"""Encapsulated adapter for Hermes Kanban SQLite & internal write helpers.

Centralizes all direct `kanban.db` queries and `hermes_cli.kanban_db` calls that used to be
scattered as inline Python strings across `bin/devflow`.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable


def _parse_ts(val) -> float | None:
    if val is None:
        return None
    if isinstance(val, (int, float)):
        return float(val) if val > 0 else None
    s = str(val).strip()
    if not s:
        return None
    try:
        f = float(s)
        return f if f > 0 else None
    except ValueError:
        pass
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


def _adj_targets_card(adj_title: str, adj_body: str, tid: str) -> bool:
    """True when an [ADJ] card explicitly targets `tid` (flow-block, failure-fix, or plan-rule repair)."""
    if not adj_title or not adj_title.lstrip().startswith("[ADJ]"):
        return False
    pat = re.compile(rf"(?<![0-9A-Za-z_]){re.escape(tid)}(?![0-9A-Za-z_])")
    if pat.search(adj_title):
        return True
    for m in re.finditer(r"^\s*處理[：:][ \t]*([^\n]+)$", adj_body or "", re.M):
        if pat.search(m.group(1)):
            return True
    if adj_title.lstrip().startswith("[ADJ] 計畫規則修正") and pat.search(adj_body or ""):
        return True
    return False


def card_review_reset_watermark(boards_dir: Path, board: str, tid: str) -> tuple[int, float]:
    """Return `(reset_event_id, reset_timestamp)` for `tid`'s review-round breaker.

    A reset watermark advances ONLY on deliberate intervention:
      1. A completed (`status='done'`) `[ADJ]` card on the same board that explicitly targets `tid`.
      2. A human-anchored `unblocked` event on `tid` following a `needs_input` or `capability` block.
    Transient retries never reset the counter.
    """
    db = boards_dir / board / "kanban.db"
    if not tid or not db.exists():
        return 0, 0.0
    wm_ev = 0
    wm_ts = 0.0
    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            # 1. Human-anchored unblock after needs_input / capability block on tid
            if "task_events" in tables:
                ev_cols = {r["name"] for r in conn.execute("PRAGMA table_info(task_events)")}
                sel = "id, kind, payload" + (", created_at" if "created_at" in ev_cols else "")
                waiting_human = False
                for ev in conn.execute(
                    f"SELECT {sel} FROM task_events WHERE task_id = ? ORDER BY id ASC", (tid,)
                ):
                    kind = ev["kind"]
                    if kind in ("blocked", "block_loop_detected"):
                        try:
                            payload = json.loads(ev["payload"] or "{}")
                        except ValueError:
                            payload = {}
                        bkind = (payload.get("kind") or "") if isinstance(payload, dict) else ""
                        if bkind in ("needs_input", "capability"):
                            waiting_human = True
                    elif kind == "unblocked" and waiting_human:
                        waiting_human = False
                        wm_ev = max(wm_ev, int(ev["id"]))
                        if "created_at" in ev_cols:
                            ts = _parse_ts(ev["created_at"])
                            if ts is not None:
                                wm_ts = max(wm_ts, ts)
            # 2. Completed [ADJ] card targeting tid
            if "tasks" in tables:
                t_cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)")}
                if {"id", "title", "status"}.issubset(t_cols):
                    sel = "id, title" + (", body" if "body" in t_cols else "") + (", completed_at" if "completed_at" in t_cols else "")
                    for row in conn.execute(f"SELECT {sel} FROM tasks WHERE status = 'done'"):
                        body = row["body"] if "body" in t_cols else ""
                        if not _adj_targets_card(row["title"] or "", body or "", tid):
                            continue
                        if "completed_at" in t_cols:
                            ts = _parse_ts(row["completed_at"])
                            if ts is not None:
                                wm_ts = max(wm_ts, ts)
                        if "task_events" in tables:
                            ev_cols = {r["name"] for r in conn.execute("PRAGMA table_info(task_events)")}
                            sel_ev = "id, kind, payload" + (", created_at" if "created_at" in ev_cols else "")
                            for er in conn.execute(
                                f"SELECT {sel_ev} FROM task_events WHERE task_id = ? ORDER BY id ASC",
                                (row["id"],),
                            ):
                                ek = (er["kind"] or "").strip().lower()
                                is_completion = ek in ("completed", "done")
                                if not is_completion and ek == "status":
                                    try:
                                        ep = json.loads(er["payload"] or "{}")
                                    except ValueError:
                                        ep = {}
                                    if isinstance(ep, dict) and str(ep.get("to") or ep.get("status") or "").lower() == "done":
                                        is_completion = True
                                if not is_completion:
                                    continue
                                wm_ev = max(wm_ev, int(er["id"]))
                                if "created_at" in ev_cols:
                                    ts = _parse_ts(er["created_at"])
                                    if ts is not None:
                                        wm_ts = max(wm_ts, ts)
    except sqlite3.Error:
        return 0, 0.0
    return wm_ev, wm_ts


def board_rows(boards_dir: Path, board: str, sql: str, args: tuple = ()) -> list[dict]:
    with closing(sqlite3.connect(f"file:{boards_dir / board / 'kanban.db'}?mode=ro", uri=True)) as c:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute(sql, args)]


def task_block_kind(boards_dir: Path, board: str, tid: str) -> str | None:
    rows = board_rows(boards_dir, board, "SELECT block_kind FROM tasks WHERE id = ?", (tid,))
    return rows[0]["block_kind"] if rows else None


def goal_modes(boards_dir: Path, board: str, ids: list[str]) -> set[str]:
    db = boards_dir / board / "kanban.db"
    if not ids or not db.exists():
        return set()
    with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
        marks = ",".join("?" * len(ids))
        return {r[0] for r in conn.execute(f"SELECT id FROM tasks WHERE goal_mode AND id IN ({marks})", ids)}


def card_changes_requested_count(boards_dir: Path, board: str, tid: str) -> int:
    """Count `changes_requested` events on `tid` strictly after its latest intervention reset
    watermark (completed targeting `[ADJ]` or human `needs_input`/`capability` unblock)."""
    db = boards_dir / board / "kanban.db"
    if not db.exists():
        return 0
    wm_ev, wm_ts = card_review_reset_watermark(boards_dir, board, tid)
    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            ev_cols = {r["name"] for r in conn.execute("PRAGMA table_info(task_events)")}
            sel = "id" + (", created_at" if "created_at" in ev_cols else "")
            rows = conn.execute(
                f"SELECT {sel} FROM task_events WHERE task_id = ? AND kind = 'changes_requested'",
                (tid,),
            ).fetchall()
            count = 0
            for r in rows:
                if wm_ev > 0 and int(r["id"]) <= wm_ev:
                    continue
                if wm_ts > 0.0 and "created_at" in ev_cols:
                    ev_ts = _parse_ts(r["created_at"])
                    if ev_ts is not None and (ev_ts < wm_ts or (ev_ts == wm_ts and wm_ev == 0)):
                        continue
                count += 1
            return count
    except sqlite3.Error:
        return 0


def set_board_project(run_fn: Callable, hermes_py: str, slug: str, project_id: str) -> None:
    run_fn([
        hermes_py, "-c",
        "import sys; from hermes_cli import kanban_db as kb; "
        "kb.write_board_metadata(sys.argv[1], project_id=sys.argv[2])",
        slug, project_id,
    ])


def leave_triage(run_fn: Callable, hermes_py: str, boards_dir: Path, board: str, task_id: str) -> None:
    run_fn([
        hermes_py, "-c",
        "import sys; from pathlib import Path; from hermes_cli import kanban_db_connect as k, "
        "kanban_db as kb; c = k.connect(Path(sys.argv[1])); "
        "sys.exit(0 if kb.specify_triage_task(c, sys.argv[2]) else 1)",
        str(boards_dir / board / "kanban.db"), task_id,
    ])


def replay_from(run_fn: Callable, hermes_py: str, boards_dir: Path, board: str, sub: dict, event_id: int) -> bool:
    p = run_fn([
        hermes_py, "-c",
        "import sys; from pathlib import Path; "
        "from hermes_cli import kanban_db_connect as k, kanban_db_notify as n; "
        "c = k.connect(Path(sys.argv[1])); "
        "print(int(n.rewind_notify_cursor(c, task_id=sys.argv[2], platform=sys.argv[3], chat_id=sys.argv[4], "
        "thread_id=sys.argv[5] or None, claimed_cursor=int(sys.argv[6]), old_cursor=int(sys.argv[7])))); c.close()",
        str(boards_dir / board / "kanban.db"), sub["task_id"], sub["platform"], sub["chat_id"],
        sub["thread_id"] or "", str(sub["last_event_id"]), str(event_id - 1),
    ])
    return p.stdout.strip() == "1"


def _native_write(run_fn: Callable, hermes_py: str, code: str, db: Path, tid: str, *args: str) -> int:
    """A successful Hermes transaction prints its row count or event id. Never replay a failed write."""
    if not db.is_file():
        raise RuntimeError(f"Hermes writer for {db.parent.name}/{tid}: board database unavailable")
    try:
        p = run_fn([hermes_py, "-c", code, str(db), tid, *args], check=False)
    except OSError as err:
        raise RuntimeError(f"Hermes writer for {db.parent.name}/{tid}: {err}") from err
    out = p.stdout.strip()
    if p.returncode != 0 or not out.isascii() or not out.isdecimal():
        detail = (p.stderr or out).strip()[-300:] or "missing write result"
        raise RuntimeError(f"Hermes writer for {db.parent.name}/{tid}: exit {p.returncode}: {detail}")
    return int(out)


def enable_goal_mode(run_fn: Callable, hermes_py: str, boards_dir: Path, board: str, tid: str) -> bool:
    db = boards_dir / board / "kanban.db"
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from hermes_cli import kanban_db_connect as k, kanban_db as kb\n"
        "c = k.connect(Path(sys.argv[1]))\n"
        "try:\n"
        "    with kb.write_txn(c):\n"
        "        cur = c.execute(\n"
        "            \"UPDATE tasks SET goal_mode = 1 WHERE id = ? \"\n"
        "            \"AND status IN ('todo', 'ready', 'scheduled') AND NOT goal_mode \"\n"
        "            \"AND NOT EXISTS (SELECT 1 FROM task_events WHERE task_id = tasks.id AND kind = 'claimed')\",\n"
        "            (sys.argv[2],),\n"
        "        )\n"
        "    print(cur.rowcount)\n"
        "finally:\n"
        "    c.close()\n"
    )
    return _native_write(run_fn, hermes_py, code, db, tid) == 1


def edit_task_body(hermes_py: str, boards_dir: Path, board: str, tid: str, body: str) -> bool:
    """Persist the body through Hermes; an unavailable or uncertain writer is a failure."""
    db = boards_dir / board / "kanban.db"
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from hermes_cli import kanban_db_connect as k, kanban_db as kb\n"
        "c = k.connect(Path(sys.argv[1]))\n"
        "try:\n"
        "    ok = kb.edit_task(c, sys.argv[2], body=sys.argv[3])\n"
        "    print(1 if ok else 0)\n"
        "finally:\n"
        "    c.close()\n"
    )
    env = {key: value for key, value in os.environ.items() if not key.startswith("HERMES_KANBAN")}

    def run_write(args: list[str], *, check: bool) -> subprocess.CompletedProcess[str]:
        return subprocess.run(args, env=env, text=True, capture_output=True, check=check)

    try:
        return _native_write(run_write, hermes_py, code, db, tid, body) == 1
    except RuntimeError as err:
        print(f"devflow: edit_task_body failed: {err}", file=sys.stderr)
        return False


def mark_plan_needs_input(
    run_fn: Callable,
    hermes_py: str,
    boards_dir: Path,
    board: str,
    epic: str,
    reason: str,
    *,
    supersede_event_id: int | None = None,
) -> tuple[int | None, bool]:
    db = boards_dir / board / "kanban.db"
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from hermes_cli import kanban_db_connect as k, kanban_db as kb\n"
        "c = k.connect(Path(sys.argv[1]))\n"
        "try:\n"
        "    tid, reason, sup_raw = sys.argv[2], sys.argv[3], sys.argv[4]\n"
        "    sup_id = int(sup_raw) if sup_raw else None\n"
        "    eid = None\n"
        "    if sup_id is not None:\n"
        "        with kb.write_txn(c):\n"
        "            trow = c.execute('SELECT status, block_kind FROM tasks WHERE id = ?', (tid,)).fetchone()\n"
        "            lrow = c.execute(\n"
        "                \"SELECT id FROM task_events WHERE task_id = ? AND kind IN ('blocked', 'triaged', 'block_loop_detected') \"\n"
        "                \"ORDER BY id DESC LIMIT 1\",\n"
        "                (tid,),\n"
        "            ).fetchone()\n"
        "            if trow and trow[0] == 'blocked' and trow[1] == 'needs_input' and lrow and int(lrow[0]) == sup_id:\n"
        "                kb._append_event(c, tid, 'blocked', {'kind': 'needs_input', 'reason': reason, 'supersedes_event_id': sup_id})\n"
        "                eid = c.execute('SELECT last_insert_rowid()').fetchone()[0]\n"
        "    else:\n"
        "        ok = kb.block_task(c, tid, reason=reason, kind='needs_input')\n"
        "        if ok:\n"
        "            row = c.execute(\n"
        "                \"SELECT id FROM task_events WHERE task_id = ? AND kind IN ('blocked', 'triaged', 'block_loop_detected') \"\n"
        "                \"ORDER BY id DESC LIMIT 1\",\n"
        "                (tid,),\n"
        "            ).fetchone()\n"
        "            eid = row[0] if row else None\n"
        "    print(eid if eid is not None else 0)\n"
        "finally:\n"
        "    c.close()\n"
    )
    try:
        eid = _native_write(run_fn, hermes_py, code, db, epic, reason, str(supersede_event_id or ""))
    except RuntimeError as err:
        print(f"devflow: plan escalation failed: {err}", file=sys.stderr)
        return None, True
    return eid or None, False


def mark_triage_needs_input(
    run_fn: Callable, hermes_py: str, boards_dir: Path, board: str, task_id: str, reason: str,
) -> tuple[int | None, bool]:
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from hermes_cli import kanban_db_connect as k, kanban_db as kb\n"
        "c = k.connect(Path(sys.argv[1]))\n"
        "try:\n"
        "    with kb.write_txn(c):\n"
        "        cur = c.execute(\n"
        "            \"UPDATE tasks SET block_kind = 'needs_input' WHERE id = ? AND status = 'triage' \"\n"
        "            \"AND (block_kind IS NULL OR block_kind NOT IN ('needs_input', 'capability'))\",\n"
        "            (sys.argv[2],),\n"
        "        )\n"
        "        eid = 0\n"
        "        if cur.rowcount == 1:\n"
        "            kb._append_event(c, sys.argv[2], 'blocked', {'kind': 'needs_input', 'reason': sys.argv[3]})\n"
        "            eid = c.execute('SELECT last_insert_rowid()').fetchone()[0]\n"
        "    print(eid)\n"
        "finally:\n"
        "    c.close()\n"
    )
    db = boards_dir / board / "kanban.db"
    try:
        eid = _native_write(run_fn, hermes_py, code, db, task_id, reason)
    except RuntimeError as err:
        print(f"devflow: stalled triage escalation failed: {err}", file=sys.stderr)
        return None, True
    return eid or None, False


def hold_task_dependency(
    run_fn: Callable,
    hermes_py: str,
    boards_dir: Path,
    board: str,
    task_id: str,
    reason: str,
    *,
    allow_review: bool = False,
) -> tuple[bool, bool]:
    """Park a pending card (or a review card with `allow_review`) in `blocked (dependency)`.

    Returns `(newly_held, transient_failure)` and remembers review as the resume status.
    """
    db = boards_dir / board / "kanban.db"
    eligible = "('todo', 'ready', 'scheduled', 'review')" if allow_review else "('todo', 'ready', 'scheduled')"
    code = (
        "import sys\n"
        "from pathlib import Path\n"
        "from hermes_cli import kanban_db_connect as k, kanban_db as kb\n"
        "c = k.connect(Path(sys.argv[1]))\n"
        "try:\n"
        "    with kb.write_txn(c):\n"
        "        row = c.execute('SELECT status FROM tasks WHERE id = ?', (sys.argv[2],)).fetchone()\n"
        "        cur = c.execute(\n"
        "            \"UPDATE tasks SET status = 'blocked', block_kind = 'dependency' \"\n"
        f"            \"WHERE id = ? AND status IN {eligible}\",\n"
        "            (sys.argv[2],),\n"
        "        )\n"
        "        if cur.rowcount == 1:\n"
        "            event = {'kind': 'dependency', 'reason': sys.argv[3]}\n"
        "            if row[0] == 'review':\n"
        "                event.update(source_status='review', resume_status='review')\n"
        "            kb._append_event(c, sys.argv[2], 'blocked', event)\n"
        "    print(cur.rowcount)\n"
        "finally:\n"
        "    c.close()\n"
    )
    try:
        changed = _native_write(run_fn, hermes_py, code, db, task_id, reason)
    except RuntimeError as err:
        print(f"devflow: dependency hold failed: {err}", file=sys.stderr)
        return False, True
    return changed == 1, False


def list_stale_project_tasks(
    boards_dir: Path,
    board: str,
    *,
    target_path: str,
    target_project_id: str,
    legacy_paths: list[str] | tuple[str, ...] | set[str] = (),
    archived_project_ids: list[str] | tuple[str, ...] | set[str] = (),
) -> list[dict]:
    """Return planned migrations for open tasks on `board` referencing known legacy pre-bind paths
    or archived/superseded project IDs.

    Fail-closed: tasks whose `workspace_path` points to a genuinely unrelated external directory
    (neither `target_path` nor any known `legacy_paths`) are never included.
    """
    db = boards_dir / board / "kanban.db"
    if not db.is_file() or not target_path:
        return []
    target_res = Path(target_path).resolve()
    legacy_res: list[Path] = []
    for raw in legacy_paths:
        if not raw:
            continue
        rp = Path(raw).resolve()
        if rp != target_res and rp not in legacy_res:
            legacy_res.append(rp)
    archived_pids = {str(p).strip() for p in archived_project_ids if p and str(p).strip() != target_project_id}

    try:
        with closing(sqlite3.connect(f"file:{db}?mode=ro", uri=True)) as conn:
            conn.row_factory = sqlite3.Row
            tables = {r["name"] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "tasks" not in tables:
                return []
            cols = {r["name"] for r in conn.execute("PRAGMA table_info(tasks)")}
            if not {"id", "status"}.issubset(cols):
                return []
            has_wk = "workspace_kind" in cols
            has_wp = "workspace_path" in cols
            has_pid = "project_id" in cols
            if not has_wp and not has_pid:
                return []
            sel = ["id", "status"]
            if has_wk:
                sel.append("workspace_kind")
            if has_wp:
                sel.append("workspace_path")
            if has_pid:
                sel.append("project_id")
            rows = conn.execute(
                f"SELECT {', '.join(sel)} FROM tasks WHERE status NOT IN ('done', 'archived') ORDER BY id ASC"
            ).fetchall()
    except sqlite3.Error:
        return []

    planned: list[dict] = []
    for row in rows:
        tid = row["id"]
        ws_kind = str((row["workspace_kind"] if has_wk else None) or "scratch").strip() or "scratch"
        ws_path = str((row["workspace_path"] if has_wp else None) or "").strip()
        cur_pid = str((row["project_id"] if has_pid else None) or "").strip()

        new_ws_path: str | None = None
        if has_wp and ws_kind != "scratch" and ws_path:
            wp = Path(ws_path).resolve()
            if wp != target_res and target_res not in wp.parents:
                matched_lp = next((lp for lp in legacy_res if wp == lp or lp in wp.parents), None)
                if matched_lp is None:
                    # Genuinely unrelated external workspace path: fail closed, never auto-migrate.
                    continue
                new_ws_path = str(target_res) if wp == matched_lp else str(target_res / wp.relative_to(matched_lp))

        new_pid: str | None = None
        if has_pid and target_project_id:
            if new_ws_path is not None and cur_pid != target_project_id:
                new_pid = target_project_id
            elif cur_pid in archived_pids:
                new_pid = target_project_id

        if new_ws_path is not None or new_pid is not None:
            planned.append({
                "id": tid,
                "old_workspace_path": ws_path or None,
                "new_workspace_path": new_ws_path,
                "old_project_id": cur_pid or None,
                "new_project_id": new_pid,
            })
    return planned


def migrate_open_tasks(
    run_fn: Callable,
    hermes_py: str,
    boards_dir: Path,
    board: str,
    migrations: list[dict],
    *,
    reason: str = "repo_bind",
) -> list[str]:
    """Atomically migrate open tasks' `workspace_path` / `project_id` via Hermes' own writer
    and record a `workspace_migrated` audit event for each updated task. Fails closed."""
    if not migrations:
        return []
    db = boards_dir / board / "kanban.db"
    if not db.is_file():
        raise RuntimeError(f"Hermes writer for {board}: board database unavailable")
    code = (
        "import json, sys\n"
        "from pathlib import Path\n"
        "from hermes_cli import kanban_db_connect as k, kanban_db as kb\n"
        "c = k.connect(Path(sys.argv[1]))\n"
        "try:\n"
        "    items = json.loads(sys.argv[2])\n"
        "    reason = sys.argv[3]\n"
        "    t_cols = {r[1] for r in c.execute('PRAGMA table_info(tasks)')}\n"
        "    migrated = []\n"
        "    with kb.write_txn(c):\n"
        "        for m in items:\n"
        "            tid = m['id']\n"
        "            sets, params = [], []\n"
        "            where, wparams = ['id = ?', \"status NOT IN ('done', 'archived')\"], [tid]\n"
        "            if m.get('new_workspace_path') is not None and 'workspace_path' in t_cols:\n"
        "                sets.append('workspace_path = ?')\n"
        "                params.append(m['new_workspace_path'])\n"
        "                where.append(\"COALESCE(workspace_path, '') = ?\")\n"
        "                wparams.append(m.get('old_workspace_path') or '')\n"
        "            if m.get('new_project_id') is not None and 'project_id' in t_cols:\n"
        "                sets.append('project_id = ?')\n"
        "                params.append(m['new_project_id'])\n"
        "                where.append(\"COALESCE(project_id, '') = ?\")\n"
        "                wparams.append(m.get('old_project_id') or '')\n"
        "            if not sets:\n"
        "                continue\n"
        "            cur = c.execute(\n"
        "                f\"UPDATE tasks SET {', '.join(sets)} WHERE {' AND '.join(where)}\",\n"
        "                (*params, *wparams),\n"
        "            )\n"
        "            if cur.rowcount == 1:\n"
        "                payload = {'reason': reason}\n"
        "                if m.get('new_workspace_path') is not None:\n"
        "                    payload['from_workspace_path'] = m.get('old_workspace_path')\n"
        "                    payload['to_workspace_path'] = m['new_workspace_path']\n"
        "                if m.get('new_project_id') is not None:\n"
        "                    payload['from_project_id'] = m.get('old_project_id')\n"
        "                    payload['to_project_id'] = m['new_project_id']\n"
        "                kb._append_event(c, tid, 'workspace_migrated', payload)\n"
        "                migrated.append(tid)\n"
        "    print(json.dumps(migrated))\n"
        "finally:\n"
        "    c.close()\n"
    )
    try:
        p = run_fn([hermes_py, "-c", code, str(db), json.dumps(migrations), reason], check=False)
    except OSError as err:
        raise RuntimeError(f"Hermes writer for {board}: {err}") from err
    out = p.stdout.strip()
    if p.returncode != 0:
        detail = (p.stderr or out).strip()[-300:] or "missing write result"
        raise RuntimeError(f"Hermes writer for {board}: exit {p.returncode}: {detail}")
    try:
        result = json.loads(out)
    except ValueError as err:
        raise RuntimeError(f"Hermes writer for {board}: invalid write result: {out[-200:]}") from err
    if not isinstance(result, list):
        raise RuntimeError(f"Hermes writer for {board}: unexpected write result type")
    return result
