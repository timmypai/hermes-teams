"""devflow PR judgment and the merge entry (`ship merge`): fail closed, bound to head + body.

GitHub, the kanban CLI and the Decisions API are replaced by in-memory fakes; the module under
test is bin/devflow with DEVFLOW_ROOT pointing at a temporary state directory.
"""
from __future__ import annotations

import importlib.machinery
import importlib.util
import io
import json
import os
import shutil
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from pathlib import Path
from types import SimpleNamespace

KIT = Path(__file__).resolve().parents[1]
REPO = "o/r"


def load_devflow(root: Path):
    os.environ["DEVFLOW_ROOT"] = str(root)
    # Use two empty temp credential directories; no test reads site credentials or config.
    config_file = root / "config.json"
    config = json.loads(config_file.read_text()) if config_file.exists() else {}
    gh = config.setdefault("gh", {})
    for role in ("builder", "reviewer"):
        path = root / "identities" / role
        path.mkdir(parents=True, exist_ok=True)
        gh.setdefault(role, str(path))
    config.setdefault("advisor", {"model": "test-model", "provider": "test-provider"})
    config.setdefault("operator", {"uid": os.geteuid()})
    if not (root / "templates").exists():
        shutil.copytree(KIT / "templates", root / "templates")
    config_file.write_text(json.dumps(config))
    if "DEVFLOW_CONFIG" in os.environ:
        raise RuntimeError("Run the kit tests without a site DEVFLOW_CONFIG")
    loader = importlib.machinery.SourceFileLoader("devflow_cli", str(KIT / "bin" / "devflow"))
    spec = importlib.util.spec_from_loader("devflow_cli", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Fake:
    """GitHub PR + kanban board + Decisions, recording every write."""

    def __init__(self, df):
        self.df = df
        self.native_run = df.run
        self.logins = {"reviewer": "rev", "builder": "bob"}
        self.pr = {"number": 7, "url": f"https://github.com/{REPO}/pull/7", "title": "feat: x", "body": "Adds x.",
                   "headRefOid": "a" * 40, "state": "OPEN", "mergeCommit": None, "author": {"login": "bob"}}
        self.files = [{"filename": "app.py", "status": "modified", "patch": "-a\n+b"}]
        self.answers: dict[str, float] = {}
        self.decide_calls = 0
        self.decide_error: str | None = None
        self.edits_after_meta: list[dict] = []   # applied after the next pr_meta read
        self.statuses: list[str] = []
        self.merges: list[list[str]] = []
        self.merge_rc = 0
        self.cards: dict[str, dict] = {}
        self.links: list[tuple[str, str]] = []
        self.resumed: list[str] = []
        # The reviewer bot ("rev") approved the current head.
        self.reviews: list[dict] = [self.review("APPROVED")]
        self.ci_heads = {self.pr["headRefOid"]}
        self.ci_jobs = ("quality", "test", "check", "verify", "verify-base", "devflow-ci")

    def review(self, state: str, commit: str | None = None, user: str = "rev", at: str = "2026-11-01T00:00:00Z") -> dict:
        return {"user": user, "state": state, "commit_id": commit or self.pr["headRefOid"], "submitted_at": at}

    def pr_reviews(self, repo, number):
        return list(self.reviews)

    def pr_meta(self, repo, number):
        import hashlib
        pr = dict(self.pr)
        pr["fingerprint"] = hashlib.sha1(json.dumps([pr["headRefOid"], pr["title"], pr["body"]]).encode()).hexdigest()[:12]
        if self.edits_after_meta:
            self.pr.update(self.edits_after_meta.pop(0))
        return pr

    def decide(self, content, questions):
        self.decide_calls += 1
        if self.decide_error:
            raise self.df.DecisionsError(self.decide_error)
        return {q["name"]: {"name": q["name"], "probability": self.answers.get(q["name"], 0.05)} for q in questions}

    def run(self, cmd, gh=None, check=True, cwd=None, input=None):
        out, rc = "", 0
        if cmd[:3] == ["gh", "api", "user"]:
            out = self.logins[gh]
        elif cmd[:2] == ["gh", "api"] and cmd[2].startswith(f"repos/{REPO}/actions/workflows/ci.yml/runs?"):
            out = json.dumps({"workflow_runs": [
                {"id": i, "run_number": i, "run_attempt": 1, "event": "pull_request", "path": ".github/workflows/ci.yml",
                 "pull_requests": [{"number": self.pr["number"]}],
                 "head_sha": head, "status": "completed", "conclusion": "success"}
                for i, head in enumerate(sorted(self.ci_heads), 1)
            ]})
        elif cmd[:2] == ["gh", "api"] and cmd[2].endswith("/attempts/1/jobs?per_page=100"):
            out = json.dumps({"total_count": len(self.ci_jobs), "jobs": [
                {"id": i, "name": name, "status": "completed", "conclusion": "success", "run_attempt": 1}
                for i, name in enumerate(self.ci_jobs, 1)
            ]})
        elif cmd[:2] == [self.df.HERMES_PY, "-c"] and cmd[0] == os.environ.get("DEVFLOW_TEST_HERMES_PY"):
            return self.native_run(cmd, check=check, cwd=cwd, input=input)
        elif cmd[:3] == ["gh", "api", "-X"] and "/statuses/" in cmd[4]:
            assert gh == "reviewer", f"judgment posted as {gh}, expected reviewer"
            self.statuses.append(next(x for x in cmd if x.startswith("state=")).split("=", 1)[1])
        elif cmd[:3] == ["gh", "pr", "merge"]:
            self.merges.append(cmd)
            rc = self.merge_rc
            if rc == 0:
                self.pr.update(state="MERGED", mergeCommit={"oid": "m" * 40})
        elif cmd[0] == self.df.HERMES and "create" in cmd:
            tid = f"t_{len(self.cards):08x}"
            self.cards[tid] = {"status": "todo", "title": cmd[cmd.index("create") + 1], "verdict": None,
                               "body": cmd[cmd.index("--body") + 1]}
            out = f"Created {tid}\n"
        elif cmd[0] == self.df.HERMES and "link" in cmd:
            self.links.append((cmd[-2], cmd[-1]))
        return SimpleNamespace(returncode=rc, stdout=out, stderr="refused" if rc else "")

    def kanban(self, board, *args):
        if args[0] == "show":
            c = self.cards[args[1]]
            runs = c.get("runs") or ([{"status": "done", "metadata": {"verdict": c["verdict"]} if c["verdict"] else {}}]
                                     if c["status"] == "done" else [])
            return json.dumps({"task": {"status": c["status"], "body": c.get("body", "")}, "runs": runs,
                               "children": c.get("children", [])})
        raise AssertionError(args)

    def resume(self, board, task, note=None):
        self.resumed.append(task)


class JudgmentCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="devflow-judgment-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "state").mkdir()
        shutil.copy(KIT / "roles.json", self.root / "roles.json")
        (self.root / "state" / "repos.json").write_text(json.dumps(
            {"b": {"slug": "b", "repo": REPO, "path": str(self.root / "repo"), "port": 1,
                   "default_branch": "main", "contract": True}}))
        os.environ["DEVFLOW_HERMES_DATA"] = str(self.root / "data")
        self.addCleanup(os.environ.pop, "DEVFLOW_HERMES_DATA", None)
        self.df = load_devflow(self.root)
        self.f = Fake(self.df)
        for name in ("pr_meta", "decide", "run", "kanban", "resume", "pr_reviews"):
            setattr(self.df, name, getattr(self.f, name))
        self.df.pr_files = lambda repo, n: self.f.files
        self.channel: list[dict] = []   # deploy_readiness items; empty = channel ready
        self.df.deploy_readiness = lambda slug: self.channel

    def seed_ship_board(self, epic_id: str) -> None:
        db = self.df.BOARDS / "b" / "kanban.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(db)) as c, c:
            c.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY, title TEXT, body TEXT, status TEXT, block_kind TEXT)")
            c.executemany("INSERT INTO tasks VALUES (?, ?, ?, ?, NULL)", [
                (epic_id, "[EPIC] Ship change", "## 目標\nShip the reviewed change.", "todo"),
                ("t_ship", "[SHIP] Merge reviewed PR", f"EPIC: {epic_id}", "running"),
            ])

    def call(self, fn, env_task: str | None = "t_ship") -> tuple[int, str]:
        if env_task:
            os.environ["HERMES_KANBAN_TASK"] = env_task
        else:
            os.environ.pop("HERMES_KANBAN_TASK", None)
        self.addCleanup(os.environ.pop, "HERMES_KANBAN_TASK", None)
        buf = io.StringIO()
        try:
            with redirect_stdout(buf):
                fn(SimpleNamespace(board="b", pr=7))
            return 0, buf.getvalue()
        except SystemExit as e:
            return int(e.code), buf.getvalue()

    def ship(self, env_task: str | None = "t_ship") -> tuple[int, str]:
        return self.call(self.df.cmd_ship_merge, env_task)

    def adv(self, status: str, verdict: str | None, fingerprint: str | None = None) -> None:
        self.f.cards["t_adv"] = {"status": status, "verdict": verdict,
                                 "body": f"fingerprint: {fingerprint or self.record()['fingerprint']}"}

    def record(self) -> dict:
        return json.loads((self.root / "state" / "pr-judgments.json").read_text())[f"{REPO}#7"]


