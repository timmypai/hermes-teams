"""Regression & native tests for onboarding bootstrap, native plan-risk blocking,
stale-answer/capability readback, explicit project binding, concrete risk reasons,
and delivery gate invariants (AC-1..AC-7).
"""
import argparse
from contextlib import closing, redirect_stdout
import io
import json
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from test_judgment import KIT, load_devflow
from test_kanban_writes import native_interpreter

ROOT = Path(__file__).resolve().parents[1]


def _load_df(root: Path):
    shutil.copy(KIT / "roles.json", root / "roles.json")
    df = load_devflow(root)
    df.DATA = root / "data"
    df.BOARDS = root / "boards"
    return df


def _create_projects_db(path: Path, projects: list[tuple[str, str, str, str | None]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path)) as c, c:
        c.execute("DROP TABLE IF EXISTS project_folders")
        c.execute("DROP TABLE IF EXISTS projects")
        c.execute(
            "CREATE TABLE projects ("
            "id TEXT PRIMARY KEY, slug TEXT, name TEXT, primary_path TEXT, "
            "board_slug TEXT, archived INTEGER DEFAULT 0)"
        )
        c.execute("CREATE TABLE project_folders (project_id TEXT, path TEXT)")
        for pid, slug, primary_path, board_slug in projects:
            c.execute(
                "INSERT INTO projects(id, slug, name, primary_path, board_slug, archived) "
                "VALUES (?, ?, ?, ?, ?, 0)",
                (pid, slug, slug, primary_path, board_slug),
            )
            c.execute("INSERT INTO project_folders(project_id, path) VALUES (?, ?)", (pid, primary_path))


