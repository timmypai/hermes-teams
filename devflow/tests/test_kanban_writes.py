"""Hermes writes must fail closed; operate exclusively on temporary board files."""
from __future__ import annotations

import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import venv
from contextlib import closing
from pathlib import Path

from test_judgment import KIT

if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))
from lib import kanban_adapter as adapter


def native_interpreter() -> str:
    path = os.environ.get("DEVFLOW_TEST_HERMES_PY", "")
    if not Path(path).is_absolute() or not os.access(path, os.X_OK):
        raise RuntimeError("Not run: DEVFLOW_TEST_HERMES_PY must select an isolated test interpreter with the native Hermes SDK")
    return path


class BoardCase(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "b" / "kanban.db"
        self.db.parent.mkdir()
        with closing(sqlite3.connect(self.db)) as c, c:
            c.executescript("""
                CREATE TABLE tasks(id TEXT PRIMARY KEY, status TEXT, block_kind TEXT, goal_mode INTEGER DEFAULT 0, assignee TEXT);
                CREATE TABLE task_events(id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER, run_id INTEGER);
                INSERT INTO tasks(id, status) VALUES ('work','ready'), ('ship','todo'), ('epic','todo');
            """)

    def command(self, argv, *, check):
        return subprocess.run(argv, check=check, cwd=self.root, capture_output=True, text=True,
                              env={"HOME": str(self.root), "HERMES_HOME": str(self.root), "PATH": os.defpath})


class UnavailableWriter(BoardCase):
    def test_missing_interpreter_and_missing_sdk_never_write_directly(self):
        isolated = self.root / "venv"
        venv.EnvBuilder(with_pip=False).create(isolated)
        for py in (str(self.root / "absent-python"), str(isolated / "bin" / "python")):
            with self.subTest(interpreter=py):
                args = self.command, py, self.root, "b"
                with self.assertRaisesRegex(RuntimeError, "Hermes writer"):
                    adapter.enable_goal_mode(*args, "work")
                self.assertEqual(adapter.mark_plan_needs_input(*args, "epic", "needs review"), (None, True))
                self.assertEqual(adapter.hold_task_dependency(*args, "ship", "waiting"), (False, True))
                with closing(sqlite3.connect(self.db)) as c:
                    self.assertEqual(c.execute("SELECT status, block_kind, goal_mode FROM tasks ORDER BY id").fetchall(),
                                     [("todo", None, 0), ("todo", None, 0), ("ready", None, 0)])
                    self.assertEqual(c.execute("SELECT COUNT(*) FROM task_events").fetchone(), (0,))


class NativeWriter(BoardCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.db = self.root / "b" / "kanban.db"
        self.db.parent.mkdir()
        init_code = (
            "import sys; from pathlib import Path; "
            "from hermes_cli import kanban_db_connect as k; "
            "c = k.connect(Path(sys.argv[1])); c.close()"
        )
        subprocess.run([native_interpreter(), "-c", init_code, str(self.db)], check=True)
        with closing(sqlite3.connect(self.db)) as c, c:
            c.executemany(
                "INSERT INTO tasks(id, title, body, status, created_at) VALUES (?,?,?,?,1)",
                [("work", "w", "", "ready"), ("ship", "s", "", "todo"), ("epic", "e", "", "todo")],
            )

    def test_goal_mode_changes_only_unclaimed_pending_work(self):
        args = self.command, native_interpreter(), self.root, "b"
        with closing(sqlite3.connect(self.db)) as c, c:
            c.executemany(
                "INSERT INTO tasks(id, title, body, status, created_at) VALUES (?,?,?,?,1)",
                [(s, s, "", s) for s in ("todo", "scheduled", "running", "review", "done")],
            )
            c.execute("INSERT INTO task_events(task_id,kind,created_at) VALUES ('work','claimed',1)")
        for tid, expected in (("todo", True), ("ship", True), ("scheduled", True), ("running", False),
                              ("review", False), ("done", False), ("work", False)):
            with self.subTest(task=tid):
                self.assertEqual(adapter.enable_goal_mode(*args, tid), expected)
                with closing(sqlite3.connect(self.db)) as c:
                    self.assertEqual(c.execute("SELECT goal_mode FROM tasks WHERE id=?", (tid,)).fetchone(), (int(expected),))

    def test_native_hold_and_escalation_have_committed_events(self):
        args = self.command, native_interpreter(), self.root, "b"
        with closing(sqlite3.connect(self.db)) as c, c:
            c.execute("UPDATE tasks SET status='ready' WHERE id='epic'")
        event_id, transient = adapter.mark_plan_needs_input(*args, "epic", "needs operator review")
        self.assertFalse(transient)
        self.assertIsInstance(event_id, int)
        # todo cards must NOT fabricate a blocked event.
        self.assertEqual(adapter.mark_plan_needs_input(*args, "ship", "should not block todo"), (None, False))
        self.assertEqual(adapter.hold_task_dependency(*args, "ship", "waiting for epic"), (True, False))
        with closing(sqlite3.connect(self.db)) as c:
            self.assertEqual(c.execute("SELECT task_id, kind FROM task_events WHERE id=?", (event_id,)).fetchone(), ("epic", "blocked"))
            self.assertEqual(c.execute("SELECT id,status,block_kind FROM tasks WHERE status='blocked' ORDER BY id").fetchall(),
                             [("epic", "blocked", "needs_input"), ("ship", "blocked", "dependency")])
            self.assertEqual(c.execute("SELECT COUNT(*) FROM task_events WHERE task_id='ship' AND kind='blocked'").fetchone(), (1,))