class Judge(JudgmentCase):
    def test_gate_file_change_is_a_finding_without_the_model(self) -> None:
        self.f.files.append({"filename": ".github/workflows/ci.yml", "status": "modified", "patch": "-x"})
        self.f.files.append({"filename": ".devflow/lessons/L-0001.toml", "status": "removed", "patch": None})
        rec = self.df.judgment("b", REPO, 7)
        self.assertEqual(rec["gate_files"], [".devflow/lessons/L-0001.toml", ".github/workflows/ci.yml"])
        self.assertEqual(len(rec["findings"]), 1)

    def test_flagged_question_is_a_finding(self) -> None:
        self.f.pr["body"] = "No-proof: hard to test here"
        self.f.answers = {"weak_exemption": 0.9}
        rec = self.df.judgment("b", REPO, 7)
        self.assertEqual([f.split("（")[0] for f in rec["findings"]], ["Decisions weak_exemption"])

    def test_questions_are_asked_only_when_they_apply(self) -> None:
        asked = []
        self.df.decide = lambda content, qs: asked.extend(q["name"] for q in qs) or {q["name"]: {"probability": 0} for q in qs}
        self.f.pr.update(title="fix: x", body="Lesson: L-0001")
        self.df.judge(self.f.pr, self.f.files)
        self.assertEqual(asked, [])
        lesson = {"filename": ".devflow/lessons/L-0002.toml", "status": "added", "patch": "+x"}
        self.f.pr.update(title="chore: x", body="No-lesson: cannot recur because removed")
        self.df.judge(self.f.pr, [*self.f.files, lesson])
        self.assertEqual(asked, ["unlabeled_fix", "weak_exemption"])
        self.f.pr.update(title="fix: x", body="Lesson: L-0002")
        self.df.judge(self.f.pr, [*self.f.files, lesson])
        self.assertEqual(asked, ["unlabeled_fix", "weak_exemption", "lesson_mismatch"])

    def test_delivery_machinery_is_a_gate_and_asks_whether_it_replaces_the_template(self) -> None:
        asked = []
        self.df.decide = lambda content, qs: asked.extend(q["name"] for q in qs) or {q["name"]: {"probability": 0} for q in qs}
        self.f.pr.update(title="fix: x", body="Lesson: L-0001")
        scenarios = {"filename": ".devflow/verify.sh", "status": "modified", "patch": "+scenario AC-2"}
        self.assertEqual(self.df.judge(self.f.pr, [*self.f.files, scenarios])["gate_files"], [])
        self.assertEqual(asked, [])   # adding scenarios is everyday work, not a change to the delivery path
        deploy = {"filename": ".devflow/deploy.sh", "status": "modified", "patch": "-compose build\n+exec python3 x.py"}
        self.assertEqual(self.df.judge(self.f.pr, [*self.f.files, deploy])["gate_files"], [".devflow/deploy.sh"])
        self.assertEqual(asked, ["replaces_standard"])

    def test_cached_per_head_and_body_and_a_new_body_drops_the_advisor(self) -> None:
        self.df.judgment("b", REPO, 7)
        self.df.judgment("b", REPO, 7)
        self.assertEqual(self.f.decide_calls, 1)
        self.df.update_judgment(f"{REPO}#7", advisor="t_old")
        self.f.pr["body"] = "Lesson: L-0001\nNo-proof: trust me"
        rec = self.df.judgment("b", REPO, 7)
        self.assertEqual(self.f.decide_calls, 2)
        self.assertIsNone(rec["advisor"])

    def test_unanswered_question_cannot_be_cached_or_replaced_by_an_advisor(self) -> None:
        self.df.decide = lambda content, qs: {}
        with self.assertRaises(self.df.DecisionsError):
            self.df.judgment("b", REPO, 7)
        self.assertNotIn(f"{REPO}#7", self.df.load_judgments())
        self.assertEqual(self.f.cards, {})

    def test_write_for_a_replaced_fingerprint_is_dropped(self) -> None:
        old = self.df.judgment("b", REPO, 7)["fingerprint"]
        self.f.pr["body"] = "edited"
        self.df.judgment("b", REPO, 7)
        self.df.update_judgment(f"{REPO}#7", fp=old, advisor="t_for_old")
        self.assertIsNone(self.record()["advisor"])

    def test_status_posted_after_a_newer_judgment_makes_that_one_post_again(self) -> None:
        rec = self.df.judgment("b", REPO, 7)
        post = self.df.run
        def newer_judged_during_post(cmd, **kw):
            if cmd[:4] == ["gh", "api", "-X", "POST"] and "/statuses/" in cmd[4]:
                self.df.update_judgment(f"{REPO}#7", fingerprint="f" * 12, posted=[rec["head_sha"], "pending"])
            return post(cmd, **kw)
        self.df.run = newer_judged_during_post
        self.df.publish(rec, "ok", author="bob")
        self.assertEqual(self.f.statuses, ["success"])
        self.assertIsNone(self.record()["posted"])

    def test_judgment_reposts_a_legacy_marker_as_reviewer_then_reuses_its_own(self) -> None:
        rec = self.df.judgment("b", REPO, 7)
        self.df.update_judgment(f"{REPO}#7", fp=rec["fingerprint"], posted=[rec["head_sha"], "success"])
        self.df.gate("b", REPO, 7)
        self.df.gate("b", REPO, 7)
        self.assertEqual(self.f.statuses, ["success"])

    def test_judgment_stops_without_a_distinct_reviewer_login(self) -> None:
        for login in ("", "BOB"):
            with self.subTest(login=login):
                self.f.logins["reviewer"] = login
                with self.assertRaisesRegex(ValueError, r"(gh\.reviewer|distinct authenticated GitHub accounts)"):
                    self.df.cmd_check_pr(SimpleNamespace(board="b", pr=7))
                self.assertEqual(self.f.statuses, [])

    def test_judgment_stops_for_reviewer_authored_or_unattributed_pr(self) -> None:
        for author in ({"login": "REV"}, {}):
            with self.subTest(author=author):
                self.f.pr["author"] = author
                with self.assertRaisesRegex(ValueError, "distinct from the GitHub reviewer"):
                    self.df.cmd_check_pr(SimpleNamespace(board="b", pr=7))
                self.assertEqual(self.f.statuses, [])

    def test_judgment_rejects_a_configured_third_role(self) -> None:
        self.df.ROLES["gh"]["judgment"] = str(self.root / "old-judgment")
        with self.assertRaisesRegex(ValueError, "configure exactly gh.builder and gh.reviewer"):
            self.df.cmd_check_pr(SimpleNamespace(board="b", pr=7))
        self.assertEqual(self.f.statuses, [])

    def test_repo_add_rejects_reused_login_before_onboarding(self) -> None:
        self.f.logins["reviewer"] = "BOB"
        with self.assertRaisesRegex(ValueError, "two distinct authenticated GitHub accounts"):
            self.df.cmd_repo_add(SimpleNamespace(repo=REPO, create=True, public=False))