def _init_git_repo(path: Path, remote_url: str, *, initial_file: str = "README.md", content: str = "hello\n") -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=path, check=True)
    (path / initial_file).write_text(content, encoding="utf-8")
    subprocess.run(["git", "add", initial_file], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    subprocess.run(["git", "remote", "add", "origin", remote_url], cwd=path, check=True)


def _init_native_board(hermes_py: str, db_path: Path, tasks: list[tuple[str, str, str, str]]) -> None:
    """Create a real Hermes Kanban DB using hermes_cli.kanban_db_connect and insert tasks."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    code = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from hermes_cli import kanban_db_connect as k, kanban_db as kb\n"
        "c = k.connect(Path(sys.argv[1]))\n"
        "try:\n"
        "    with kb.write_txn(c):\n"
        "        for tid, title, body, status in json.loads(sys.argv[2]):\n"
        "            c.execute(\n"
        "                'INSERT INTO tasks (id, title, body, status, assignee, created_at) '\n"
        "                'VALUES (?, ?, ?, ?, ?, 1000)',\n"
        "                (tid, title, body, status, 'orchestrator'),\n"
        "            )\n"
        "finally:\n"
        "    c.close()\n"
    )
    subprocess.run([hermes_py, "-c", code, str(db_path), json.dumps(tasks)], check=True)


class OnboardingBootstrapTests(unittest.TestCase):
    """AC-1: New repo without initial contract lists missing prerequisites and
    controlled bootstrap handoff steps in both repo add and repo doctor, without
    instructing direct PR card dispatch or auto-merging.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.df = _load_df(self.root)
        _create_projects_db(self.df.DATA / "projects.db", [])

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _setup_new_repo(self, slug: str, repo: str, *, with_contract: bool = False) -> Path:
        repo_dir = self.df.BOARDS / slug / "repo"
        _init_git_repo(repo_dir, f"https://github.com/{repo}.git")
        if with_contract:
            for rel, txt in {
                ".devflow/config.env": "DEVFLOW_SERVICE=0\nDEVFLOW_PORT=19001\nDEVFLOW_DEPLOY=0\n",
                ".devflow/test.sh": "#!/bin/sh\nexit 0\n",
                ".devflow/quality.sh": "#!/bin/sh\nexit 0\n",
                ".devflow/check.sh": "#!/bin/sh\nexit 0\n",
                ".devflow/verify.sh": "#!/bin/sh\nexit 0\n",
                ".github/workflows/ci.yml": "name: ci\n",
            }.items():
                p = repo_dir / rel
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(txt, encoding="utf-8")
        return repo_dir

    def test_repo_add_and_doctor_on_unbootstrapped_repo_list_bootstrap_handoff_and_forbid_pr_dispatch(self) -> None:
        slug = "alpha-svc"
        repo = "acme-org/alpha-svc"
        repo_dir = self._setup_new_repo(slug, repo, with_contract=False)
        (self.df.BOARDS / slug / "board.json").write_text(
            json.dumps({"slug": slug, "project_id": "proj-alpha", "default_workdir": str(repo_dir)}),
            encoding="utf-8",
        )
        _create_projects_db(self.df.DATA / "projects.db", [("proj-alpha", slug, str(repo_dir), slug)])

        self.df.default_branch = lambda r: "main"
        self.df.gh_json = lambda *a, **kw: {"nameWithOwner": repo, "defaultBranchRef": {"name": "main"}, "isPrivate": True, "admin": True}
        self.df.ensure_access = lambda r, l: []
        self.df.branch_file = lambda r, b, p: None
        self.df._missing_required_checks = lambda r, b: ["devflow-ci", "devflow-judgment"]
        self.df.protect_repo = lambda s: {"contract": False, "contract_note": "main 缺 .github/workflows/ci.yml"}
        self.df.gh_login = lambda role: f"{role}-acct"
        self.df.has_devflow_runner = lambda r: False
        self.df.request_runner = lambda r: "requested"
        self.df.RUNNER_WAIT = 0
        real_run = self.df.run
        self.df.run = lambda cmd, **kw: real_run(cmd, **kw) if cmd and cmd[0] == "git" else subprocess.CompletedProcess(cmd, 0, "", "")

        buf = io.StringIO()
        with redirect_stdout(buf):
            self.df.cmd_repo_add(argparse.Namespace(
                repo=repo, slug=slug, create=False, private=False, port=19001, project=None,
            ))
        add_out = json.loads(buf.getvalue())

        self.assertFalse(add_out["delivery_allowed"])
        self.assertTrue(add_out["bootstrap"]["required"])
        self.assertTrue(add_out["bootstrap"]["missing_prerequisites"])
        self.assertTrue(add_out["bootstrap"]["handoff_steps"])
        self.assertTrue(add_out["bootstrap"]["forbid_direct_pr_dispatch"])
        self.assertTrue(add_out["bootstrap"]["forbid_auto_merge"])

        # Must NOT instruct directly dispatching [OPS]/PR cards or auto-merging.
        serialized_add = json.dumps(add_out, ensure_ascii=False)
        self.assertNotIn("在 [OPS] worktree", serialized_add)
        self.assertNotIn("補齊後走 PR", serialized_add)
        self.assertIn("devflow contract", serialized_add)
        self.assertIn("devflow repo protect", serialized_add)
        self.assertIn("devflow repo doctor", serialized_add)

        # Now check repo doctor on the same unbootstrapped repo.
        buf2 = io.StringIO()
        with redirect_stdout(buf2), self.assertRaises(SystemExit) as cm:
            self.df.cmd_repo_doctor(argparse.Namespace(slug=slug))
        self.assertEqual(cm.exception.code, 1)
        doc_out = json.loads(buf2.getvalue())

        self.assertFalse(doc_out["delivery_allowed"])
        self.assertTrue(doc_out["bootstrap"]["required"])
        self.assertTrue(doc_out["bootstrap"]["missing_prerequisites"])
        self.assertTrue(doc_out["bootstrap"]["handoff_steps"])
        serialized_doc = json.dumps(doc_out, ensure_ascii=False)
        self.assertNotIn("在 [OPS] worktree", serialized_doc)
        self.assertNotIn("補齊後走 PR", serialized_doc)

    def test_repo_doctor_allows_delivery_only_after_prerequisites_read_back_complete(self) -> None:
        slug = "beta-svc"
        repo = "acme-org/beta-svc"
        repo_dir = self._setup_new_repo(slug, repo, with_contract=True)
        (self.df.BOARDS / slug / "board.json").write_text(
            json.dumps({"slug": slug, "project_id": "proj-beta", "default_workdir": str(repo_dir)}),
            encoding="utf-8",
        )
        _create_projects_db(self.df.DATA / "projects.db", [("proj-beta", slug, str(repo_dir), slug)])
        self.df.save_state({slug: {
            "slug": slug, "repo": repo, "path": str(repo_dir), "port": 19001, "default_branch": "main",
            "github": {"dev": "dev-acct", "reviewer": "rev-acct"},
        }})

        self.df.deploy_readiness = lambda s: [
            {"id": "contract-files", "ok": True, "detail": ""},
            {"id": "port", "ok": True, "detail": ""},
            {"id": "ci-required", "ok": True, "detail": ""},
        ]
        self.df.gh_login = lambda role: f"{role}-acct"
        self.df.standard_lib.check_standard_delivery_dir = lambda *a, **kw: {
            "ok": True, "checked": [], "missing": [], "drifted": [], "custom_allowed": False, "findings": [],
        }

        buf = io.StringIO()
        with redirect_stdout(buf):
            self.df.cmd_repo_doctor(argparse.Namespace(slug=slug))
        doc_out = json.loads(buf.getvalue())
        self.assertTrue(doc_out["delivery_allowed"])
        self.assertFalse(doc_out["bootstrap"]["required"])
        self.assertEqual(doc_out["bootstrap"]["missing_prerequisites"], [])
        self.assertEqual(doc_out["bootstrap"]["handoff_steps"], [])


class NativePlanRiskAndRecurrenceTests(unittest.TestCase):
    """AC-2 & AC-3 (native): Native Hermes Kanban transitions for mark_plan_needs_input,
    idempotency on ready cards, no fabricated blocked events on todo/scheduled,
    preservation of existing unanswered questions, and native triage recurrence counting.
    """

    def setUp(self) -> None:
        self.hermes_py = native_interpreter()
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.df = _load_df(self.root)
        self.df.HERMES_PY = self.hermes_py

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_processing_plan_risk_twice_on_ready_card_performs_single_native_transition(self) -> None:
        board = "b-ready"
        db = self.df.BOARDS / board / "kanban.db"
        epic_body = "## 使用者原話\n只修登入錯誤\n## 驗收\n- AC-1 [cli] 修登入\n"
        _init_native_board(self.hermes_py, db, [("t_ep", "[EPIC] login", epic_body, "ready")])

        cards = {
            "t_ep": {
                "id": "t_ep", "title": "[EPIC] login", "body": epic_body,
                "status": "ready", "block_kind": None, "parents": [], "children": [],
            },
        }
        rhash = "hash_v1"
        gating = ["scope_creep（p=0.90）：新增了與登入無關的帳單模組"]
        rep = {"plan_risk_hash": rhash, "gating_risks": gating}

        # Process plan risk TWICE for the same plan version (even with fresh tick state!).
        st1: dict = {}
        esc1, _ = self.df._apply_plan_risk_needs_input(board, "t_ep", cards, rep, st1)
        self.assertTrue(esc1)

        # Reload card status from DB as a second tick would, with a fresh state dict.
        with closing(sqlite3.connect(db)) as c:
            c.row_factory = sqlite3.Row
            row = dict(c.execute("SELECT status, block_kind, block_recurrences FROM tasks WHERE id = 't_ep'").fetchone())
        cards["t_ep"]["status"] = row["status"]
        cards["t_ep"]["block_kind"] = row["block_kind"]

        st2: dict = {}
        esc2, _ = self.df._apply_plan_risk_needs_input(board, "t_ep", cards, rep, st2)
        self.assertFalse(esc2)

        # Verify card status, task_runs, block_recurrences, and blocked events equal ONE native operation.
        with closing(sqlite3.connect(db)) as c:
            status, bkind, recur = c.execute(
                "SELECT status, block_kind, block_recurrences FROM tasks WHERE id = 't_ep'"
            ).fetchone()
            blocked_events = c.execute(
                "SELECT id, kind, run_id FROM task_events WHERE task_id = 't_ep' AND kind = 'blocked'"
            ).fetchall()
            runs = c.execute("SELECT id, outcome FROM task_runs WHERE task_id = 't_ep'").fetchall()

        self.assertEqual(status, "blocked")
        self.assertEqual(bkind, "needs_input")
        self.assertEqual(recur, 1)
        self.assertEqual(len(blocked_events), 1)
        self.assertEqual(len(runs), 1)
        self.assertEqual(blocked_events[0][2], runs[0][0])

    def test_todo_and_scheduled_cards_do_not_fabricate_blocked_events(self) -> None:
        board = "b-nonready"
        db = self.df.BOARDS / board / "kanban.db"
        _init_native_board(self.hermes_py, db, [
            ("t_todo", "[EPIC] todo", "body", "todo"),
            ("t_sched", "[EPIC] sched", "body", "scheduled"),
        ])

        for tid, expected_status in (("t_todo", "todo"), ("t_sched", "scheduled")):
            ev, transient = self.df.mark_plan_needs_input(board, tid, "should not fabricate")
            self.assertIsNone(ev)
            self.assertFalse(transient)
            with closing(sqlite3.connect(db)) as c:
                status, bkind, recur = c.execute(
                    "SELECT status, block_kind, block_recurrences FROM tasks WHERE id = ?", (tid,)
                ).fetchone()
                evs = c.execute("SELECT id FROM task_events WHERE task_id = ? AND kind = 'blocked'", (tid,)).fetchall()
            self.assertEqual(status, expected_status)
            self.assertIsNone(bkind)
            self.assertEqual(recur, 0)
            self.assertEqual(evs, [])

    def test_existing_unanswered_question_event_id_and_content_are_preserved(self) -> None:
        board = "b-existing"
        db = self.df.BOARDS / board / "kanban.db"
        _init_native_board(self.hermes_py, db, [("t_ep", "[EPIC] q", "body", "ready")])

        # First create an unrelated native unanswered question.
        ev1, _ = self.df.mark_plan_needs_input(board, "t_ep", "既有未回覆問題：請確認資料庫遷移窗口")
        self.assertIsInstance(ev1, int)

        # Now attempt to escalate plan risk on the same card.
        cards = {
            "t_ep": {
                "id": "t_ep", "title": "[EPIC] q", "body": "body",
                "status": "blocked", "block_kind": "needs_input", "parents": [], "children": [],
            },
        }
        st: dict = {}
        esc, _ = self.df._apply_plan_risk_needs_input(
            board, "t_ep", cards, {"plan_risk_hash": "hash_new", "gating_risks": ["scope_creep"]}, st,
        )
        self.assertFalse(esc)

        with closing(sqlite3.connect(db)) as c:
            evs = c.execute(
                "SELECT id, payload FROM task_events WHERE task_id = 't_ep' AND kind = 'blocked' ORDER BY id"
            ).fetchall()
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0][0], ev1)
        self.assertIn("既有未回覆問題：請確認資料庫遷移窗口", evs[0][1])

    def test_repeated_blocking_for_same_reason_enters_triage_via_native_recurrence(self) -> None:
        board = "b-triage"
        db = self.df.BOARDS / board / "kanban.db"
        _init_native_board(self.hermes_py, db, [("t_ep", "[EPIC] loop", "body", "ready")])

        unblock_code = (
            "import sys\n"
            "from pathlib import Path\n"
            "from hermes_cli import kanban_db_connect as k, kanban_db as kb\n"
            "c = k.connect(Path(sys.argv[1]))\n"
            "try:\n"
            "    assert kb.unblock_task(c, sys.argv[2])\n"
            "finally:\n"
            "    c.close()\n"
        )

        # Repeat block -> unblock -> block cycle until native BLOCK_RECURRENCE_LIMIT enters triage.
        entered_triage = False
        for _ in range(5):
            ev, failed = self.df.mark_plan_needs_input(board, "t_ep", "recurring plan risk")
            self.assertFalse(failed)
            self.assertIsInstance(ev, int)
            with closing(sqlite3.connect(db)) as c:
                cur_status = c.execute("SELECT status FROM tasks WHERE id = 't_ep'").fetchone()[0]
            if cur_status == "triage":
                entered_triage = True
                break
            subprocess.run([self.hermes_py, "-c", unblock_code, str(db), "t_ep"], check=True)

        self.assertTrue(entered_triage, "expected native recurrence cap to transition card to triage")
        with closing(sqlite3.connect(db)) as c:
            status, bkind, recur = c.execute(
                "SELECT status, block_kind, block_recurrences FROM tasks WHERE id = 't_ep'"
            ).fetchone()
            loop_evs = c.execute(
                "SELECT id FROM task_events WHERE task_id = 't_ep' AND kind = 'block_loop_detected'"
            ).fetchall()
        self.assertEqual(status, "triage")
        self.assertEqual(bkind, "needs_input")
        self.assertGreaterEqual(recur, 2)
        self.assertEqual(len(loop_evs), 1)

    def test_bind_project_migrates_stale_open_cards_writes_audit_event_and_clears_plan_rules(self) -> None:
        """Open EPIC with legacy BOARDS/<slug>/repo workspace_path + archived project_id is detected
        by binding_plan / repo doctor, migrated atomically by bind_project (even on an already-bound
        board) with an audit event, clears outside_project in plan_rules, and leaves done cards and
        unrelated external workspace_path cards untouched (fail-closed)."""
        slug = "migrate-board"
        repo = "acme-org/migrate-svc"
        bound_dir = self.root / "workspaces" / "migrate-svc"
        legacy_dir = self.df.BOARDS / slug / "repo"
        unrelated_dir = self.root / "unrelated-external"
        _init_git_repo(bound_dir, f"https://github.com/{repo}.git")
        legacy_dir.mkdir(parents=True, exist_ok=True)
        unrelated_dir.mkdir(parents=True, exist_ok=True)

        self.df.save_state({
            slug: {
                "slug": slug,
                "repo": repo,
                "path": str(bound_dir),
                "port": 19150,
                "default_branch": "main",
                "contract": True,
            },
        })
        (self.df.BOARDS / slug / "board.json").write_text(
            json.dumps({"slug": slug, "project_id": "proj-active", "default_workdir": str(bound_dir)}),
            encoding="utf-8",
        )
        # Create projects.db with active bound project + archived legacy project for the same board.
        _create_projects_db(
            self.df.DATA / "projects.db",
            [("proj-active", slug, str(bound_dir), slug)],
        )
        with closing(sqlite3.connect(self.df.DATA / "projects.db")) as c:
            c.execute(
                "INSERT INTO projects (id, slug, name, primary_path, board_slug, archived) VALUES (?, ?, ?, ?, ?, 1)",
                ("proj-archived", f"{slug}-old", f"{slug}-old", str(legacy_dir), slug),
            )
            c.commit()

        epic_body = (
            "## 驗收\n"
            "- AC-1 [cli] 驗證綁定後不再誤報\n"
            "  - S1: 正常情境\n"
            "    - Given: 已綁定工作區\n"
            "    - When: 執行檢查\n"
            "    - Then: 通過\n"
        )
        db = self.df.BOARDS / slug / "kanban.db"
        _init_native_board(
            self.hermes_py,
            db,
            [
                ("t_ep", "[EPIC] migrate me", epic_body, "ready"),
                ("t_done", "[RES] done legacy", "done", "done"),
                ("t_ext", "[RES] unrelated ext", "external", "ready"),
            ],
        )
        # Set workspace_kind, workspace_path, and project_id via native DB write.
        set_ws_code = (
            "import sys\n"
            "from pathlib import Path\n"
            "from hermes_cli import kanban_db_connect as k, kanban_db as kb\n"
            "c = k.connect(Path(sys.argv[1]))\n"
            "try:\n"
            "    with kb.write_txn(c):\n"
            "        c.execute(\"UPDATE tasks SET workspace_kind='dir', workspace_path=?, project_id=? WHERE id='t_ep'\", (sys.argv[2], 'proj-archived'))\n"
            "        c.execute(\"UPDATE tasks SET workspace_kind='dir', workspace_path=?, project_id=? WHERE id='t_done'\", (sys.argv[2], 'proj-archived'))\n"
            "        c.execute(\"UPDATE tasks SET workspace_kind='dir', workspace_path=?, project_id=? WHERE id='t_ext'\", (sys.argv[3], 'proj-active'))\n"
            "finally:\n"
            "    c.close()\n"
        )
        subprocess.run([self.hermes_py, "-c", set_ws_code, str(db), str(legacy_dir), str(unrelated_dir)], check=True)

        # 1. Before migration: binding_plan detects migrate-open-cards; doctor reports state='needs-bind'.
        proj, actions, problems = self.df.binding_plan(slug)
        self.assertEqual(proj["id"], "proj-active")
        self.assertEqual(problems, [])
        self.assertIn("migrate-open-cards", actions)

        orig_deploy_readiness = self.df.deploy_readiness
        orig_gh_login = self.df.gh_login
        self.addCleanup(setattr, self.df, "deploy_readiness", orig_deploy_readiness)
        self.addCleanup(setattr, self.df, "gh_login", orig_gh_login)
        self.df.deploy_readiness = lambda s: []
        self.df.gh_login = lambda role: f"{role}-acct"
        buf = io.StringIO()
        with redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
            self.df.cmd_repo_doctor(argparse.Namespace(slug=slug))
        self.assertEqual(cm.exception.code, 1)
        doc_before = json.loads(buf.getvalue())
        self.assertEqual(doc_before["state"], "needs-bind")
        self.assertIn("migrate-open-cards", doc_before["actions"])

        # 2. Before migration: plan_rule_findings reports outside_project with owner=operator, repair_mode=operator_escalate.
        cards_before = self.df.plan_cards(slug, "t_ep")
        findings_before = self.df.plan_rule_findings(slug, "t_ep", cards_before)
        outside = [f for f in findings_before if f["code"] == "outside_project"]
        self.assertEqual(len(outside), 1)
        self.assertEqual(outside[0]["owner"], "operator")
        self.assertEqual(outside[0]["repair_mode"], "operator_escalate")

        # 3. Run bind_project on the ALREADY-BOUND board -> migrates t_ep only, writes audit event.
        res = self.df.bind_project(slug)
        self.assertEqual(res["id"], "proj-active")
        self.assertEqual(res["migrated_cards"], ["t_ep"])

        with closing(sqlite3.connect(db)) as c:
            c.row_factory = sqlite3.Row
            rows = {r["id"]: dict(r) for r in c.execute("SELECT id, workspace_path, project_id FROM tasks")}
            evs = [dict(r) for r in c.execute("SELECT task_id, kind, payload FROM task_events WHERE kind = 'workspace_migrated'")]

        self.assertEqual(rows["t_ep"]["workspace_path"], str(bound_dir.resolve()))
        self.assertEqual(rows["t_ep"]["project_id"], "proj-active")
        # Done card and unrelated external path card are NOT migrated (fail-closed).
        self.assertEqual(rows["t_done"]["workspace_path"], str(legacy_dir))
        self.assertEqual(rows["t_done"]["project_id"], "proj-archived")
        self.assertEqual(rows["t_ext"]["workspace_path"], str(unrelated_dir))
        self.assertEqual(rows["t_ext"]["project_id"], "proj-active")
        # Audit event recorded for t_ep only.
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["task_id"], "t_ep")
        payload = json.loads(evs[0]["payload"])
        self.assertEqual(payload["from_workspace_path"], str(legacy_dir))
        self.assertEqual(payload["to_workspace_path"], str(bound_dir.resolve()))
        self.assertEqual(payload["from_project_id"], "proj-archived")
        self.assertEqual(payload["to_project_id"], "proj-active")

        # 4. After migration: plan_rules returns [] for t_ep, doctor reports state='ok', and re-run is idempotent.
        cards_after = self.df.plan_cards(slug, "t_ep")
        self.assertEqual(self.df.plan_rules(slug, "t_ep", cards_after), [])

        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            try:
                self.df.cmd_repo_doctor(argparse.Namespace(slug=slug))
            except SystemExit:
                pass
        doc_after = json.loads(buf2.getvalue())
        self.assertEqual(doc_after["state"], "ok")
        self.assertEqual(doc_after["actions"], [])

        res2 = self.df.bind_project(slug)
        self.assertEqual(res2["actions"], [])
        self.assertEqual(res2["migrated_cards"], [])