class ShipMerge(JudgmentCase):
    def setUp(self) -> None:
        super().setUp()
        self.seed_ship_board("t_epic")

    def test_api_failure_blocks_merge_even_with_an_old_advisor_verdict(self) -> None:
        old = self.df.judgment("b", REPO, 7)
        self.df.update_judgment(f"{REPO}#7", fp=old["fingerprint"], advisor="t_adv",
                                unjudged="Decisions unavailable", findings=["unjudged"])
        self.adv("done", "ok")
        self.f.decide_error = "HTTP 500"
        self.assertEqual(self.ship()[0], 1)
        self.assertNotIn("success", self.f.statuses)
        self.assertEqual(self.f.merges, [])
        self.df.tick_prs("b", REPO, [])
        self.assertFalse(any(c.get("title", "").startswith("[ADV]") for c in self.f.cards.values()))
        self.assertEqual(self.ship()[0], 1)
        self.assertEqual(self.f.merges, [])

    def test_clean_pr_posts_status_then_merges_the_judged_head(self) -> None:
        code, out = self.ship()
        self.assertEqual(code, 0, out)
        self.assertEqual(self.f.statuses, ["success"])
        self.assertIn("a" * 40, self.f.merges[0][self.f.merges[0].index("--match-head-commit") + 1])

    def test_missing_ci_contract_or_stale_pr_run_never_merges(self) -> None:
        self.channel = [{"id": "ci-required", "ok": False, "detail": "devflow-judgment missing"}]
        code, out = self.ship()
        self.assertEqual(code, 5)
        self.assertFalse(json.loads(out)["merged"])
        self.assertEqual(self.f.merges, [])
        self.channel.clear()
        self.f.ci_heads = {"b" * 40}
        self.assertEqual(self.ship()[0], 1)
        self.assertEqual(self.f.merges, [])
        self.f.ci_heads = {self.f.pr["headRefOid"]}
        self.f.ci_jobs = tuple(job for job in self.f.ci_jobs if job != "quality")
        self.assertEqual(self.ship()[0], 1)
        self.assertEqual(self.f.merges, [])

    def test_down_deploy_channel_stops_before_judging_with_a_question(self) -> None:
        # A contract PR fixes contract-files; only the shared channel (runner, GitHub settings) stops a merge.
        self.channel = [{"id": "contract-files", "ok": False, "detail": "main 缺 Dockerfile"},
                        {"id": "runner-request", "ok": False, "detail": "主機 12 分鐘沒處理 runner 申請"}]
        code, out = self.ship()
        res = json.loads(out)
        self.assertEqual((code, [i["id"] for i in res["deploy_channel"]]), (5, ["runner-request"]))
        self.assertIn("交付通道未就緒（runner-request）", res["question"])
        self.assertEqual((self.f.decide_calls, self.f.statuses, self.f.merges), (0, [], []))
        self.channel = self.channel[:1]
        self.assertEqual(self.ship()[0], 0)

    def test_finding_without_advisor_posts_pending_and_asks_to_retry(self) -> None:
        self.f.answers = {"unlabeled_fix": 0.8}
        code, out = self.ship()
        self.assertEqual((code, json.loads(out)["wait"]), (3, "retry"))
        self.assertEqual((self.f.statuses, self.f.merges), (["pending"], []))

    def test_advisor_verdict_decides(self) -> None:
        self.f.answers = {"unlabeled_fix": 0.8}
        self.df.judgment("b", REPO, 7)
        self.df.update_judgment(f"{REPO}#7", advisor="t_adv")
        for status, verdict, want in (("running", None, 3), ("done", "revise", 4), ("done", None, 4)):
            self.adv(status, verdict)
            self.assertEqual(self.ship()[0], want, (status, verdict))
            self.assertEqual(self.f.merges, [])
        self.adv("done", "ok")
        self.assertEqual(self.ship()[0], 0)
        self.assertEqual(len(self.f.merges), 1)
        self.assertEqual(self.f.statuses, ["pending", "failure", "success"])

    def test_advisor_of_another_fingerprint_does_not_count(self) -> None:
        self.f.answers = {"unlabeled_fix": 0.8}
        self.df.judgment("b", REPO, 7)
        self.df.update_judgment(f"{REPO}#7", advisor="t_adv")
        self.adv("done", "ok", fingerprint="0" * 12)
        self.assertEqual(self.ship()[0], 3)
        self.assertIsNone(self.record()["advisor"])

    def test_archived_advisor_is_dropped(self) -> None:
        self.f.answers = {"unlabeled_fix": 0.8}
        self.df.judgment("b", REPO, 7)
        self.df.update_judgment(f"{REPO}#7", advisor="t_adv")
        self.adv("archived", None)
        self.assertEqual(self.ship()[0], 3)
        self.assertIsNone(self.record()["advisor"])

    def test_body_edited_after_judgment_refuses_and_judges_the_new_body(self) -> None:
        self.f.edits_after_meta = [{"body": "Lesson: L-0001\nNo-proof: edited after judging"}]
        code, _ = self.ship()
        self.assertEqual(code, 1)
        self.assertEqual(self.f.merges, [])
        self.assertEqual(self.f.decide_calls, 2)

    def test_refused_merge_exits_1(self) -> None:
        self.f.merge_rc = 1
        self.assertEqual(self.ship()[0], 1)

    def test_already_merged_is_reported_without_judging(self) -> None:
        self.f.pr.update(state="MERGED", mergeCommit={"oid": "m" * 40})
        code, out = self.ship()
        self.assertEqual((code, self.f.decide_calls), (0, 0))
        self.assertIn("m" * 40, out)

    def test_merges_only_on_the_reviewers_latest_effective_approval_of_the_head(self) -> None:
        r = self.f.review
        refused = {
            "同一 head：先 APPROVED，後 CHANGES_REQUESTED": [r("APPROVED"), r("CHANGES_REQUESTED", at="2026-11-02T00:00:00Z")],
            "目前 head 的核准被撤銷（狀態變 DISMISSED）": [r("CHANGES_REQUESTED"), r("DISMISSED", at="2026-11-02T00:00:00Z")],
            "最新的 APPROVED 在舊 head": [r("APPROVED", commit="b" * 40)],
            "只有其他帳號 APPROVED": [r("APPROVED", user="bob")],
            "沒有有效 review": [r("COMMENTED")],
        }
        for case, reviews in refused.items():
            self.f.reviews = reviews
            self.assertEqual(self.ship()[0], 1, case)
            self.assertEqual((self.f.merges, self.f.decide_calls), ([], 0), case)
        allowed = {
            "APPROVED 之後只有 COMMENTED": [r("APPROVED"), r("COMMENTED", at="2026-11-02T00:00:00Z")],
            "先退件，後在目前 head 重新 APPROVED": [r("CHANGES_REQUESTED"), r("APPROVED", at="2026-11-02T00:00:00Z")],
        }
        for case, reviews in allowed.items():
            self.f.reviews = reviews
            self.f.pr.update(state="OPEN", mergeCommit=None)
            self.assertEqual(self.ship()[0], 0, case)
        self.assertEqual(len(self.f.merges), 2)