class StaleAnswerAndCapabilityReadbackTests(unittest.TestCase):
    """AC-3: Stale question/plan-version answers exit non-zero without resuming,
    replan answer leaves ship merge unmerged when risk persists, and capability
    answer when readback still shows missing prerequisites leaves card blocked.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.df = _load_df(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_board_db(
        self,
        board: str,
        tasks: list[tuple[str, str, str, str, str | None]],
        events: list[tuple[int, str, str, str]],
        links: list[tuple[str, str]] | None = None,
        *,
        full_schema: bool = True,
    ) -> Path:
        db = self.df.BOARDS / board / "kanban.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        extra_cols = (
            ", workspace_kind TEXT DEFAULT 'dir', workspace_path TEXT DEFAULT '', "
            "completion_contract TEXT DEFAULT '', created_by TEXT DEFAULT '', "
            "result TEXT DEFAULT '', goal_mode INTEGER DEFAULT 0"
            if full_schema else ""
        )
        with closing(sqlite3.connect(db)) as c, c:
            c.executescript(f"""
                CREATE TABLE tasks (
                    id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, block_kind TEXT,
                    assignee TEXT DEFAULT 'orchestrator', created_at INTEGER DEFAULT 1000{extra_cols}
                );
                CREATE TABLE task_links (parent_id TEXT, child_id TEXT);
                CREATE TABLE task_events (
                    id INTEGER PRIMARY KEY, task_id TEXT, kind TEXT, payload TEXT, created_at INTEGER DEFAULT 1000
                );
            """)
            c.executemany("INSERT INTO tasks(id, title, body, status, block_kind) VALUES (?,?,?,?,?)", tasks)
            c.executemany("INSERT INTO task_events(id, task_id, kind, payload) VALUES (?,?,?,?)", events)
            if links:
                c.executemany("INSERT INTO task_links(parent_id, child_id) VALUES (?,?)", links)
        return db

    def test_answer_to_older_question_after_new_question_fails_without_resuming(self) -> None:
        board = "b-stale-q"
        self._make_board_db(
            board,
            [("t_ep", "[EPIC] e", "body", "blocked", "needs_input")],
            [
                (10, "t_ep", "blocked", json.dumps({"kind": "needs_input", "reason": "older question"})),
                (20, "t_ep", "blocked", json.dumps({"kind": "needs_input", "reason": "newer question"})),
            ],
        )
        resumed: list[str] = []
        self.df.resume = lambda b, tid, *a, **kw: resumed.append(tid)
        self.df.kanban = lambda *a, **kw: ""

        with self.assertRaises(SystemExit) as cm:
            self.df.answer(board, "t_ep", 10, "A", "App 對話")
        self.assertNotEqual(cm.exception.code, 0)
        self.assertEqual(resumed, [])

    def test_answer_to_old_plan_version_after_plan_edit_fails_without_resuming(self) -> None:
        board = "b-stale-plan"
        old_hash = "111111111111"
        new_hash = "222222222222"
        reason = (
            f"問題：自動計畫風險檢查發現以下疑慮（計畫雜湊：{old_hash}）。\n"
            f"選項：\nA. 退回重規劃\nB. devflow approve-plan {board} t_ep --plan-hash {old_hash}"
        )
        self._make_board_db(
            board,
            [("t_ep", "[EPIC] e", "## 驗收\n- AC-1 [cli] updated\n", "blocked", "needs_input")],
            [(11, "t_ep", "blocked", json.dumps({"kind": "needs_input", "reason": reason}))],
        )
        # plan-risk.json now points to new_hash (plan was edited after question 11 was raised).
        self.df.save_plan_risk_state({
            self.df.plan_risk_key(board, "t_ep"): {
                "status": "pending",
                "rhash": new_hash,
                "gating": ["scope_creep"],
                "question_event_id": 11,
            }
        })
        resumed: list[str] = []
        self.df.resume = lambda b, tid, *a, **kw: resumed.append(tid)
        self.df.kanban = lambda *a, **kw: ""

        with self.assertRaises(SystemExit) as cm:
            self.df.answer(board, "t_ep", 11, "A 退回重規劃", "App 對話")
        self.assertNotEqual(cm.exception.code, 0)
        self.assertEqual(resumed, [])

    def test_capability_answer_stays_blocked_when_readback_still_missing_prerequisites(self) -> None:
        board = "b-cap"
        repo = "acme-org/cap-svc"
        self.df.save_state({board: {
            "repo": repo, "path": str(self.root / "cap"), "port": 19002, "default_branch": "main",
            "github": {"dev": "dev-acct", "reviewer": "rev-acct"},
        }})
        reason = (
            f"問題：{repo} 的交付通道未就緒（ci-required）；需要授權者修復後重新檢查，未合併。\n"
            f"- ci-required：main 的保護規則缺少必過檢查 devflow-ci, devflow-judgment"
        )
        self._make_board_db(
            board,
            [("t_sh", "[SHIP] s", "EPIC: t_ep", "blocked", "capability")],
            [(30, "t_sh", "blocked", json.dumps({"kind": "capability", "reason": reason}))],
        )
        # Live readback STILL reports ci-required failing.
        self.df.deploy_readiness = lambda s: [
            {"id": "ci-required", "ok": False, "detail": "main 缺少 devflow-ci, devflow-judgment"},
        ]
        resumed: list[str] = []
        self.df.resume = lambda b, tid, *a, **kw: resumed.append(tid)
        self.df.kanban = lambda *a, **kw: ""

        with self.assertRaises(SystemExit) as cm:
            self.df.answer(board, "t_sh", 30, "已補好分支保護", "App 對話")
        self.assertNotEqual(cm.exception.code, 0)
        self.assertEqual(resumed, [])

        # Confirm card remains blocked:capability in DB.
        with closing(sqlite3.connect(self.df.BOARDS / board / "kanban.db")) as c:
            status, bkind = c.execute("SELECT status, block_kind FROM tasks WHERE id = 't_sh'").fetchone()
        self.assertEqual((status, bkind), ("blocked", "capability"))

    def test_replan_answer_still_leaves_ship_merge_unmerged_when_risk_unresolved(self) -> None:
        board = "b-replan"
        repo = "acme-org/replan-svc"
        self.df.save_state({board: {
            "slug": board, "repo": repo, "path": str(self.root / "rp"), "port": 19003, "default_branch": "main",
            "github": {"dev": "dev-acct", "reviewer": "rev-acct"},
        }})
        db = self._make_board_db(
            board,
            [
                ("t_ep", "[EPIC] e", "## 驗收\n- AC-1 [cli] ok\n", "blocked", "needs_input"),
                ("t_dev", "[DEV] d", "覆蓋：AC-1\n", "todo", None),
                ("t_sh", "[SHIP] s", "覆蓋：AC-1\n", "todo", None),
            ],
            [],
            links=[("t_dev", "t_sh"), ("t_sh", "t_ep")],
        )
        rhash = self.df.plan_risk_fingerprint("t_ep", self.df.plan_cards(board, "t_ep"), ["scope_creep"])
        reason = (
            f"問題：自動計畫風險檢查發現以下疑慮（計畫雜湊：{rhash}）。\n"
            f"選項：\nA. 退回重規劃\nB. devflow approve-plan {board} t_ep --plan-hash {rhash}"
        )
        with closing(sqlite3.connect(db)) as c, c:
            c.execute(
                "INSERT INTO task_events(id, task_id, kind, payload) VALUES (?,?,?,?)",
                (40, "t_ep", "blocked", json.dumps({"kind": "needs_input", "reason": reason})),
            )
        self.df.save_plan_risk_state({
            self.df.plan_risk_key(board, "t_ep"): {
                "status": "pending", "rhash": rhash, "gating": ["scope_creep"], "question_event_id": 40,
            }
        })

        def fake_resume(b, tid, *a, **kw):
            with closing(sqlite3.connect(db)) as c, c:
                c.execute("UPDATE tasks SET status = 'ready', block_kind = NULL WHERE id = ?", (tid,))
            return "resumed"

        self.df.resume = fake_resume
        self.df.kanban = lambda *a, **kw: ""

        # User answers A (replan) — transitions t_ep out of blocked, does NOT approve risk.
        res = self.df.answer(board, "t_ep", 40, "A 退回重規劃", "App 對話")
        self.assertEqual(res, "resumed")
        with closing(sqlite3.connect(db)) as c:
            status, bkind = c.execute("SELECT status, block_kind FROM tasks WHERE id = 't_ep'").fetchone()
        self.assertEqual((status, bkind), ("ready", None))

        # ship merge MUST still report unmerged (exit 7) while risk is unresolved.
        self.df.deploy_readiness = lambda s: []
        self.df.gh_login = lambda role: "rev-acct" if role == "reviewer" else "dev-acct"
        self.df.pr_meta = lambda r, n: {
            "number": n, "state": "OPEN", "isDraft": False, "title": "feat", "body": "EPIC: t_ep",
            "baseRefName": "main", "headRefName": "feat", "headRefOid": "a" * 40,
            "author": {"login": "dev-acct"}, "mergeable": "MERGEABLE",
            "statusCheckRollup": [{"name": "devflow-ci", "conclusion": "SUCCESS"}],
        }
        self.df.pr_files = lambda r, n: ["src/app.py"]
        self.df.pr_reviews = lambda r, n: [{"user": "rev-acct", "state": "APPROVED", "commit_id": "a" * 40, "submitted_at": "2026-12-07T00:00:00Z"}]
        self.df.workflow_runs = lambda *a, **kw: [{"id": 1, "head_sha": "a" * 40, "status": "completed", "conclusion": "success"}]
        self.df.pick_run = lambda *a, **kw: {"id": 1, "head_sha": "a" * 40, "status": "completed", "conclusion": "success"}
        self.df.ci_problem = lambda *a, **kw: None
        self.df.gate = lambda s, r, n, pr: ({"fingerprint": "fp1", "head": "a" * 40}, "ok")
        self.df.resolve_pr_judgment_inputs = lambda s, r, n, pr: ({"epic_id": "t_ep"}, {}, "fp1")
        buf = io.StringIO()
        with redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
            self.df.cmd_ship_merge(argparse.Namespace(
                board=board, pr=1, epic="t_ep", card="t_sh", no_merge=False,
            ))
        self.assertEqual(cm.exception.code, 7)
        out = json.loads(buf.getvalue())
        self.assertFalse(out["merged"])
        self.assertTrue(out["plan_risk_blocked"])

    def test_valid_answer_with_task_links_succeeds_while_changed_plan_or_older_event_fails(self) -> None:
        for full_schema in (True, False):
            board = f"b-links-{'full' if full_schema else 'min'}"
            tasks = [
                ("t_ep", "[EPIC] e", "## 驗收\n- AC-1 [cli] ok\n", "blocked", "needs_input"),
                ("t_dev", "[DEV] d", "覆蓋：AC-1\n", "todo", None),
                ("t_sh", "[SHIP] s", "覆蓋：AC-1\n", "todo", None),
                ("t_arch", "[DEV] old", "覆蓋：AC-1\n", "archived", None),
                ("t_other", "[EPIC] other", "unrelated\n", "todo", None),
            ]
            links = [
                ("t_dev", "t_sh"),
                ("t_sh", "t_ep"),
                ("t_arch", "t_sh"),
                ("t_other", "t_ep"),
            ]
            db = self._make_board_db(board, tasks, [], links=links, full_schema=full_schema)
            cards = self.df.plan_cards(board, "t_ep") if full_schema else self.df._plan_cards_from_db(board, "t_ep")
            self.assertEqual(set(cards.keys()), {"t_ep", "t_dev", "t_sh"})
            self.assertEqual(cards["t_sh"]["parents"], ["t_dev"])
            self.assertEqual(cards["t_ep"]["parents"], ["t_sh"])

            rhash = self.df.plan_risk_fingerprint("t_ep", cards, ["scope_creep"])
            reason = (
                f"問題：自動計畫風險檢查發現以下疑慮（計畫雜湊：{rhash}）。\n"
                f"選項：\nA. 退回重規劃\nB. devflow approve-plan {board} t_ep --plan-hash {rhash}"
            )
            with closing(sqlite3.connect(db)) as c, c:
                c.executemany(
                    "INSERT INTO task_events(id, task_id, kind, payload) VALUES (?,?,?,?)",
                    [
                        (50, "t_ep", "blocked", json.dumps({"kind": "needs_input", "reason": "older question"})),
                        (60, "t_ep", "blocked", json.dumps({"kind": "needs_input", "reason": reason})),
                    ],
                )
            self.df.save_plan_risk_state({
                self.df.plan_risk_key(board, "t_ep"): {
                    "status": "pending", "rhash": rhash, "gating": ["scope_creep"], "question_event_id": 60,
                }
            })

            resumed: list[str] = []

            def fake_resume(b, tid, *a, **kw):
                resumed.append(tid)
                with closing(sqlite3.connect(db)) as c, c:
                    c.execute("UPDATE tasks SET status = 'ready', block_kind = NULL WHERE id = ?", (tid,))
                return "resumed"

            self.df.resume = fake_resume
            self.df.kanban = lambda *a, **kw: ""

            # 1) Older event (50) fails without resuming.
            with self.assertRaises(SystemExit) as cm_old:
                self.df.cmd_answer(argparse.Namespace(
                    slug=board, task="t_ep", event=50, text="A", where="App 對話", add_scope=[],
                ))
            self.assertNotEqual(cm_old.exception.code, 0)
            self.assertEqual(resumed, [])

            # 2) Valid answer to unchanged active plan-risk question (60) succeeds (exit 0).
            buf = io.StringIO()
            with redirect_stdout(buf):
                self.df.cmd_answer(argparse.Namespace(
                    slug=board, task="t_ep", event=60, text="A 退回重規劃", where="App 對話", add_scope=[],
                ))
            self.assertEqual(buf.getvalue().strip(), "resumed")
            self.assertEqual(resumed, ["t_ep"])

            # 3) Re-block on event 60, then mutate linked DEV card (via task_links) -> answer MUST fail!
            with closing(sqlite3.connect(db)) as c, c:
                c.execute("UPDATE tasks SET status = 'blocked', block_kind = 'needs_input' WHERE id = 't_ep'")
                c.execute("UPDATE tasks SET body = '覆蓋：AC-1\n新增未核准重構\n' WHERE id = 't_dev'")
            resumed.clear()
            with self.assertRaises(SystemExit) as cm_mut:
                self.df.cmd_answer(argparse.Namespace(
                    slug=board, task="t_ep", event=60, text="A 退回重規劃", where="App 對話", add_scope=[],
                ))
            self.assertNotEqual(cm_mut.exception.code, 0)
            self.assertEqual(resumed, [])


class ExplicitProjectBindingTests(unittest.TestCase):
    """AC-4 & AC-5: Explicit --project targeting preserves existing project identity
    and primary_path, keeps registry/board/project consistent and idempotent on rerun;
    binding stops without writing on multiple candidates, mismatched git remote,
    non-empty non-git dir, or occupied board; write failure allows readback without
    reporting completion or destroying files/history.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.df = _load_df(self.root)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_repo_add_with_explicit_project_preserves_identity_and_path_and_is_idempotent(self) -> None:
        slug = "custom-board"
        repo = "org-x/custom-app"
        proj_id = "proj-existing-99"
        primary = self.root / "user-workspace" / "custom-app"
        _init_git_repo(primary, f"https://github.com/{repo}.git", initial_file="app.py", content="print(1)\n")
        _create_projects_db(self.df.DATA / "projects.db", [(proj_id, "my-desktop-proj", str(primary), None)])

        board_dir = self.df.BOARDS / slug
        board_meta: dict = {"slug": slug, "project_id": None}
        created_projects: list[str] = []

        real_run = self.df.run

        def fake_run(cmd, **kw):
            if cmd and cmd[0] == "git":
                return real_run(cmd, **kw)
            if "set-default-workdir" in cmd:
                board_meta["default_workdir"] = cmd[-1]
                (board_dir / "board.json").write_text(json.dumps(board_meta), encoding="utf-8")
            elif "boards" in cmd and "create" in cmd:
                board_dir.mkdir(parents=True, exist_ok=True)
                (board_dir / "board.json").write_text(json.dumps(board_meta), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        def fake_bind_board(pid_or_slug, bslug):
            with closing(sqlite3.connect(self.df.DATA / "projects.db")) as c, c:
                c.execute("UPDATE projects SET board_slug = ? WHERE id = ? OR slug = ?", (bslug, pid_or_slug, pid_or_slug))

        def fake_set_board_project(bslug, pid):
            board_meta["project_id"] = pid
            (board_dir / "board.json").write_text(json.dumps(board_meta), encoding="utf-8")

        self.df.run = fake_run
        self.df.gh_login = lambda role: f"{role}-x"
        self.df.ensure_access = lambda r, l: []
        self.df.gh_json = lambda *a, **kw: {"nameWithOwner": repo, "defaultBranchRef": {"name": "main"}, "isPrivate": True}
        self.df.has_devflow_runner = lambda r: True
        self.df.bind_board = fake_bind_board
        self.df.set_board_project = fake_set_board_project
        self.df.create_project = lambda *a, **kw: created_projects.append(str(a)) or "dup"
        self.df.default_branch = lambda r: "main"
        self.df.protect_repo = lambda s: {"contract": True, "contract_note": ""}
        self.df.deploy_readiness = lambda s: []

        # First run: repo add --project proj-existing-99
        buf1 = io.StringIO()
        with redirect_stdout(buf1):
            self.df.cmd_repo_add(argparse.Namespace(
                repo=repo, slug=slug, create=False, private=False, port=19100, project=proj_id,
            ))
        out1 = json.loads(buf1.getvalue())
        self.assertEqual(out1["path"], str(primary))
        self.assertEqual(out1["project"]["id"], proj_id)
        self.assertEqual(created_projects, [])
        self.assertEqual(self.df.load_state()[slug]["path"], str(primary))
        self.assertEqual(board_meta["default_workdir"], str(primary))
        self.assertEqual(board_meta["project_id"], proj_id)

        # Second run WITHOUT --project (rerun idempotency: must NOT revert to default path or duplicate project!)
        buf2 = io.StringIO()
        with redirect_stdout(buf2):
            self.df.cmd_repo_add(argparse.Namespace(
                repo=repo, slug=slug, create=False, private=False, port=None, project=None,
            ))
        out2 = json.loads(buf2.getvalue())
        self.assertEqual(out2["path"], str(primary))
        self.assertEqual(out2["project"]["id"], proj_id)
        self.assertEqual(created_projects, [])
        self.assertEqual(self.df.load_state()[slug]["path"], str(primary))
        self.assertFalse((self.df.BOARDS / slug / "repo").exists())

        # Third run WITH --project again: still idempotent.
        buf3 = io.StringIO()
        with redirect_stdout(buf3):
            self.df.cmd_repo_add(argparse.Namespace(
                repo=repo, slug=slug, create=False, private=False, port=None, project=proj_id,
            ))
        out3 = json.loads(buf3.getvalue())
        self.assertEqual(out3["path"], str(primary))
        self.assertEqual(out3["project"]["id"], proj_id)
        self.assertEqual(created_projects, [])

    def test_repo_bind_with_explicit_project_aligns_registry_workdir_and_bidirectional_links(self) -> None:
        slug = "bind-board"
        repo = "org-y/bind-app"
        proj_id = "proj-target-77"
        primary = self.root / "desktop" / "bind-app"
        old_clone = self.df.BOARDS / slug / "repo"
        _init_git_repo(primary, f"https://github.com/{repo}.git")
        _init_git_repo(old_clone, f"https://github.com/{repo}.git")
        _create_projects_db(self.df.DATA / "projects.db", [(proj_id, "bind-app-proj", str(primary), None)])
        self.df.save_state({slug: {
            "slug": slug, "repo": repo, "path": str(old_clone), "port": 19101, "default_branch": "main",
            "github": {"dev": "d", "reviewer": "r"},
        }})
        board_dir = self.df.BOARDS / slug
        board_dir.mkdir(parents=True, exist_ok=True)
        board_meta = {"slug": slug, "project_id": None, "default_workdir": str(old_clone)}
        (board_dir / "board.json").write_text(json.dumps(board_meta), encoding="utf-8")

        real_run = self.df.run

        def fake_run(cmd, **kw):
            if cmd and cmd[0] == "git":
                return real_run(cmd, **kw)
            if "set-default-workdir" in cmd:
                board_meta["default_workdir"] = cmd[-1]
                (board_dir / "board.json").write_text(json.dumps(board_meta), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")

        def fake_bind_board(pid_or_slug, bslug):
            with closing(sqlite3.connect(self.df.DATA / "projects.db")) as c, c:
                c.execute("UPDATE projects SET board_slug = ? WHERE id = ? OR slug = ?", (bslug, pid_or_slug, pid_or_slug))

        def fake_set_board_project(bslug, pid):
            board_meta["project_id"] = pid
            (board_dir / "board.json").write_text(json.dumps(board_meta), encoding="utf-8")

        self.df.run = fake_run
        self.df.gh_login = lambda role: f"{role}-x"
        self.df.bind_board = fake_bind_board
        self.df.set_board_project = fake_set_board_project

        res = self.df.bind_project(slug, target_project=proj_id)
        self.assertEqual(res["id"], proj_id)
        self.assertEqual(res["primary_path"], str(primary))
        self.assertEqual(self.df.load_state()[slug]["path"], str(primary))
        self.assertEqual(board_meta["default_workdir"], str(primary))
        self.assertEqual(board_meta["project_id"], proj_id)

        # Rerun is a no-op.
        res2 = self.df.bind_project(slug, target_project=proj_id)
        self.assertEqual(res2["actions"], [])

    def test_binding_stops_without_writing_on_mismatched_remote_nonempty_nongit_occupied_board_and_multi_candidates(self) -> None:
        slug = "guard-board"
        repo = "org-z/guard-app"
        board_dir = self.df.BOARDS / slug
        board_dir.mkdir(parents=True, exist_ok=True)
        writes: list[str] = []
        self.df.bind_board = lambda *a: writes.append(f"bind_board:{a}")
        self.df.set_board_project = lambda *a: writes.append(f"set_board_project:{a}")
        self.df.create_project = lambda *a: writes.append(f"create_project:{a}") or "x"

        # (a) Mismatched git remote
        wrong_git = self.root / "wrong-git"
        _init_git_repo(wrong_git, "https://github.com/other-org/other-repo.git")
        _create_projects_db(self.df.DATA / "projects.db", [("p-wrong", "wrong", str(wrong_git), None)])
        (board_dir / "board.json").write_text(json.dumps({"slug": slug, "project_id": None}), encoding="utf-8")
        self.df.save_state({slug: {"repo": repo, "path": str(wrong_git), "port": 19102, "default_branch": "main", "github": {}}})
        with self.assertRaises(SystemExit):
            self.df.bind_project(slug, target_project="p-wrong")
        self.assertEqual(writes, [])

        # (b) Non-empty non-git directory
        nongit = self.root / "user-files"
        nongit.mkdir()
        user_file = nongit / "important.txt"
        user_file.write_text("do not overwrite", encoding="utf-8")
        _create_projects_db(self.df.DATA / "projects.db", [("p-nongit", "nongit", str(nongit), None)])
        self.df.save_state({slug: {"repo": repo, "path": str(nongit), "port": 19102, "default_branch": "main", "github": {}}})
        with self.assertRaises(SystemExit):
            self.df.bind_project(slug, target_project="p-nongit")
        self.assertEqual(writes, [])
        self.assertEqual(user_file.read_text(encoding="utf-8"), "do not overwrite")

        # (c) Occupied board (board.json already belongs to another project)
        good_git = self.root / "good-git"
        _init_git_repo(good_git, f"https://github.com/{repo}.git")
        _create_projects_db(self.df.DATA / "projects.db", [
            ("p-owner", "owner", str(self.root / "other"), slug),
            ("p-new", "new", str(good_git), None),
        ])
        (board_dir / "board.json").write_text(json.dumps({"slug": slug, "project_id": "p-owner"}), encoding="utf-8")
        self.df.save_state({slug: {"repo": repo, "path": str(good_git), "port": 19102, "default_branch": "main", "github": {}}})
        with self.assertRaises(SystemExit):
            self.df.bind_project(slug, target_project="p-new")
        self.assertEqual(writes, [])

        # (d) Multiple candidates on implicit discovery
        good_git2 = self.root / "good-git2"
        _init_git_repo(good_git2, f"https://github.com/{repo}.git")
        _create_projects_db(self.df.DATA / "projects.db", [
            ("p1", "p1", str(good_git), None),
            ("p2", "p2", str(good_git2), None),
        ])
        (board_dir / "board.json").write_text(json.dumps({"slug": slug, "project_id": None}), encoding="utf-8")
        self.df.save_state({slug: {"repo": repo, "path": str(good_git), "port": 19102, "default_branch": "main", "github": {}}})
        with self.assertRaises(SystemExit):
            self.df.bind_project(slug)
        self.assertEqual(writes, [])

    def test_write_failure_during_binding_does_not_report_completion_and_allows_readback(self) -> None:
        slug = "fail-board"
        repo = "org-f/fail-app"
        primary = self.root / "fail-workspace"
        _init_git_repo(primary, f"https://github.com/{repo}.git", initial_file="notes.txt", content="keep me\n")
        _create_projects_db(self.df.DATA / "projects.db", [("p-fail", "fail-proj", str(primary), None)])
        board_dir = self.df.BOARDS / slug
        board_dir.mkdir(parents=True, exist_ok=True)
        # First verify binding_plan detects missing default_workdir on an existing board.json (AC-4).
        (board_dir / "board.json").write_text(json.dumps({"slug": slug, "project_id": None}), encoding="utf-8")
        self.df.save_state({slug: {
            "slug": slug, "repo": repo, "path": str(primary), "port": 19103, "default_branch": "main",
            "github": {"dev": "d", "reviewer": "r"},
        }})
        _, actions_no_wd, probs_no_wd = self.df.binding_plan(slug, target_project="p-fail")
        self.assertEqual(probs_no_wd, [])
        self.assertIn("set-workdir", actions_no_wd)

        # Now set default_workdir so bind_project exercises bind-board -> failing set-board-project.
        (board_dir / "board.json").write_text(
            json.dumps({"slug": slug, "project_id": None, "default_workdir": str(primary)}),
            encoding="utf-8",
        )

        def partial_bind_board(pid_or_slug, bslug):
            with closing(sqlite3.connect(self.df.DATA / "projects.db")) as c, c:
                c.execute("UPDATE projects SET board_slug = ? WHERE id = ? OR slug = ?", (bslug, pid_or_slug, pid_or_slug))

        def failing_set_board_project(bslug, pid):
            raise RuntimeError("disk write failed")

        self.df.bind_board = partial_bind_board
        self.df.set_board_project = failing_set_board_project

        with self.assertRaises(SystemExit) as cm:
            self.df.bind_project(slug, target_project="p-fail")
        self.assertNotEqual(cm.exception.code, 0)

        # Readback via binding_plan & repo doctor shows bind-board completed and set-board-project incomplete!
        proj, remaining, problems = self.df.binding_plan(slug)
        self.assertEqual(proj["id"], "p-fail")
        self.assertEqual(problems, [])
        self.assertEqual(remaining, ["set-board-project"])

        # Make gh_verified, deploy_ready, and standard_delivery all OK so ONLY incomplete binding remains.
        (primary / ".devflow").mkdir(parents=True, exist_ok=True)
        (primary / ".devflow" / "config.env").write_text("MERGE_METHOD=squash\n", encoding="utf-8")
        self.df.gh_login = lambda role: f"{role}-acct"
        self.df.deploy_readiness = lambda s: []
        std_ok = {"ok": True, "checked": [], "missing": [], "drifted": [], "custom_allowed": False, "findings": []}
        buf = io.StringIO()
        with (
            mock.patch.object(self.df.standard_lib, "check_standard_delivery_dir", return_value=std_ok),
            redirect_stdout(buf),
            self.assertRaises(SystemExit) as cm2,
        ):
            self.df.cmd_repo_doctor(argparse.Namespace(slug=slug))
        self.assertEqual(cm2.exception.code, 1)
        doc = json.loads(buf.getvalue())
        self.assertTrue(doc["github_accounts_verified"])
        self.assertTrue(doc["deploy_ready"])
        self.assertTrue(doc["standard_delivery"]["ok"])
        self.assertEqual(doc["state"], "needs-bind")
        self.assertEqual(doc["actions"], ["set-board-project"])
        self.assertFalse(doc["delivery_allowed"])
        self.assertTrue(
            any("project-binding" in m and "set-board-project" in m for m in doc["bootstrap"]["missing_prerequisites"]),
            doc["bootstrap"]["missing_prerequisites"],
        )

        # User files and git history remain intact.
        self.assertEqual((primary / "notes.txt").read_text(encoding="utf-8"), "keep me\n")
        self.assertTrue((primary / ".git").exists())


class PlanRiskConcreteReasonsTests(unittest.TestCase):
    """AC-6: Plan risk question notifications list concrete concerns mapped to user
    verbatim words or AC and plan version; when model gives no concrete reason,
    explicitly state insufficient evidence instead of generic category prompt, and
    do NOT auto-pass or switch models.
    """

    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.df = _load_df(self.root)
        self.df.PLAN_RISK_MODE = "needs_input"
        self.df.deploy_readiness = lambda s: []
        self.df.save_state({"b-csv": {
            "slug": "b-csv", "repo": "acme/csv", "path": str(self.root / "csv"),
            "port": 19110, "default_branch": "main", "github": {"dev": "d", "reviewer": "r"},
        }})

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _sample_cards(self) -> dict[str, dict]:
        epic_body = (
            "## 使用者原話\n"
            "只要修正匯出 CSV 編碼問題，不要改動權限系統\n"
            "## 驗收\n"
            "- AC-1 [cli] 匯出 CSV 使用 UTF-8 BOM\n"
            "  - S1 匯出成功\n"
            "    - Given 資料存在\n"
            "    - When 執行匯出\n"
            "    - Then 檔案含 UTF-8 BOM\n"
        )
        return {
            "t_ep": {"id": "t_ep", "title": "[EPIC] csv", "body": epic_body, "status": "ready", "assignee": "orchestrator", "workspace_kind": "dir", "parents": ["t_sh"], "children": []},
            "t_dev": {"id": "t_dev", "title": "[DEV] csv", "body": "覆蓋：AC-1\n順便重構整個 RBAC 權限表\n", "status": "todo", "assignee": "builder", "workspace_kind": "worktree", "parents": [], "children": ["t_sh"]},
            "t_sh": {"id": "t_sh", "title": "[SHIP] csv", "body": "覆蓋：AC-1\n", "status": "todo", "assignee": "devops", "workspace_kind": "worktree", "parents": ["t_dev"], "children": ["t_ep"]},
        }

    def test_concrete_model_reason_is_mapped_to_verbatim_ac_and_plan_version(self) -> None:
        cards = self._sample_cards()
        self.df.decide = lambda content, qs: {
            q["name"]: (
                {"probability": 0.92, "reason": "DEV 卡要求重構 RBAC 權限表，超出匯出 CSV 編碼需求"}
                if q["name"] == "scope_creep"
                else {"probability": 0.05}
            )
            for q in qs
        }
        report = self.df.check_plan("b-csv", "t_ep", cards=cards, advise=False)
        self.assertTrue(report["gating_risks"])
        msg = self.df._plan_risk_question(
            "b-csv", "t_ep", report["gating_risks"], "deadbeef1234", epic_body=cards["t_ep"]["body"],
        )
        self.assertIn("DEV 卡要求重構 RBAC 權限表", msg)
        self.assertIn("只要修正匯出 CSV 編碼問題", msg)
        self.assertIn("AC-1", msg)
        self.assertIn("deadbeef1234", msg)
        # Must NOT fall back to the generic category prompt text as the reason.
        self.assertNotIn("Does the plan include substantial work that the EPIC does not ask for?", msg)

    def test_missing_or_generic_model_reason_states_insufficient_evidence_and_does_not_autopass_or_switch_models(self) -> None:
        cards = self._sample_cards()
        call_count = 0

        def fake_decide(content, qs):
            nonlocal call_count
            call_count += 1
            return {
                q["name"]: (
                    {"probability": 0.88}  # No concrete reason provided!
                    if q["name"] == "beyond_said"
                    else {"probability": 0.02}
                )
                for q in qs
            }

        self.df.decide = fake_decide
        report = self.df.check_plan("b-csv", "t_ep", cards=cards, advise=False)
        # Must NOT switch models / retry with another model.
        self.assertEqual(call_count, 1)
        # Must NOT auto-pass!
        self.assertIn("beyond_said", report["risks"])
        self.assertTrue(report["gating_risks"])
        joined = "\n".join(report["gating_risks"])
        self.assertIn("證據不足", joined)
        self.assertNotIn("Does the plan invent requirements", joined)

        msg = self.df._plan_risk_question(
            "b-csv", "t_ep", report["gating_risks"], "cafe99990000", epic_body=cards["t_ep"]["body"],
        )
        self.assertIn("證據不足", msg)
        self.assertIn("cafe99990000", msg)


class DeliveryGateAndNoHardcodingTests(unittest.TestCase):
    """AC-7: Delivery is still refused when required checks, independent review,
    or required approvals are missing; works across varied repo, board, account,
    project ID, and paths without hardcoding.
    """

    def test_delivery_refused_without_checks_review_or_approval_across_varied_identifiers(self) -> None:
        variants = [
            ("board-one", "acme/service-one", "dev-one", "rev-one", "proj-001", "ws-one"),
            ("board-two", "globex/platform-two", "dev-two", "rev-two", "proj-002", "nested/ws-two"),
        ]
        for board, repo, dev_acct, rev_acct, proj_id, rel_path in variants:
            with self.subTest(board=board, repo=repo):
                with tempfile.TemporaryDirectory() as td:
                    root = Path(td)
                    df = _load_df(root)
                    work_dir = root / rel_path
                    _init_git_repo(work_dir, f"https://github.com/{repo}.git")
                    df.save_state({board: {
                        "slug": board, "repo": repo, "path": str(work_dir), "port": 19200, "default_branch": "main",
                        "github": {"dev": dev_acct, "reviewer": rev_acct},
                    }})
                    _create_projects_db(df.DATA / "projects.db", [(proj_id, board, str(work_dir), board)])
                    (df.BOARDS / board).mkdir(parents=True, exist_ok=True)
                    (df.BOARDS / board / "board.json").write_text(
                        json.dumps({"slug": board, "project_id": proj_id, "default_workdir": str(work_dir)}),
                        encoding="utf-8",
                    )

                    base_pr = {
                        "number": 7, "state": "OPEN", "isDraft": False, "title": "feat", "body": "ok",
                        "baseRefName": "main", "headRefName": "feat", "headRefOid": "b" * 40,
                        "author": {"login": dev_acct}, "mergeable": "MERGEABLE",
                        "statusCheckRollup": [{"name": "devflow-ci", "conclusion": "SUCCESS"}],
                    }
                    df.pr_meta = lambda r, n, p=base_pr: dict(p)
                    df.pr_files = lambda r, n: ["src/core.py"]
                    df.pr_reviews = lambda r, n, ra=rev_acct: [{"user": ra, "state": "APPROVED", "commit_id": "b" * 40, "submitted_at": "2026-12-07T00:00:00Z"}]
                    df.gh_login = lambda role, da=dev_acct, ra=rev_acct: ra if role == "reviewer" else da

                    # 1. Missing required checks (ci-required failing) -> exit 5, unmerged
                    df.deploy_readiness = lambda s: [{"id": "ci-required", "ok": False, "detail": "missing checks"}]
                    buf = io.StringIO()
                    with redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
                        df.cmd_ship_merge(argparse.Namespace(board=board, pr=7, epic="", card="", no_merge=False))
                    self.assertEqual(cm.exception.code, 5)
                    self.assertFalse(json.loads(buf.getvalue())["merged"])

                    # 2. Missing independent review (self-approval only) -> non-zero exit, unmerged
                    df.deploy_readiness = lambda s: []
                    df.workflow_runs = lambda *a, **kw: [{"id": 1, "head_sha": "b" * 40, "status": "completed", "conclusion": "success"}]
                    df.pick_run = lambda *a, **kw: {"id": 1, "head_sha": "b" * 40, "status": "completed", "conclusion": "success"}
                    df.ci_problem = lambda *a, **kw: None
                    df.pr_reviews = lambda r, n, da=dev_acct: [{"user": da, "state": "APPROVED", "commit_id": "b" * 40, "submitted_at": "2026-12-07T00:00:00Z"}]
                    buf = io.StringIO()
                    with redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
                        df.cmd_ship_merge(argparse.Namespace(board=board, pr=7, epic="", card="", no_merge=False))
                    self.assertNotEqual(cm.exception.code, 0)
                    if buf.getvalue().strip():
                        self.assertFalse(json.loads(buf.getvalue())["merged"])

                    # 3. Missing required human approval (protected workflow file touched) -> exit 6, unmerged
                    df.pr_reviews = lambda r, n, ra=rev_acct: [{"user": ra, "state": "APPROVED", "commit_id": "b" * 40, "submitted_at": "2026-12-07T00:00:00Z"}]
                    df.pr_files = lambda r, n: [".github/workflows/ci.yml"]
                    df.gate = lambda s, r, n, pr: ({"fingerprint": "fp-prot", "head": "b" * 40, "needs_human_approval": True, "approval_reasons": ["protected workflow"]}, "ok")
                    df.resolve_pr_judgment_inputs = lambda s, r, n, pr: (None, {"require_human_approval": True}, "fp-prot")
                    buf = io.StringIO()
                    with redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
                        df.cmd_ship_merge(argparse.Namespace(board=board, pr=7, epic="", card="", no_merge=False))
                    self.assertEqual(cm.exception.code, 6)
                    self.assertFalse(json.loads(buf.getvalue())["merged"])


class BindMigrateAndPlanRuleRegistryTests(unittest.TestCase):
    """Tests for PLAN_RULE_REGISTRY, operator_escalate routing in open_plan_adj,
    duplicate blocked-ADJ suppression, fail-closed stale-task detection, and static lint."""

    def test_outside_project_escalates_directly_to_needs_input_without_spawning_adj_and_dedups(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            df = _load_df(root)
            slug = "svc-alpha"
            bound_dir = root / "bound-repo"
            legacy_dir = df.BOARDS / slug / "repo"
            bound_dir.mkdir(parents=True, exist_ok=True)
            legacy_dir.mkdir(parents=True, exist_ok=True)
            df.save_state({
                slug: {"slug": slug, "repo": "acme/svc-alpha", "path": str(bound_dir), "port": 19300, "contract": True},
            })

            epic_body = (
                "## 驗收\n"
                "- AC-1 [cli] 正常情境\n"
                "  - S1: 測試\n"
                "    - Given: 條件\n"
                "    - When: 動作\n"
                "    - Then: 結果\n"
            )
            cards = {
                "t_ep01": {
                    "id": "t_ep01",
                    "title": "[EPIC] alpha",
                    "body": epic_body,
                    "status": "todo",
                    "block_kind": None,
                    "assignee": "orchestrator",
                    "workspace_kind": "dir",
                    "workspace_path": str(legacy_dir),
                    "parents": [],
                    "children": [],
                },
            }

            findings = df.plan_rule_findings(slug, "t_ep01", cards)
            self.assertEqual([f["code"] for f in findings], ["outside_project"])
            self.assertEqual(findings[0]["owner"], "operator")
            self.assertEqual(findings[0]["repair_mode"], "operator_escalate")

            run_calls: list[list[str]] = []
            escalations: list[tuple[str, str, str]] = []

            def fake_run(cmd, *a, **kw):
                run_calls.append(list(cmd))
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            def fake_mark(board, epic, reason, **kw):
                escalations.append((board, epic, reason))
                return 42, False

            df.run = fake_run
            df.mark_plan_needs_input = fake_mark

            st: dict = {}
            rules = [f["message"] for f in findings]
            handler, retry = df.open_plan_adj(slug, "t_ep01", cards, rules, st, findings=findings)
            self.assertEqual((handler, retry), ("user", False))
            # Never spawns [ADJ] 計畫規則修正.
            self.assertEqual(run_calls, [])
            self.assertEqual(len(escalations), 1)
            self.assertIn(f"devflow repo bind {slug}", escalations[0][2])
            self.assertEqual(cards["t_ep01"]["status"], "blocked")
            self.assertEqual(cards["t_ep01"]["block_kind"], "needs_input")
            self.assertTrue(st["plan_adj"]["t_ep01"]["operator"])

            # Repeated tick with same finding while EPIC is still waiting is idempotent (no second escalation, no ADJ).
            handler2, retry2 = df.open_plan_adj(slug, "t_ep01", cards, rules, st)
            self.assertEqual((handler2, retry2), (None, False))
            self.assertEqual(run_calls, [])
            self.assertEqual(len(escalations), 1)

    def test_adj_findings_do_not_spawn_duplicate_when_identical_blocked_adj_waiting(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            df = _load_df(root)
            slug = "svc-beta"
            bound_dir = root / "bound-beta"
            bound_dir.mkdir(parents=True, exist_ok=True)
            df.save_state({
                slug: {"slug": slug, "repo": "acme/svc-beta", "path": str(bound_dir), "port": 19301, "contract": True},
            })

            rules = ["t_dev1: completion_contract 應為 acme/svc-beta，現在是 local-only"]
            body = df._plan_adj_body("t_ep02", rules)
            cards = {
                "t_ep02": {"id": "t_ep02", "title": "[EPIC] beta", "status": "todo", "parents": [], "children": []},
                "t_adj1": {
                    "id": "t_adj1",
                    "title": "[ADJ] 計畫規則修正 t_ep02",
                    "status": "blocked",
                    "block_kind": "needs_input",
                    "assignee": "orchestrator",
                    "workspace_kind": "dir",
                    "body": body,
                    "parents": [],
                    "children": [],
                },
            }

            run_calls: list[list[str]] = []
            df.run = lambda cmd, *a, **kw: (run_calls.append(list(cmd)) or subprocess.CompletedProcess(cmd, 0, "", ""))

            st: dict = {}
            res = df.open_plan_adj(slug, "t_ep02", cards, rules, st)
            self.assertEqual(res, (None, False))
            self.assertEqual(run_calls, [])
            self.assertEqual(st["plan_adj"]["t_ep02"]["adj"], "t_adj1")

    def test_list_stale_project_tasks_fails_closed_on_unrelated_external_path(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            boards = root / "boards"
            slug = "svc-gamma"
            db = boards / slug / "kanban.db"
            db.parent.mkdir(parents=True, exist_ok=True)
            legacy = str((boards / slug / "repo").resolve())
            bound = str((root / "bound-gamma").resolve())
            unrelated = str((root / "other-project").resolve())
            with closing(sqlite3.connect(db)) as c:
                c.execute(
                    "CREATE TABLE tasks (id TEXT PRIMARY KEY, status TEXT, workspace_kind TEXT, workspace_path TEXT, project_id TEXT)"
                )
                c.executemany(
                    "INSERT INTO tasks VALUES (?, ?, ?, ?, ?)",
                    [
                        ("t_legacy_path", "ready", "dir", legacy, "proj-new"),
                        ("t_archived_proj", "todo", "dir", bound, "proj-old"),
                        ("t_unrelated", "ready", "dir", unrelated, "proj-new"),
                        ("t_done_legacy", "done", "dir", legacy, "proj-old"),
                        ("t_arch_legacy", "archived", "dir", legacy, "proj-old"),
                        ("t_clean", "ready", "dir", bound, "proj-new"),
                    ],
                )
                c.commit()

            df = _load_df(root)
            plans = df.kanban_adapter.list_stale_project_tasks(
                boards,
                slug,
                target_path=str(bound),
                target_project_id="proj-new",
                legacy_paths={str(legacy)},
                archived_project_ids={"proj-old"},
            )
            ids = [p["id"] for p in plans]
            self.assertEqual(ids, ["t_archived_proj", "t_legacy_path"])
            by_id = {p["id"]: p for p in plans}
            self.assertEqual(by_id["t_legacy_path"]["new_workspace_path"], bound)
            self.assertEqual(by_id["t_archived_proj"]["new_project_id"], "proj-new")

    def test_plan_rule_registry_lint_and_no_hardcoding_pass(self) -> None:
        tests_dir = str(Path(__file__).resolve().parent)
        if tests_dir not in sys.path:
            sys.path.insert(0, tests_dir)
        import lint_plan_rules

        self.assertEqual(lint_plan_rules.check_plan_rule_registry(), [])
        self.assertEqual(lint_plan_rules.check_no_hardcoded_identifiers(), [])


if __name__ == "__main__":
    unittest.main()