class Tick(JudgmentCase):
    """A card in review still has the OWNER/REPO contract; the PR comes from the handoff metadata."""

    def tasks(self, review_status: str) -> list[dict]:
        self.f.cards.setdefault("t_dev", {"verdict": None, "body": "EPIC: t_00000abc",
                                          "runs": [{"status": "review", "metadata": {"published_pr": self.f.pr["url"]}}]})
        self.f.cards["t_dev"]["status"] = review_status
        return [{"id": "t_dev", "title": "[DEV] x", "assignee": "reviewer", "status": review_status,
                 "completion_contract": REPO}]

    def test_clean_review_card_gets_success_once(self) -> None:
        self.df.tick_prs("b", REPO, self.tasks("review"))
        self.df.tick_prs("b", REPO, self.tasks("review"))
        self.assertEqual(self.f.statuses, ["success"])

    def test_review_finding_posts_pending_and_opens_one_advisor_without_board_links(self) -> None:
        self.f.answers = {"unlabeled_fix": 0.9}
        self.df.tick_prs("b", REPO, self.tasks("running"))
        self.df.tick_prs("b", REPO, self.tasks("running"))
        adv = self.record()["advisor"]
        self.assertEqual([c.get("title") for c in self.f.cards.values() if "title" in c], [f"[ADV] PR 判斷 {REPO}#7"])
        self.assertIn("EPIC: t_00000abc", self.f.cards[adv]["body"])
        self.assertEqual((self.f.statuses, self.f.links, self.f.resumed), (["pending"], [], []))

    def test_reviewer_retries_until_the_advisor_exists_then_waits_on_it(self) -> None:
        self.f.answers = {"unlabeled_fix": 0.9}
        code, out = self.call(self.df.cmd_check_pr, "t_dev")
        self.assertEqual((code, json.loads(out)["wait"]), (3, "retry"))
        self.df.tick_prs("b", REPO, [])  # the pending judgment alone gets its [ADV]
        adv = self.record()["advisor"]
        code, out = self.call(self.df.cmd_check_pr, "t_dev")
        self.assertEqual((code, json.loads(out)["wait"], json.loads(out)["advisor"]), (3, "dependency", adv))
        self.f.cards[adv].update(status="done", verdict="ok")
        self.assertEqual(self.call(self.df.cmd_check_pr, "t_dev")[0], 0)
        self.assertEqual(self.f.statuses, ["pending", "success"])

    def test_judgment_stored_for_another_fingerprint_is_not_used(self) -> None:
        def judge_while_another_writer_wins(pr, files):
            self.df.update_judgment(f"{REPO}#7", fingerprint="f" * 12, findings=[], head_sha="a" * 40)
            return {"gate_files": [], "risks": {}, "findings": []}
        self.df.judge = judge_while_another_writer_wins
        with self.assertRaises(self.df.DecisionsError):
            self.df.gate("b", REPO, 7)
        self.assertEqual(self.f.statuses, [])

    def test_tick_prs_isolates_per_card_failure_and_supports_fullwidth_epic_ref(self) -> None:
        """#5 & #8: one failing PR card must not abort tick_prs for other PRs; EPIC：t_... is recognized."""
        self.f.answers = {"unlabeled_fix": 0.9}
        self.f.cards["t_bad"] = {"status": "review", "body": "EPIC: t_00000abc",
                                 "runs": [{"status": "review", "metadata": {"published_pr": f"https://github.com/{REPO}/pull/999"}}]}
        self.f.cards["t_good"] = {"status": "review", "body": "EPIC：t_00000abc\n",
                                  "runs": [{"status": "review", "metadata": {"published_pr": self.f.pr["url"]}}]}
        orig_meta = self.df.pr_meta
        self.df.pr_meta = lambda repo, n: (_ for _ in ()).throw(SystemExit(1)) if n == 999 else orig_meta(repo, n)
        tasks = [
            {"id": "t_bad", "title": "[DEV] bad", "assignee": "reviewer", "status": "review", "completion_contract": REPO},
            {"id": "t_good", "title": "[DEV] good", "assignee": "reviewer", "status": "review", "completion_contract": REPO},
        ]
        err = io.StringIO()
        from contextlib import redirect_stderr
        with redirect_stderr(err):
            retry = self.df.tick_prs("b", REPO, tasks)
        self.assertTrue(retry)
        adv = self.record()["advisor"]
        self.assertIsNotNone(adv)
        self.assertIn("EPIC: t_00000abc", self.f.cards[adv]["body"])

    def test_advisor_verdict_handles_missing_or_unreadable_advisor_card_without_dying(self) -> None:
        """#7: unreadable [ADV] returns None safely; deleted [ADV] (absent from kanban.db) clears stale pointer."""
        from contextlib import redirect_stderr
        self.f.answers = {"unlabeled_fix": 0.8}
        self.df.judgment("b", REPO, 7)
        self.df.update_judgment(f"{REPO}#7", advisor="t_gone")
        self.df.kanban = lambda *a: (_ for _ in ()).throw(SystemExit(1))
        # Without kanban.db (transient error), keep pointer and return None without crashing.
        with redirect_stderr(io.StringIO()):
            self.assertIsNone(self.df.advisor_verdict("b", self.record()))
        self.assertEqual(self.record()["advisor"], "t_gone")
        # With kanban.db where t_gone does not exist, clear stale pointer so tick_prs can recreate.
        db = self.df.BOARDS / "b" / "kanban.db"
        db.parent.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(db)) as c, c:
            c.execute("CREATE TABLE tasks (id TEXT PRIMARY KEY)")
        rec = self.record()
        with redirect_stderr(io.StringIO()):
            self.assertIsNone(self.df.advisor_verdict("b", rec))
        self.assertIsNone(rec["advisor"])            # in-memory rec synced so gate()/ensure_pr_advisor sees it immediately
        self.assertIsNone(self.record()["advisor"])

    def test_tick_prs_archives_superseded_open_pr_advisor_cards(self) -> None:
        """Item 5: teams-transcription PR #13 left old-head [ADV] t_a34f8867 running alongside t_8d25cd59."""
        self.f.answers = {"unlabeled_fix": 0.9}
        rec = self.df.judgment("b", REPO, 7)
        self.df.update_judgment(f"{REPO}#7", fp=rec["fingerprint"], advisor="t_newadv")
        self.f.cards["t_oldadv"] = {"status": "ready", "body": f"PR: {self.f.pr['url']}\nfingerprint: 000000000000\n"}
        self.f.cards["t_newadv"] = {"status": "ready", "body": f"PR: {self.f.pr['url']}\nfingerprint: {rec['fingerprint']}\n"}
        archived = []
        orig_kanban = self.df.kanban

        def kanban(board, cmd, *args):
            if cmd == "archive":
                archived.append(args[0])
                self.f.cards[args[0]]["status"] = "archived"
                return ""
            return orig_kanban(board, cmd, *args)
        self.df.kanban = kanban
        tasks = [
            {"id": "t_oldadv", "title": f"{self.df.PR_ADVISOR_TITLE}{REPO}#7", "assignee": "default", "status": "ready"},
            {"id": "t_newadv", "title": f"{self.df.PR_ADVISOR_TITLE}{REPO}#7", "assignee": "default", "status": "ready"},
        ]
        self.assertFalse(self.df.tick_prs("b", REPO, tasks))
        self.assertEqual(archived, ["t_oldadv"])


if __name__ == "__main__":
    unittest.main()
