"""devflow EPIC acceptance spec, its plan rules, and `check acceptance` against GitHub run metadata.

GitHub (`gh api`, `gh run download`), the board and the Decisions API are in-memory fakes; the module
under test is bin/devflow with DEVFLOW_ROOT pointing at a temporary state directory.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import re
import shutil
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace

from test_judgment import KIT, REPO, load_devflow

EPIC = "t_ep01"
H, M, D = "a" * 40, "m" * 40, "d" * 40
BODY = """\
## 目標
待辦清單

## 驗收
- AC-1 [ui] 使用者可新增待辦
  - S1 新增後重新整理仍存在
    - Given 已登入、清單為空
    - When 輸入「買牛奶」並按「新增」
    - Then 清單只有「買牛奶」
  - S2 首頁顯示清單
    - Given 已登入
    - When 開啟首頁
    - Then 看到標題「待辦」與「新增」按鈕
- AC-2 [cli] 匯出 CSV
  - S1 匯出
    - Given 資料庫有 2 筆訂單
    - When 執行 export --csv
    - Then 第一列是 id,amount
- AC-3 [manual] README 說明安裝步驟
"""
A1S1, A1S2, A2S1 = f"{EPIC}/AC-1.S1", f"{EPIC}/AC-1.S2", f"{EPIC}/AC-2.S1"
ALL = [A1S1, A1S2, A2S1]
PR_BODY = (f"Adds todos.\n\nCovers: {A1S1}, {A1S2}\nCovers: {A2S1}\n"
           f"Already-met: {A1S2} 首頁在這個變更前就已顯示標題與新增按鈕\n")


class Case(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="devflow-acceptance-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)
        (self.root / "state").mkdir()
        shutil.copy(KIT / "roles.json", self.root / "roles.json")
        (self.root / "state" / "repos.json").write_text(json.dumps(
            {"b": {"slug": "b", "repo": REPO, "path": str(self.root / "repo"), "port": 1, "default_branch": "main"}}))
        self.df = load_devflow(self.root)


class Spec(Case):
    def test_types_scenarios_and_ids(self) -> None:
        spec = self.df.acceptance_spec(EPIC, BODY)
        self.assertEqual([(a["ac"], a["type"], a["text"]) for a in spec],
                         [("AC-1", "ui", "使用者可新增待辦"), ("AC-2", "cli", "匯出 CSV"), ("AC-3", "manual", "README 說明安裝步驟")])
        self.assertEqual([[(s["id"], s["description"]) for s in a["scenarios"]] for a in spec],
                         [[(A1S1, "新增後重新整理仍存在"), (A1S2, "首頁顯示清單")], [(A2S1, "匯出")], []])
        s = spec[0]["scenarios"][0]
        self.assertEqual((s["given"], s["when"], s["then"]), ("已登入、清單為空", "輸入「買牛奶」並按「新增」", "清單只有「買牛奶」"))
        self.assertTrue(all(self.df.SCENARIO_ID.match(x["id"]) for a in spec for x in a["scenarios"]))
        self.assertEqual([self.df.spec_problems(a) for a in spec], [[], [], []])
        self.assertEqual(self.df.criteria(BODY), [(a["ac"], a["text"]) for a in spec])

    def test_texts_are_normalised_and_hashed(self) -> None:
        spec = self.df.acceptance_spec(EPIC, "- AC-1 [api]   GET  /api/todos\n  - S1   讀取\n"
                                             "    - Given   有 2 筆 \n    -  When GET   /api/todos\n    - Then 回 2 筆\t陣列\n")
        s = spec[0]["scenarios"][0]
        self.assertEqual((spec[0]["text"], s["description"], s["given"], s["when"], s["then"]),
                         ("GET /api/todos", "讀取", "有 2 筆", "GET /api/todos", "回 2 筆 陣列"))
        self.assertEqual(s["spec_hash"], hashlib.sha256("有 2 筆\nGET /api/todos\n回 2 筆 陣列".encode()).hexdigest()[:12])

    def test_shape_problems(self) -> None:
        body = ("- AC-1 [ui] a\n  - Given 孤兒\n  - S1 x\n    - Given g\n    - When w\n    - When w2\n"
                "  - S1 again\n    - Given g\n    - When w\n    - Then t\n"
                "- AC-2 b\n- AC-3 [manual] c\n  - S1 y\n    - Given g\n    - When w\n    - Then t\n"
                "- AC-4 [api] d\n## 備註\n- S2 not a scenario\n")
        spec = self.df.acceptance_spec(EPIC, body)
        probs = {a["ac"]: self.df.spec_problems(a) for a in spec}
        self.assertEqual(len(probs["AC-1"]), 4, probs["AC-1"])
        self.assertTrue(any("Given 不在任何情境" in p for p in probs["AC-1"]))
        self.assertTrue(any("多個 When" in p for p in probs["AC-1"]))
        self.assertTrue(any(f"{EPIC}/AC-1.S1 重複" in p for p in probs["AC-1"]))
        self.assertTrue(any(f"{EPIC}/AC-1.S1 缺少 Then" in p for p in probs["AC-1"]))
        self.assertEqual(len(probs["AC-2"]), 2)  # no type tag, no scenario
        self.assertIn("沒有類型標記", probs["AC-2"][0])
        self.assertIn("[manual] 卻有情境", probs["AC-3"][0])
        self.assertIn("沒有任何情境", probs["AC-4"][0])
        self.assertEqual(spec[3]["scenarios"], [])


class PlanRules(Case):
    def findings(self, body: str) -> list[str]:
        cards = {EPIC: {"title": "[EPIC] e", "body": body, "status": "todo", "assignee": "orchestrator",
                        "workspace_kind": "dir", "parents": [], "children": []}}
        return [f for f in self.df.plan_rules("b", EPIC, cards) if "AC-" in f]

    def test_well_formed_spec_only_asks_the_advisor_about_manual(self) -> None:
        self.assertEqual(self.findings(BODY),
                         [f"{EPIC}: AC-3 標為 [manual]，無法自動驗證：請 advisor 確認確實無法寫成情境，並指定證據"])

    def test_spec_problems_are_findings(self) -> None:
        found = self.findings("- AC-1 x\n- AC-2 [api] y\n  - S1 z\n    - Given g\n    - When w\n"
                              "  - S1 z\n    - Given g\n    - When w\n    - Then t\n")
        for want in ("AC-1 沒有類型標記", "AC-1 沒有任何情境", f"{EPIC}/AC-2.S1 缺少 Then", f"{EPIC}/AC-2.S1 重複"):
            self.assertTrue(any(want in f for f in found), (want, found))


class FakeGitHub:
    def __init__(self, df) -> None:
        self.df = df
        self.runs: dict[str, list[dict]] = {}
        self.artifacts: dict[int, dict[str, dict]] = {}
        self.compare: dict[tuple[str, str], str] = {}
        self.contents: dict[tuple[str, str], dict | str] = {}
        self.calls: list[list[str]] = []
        self.tip = D  # newest commit of the default branch
        self.config = "DEVFLOW_DEPLOY=true\nDEVFLOW_SERVICE=web\nDEVFLOW_PORT=8989\nDEVFLOW_HEALTH_PATH=/status\n"

    def run(self, cmd, gh=None, check=True, cwd=None, input=None):
        self.calls.append(cmd)
        out = None
        if cmd[:2] == ["gh", "api"]:
            path = cmd[2].split("?")[0]
            if path == f"repos/{REPO}":
                out = {"default_branch": "main"}
            elif path == f"repos/{REPO}/commits/main":
                out = {"sha": self.tip}
            elif m := re.fullmatch(rf"repos/{REPO}/actions/workflows/(.+)/runs", path):
                out = {"workflow_runs": self.runs.get(m[1], [])}
            elif m := re.fullmatch(rf"repos/{REPO}/actions/runs/(\d+)/attempts/\d+/jobs", path):
                pr = any(r["id"] == int(m[1]) and r["event"] == "pull_request" for r in self.runs["ci.yml"])
                out = {"jobs": [{"name": name, "status": "completed",
                                 "conclusion": "skipped" if name == "verify-base" and not pr else "success"}
                                for name in ("quality", "test", "check", "verify", "verify-base", "devflow-ci")]}
            elif m := re.fullmatch(rf"repos/{REPO}/actions/runs/(\d+)/artifacts", path):
                out = {"artifacts": [{"name": n, "expired": False} for n in self.artifacts.get(int(m[1]), {})]}
            elif m := re.fullmatch(rf"repos/{REPO}/compare/(\w+)\.\.\.(\w+)", path):
                out = {"status": self.compare.get((m[1], m[2]), "diverged")}
            elif m := re.fullmatch(rf"repos/{REPO}/contents/(.+)", path):
                ref = cmd[2].split("ref=")[1].split("&")[0] if "ref=" in cmd[2] else ""
                if m[1] == ".devflow/config.env" and ref == self.tip:
                    out = self.contents.get((m[1], ref), self.config)
                else:
                    out = self.contents.get((m[1], ref))
                if isinstance(out, str):
                    encoded = base64.b64encode(out.encode()).decode()
                    if "--jq" in cmd:
                        return SimpleNamespace(returncode=0, stdout=encoded, stderr="")
                    out = {"content": encoded, "encoding": "base64"}
                if out is None:
                    return SimpleNamespace(returncode=1, stdout="", stderr="404")
        elif cmd[:3] == ["gh", "run", "download"]:
            dest = Path(cmd[cmd.index("-D") + 1])
            for name, data in self.artifacts[int(cmd[3])][cmd[cmd.index("-n") + 1]].items():
                f = dest / name
                f.parent.mkdir(parents=True, exist_ok=True)
                if isinstance(data, bytes):
                    f.write_bytes(data)
                else:
                    f.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False))
            return SimpleNamespace(returncode=0, stdout="", stderr="")
        if out is None:
            raise AssertionError(cmd)
        return SimpleNamespace(returncode=0, stdout=json.dumps(out), stderr="")


def wf_run(rid: int, workflow: str, event: str, sha: str, branch: str, attempt: int = 1, pr: int = 5) -> dict:
    return {"id": rid, "run_number": rid, "run_attempt": attempt, "path": f".github/workflows/{workflow}",
            "event": event, "head_sha": sha, "head_branch": branch, "status": "completed", "conclusion": "success",
            "pull_requests": [{"number": pr}] if event == "pull_request" else []}


class CheckAcceptance(Case):
    """One merged PR covering every scenario; deploy and integration on D, which contains its merge."""

    def setUp(self) -> None:
        super().setUp()
        self.gh = FakeGitHub(self.df)
        self.df.run = self.gh.run
        self.body = BODY
        self.df.plan_cards = lambda board, epic: {
            EPIC: {"title": "[EPIC] e", "body": self.body, "status": "todo"},
            "t_dev": {"title": "[DEV] d", "status": "done", "result": "README 已寫安裝步驟"}}
        self.pr = {"number": 5, "title": "feat: todos", "state": "MERGED", "headRefOid": H, "mergeCommit": {"oid": M},
                   "body": PR_BODY}
        self.df.pr_meta = lambda repo, n: dict(self.pr)
        self.decided: list[tuple[str, list[str], list[dict]]] = []
        self.answers: dict[str, float] = {}

        def decide(content, questions):
            data = next(p["data"] for p in content if p["type"] == "input_json")
            self.decided.append((data["ac"], [q["name"] for q in questions], content))
            return {q["name"]: {"name": q["name"], "probability": self.answers.get(q["name"], 0.95)} for q in questions}
        self.df.decide = decide
        self.spec = {s["id"]: s for a in self.df.acceptance_spec(EPIC, BODY) for s in a["scenarios"]}
        self.pr_run = wf_run(100, "ci.yml", "pull_request", H, "feat")
        self.deploy_run = wf_run(200, "deploy.yml", "workflow_dispatch", D, "main")
        self.integ_run = wf_run(300, "ci.yml", "workflow_dispatch", D, "main")
        self.base = {A1S1: "red", A1S2: "green", A2S1: "red"}  # how each scenario ran on the base
        self.ids = {"pr": list(ALL), "integration": list(ALL)}
        self.deploy_artifact: dict[str, dict] | None = None
        self.manual_observation = self.root / "manual-observation.txt"
        self.manual_observation.write_text("Fixture: the test operator observed the installation instructions.\n")
        self.identity: dict[str, dict] = {}  # kind -> identity overrides
        self.gh.compare[(M, D)] = "ahead"

    def scenario(self, sid: str, how: str = "passed") -> dict:
        s = self.spec[sid]
        steps = [{"phase": ph, "title": f"{ph.capitalize()} {s[ph]}", "status": "passed", "error": ""} for ph in self.df.PHASES]
        if how == "red":
            steps[2].update(status="failed", error="expected 1 item, got 0")
            return {"id": sid, "runner": "playwright", "status": "failed", "steps": steps,
                    "failed_phase": "then", "evidence": []}
        safe = sid.replace("/", "__")
        return {"id": sid, "runner": "playwright", "status": "passed", "steps": steps,
                "failed_phase": None, "evidence": [f"shots/{safe}.png"]}

    def report(self, kind: str, sha: str, r: dict, scenarios: list[dict]) -> dict:
        ident = {"repo": REPO, "head_sha": sha, "run_id": str(r["id"]), "run_attempt": str(r["run_attempt"]),
                 "workflow_ref": "o/r/.github/workflows/ci.yml@refs/heads/x", "image_id": ""}
        return {"version": 1, "kind": kind, "identity": {**ident, **self.identity.get(kind, {})}, "health": "passed",
                "scenarios": scenarios, "problems": []}

    def evidence(self, kind: str, sha: str, r: dict, scenarios: list[dict]) -> dict:
        if kind == "deploy":
            ident = self.report(kind, sha, r, [])["identity"]
            ident["workflow_ref"] = f"{REPO}/.github/workflows/deploy.yml@refs/heads/main"
            return {"deployment.json": {"identity": ident, "version": 1, "kind": kind, "service": "web",
                                        "container_id": "a" * 64, "image_id": "sha256:" + "d" * 64,
                                        "source_sha": sha, "health": "passed", "health_status": 200,
                                        "health_url": "http://127.0.0.1:8989/status"}}
        files = {"acceptance.json": self.report(kind, sha, r, scenarios),
                 "sources/ui/ac.ts": "\n".join(f"scenario('{x}', 'x', {{...}});" for x in (A1S1, A1S2)),
                 "sources/verify.sh": f"ac2_s1_given() {{ seed 2; }}\nscenario {A2S1} \"匯出\" ac2_s1\n"}
        for s in scenarios:
            files[f"shots/{s['id'].replace('/', '__')}.png"] = b"\x89PNG\r\n\x1a\n" + s["id"].encode()
        return files

    def materialize(self) -> None:
        """GitHub state from the fixture fields (tests change the fields, not the files)."""
        pr, dep, integ = self.pr_run, self.deploy_run, self.integ_run
        base_rep = self.report("base", H, pr, [self.scenario(x, "passed" if how == "green" else how)
                                               for x, how in self.base.items()])
        verdicts = {"red": "RED", "green": "GREEN"}
        self.gh.runs.setdefault("ci.yml", [pr, integ])
        self.gh.runs.setdefault("deploy.yml", [dep])
        self.gh.artifacts = {
            pr["id"]: {f"devflow-evidence-pr-{H}-1": self.evidence("pr", H, pr, [self.scenario(x) for x in self.ids["pr"]]),
                       f"devflow-evidence-base-{H}-1": {
                           "acceptance.json": base_rep,
                           "acceptance-base.json": {"identity": base_rep["identity"], "base_sha": "c" * 40, "results": [
                               {"id": x, "verdict": verdicts[how], "failed_phase": None, "error": "", "exempt": None}
                               for x, how in self.base.items()]}}},
            dep["id"]: (self.deploy_artifact if self.deploy_artifact is not None else {
                f"devflow-evidence-deploy-{dep['head_sha']}-1": self.evidence("deploy", dep["head_sha"], dep, [])}),
            integ["id"]: {f"devflow-evidence-integration-{integ['head_sha']}-1": self.evidence(
                "integration", integ["head_sha"], integ, [self.scenario(x) for x in self.ids["integration"]])},
        }

    def check(self, review: bool = False, evidence: list[str] | None = None) -> tuple[int, dict]:
        if evidence is None:
            evidence = [str(self.manual_observation)]
        self.materialize()
        buf = io.StringIO()
        code = 0
        try:
            with redirect_stdout(buf):
                self.df.cmd_check_acceptance(SimpleNamespace(board="b", epic=EPIC, pr=[5], review=review,
                                                             evidence=evidence or [], json=True))
        except SystemExit as e:
            code = int(e.code)
        return code, json.loads(buf.getvalue())

    def rows(self, rep: dict) -> dict[str, dict]:
        return {r["ac"]: r for r in rep["criteria"]}

    def assert_fails(self, acs: list[str], reason: str) -> dict:
        code, rep = self.check()
        rows = self.rows(rep)
        self.assertEqual(code, 1, rep)
        for ac in acs:
            self.assertEqual(rows[ac]["verdict"], "FAIL", rows[ac])
            self.assertTrue(any(reason in x for x in rows[ac]["reasons"]), (reason, rows[ac]["reasons"]))
        decided = [ac for ac, _, _ in self.decided]
        self.assertFalse(set(acs) & set(decided), decided)
        self.assertIn("AC-3", decided)  # [manual] is judged on its own evidence
        return rep

    # --- consistent evidence ------------------------------------------------------------------

    def test_consistent_evidence_passes_with_one_decision_per_ac(self) -> None:
        code, rep = self.check()
        self.assertEqual(code, 0, rep)
        self.assertEqual((rep["mode"], rep["deploy_sha"], rep["problems"]), ("final", D, []))
        rows = self.rows(rep)
        self.assertEqual({ac: r["verdict"] for ac, r in rows.items()}, {"AC-1": "PASS", "AC-2": "PASS", "AC-3": "PASS"})
        self.assertEqual(rows["AC-1"]["scenarios"], [
            {"id": A1S1, "head": "passed", "base": "RED", "integration": "passed"},
            {"id": A1S2, "head": "passed", "base": "GREEN (Already-met)", "integration": "passed"}])
        self.assertEqual(rows["AC-1"]["probabilities"], {"met": 0.95, "assertions_sufficient": 0.95})
        self.assertEqual([(ac, qs) for ac, qs, _ in self.decided],
                         [("AC-1", ["met", "assertions_sufficient"]), ("AC-2", ["met", "assertions_sufficient"]),
                          ("AC-3", ["met"])])
        ac1 = self.decided[0][2]
        text = json.dumps([p for p in ac1 if p["type"] != "input_image"], ensure_ascii=False)
        self.assertNotIn("AC-2", text)  # only this AC's evidence
        self.assertIn("scenario('t_ep01/AC-1.S1'", text)  # source excerpt
        self.assertEqual(sum(p["type"] == "input_image" for p in ac1), 2)
        self.assertEqual(sum(p["type"] == "input_image" for p in self.decided[1][2]), 1)

    def test_low_probability_fails(self) -> None:
        self.df.POLICY["decisions_acceptance_mode"] = "veto"
        self.answers = {"assertions_sufficient": 0.4}
        code, rep = self.check()
        self.assertEqual((code, self.rows(rep)["AC-1"]["verdict"]), (1, "FAIL"))

    def test_final_acceptance_includes_structured_evidence_and_excerpt_manifest(self) -> None:
        integ_ev = self.evidence("integration", D, self.integ_run, [
            {**self.scenario(x), "evidence": ([f"shots/{x.replace('/', '__')}.png", "receipts.json"] if x == A1S1 else [f"shots/{x.replace('/', '__')}.png"])}
            for x in self.ids["integration"]
        ])
        integ_ev["receipts.json"] = json.dumps({"marker": "structured_ok"})
        orig_materialize = self.materialize

        def materialize_with_structured() -> None:
            orig_materialize()
            self.gh.artifacts[self.integ_run["id"]][f"devflow-evidence-integration-{self.integ_run['head_sha']}-1"] = integ_ev

        self.materialize = materialize_with_structured
        code, rep = self.check()
        self.assertEqual(code, 0, rep)
        row_ac1 = {r["ac"]: r for r in rep["criteria"]}["AC-1"]
        manifest_paths = [e["path"] for e in row_ac1["excerpt_manifest"]]
        self.assertIn("receipts.json", manifest_paths)
        ac1_text = json.dumps([p for p in self.decided[0][2] if p["type"] != "input_image"], ensure_ascii=False)
        self.assertIn("structured_ok", ac1_text)

    def test_review_checks_the_open_pr_without_deploy_or_decisions(self) -> None:
        self.pr.update(state="OPEN", mergeCommit=None)
        code, rep = self.check(review=True)
        self.assertEqual(code, 0, rep)
        self.assertEqual((rep["mode"], [r["ac"] for r in rep["criteria"]], self.decided), ("review", ["AC-1", "AC-2"], []))
        self.assertFalse([c for c in self.gh.calls if "deploy.yml" in " ".join(c) or "compare" in " ".join(c)])

    def test_open_pr_fails_the_final_check(self) -> None:
        self.pr.update(state="OPEN", mergeCommit=None)
        self.assert_fails(["AC-1", "AC-2"], "最終驗收需要 MERGED")

    def test_repo_without_deploy_only_accepts_current_tip_and_reports_no_deploy(self) -> None:
        self.gh.config = "DEVFLOW_DEPLOY=false\n"
        code, rep = self.check()
        self.assertEqual((code, rep["deploy_sha"], rep["integration_sha"]), (0, None, D), rep)
        self.decided.clear()
        self.gh.tip = "e" * 40
        self.assert_fails(["AC-1", "AC-2"], "整合 run")

    # --- the deploy that counts is the one of the default branch tip --------------------------

    def test_tip_deployed_by_workflow_dispatch_counts(self) -> None:
        self.deploy_run = wf_run(200, "deploy.yml", "workflow_dispatch", D, "main")
        code, rep = self.check()
        self.assertEqual((code, rep["deploy_sha"]), (0, D), rep)

    def test_failed_deploy_of_the_tip_hides_an_older_success(self) -> None:
        self.gh.tip = "e" * 40
        self.gh.runs["deploy.yml"] = [self.deploy_run, {**wf_run(201, "deploy.yml", "workflow_dispatch", "e" * 40, "main"),
                                                        "conclusion": "failure"}]
        self.assert_fails(["AC-1", "AC-2"], "部署 run 201 是 failure")

    def test_running_deploy_of_the_tip_waits(self) -> None:
        self.gh.runs["deploy.yml"] = [{**self.deploy_run, "status": "in_progress", "conclusion": None}]
        self.assert_fails(["AC-1", "AC-2"], "還在 in_progress")

    def test_tip_never_deployed(self) -> None:
        self.gh.tip = "e" * 40
        self.assert_fails(["AC-1", "AC-2"], f"找不到 main 最新 commit {'e' * 12} 的 deploy.yml run")

    # --- deterministic failures: that AC FAILs, no Decisions call for it ----------------------

    def test_ci_run_for_another_head_sha(self) -> None:
        self.pr_run["head_sha"] = "b" * 40
        self.assert_fails(["AC-1", "AC-2"], "找不到 head")

    def test_ci_run_of_another_workflow_file(self) -> None:
        self.pr_run["path"] = ".github/workflows/other.yml"
        self.assert_fails(["AC-1", "AC-2"], "找不到 head")

    def test_artifact_of_an_older_run_attempt(self) -> None:
        self.pr_run["run_attempt"] = 2
        self.assert_fails(["AC-1", "AC-2"], f"沒有 artifact devflow-evidence-pr-{H}-2")

    def test_report_identity_differs_from_github(self) -> None:
        self.identity["pr"] = {"run_id": "999"}
        self.assert_fails(["AC-1", "AC-2"], "identity.run_id='999'")

    def test_epic_step_text_changed_after_the_run(self) -> None:
        self.body = BODY.replace("Then 清單只有「買牛奶」", "Then 清單只有一筆「買牛奶」")
        rep = self.assert_fails(["AC-1"], "then 文字")
        self.assertEqual(self.rows(rep)["AC-2"]["verdict"], "PASS")

    def test_pr_covering_only_another_epics_scenario(self) -> None:
        self.pr["body"] = "Covers: t_other/AC-1.S1\n"
        rep = self.assert_fails(["AC-1", "AC-2"], "沒有 PR 以 Covers: 覆蓋")
        self.assertTrue(any(f"沒有 {EPIC} 的情境" in p for p in rep["problems"]))

    def test_base_green_without_already_met(self) -> None:
        self.base[A2S1] = "green"
        rep = self.assert_fails(["AC-2"], f"沒有 `Already-met: {A2S1}")
        self.assertEqual(self.rows(rep)["AC-1"]["verdict"], "PASS")

    def test_short_already_met_reason_does_not_exempt(self) -> None:
        self.pr["body"] = PR_BODY.replace("首頁在這個變更前就已顯示標題與新增按鈕", "早就有")
        self.assert_fails(["AC-1"], "Already-met")

    def test_merge_commit_not_in_the_integrated_sha(self) -> None:
        self.gh.compare[(M, D)] = "diverged"
        self.assert_fails(["AC-1", "AC-2"], "祖先")

    def test_integration_run_on_another_sha_than_deployed(self) -> None:
        self.integ_run["head_sha"] = "e" * 40
        self.assert_fails(["AC-1", "AC-2"], "workflow_dispatch 整合 run")

    def test_missing_integration_run(self) -> None:
        self.gh.runs["ci.yml"] = [self.pr_run]
        self.assert_fails(["AC-1", "AC-2"], "workflow_dispatch 整合 run")

    def test_deployment_for_another_service_is_not_delivery_evidence(self) -> None:
        self.gh.config = self.gh.config.replace("SERVICE=web", "SERVICE=worker")
        self.assert_fails(["AC-1", "AC-2"], "不是設定的目標服務")

    def test_scenario_failed_on_the_integrated_sha(self) -> None:
        self.ids["integration"] = [A1S1, A1S2]
        self.assert_fails(["AC-2"], "integration 報告沒有這個情境")

    # --- [manual] ----------------------------------------------------------------------------

    def test_manual_ac_is_judged_by_decisions_with_handoffs_and_evidence(self) -> None:
        shot = self.root / "readme.png"
        shot.write_bytes(b"\x89PNG\r\n\x1a\nreadme")
        code, rep = self.check(evidence=[str(shot)])
        self.assertEqual(code, 0, rep)
        self.assertEqual(self.rows(rep)["AC-3"]["scenarios"], [])
        _, qs, content = next(d for d in self.decided if d[0] == "AC-3")
        self.assertEqual(qs, ["met"])
        data = next(p["data"] for p in content if p["type"] == "input_json")
        self.assertEqual(data["handoffs"][0]["result"], "README 已寫安裝步驟")
        self.assertEqual(sum(p["type"] == "input_image" for p in content), 1)

    def test_manual_claim_without_observation_fails(self) -> None:
        code, rep = self.check(evidence=[])
        self.assertEqual((code, self.rows(rep)["AC-3"]["verdict"]), (1, "FAIL"))

    def test_manual_ac_fails_when_decisions_says_not_met(self) -> None:
        self.answers = {"met": 0.2}
        code, rep = self.check()
        self.assertEqual((code, self.rows(rep)["AC-3"]["verdict"]), (1, "FAIL"))

    def test_unavailable_decisions_is_unjudged_not_a_failure(self) -> None:
        self.df.POLICY["decisions_acceptance_mode"] = "veto"
        def down(content, questions):
            raise self.df.DecisionsError("HTTP 503")
        self.df.decide = down
        code, rep = self.check()
        self.assertEqual(code, 3, rep)
        self.assertEqual({r["verdict"] for r in rep["criteria"]}, {"UNJUDGED"})

    def test_unjudged_next_to_an_evidence_failure_is_still_a_failure(self) -> None:
        self.df.POLICY["decisions_acceptance_mode"] = "veto"
        def down(content, questions):
            raise self.df.DecisionsError("HTTP 503")
        self.df.decide = down
        self.pr.update(state="OPEN", mergeCommit=None)
        code, rep = self.check()
        self.assertEqual((code, self.rows(rep)["AC-1"]["verdict"], self.rows(rep)["AC-3"]["verdict"]), (1, "FAIL", "UNJUDGED"))

    def test_review_and_final_resolve_scenarios_json_from_verified_git_revisions_not_main_checkout(self) -> None:
        """When `.devflow/scenarios.json` exists only on the PR head and the board checkout remains on `main`,
        `check acceptance --review` resolves scenarios from the verified PR head, and final acceptance uses the
        verified default-branch revision rather than arbitrary uncommitted local checkout files."""
        import subprocess
        repo_dir = self.root / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        git = lambda *args: subprocess.run(["git", "-C", str(repo_dir), *args], check=True, capture_output=True, text=True)
        git("init", "-b", "main")
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "Test")
        (repo_dir / "README.md").write_text("init\n")
        git("add", "README.md")
        git("commit", "-m", "init main")
        main_sha = git("rev-parse", "HEAD").stdout.strip()

        git("checkout", "-b", "feat")
        (repo_dir / ".devflow").mkdir(parents=True, exist_ok=True)
        scenarios_payload = {
            sid: {
                "description": s["description"],
                "given": s["given"],
                "when": s["when"],
                "then": s["then"],
            }
            for sid, s in self.spec.items()
        }
        (repo_dir / ".devflow" / "scenarios.json").write_text(json.dumps(scenarios_payload, ensure_ascii=False))
        git("add", ".devflow/scenarios.json")
        git("commit", "-m", "add scenarios on feat")
        feat_sha = git("rev-parse", "HEAD").stdout.strip()

        # Keep the board's main checkout on `main` where `.devflow/scenarios.json` does NOT exist!
        git("checkout", "main")
        self.assertFalse((repo_dir / ".devflow" / "scenarios.json").exists())

        self.body = (
            "## 目標\n待辦清單\n\n## 驗收\n"
            "- AC-1 [ui] 使用者可新增待辦\n"
            "- AC-2 [cli] 匯出 CSV\n"
            "- AC-3 [manual] README 說明安裝步驟\n"
        )
        self.pr["state"] = "OPEN"
        self.pr["headRefOid"] = feat_sha
        self.pr_run = wf_run(100, "ci.yml", "pull_request", feat_sha, "feat")
        # 1) `--review` resolves `.devflow/scenarios.json` from the verified PR head `feat_sha` and PASSES.
        self.materialize()
        self.gh.artifacts[100] = {
            f"devflow-evidence-pr-{feat_sha}-1": self.evidence("pr", feat_sha, self.pr_run, [self.scenario(x) for x in self.ids["pr"]]),
            f"devflow-evidence-base-{feat_sha}-1": {
                "acceptance.json": self.report("base", feat_sha, self.pr_run, [self.scenario(x, "passed" if how == "green" else how) for x, how in self.base.items()]),
                "acceptance-base.json": {
                    "identity": self.report("base", feat_sha, self.pr_run, [])["identity"],
                    "base_sha": main_sha,
                    "results": [{"id": x, "verdict": {"red": "RED", "green": "GREEN"}[how], "failed_phase": None, "error": "", "exempt": None} for x, how in self.base.items()],
                },
            },
        }
        with tempfile.TemporaryDirectory() as tmp:
            rep = self.df.check_acceptance("b", EPIC, [5], review=True, evidence=[], tmp=Path(tmp))
        self.assertEqual(rep["problems"], [])
        self.assertEqual([r["verdict"] for r in rep["criteria"]], ["PASS", "PASS"])

        # 2) In final mode, writing an uncommitted `.devflow/scenarios.json` into the local checkout on `main`
        # while the verified deployed tip `main_sha` lacks it in git must NOT be trusted.
        (repo_dir / ".devflow").mkdir(parents=True, exist_ok=True)
        (repo_dir / ".devflow" / "scenarios.json").write_text(json.dumps(scenarios_payload, ensure_ascii=False))
        self.pr["state"] = "MERGED"
        self.pr["mergeCommit"] = {"oid": feat_sha}
        self.gh.tip = main_sha
        self.deploy_run = wf_run(200, "deploy.yml", "workflow_dispatch", main_sha, "main")
        self.integ_run = wf_run(300, "ci.yml", "workflow_dispatch", main_sha, "main")
        self.gh.compare[(feat_sha, main_sha)] = "ahead"
        self.gh.runs["ci.yml"] = [self.pr_run, self.integ_run]
        self.gh.runs["deploy.yml"] = [self.deploy_run]
        with tempfile.TemporaryDirectory() as tmp:
            rep_unmerged = self.df.check_acceptance("b", EPIC, [5], review=False, evidence=[], tmp=Path(tmp))
        self.assertTrue(any("沒有任何情境" in r for row in rep_unmerged["criteria"] for r in row["reasons"]))

        # 3) Once `feat` is merged into `main` at `feat_sha` and deployed, final acceptance reads `feat_sha` and PASSES.
        (repo_dir / ".devflow" / "scenarios.json").unlink()
        self.gh.tip = feat_sha
        self.deploy_run = wf_run(200, "deploy.yml", "workflow_dispatch", feat_sha, "main")
        self.integ_run = wf_run(300, "ci.yml", "workflow_dispatch", feat_sha, "main")
        self.gh.compare[(feat_sha, feat_sha)] = "identical"
        self.gh.runs["ci.yml"] = [self.pr_run, self.integ_run]
        self.gh.runs["deploy.yml"] = [self.deploy_run]
        self.gh.artifacts[200] = {f"devflow-evidence-deploy-{feat_sha}-1": self.evidence("deploy", feat_sha, self.deploy_run, [])}
        self.gh.artifacts[300] = {f"devflow-evidence-integration-{feat_sha}-1": self.evidence("integration", feat_sha, self.integ_run, [self.scenario(x) for x in self.ids["integration"]])}
        ev_file = self.root / "manual.txt"
        ev_file.write_text("installed")
        with tempfile.TemporaryDirectory() as tmp:
            rep_final = self.df.check_acceptance("b", EPIC, [5], review=False, evidence=[ev_file], tmp=Path(tmp))
        self.assertEqual(rep_final["problems"], [])
        self.assertEqual([r["verdict"] for r in rep_final["criteria"]], ["PASS", "PASS", "PASS"])

    def test_review_flags_multi_pr_scenarios_json_conflicts(self) -> None:
        """When two PRs define conflicting `.devflow/scenarios.json` steps for the same scenario id,
        `check acceptance --review` fails closed with an explicit conflict problem."""
        self.body = "## 目標\n待辦清單\n\n## 驗收\n- AC-1 [ui] 使用者可新增待辦\n- AC-2 [cli] 匯出 CSV\n"
        h1, h2 = "1" * 40, "2" * 40
        prs = {
            5: {"number": 5, "title": "pr5", "state": "OPEN", "headRefOid": h1, "body": f"Covers: {A1S1}, {A1S2}"},
            6: {"number": 6, "title": "pr6", "state": "OPEN", "headRefOid": h2, "body": f"Covers: {A2S1}"},
        }
        self.df.pr_meta = lambda repo, n: dict(prs[n])
        base_map = {
            sid: {"description": s["description"], "given": s["given"], "when": s["when"], "then": s["then"]}
            for sid, s in self.spec.items()
        }
        conflicting_map = {**base_map, A1S1: {**base_map[A1S1], "then": "不一樣的結果"}}
        self.gh.contents[(".devflow/scenarios.json", h1)] = base_map
        self.gh.contents[(".devflow/scenarios.json", h2)] = conflicting_map
        with tempfile.TemporaryDirectory() as tmp:
            rep = self.df.check_acceptance("b", EPIC, [5, 6], review=True, evidence=[], tmp=Path(tmp))
        self.assertTrue(any("定義衝突" in p for p in rep["problems"]), rep["problems"])
        self.assertTrue(any("定義衝突" in r for row in rep["criteria"] for r in row["reasons"]), rep["criteria"])

    def test_unresolved_sha_never_falls_back_to_uncommitted_worktree_or_non_git_files(self) -> None:
        """Missing local commit + failed GitHub contents API must return an explicit unresolved-spec failure
        even when an uncommitted `.devflow/scenarios.json` sits in a feature worktree or a non-git directory."""
        import subprocess
        uncommitted = {
            A1S1: {"description": "d", "given": "g", "when": "w", "then": "uncommitted then"},
        }
        # Case 1: real git repo on main + modified uncommitted feature worktree + unresolved 40-char SHA + API failure.
        repo_dir = self.root / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        git = lambda *args: subprocess.run(["git", "-C", str(repo_dir), *args], check=True, capture_output=True, text=True)
        git("init", "-b", "main")
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "Test")
        (repo_dir / "README.md").write_text("init\n")
        git("add", "README.md")
        git("commit", "-m", "init")
        feat_wt = self.root / "feat-wt"
        git("worktree", "add", "-b", "feat", str(feat_wt))
        (feat_wt / ".devflow").mkdir(parents=True, exist_ok=True)
        (feat_wt / ".devflow" / "scenarios.json").write_text(json.dumps(uncommitted, ensure_ascii=False))
        missing_sha = "f" * 40
        cards = {
            EPIC: {"title": "[EPIC] e", "body": "## 目標\nx\n\n## 驗收\n- AC-1 [ui] 新增\n", "status": "todo"},
            "t_dev": {"title": "[DEV] d", "status": "review", "workspace_path": str(feat_wt),
                      "completion_contract": f"https://github.com/{REPO}/pull/5", "body": f"EPIC: {EPIC}", "result": ""},
        }
        self.df.plan_cards = lambda board, epic: cards
        self.pr.update(state="OPEN", headRefOid=missing_sha, body=f"Covers: {A1S1}")
        by_ac, err = self.df.repo_scenarios_for_rev("b", REPO, EPIC, missing_sha, cards=cards, pr_number=5, total_prs=1)
        self.assertEqual(by_ac, {})
        self.assertIsNotNone(err)
        self.assertIn(missing_sha[:12], err)
        with tempfile.TemporaryDirectory() as tmp:
            rep = self.df.check_acceptance("b", EPIC, [5], review=True, evidence=[], tmp=Path(tmp))
        self.assertTrue(any(missing_sha[:12] in p for p in rep["problems"]), rep["problems"])

        # Case 2: non-git main and feature directories with `.devflow/scenarios.json` on disk + API failure.
        non_git_main = self.root / "plain-main"
        non_git_feat = self.root / "plain-feat"
        for d in (non_git_main, non_git_feat):
            (d / ".devflow").mkdir(parents=True, exist_ok=True)
            (d / ".devflow" / "scenarios.json").write_text(json.dumps(uncommitted, ensure_ascii=False))
        (self.root / "state" / "repos.json").write_text(json.dumps(
            {"b": {"slug": "b", "repo": REPO, "path": str(non_git_main), "port": 1, "default_branch": "main"}}))
        cards["t_dev"]["workspace_path"] = str(non_git_feat)
        by_ac2, err2 = self.df.repo_scenarios_for_rev("b", REPO, EPIC, missing_sha, cards=cards, pr_number=5, total_prs=1)
        self.assertEqual(by_ac2, {})
        self.assertIsNotNone(err2)
        self.assertIn(missing_sha[:12], err2)

    def test_final_acceptance_allows_sequential_merged_prs_adding_scenarios_to_same_ac(self) -> None:
        """In final acceptance, sequential merged PRs that add scenarios to the same AC (PR #5 adds S1,
        PR #6 keeps S1 unchanged and adds S2) must pass using the verified final revision inventory, while
        genuinely conflicting step text in an earlier PR's evidence still fails."""
        import subprocess
        repo_dir = self.root / "repo"
        repo_dir.mkdir(parents=True, exist_ok=True)
        git = lambda *args: subprocess.run(["git", "-C", str(repo_dir), *args], check=True, capture_output=True, text=True)
        git("init", "-b", "main")
        git("config", "user.email", "test@example.com")
        git("config", "user.name", "Test")
        (repo_dir / ".devflow").mkdir(parents=True, exist_ok=True)

        def entry_for(sid: str) -> dict:
            s = self.spec[sid]
            return {"description": s["description"], "given": s["given"], "when": s["when"], "then": s["then"]}

        # Commit 1 (PR #5): adds AC-1.S1 only
        (repo_dir / ".devflow" / "scenarios.json").write_text(json.dumps({A1S1: entry_for(A1S1)}, ensure_ascii=False))
        git("add", ".devflow/scenarios.json")
        git("commit", "-m", "pr5: add AC-1.S1")
        sha1 = git("rev-parse", "HEAD").stdout.strip()

        # Commit 2 (PR #6): retains AC-1.S1 unchanged and adds AC-1.S2
        (repo_dir / ".devflow" / "scenarios.json").write_text(json.dumps({A1S1: entry_for(A1S1), A1S2: entry_for(A1S2)}, ensure_ascii=False))
        git("add", ".devflow/scenarios.json")
        git("commit", "-m", "pr6: add AC-1.S2")
        sha2 = git("rev-parse", "HEAD").stdout.strip()

        self.body = "## 目標\n待辦清單\n\n## 驗收\n- AC-1 [ui] 使用者可新增待辦\n"
        prs = {
            5: {"number": 5, "title": "pr5", "state": "MERGED", "headRefOid": sha1, "mergeCommit": {"oid": sha1},
                "body": f"Covers: {A1S1}\n"},
            6: {"number": 6, "title": "pr6", "state": "MERGED", "headRefOid": sha2, "mergeCommit": {"oid": sha2},
                "body": f"Covers: {A1S2}\nAlready-met: {A1S2} 首頁在這個變更前就已顯示標題與新增按鈕\n"},
        }
        self.df.pr_meta = lambda repo, n: dict(prs[n])
        pr5_run = wf_run(101, "ci.yml", "pull_request", sha1, "feat-1")
        pr6_run = wf_run(102, "ci.yml", "pull_request", sha2, "feat-2", pr=6)
        dep_run = wf_run(200, "deploy.yml", "workflow_dispatch", sha2, "main")
        int_run = wf_run(300, "ci.yml", "workflow_dispatch", sha2, "main")
        self.gh.tip = sha2
        self.gh.compare[(sha1, sha2)] = "ahead"
        self.gh.compare[(sha2, sha2)] = "identical"
        self.gh.runs = {"ci.yml": [pr5_run, pr6_run, int_run], "deploy.yml": [dep_run]}
        self.gh.artifacts = {
            101: {
                f"devflow-evidence-pr-{sha1}-1": self.evidence("pr", sha1, pr5_run, [self.scenario(A1S1)]),
                f"devflow-evidence-base-{sha1}-1": {
                    "acceptance.json": self.report("base", sha1, pr5_run, [self.scenario(A1S1, "red")]),
                    "acceptance-base.json": {
                        "identity": self.report("base", sha1, pr5_run, [])["identity"],
                        "base_sha": "0" * 40,
                        "results": [{"id": A1S1, "verdict": "RED", "failed_phase": "then", "error": "", "exempt": None}],
                    },
                },
            },
            102: {
                f"devflow-evidence-pr-{sha2}-1": self.evidence("pr", sha2, pr6_run, [self.scenario(A1S2)]),
                f"devflow-evidence-base-{sha2}-1": {
                    "acceptance.json": self.report("base", sha2, pr6_run, [self.scenario(A1S2, "passed")]),
                    "acceptance-base.json": {
                        "identity": self.report("base", sha2, pr6_run, [])["identity"],
                        "base_sha": sha1,
                        "results": [{"id": A1S2, "verdict": "GREEN", "failed_phase": None, "error": "", "exempt": None}],
                    },
                },
            },
            200: {f"devflow-evidence-deploy-{sha2}-1": self.evidence("deploy", sha2, dep_run, [])},
            300: {f"devflow-evidence-integration-{sha2}-1": self.evidence("integration", sha2, int_run, [self.scenario(A1S1), self.scenario(A1S2)])},
        }
        with tempfile.TemporaryDirectory() as tmp:
            rep = self.df.check_acceptance("b", EPIC, [5, 6], review=False, evidence=[], tmp=Path(tmp))
        self.assertEqual(rep["problems"], [])
        self.assertEqual([r["verdict"] for r in rep["criteria"]], ["PASS"])

        # Negative check: if PR #6 also altered AC-1.S1's step text in final main, PR #5's older evidence mismatches and FAILS.
        altered = {**entry_for(A1S1), "then": "改寫後的不同結果"}
        (repo_dir / ".devflow" / "scenarios.json").write_text(json.dumps({A1S1: altered, A1S2: entry_for(A1S2)}, ensure_ascii=False))
        git("add", ".devflow/scenarios.json")
        git("commit", "-m", "pr7: alter AC-1.S1 text")
        sha3 = git("rev-parse", "HEAD").stdout.strip()
        self.gh.tip = sha3
        self.gh.compare[(sha1, sha3)] = "ahead"
        self.gh.compare[(sha2, sha3)] = "ahead"
        dep3 = wf_run(201, "deploy.yml", "workflow_dispatch", sha3, "main")
        int3 = wf_run(301, "ci.yml", "workflow_dispatch", sha3, "main")
        self.gh.runs = {"ci.yml": [pr5_run, pr6_run, int3], "deploy.yml": [dep3]}
        self.gh.artifacts[201] = {f"devflow-evidence-deploy-{sha3}-1": self.evidence("deploy", sha3, dep3, [])}
        self.gh.artifacts[301] = {f"devflow-evidence-integration-{sha3}-1": self.evidence("integration", sha3, int3, [self.scenario(A1S1), self.scenario(A1S2)])}
        with tempfile.TemporaryDirectory() as tmp:
            rep_bad = self.df.check_acceptance("b", EPIC, [5, 6], review=False, evidence=[], tmp=Path(tmp))
        self.assertEqual([r["verdict"] for r in rep_bad["criteria"]], ["FAIL"])
        self.assertTrue(any("改寫後的不同結果" in r for r in rep_bad["criteria"][0]["reasons"]), rep_bad["criteria"])

    def _configure_lib_epic(self) -> None:
        self.body = (
            "## 目標\n診斷交付\n\n## 驗收\n"
            "- AC-1 [lib] 診斷回執只補白名單欄位\n"
            "  - S1 離線驗證收據\n"
            "    - Given 相同音訊\n"
            "    - When 重放拒絕與換軌\n"
            "    - Then 原行為不變\n"
            "- AC-2 [manual] 標準流程上線\n"
        )
        self.pr["body"] = f"Diagnostics only.\n\nCovers: {A1S1}\n"
        self.spec = {s["id"]: s for a in self.df.acceptance_spec(EPIC, self.body) for s in a["scenarios"]}
        self.base = {A1S1: "red"}
        self.ids = {"pr": [A1S1], "integration": [A1S1]}

    def test_deployment_receipt_does_not_need_scenario_results(self) -> None:
        self._configure_lib_epic()
        code, rep = self.check()
        rows = self.rows(rep)
        self.assertEqual(code, 0, rep)
        self.assertEqual(rep["deploy_sha"], D)
        self.assertEqual((rows["AC-1"]["verdict"], rows["AC-2"]["verdict"]), ("PASS", "PASS"))
        self.assertNotIn("deploy", rows["AC-1"]["scenarios"][0])
        self.assertEqual(rep["deployment"]["source_sha"], D)

    def test_lib_epic_still_requires_successful_deploy_run(self) -> None:
        self._configure_lib_epic()
        self.deploy_run["conclusion"] = "failure"
        code, rep = self.check()
        rows = self.rows(rep)
        self.assertEqual((code, rows["AC-1"]["verdict"]), (1, "FAIL"))
        self.assertTrue(any("failure" in r for r in rows["AC-1"]["reasons"]), rows["AC-1"]["reasons"])

        self.gh.runs["deploy.yml"] = []
        code_missing, rep_missing = self.check()
        rows_missing = self.rows(rep_missing)
        self.assertEqual((code_missing, rows_missing["AC-1"]["verdict"]), (1, "FAIL"))
        self.assertTrue(any("deploy.yml run" in r for r in rows_missing["AC-1"]["reasons"]), rows_missing["AC-1"]["reasons"])

    def test_smoke_receipt_is_not_deployment_evidence(self) -> None:
        self._configure_lib_epic()
        self.deploy_artifact = {
            f"devflow-evidence-deploy-{D}-1": {"deploy-smoke.json": {"kind": "deploy-smoke", "head_sha": D, "ok": True}},
        }
        code, rep = self.check()
        row = self.rows(rep)["AC-1"]
        self.assertEqual((code, rep["deploy_sha"], row["verdict"]), (1, None, "FAIL"), rep)
        self.assertTrue(any("expected exactly one deployment.json, found 0" in reason for reason in row["reasons"]), row)
        self.assertEqual([ac for ac, _, _ in self.decided], ["AC-2"])


class SourceExcerpts(Case):
    def write(self, name: str, text: str) -> Path:
        p = self.root / "ev" / "sources" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return self.root / "ev"

    def test_data_driven_spec_sends_assertions_far_below_the_id_table(self) -> None:
        # ids in a spec table; the shared Then assertion sits 80 lines below (seen in a real run: the
        # judge got only the table and refused to rate assertions_sufficient)
        table = "\n".join(f"  {{ id: '{x}' }}," for x in (A1S1, A1S2))
        root = self.write("ui/ac.spec.ts", f"for (const spec of [\n{table}\n]) {{\n" + "  // step\n" * 80
                          + "  expect(text).toBe('requests: 1');\n}\n")
        text = "".join(p["text"] for p in self.df.source_excerpts(root, [A1S1]))
        self.assertIn("expect(text).toBe('requests: 1')", text)

    def test_file_over_budget_falls_back_to_lines_around_the_id(self) -> None:
        root = self.write("verify.sh", "filler\n" * 200 + f"scenario {A2S1} x\n" + "tail\n" * 200)
        text = self.df.source_excerpts(root, [A2S1], budget=1000)[0]["text"]
        self.assertIn(A2S1, text)
        self.assertLess(len(text), 1000)

    def test_files_without_the_ids_are_left_out(self) -> None:
        root = self.write("verify.sh", f"scenario {A2S1} x\n")
        self.assertEqual(self.df.source_excerpts(root, [A1S1]), [])

    def test_deduplicates_identical_files_and_includes_referenced_companion_assertions(self) -> None:
        shared = f"SCENARIO = '{A1S1}'\nrun(['bash', 'verify.sh'])\n"
        self.write("group_a/runner.py", shared)
        self.write("group_b/runner.py", shared)
        self.write("group_b/verify.sh", "python - < test_receipts.py\n")
        self.write("group_b/test_receipts.py", "assert receipt['checkpoint'] == 'after_replace_track'\n")
        root = self.write("unrelated/other.py", "assert False\n")
        parts = self.df.source_excerpts(root, [A1S1])
        texts = [p["text"] for p in parts]
        joined = "\n".join(texts)
        self.assertEqual(sum("SCENARIO =" in t for t in texts), 1)
        self.assertIn("--- source group_b/verify.sh ---", joined)
        self.assertIn("assert receipt['checkpoint'] == 'after_replace_track'", joined)
        self.assertNotIn("unrelated/other.py", joined)

    def test_prioritizes_multi_referenced_companion_under_tight_budget(self) -> None:
        runner = f"SCENARIO = '{A1S1}'\n# verify.sh test_receipts.py big_other.py\n"
        verify = "run test_receipts.py\n"
        receipts = "assert receipt['first_failed_condition'] == 'state_current'\n"
        big_other = ("x" * 200) + "\n"
        self.write("runner.py", runner)
        self.write("verify.sh", verify)
        root = self.write("test_receipts.py", receipts)
        self.write("big_other.py", big_other)
        tight = len(runner) + len(verify) + len(receipts)
        parts = self.df.source_excerpts(root, [A1S1], budget=tight)
        joined = "\n".join(p["text"] for p in parts)
        self.assertIn(receipts.strip(), joined)
        self.assertNotIn("--- source big_other.py ---", joined)
        self.assertNotIn("x" * 20, joined)

    def test_filename_boundary_prevents_substring_false_match(self) -> None:
        self.write("runner.py", f"SCENARIO = '{A1S1}'\nrun(['python', 'extra.py'])\n")
        root = self.write("a.py", "should_not_match\n")
        parts = self.df.source_excerpts(root, [A1S1])
        joined = "\n".join(p["text"] for p in parts)
        self.assertIn("--- source runner.py ---", joined)
        self.assertNotIn("--- source a.py ---", joined)
        self.assertNotIn("should_not_match", joined)

    def test_shared_multi_epic_runner_ignores_unrelated_epic_companions(self) -> None:
        shared_runner = (
            f"SCENARIO_A = '{A1S1}'\n"
            f"SCENARIO_B = '{A2S1}'\n"
            + ("# spacing between constants and helpers\n" * 45)
            + "def run_a():\n"
            + "    run(['bash', 'verify.sh', '--mode-a'])\n"
            + "    copy('operate_export.py')\n"
            + "    return SCENARIO_A\n"
            + ("# filler separating handlers\n" * 45)
            + "def run_b():\n"
            + "    run(['bash', 'verify.sh', '--mode-b'])\n"
            + "    copy('test_b.py')\n"
            + "    return SCENARIO_B\n"
        )
        verify_sh = (
            "if [[ \"$1\" == \"--mode-b\" ]]; then\n"
            "  python test_b.py\n"
            "  exit 0\n"
            "fi\n"
            + ("# unrelated lines\n" * 35)
            + "python operate_export.py\n"
        )
        self.write("runner.py", shared_runner)
        self.write("verify.sh", verify_sh)
        self.write("operate_export.py", "def test_export():\n" + ("# padding\n" * 50) + "    assert 'export_only'\n")
        root = self.write(
            "test_b.py",
            ("def test_legacy(): pass\n" * 120) + "assert receipt['tail_marker'] == 'exact_b'\n",
        )
        manifest: list[dict] = []
        parts = self.df.source_excerpts(root, [A2S1], manifest=manifest)
        joined = "\n".join(p["text"] for p in parts)
        self.assertIn("assert receipt['tail_marker'] == 'exact_b'", joined)
        self.assertNotIn("export_only", joined)
        paths = [entry["path"] for entry in manifest]
        self.assertNotIn("operate_export.py", paths)
        tb = next(entry for entry in manifest if entry["path"] == "test_b.py")
        self.assertFalse(tb["truncated"])

    def test_declared_sources_override_fallback_and_block_traversal(self) -> None:
        (self.root / "secret.py").write_text("SECRET_TOKEN = 'nope'\n")
        self.write("unrelated.py", f"SCENARIO = '{A1S1}'\n# ignored once declared_sources exists\n")
        root = self.write("target_spec.py", "assert target_receipt['ok'] is True\n")
        manifest: list[dict] = []
        parts = self.df.source_excerpts(
            root,
            [A1S1],
            declared_sources=["../secret.py", "target_spec.py", "sources/missing.py"],
            manifest=manifest,
        )
        joined = "\n".join(p["text"] for p in parts)
        self.assertIn("assert target_receipt['ok'] is True", joined)
        self.assertNotIn("SECRET_TOKEN", joined)
        self.assertNotIn("unrelated.py", joined)
        self.assertEqual([e["reason"] for e in manifest], ["declared_source"])

    def test_tight_budget_companion_clipping_preserves_symbol_match_and_reports_truncated(self) -> None:
        runner = (
            f"SCENARIO = '{A1S1}'\n"
            "def check_special():\n"
            "    run('verify.sh --special-check')\n"
            "    # test_special.py target_tail_assertion\n"
        )
        self.write("runner.py", runner)
        self.write("verify.sh", "if [[ \"$1\" == \"--special-check\" ]]; then python test_special.py; fi\n")
        long_head = ("def legacy_case():\n    assert True\n" * 60)
        tail_assert = "\ndef target_tail_assertion():\n    assert receipt['first_failed_condition'] == 'control_open'\n"
        root = self.write("test_special.py", long_head + tail_assert)
        manifest: list[dict] = []
        tight = len(runner) + 120 + 750
        parts = self.df.source_excerpts(root, [A1S1], budget=tight, manifest=manifest)
        joined = "\n".join(p["text"] for p in parts)
        self.assertIn("target_tail_assertion", joined)
        ts = next(e for e in manifest if e["path"] == "test_special.py")
        self.assertTrue(ts["truncated"])

    def test_policy_acceptance_budgets_override_via_env(self) -> None:
        import os
        old = {k: os.environ.get(k) for k in ("DEVFLOW_ACCEPTANCE_SOURCE_BUDGET", "DEVFLOW_ACCEPTANCE_EVIDENCE_BUDGET")}
        try:
            os.environ["DEVFLOW_ACCEPTANCE_SOURCE_BUDGET"] = "12345"
            os.environ["DEVFLOW_ACCEPTANCE_EVIDENCE_BUDGET"] = "6789"
            cfg = self.df.policy_lib.load_policy(self.root / "kit", {})
            self.assertEqual(cfg["acceptance_source_budget"], 12345)
            self.assertEqual(cfg["acceptance_evidence_budget"], 6789)
        finally:
            for k, v in old.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v

    def test_scenario_structured_evidence_included_and_bounded(self) -> None:
        root = self.root / "ev_struct"
        root.mkdir(parents=True, exist_ok=True)
        (root / "receipts.json").write_text(json.dumps({"tx_first_failure": {"site": "guard"}}))
        (self.root / "escape.json").write_text('{"escape": true}')
        rep = {"scenarios": [{"id": A1S1, "evidence": ["receipts.json", "../escape.json"]}]}
        parts, manifest = self.df.scenario_evidence_parts([(root, rep)], [A1S1], budget=5000)
        joined = "\n".join(p["text"] for p in parts)
        self.assertIn('"site": "guard"', joined)
        self.assertNotIn('"escape"', joined)
        self.assertEqual(len(manifest), 1)
        self.assertEqual((manifest[0]["path"], manifest[0]["reason"], manifest[0]["truncated"]),
                         ("receipts.json", "scenario_evidence", False))


class CheckAc(Case):
    """D0: draft AC lines before the EPIC exists (no scenarios yet)."""

    DRAFT = "- AC-1 [ui] 在待辦頁輸入「買牛奶」按新增，清單出現「買牛奶」\n- AC-2 [api] GET /api/todos 回 200 與 JSON 陣列\n"

    def setUp(self) -> None:
        super().setUp()
        self.asked: list[str] = []
        self.answers: dict[str, float] = {}

        def decide(content, questions):
            self.asked = [q["name"] for q in questions]
            return {q["name"]: {"probability": self.answers.get(q["name"], 0.1)} for q in questions}
        self.df.decide = decide

    def test_clear_draft_passes_without_scenarios(self) -> None:
        rep = self.df.check_ac(self.DRAFT, "我要能新增待辦")
        self.assertEqual((rep["findings"], rep["note"]), ([], ""))
        self.assertEqual(self.asked, ["vague_1", "vague_2", "uncovered"])

    def test_shape_problems_skip_the_model(self) -> None:
        rep = self.df.check_ac("- AC-1 很好用\n", "")
        self.assertTrue(any("沒有類型標記" in f for f in rep["findings"]), rep)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.df.check_ac("要做一個待辦清單", "")["findings"], ["沒有任何 `AC-n` 驗收條件"])

    def test_vague_and_uncovered_become_questions_for_the_user(self) -> None:
        self.answers = {"vague_2": 0.9, "uncovered": 0.7}
        found = self.df.check_ac(self.DRAFT, "新增待辦，而且要能匯出 CSV")["findings"]
        self.assertTrue(any(f.startswith("AC-2 太模糊") for f in found), found)
        self.assertTrue(any("沒有任何 AC 覆蓋" in f for f in found), found)

    def test_unavailable_decisions_is_a_note_not_a_finding(self) -> None:
        def down(content, questions):
            raise self.df.DecisionsError("timed out")
        self.df.decide = down
        rep = self.df.check_ac(self.DRAFT, "")
        self.assertEqual(rep["findings"], [])
        self.assertIn("timed out", rep["note"])


class PlanUnjudged(Case):
    def test_unavailable_decisions_does_not_substitute_an_advisor(self) -> None:
        def down(content, questions):
            raise self.df.DecisionsError("HTTP 500")
        self.df.decide = down
        cards = {EPIC: {"title": "[EPIC] e", "body": BODY, "status": "todo", "assignee": "orchestrator",
                        "workspace_kind": "dir", "parents": [], "children": []}}
        opened = []
        self.df.plan_rules = lambda board, epic, cards: []
        self.df.open_advisor_card = lambda board, epic, cards, findings, risky: opened.append((findings, risky)) or "t_adv"
        rep = self.df.check_plan("b", EPIC, advise=True, cards=cards)
        self.assertEqual(opened, [])
        self.assertIn("HTTP 500", rep["note"])
        self.assertIn(rep["note"], rep["gating_risks"])

    def test_beyond_said_is_asked_only_when_the_epic_keeps_the_users_words(self) -> None:
        asked = []
        self.df.decide = lambda content, qs: asked.append([q["name"] for q in qs]) or {
            q["name"]: {"probability": 0.9 if q["name"] == "beyond_said" else 0.0} for q in qs}
        self.df.plan_rules = lambda board, epic, cards: []
        card = {"title": "[EPIC] e", "status": "todo", "assignee": "orchestrator", "workspace_kind": "dir",
                "parents": [], "children": []}
        plain = self.df.check_plan("b", EPIC, advise=False, cards={EPIC: {**card, "body": BODY}})
        said = self.df.check_plan("b", EPIC, advise=False, cards={EPIC: {**card, "body": f"{BODY}\n## 使用者原話\n部署並登入"}})
        self.assertEqual(["beyond_said" in a for a in asked], [False, True])
        self.assertEqual([any("beyond_said" in f for f in r["findings"]) for r in (plain, said)], [False, True])

    def test_deterministic_schema_findings_do_not_open_an_advisor_only_manual_and_risks_do(self) -> None:
        """#2: deterministic schema errors (body length, missing goal_mode, assignee) stay in findings/EPIC
        comments and never open an Opus [ADV]; [manual] ACs and Decisions risks still open one."""
        self.df.decide = lambda content, qs: {q["name"]: {"probability": 0.0} for q in qs}
        long = self.df.body_problem("SHIP", "[SHIP] s", "x" * 1600)
        schema_other = "t_dev: [DEV] 沒有 goal_mode"
        manual = f"{EPIC}: AC-3 標為 [manual]，無法自動驗證：請 advisor 確認確實無法寫成情境，並指定證據"
        self.df.plan_rules = lambda board, epic, cards: [f"t_ship: {long}", schema_other]
        self.df.readiness_rules = lambda board, cards: []
        opened = []
        self.df.open_advisor_card = lambda board, epic, cards, findings, risky: opened.append(findings) or "t_adv"
        cards = {EPIC: {"title": "[EPIC] e", "body": BODY, "status": "todo", "assignee": "orchestrator", "parents": []}}
        rep = self.df.check_plan("b", EPIC, advise=True, cards=cards)
        self.assertEqual((rep["findings"], opened), ([f"t_ship: {long}", schema_other], []))
        # A [manual] AC finding (advisory) DOES open an [ADV], without dragging the schema errors in.
        self.df.plan_rules = lambda board, epic, cards: [f"t_ship: {long}", schema_other, manual]
        self.df.check_plan("b", EPIC, advise=True, cards=cards)
        self.assertEqual(opened, [[manual]])


class PlanShipGate(Case):
    """An advisor's ok covers the [SHIP] cards it gated, not ones the plan gains later."""

    def setUp(self) -> None:
        super().setUp()
        self.df.plan_rules = lambda board, epic, cards: []
        self.df.readiness_rules = lambda board, cards: []
        self.df.decide = lambda content, qs: {q["name"]: {"name": q["name"], "probability": 0.9 if q["name"] == "irreversible"
                                                          else 0.0} for q in qs}
        self.created: list[str] = []   # idempotency keys
        self.links: list[tuple[str, str]] = []

        def run(cmd, gh=None, check=True, cwd=None, input=None):
            if "create" in cmd:
                self.created.append(cmd[cmd.index("--idempotency-key") + 1])
                return SimpleNamespace(returncode=0, stdout=f"Created t_{len(self.created):08x}\n", stderr="")
            if "link" in cmd:
                self.links.append((cmd[-2], cmd[-1]))
                return SimpleNamespace(returncode=0, stdout="", stderr="")
            raise AssertionError(cmd)
        self.df.run = run

    def plan(self, **ships: str) -> dict[str, dict]:
        cards = {EPIC: {"title": "[EPIC] e", "body": BODY, "status": "todo", "assignee": "orchestrator", "parents": []}}
        for t, status in ships.items():
            cards[t] = {"title": f"[SHIP] {t}", "body": f"EPIC: {EPIC}", "status": status, "assignee": "devops", "parents": []}
        return cards

    def test_a_new_ship_gets_its_own_advisor_and_link(self) -> None:
        rep = self.df.check_plan("b", EPIC, advise=True, cards=self.plan(t_a="todo"))
        self.assertEqual((rep["advisor_card"], self.links), ("t_00000001", [("t_00000001", "t_a")]))
        advised = set(rep["advised"])
        # Advisor said ok; the plan now adds t_b with the same finding text: ask again and gate it.
        rep = self.df.check_plan("b", EPIC, advise=True, cards=self.plan(t_a="todo", t_b="todo"), advised=frozenset(advised))
        self.assertEqual(rep.get("advisor_card"), "t_00000002")
        self.assertNotEqual(self.created[0], self.created[1])
        self.assertIn(("t_00000002", "t_b"), self.links)
        advised |= set(rep["advised"])
        # t_a shipped: nothing new to gate, no third [ADV].
        rep = self.df.check_plan("b", EPIC, advise=True, cards=self.plan(t_a="done", t_b="todo"), advised=frozenset(advised))
        self.assertNotIn("advisor_card", rep)
        self.assertEqual(len(self.created), 2)

    def test_already_linked_ship_is_not_linked_again(self) -> None:
        cards = self.plan(t_a="todo")
        cards["t_a"]["parents"] = ["t_00000001"]
        self.df.check_plan("b", EPIC, advise=True, cards=cards)
        self.assertEqual(self.links, [])

    def test_scope_risks_rearm_for_new_work_cards_and_gate_pending_ships(self) -> None:
        """Items 2 & 3: beyond_said/scope_creep must re-arm when new cards join (not permanently muted after
        first firing) and must gate pending [SHIP] cards; BEYOND_SAID inspects cards too."""
        self.assertIn("cards", self.df.BEYOND_SAID[1])
        self.df.decide = lambda content, qs: {
            q["name"]: {"name": q["name"], "probability": 0.9 if q["name"] == "beyond_said" else 0.0} for q in qs}
        epic_said = {"title": "[EPIC] e", "body": f"{BODY}\n## 使用者原話\n只部署並登入", "status": "todo",
                     "assignee": "orchestrator", "parents": ["t_s1"]}
        cards1 = {
            EPIC: epic_said,
            "t_d1": {"title": "[DEV] d1", "body": f"EPIC: {EPIC}", "status": "ready", "assignee": "developer", "parents": []},
            "t_s1": {"title": "[SHIP] s1", "body": f"EPIC: {EPIC}", "status": "todo", "assignee": "devops", "parents": ["t_d1"]},
        }
        rep1 = self.df.check_plan("b", EPIC, advise=True, cards=cards1)
        self.assertEqual(rep1.get("advisor_card"), "t_00000001")
        self.assertIn(("t_00000001", "t_s1"), self.links)   # beyond_said gates pending [SHIP]
        advised = set(rep1["advised"])
        # Same cards: no duplicate [ADV].
        rep2 = self.df.check_plan("b", EPIC, advise=True, cards=cards1, advised=frozenset(advised))
        self.assertNotIn("advisor_card", rep2)
        # Adding a brand-new work card t_d2 re-arms beyond_said with a distinct idempotency key.
        cards2 = {**cards1, "t_d2": {"title": "[OPS] d2", "body": f"EPIC: {EPIC}", "status": "ready", "assignee": "devops", "parents": []}}
        rep3 = self.df.check_plan("b", EPIC, advise=True, cards=cards2, advised=frozenset(advised))
        self.assertEqual(rep3.get("advisor_card"), "t_00000002")
        self.assertNotEqual(self.created[0], self.created[1])
        self.assertIn(("t_00000002", "t_s1"), self.links)

    def test_blocked_or_running_ship_cannot_bypass_scope_advisor_on_resume(self) -> None:
        """A blocked SHIP must be linked to the scope advisor immediately (before resuming to ready/todo),
        and a SHIP that was running when scope_creep fired must invalidate plan_fingerprint and get gated
        once it transitions into a gateable state."""
        self.df.decide = lambda content, qs: {
            q["name"]: {"name": q["name"], "probability": 0.99 if q["name"] == "scope_creep" else 0.0} for q in qs}
        # Case 1: SHIP is blocked (capability) when scope_creep first fires -> linked immediately.
        cards_blocked = {
            EPIC: {"title": "[EPIC] e", "body": BODY, "status": "todo", "assignee": "orchestrator",
                   "workspace_kind": "dir", "parents": ["t_s1"]},
            "t_s1": {"title": "[SHIP] s1", "body": f"EPIC: {EPIC}", "status": "blocked", "block_kind": "capability",
                     "assignee": "devops", "workspace_kind": "dir", "parents": []},
        }
        rep_b = self.df.check_plan("b", EPIC, advise=True, cards=cards_blocked)
        self.assertEqual(rep_b.get("advisor_card"), "t_00000001")
        self.assertIn(("t_00000001", "t_s1"), self.links)

        # Case 2: SHIP is running when scope_creep fires (cannot be linked yet) -> not marked advised for t_s2;
        # once t_s2 moves to ready/todo, plan_fingerprint changes and check_plan gates t_s2 before dispatch.
        cards_running = {
            EPIC: {"title": "[EPIC] e", "body": BODY, "status": "todo", "assignee": "orchestrator",
                   "workspace_kind": "dir", "parents": ["t_s2"]},
            "t_d2": {"title": "[DEV] d2", "body": f"EPIC: {EPIC}", "status": "ready", "assignee": "developer",
                     "workspace_kind": "worktree", "parents": []},
            "t_s2": {"title": "[SHIP] s2", "body": f"EPIC: {EPIC}", "status": "running", "assignee": "devops",
                     "workspace_kind": "dir", "parents": []},
        }
        fp_running = self.df.plan_fingerprint(EPIC, cards_running, REPO)
        rep_r = self.df.check_plan("b", EPIC, advise=True, cards=cards_running)
        self.assertEqual(rep_r.get("advisor_card"), "t_00000002")
        self.assertNotIn(("t_00000002", "t_s2"), self.links)
        advised = set(rep_r["advised"])
        self.assertFalse(any(k.endswith("@ t_s2") for k in advised), advised)

        cards_ready = {**cards_running, "t_s2": {**cards_running["t_s2"], "status": "ready"}}
        fp_ready = self.df.plan_fingerprint(EPIC, cards_ready, REPO)
        self.assertNotEqual(fp_running, fp_ready)
        rep_ready = self.df.check_plan("b", EPIC, advise=True, cards=cards_ready, advised=frozenset(advised))
        self.assertEqual(rep_ready.get("advisor_card"), "t_00000003")
        self.assertIn(("t_00000003", "t_s2"), self.links)

    def test_actionable_rules_exclude_body_length_and_manual_advisory(self) -> None:
        """Item 1: check_plan separates actionable structural rules from body-length and [manual] reminders."""
        self.df.decide = lambda content, qs: {q["name"]: {"name": q["name"], "probability": 0.0} for q in qs}
        long_msg = f"t_s1: {self.df.body_problem('SHIP', '[SHIP] s1', 'x' * 1600)}"
        manual_msg = f"{EPIC}: AC-3 標為 [manual]，無法自動驗證：請 advisor 確認確實無法寫成情境，並指定證據"
        bad_rule = "t_d1: [DEV] assignee 應為 developer，現在是 devops"
        self.df.plan_rules = lambda board, epic, cards: [long_msg, manual_msg, bad_rule]
        cards = {
            EPIC: {"title": "[EPIC] e", "body": BODY, "status": "todo", "assignee": "orchestrator", "parents": ["t_s1"]},
            "t_s1": {"title": "[SHIP] s1", "body": "x" * 1600, "status": "todo", "assignee": "devops", "parents": []},
        }
        rep = self.df.check_plan("b", EPIC, advise=False, cards=cards)
        self.assertEqual(rep["actionable_rules"], [bad_rule])

    def test_epic_acceptance_spec_hydrates_scenarios_from_repo_scenarios_json_so_epic_card_stays_human_readable(self) -> None:
        """Human-readable EPIC cards list only plain-language AC lines while automated Given/When/Then
        scenarios live in `<repo>/.devflow/scenarios.json`."""
        repo_dir = self.root / "repo" / ".devflow"
        repo_dir.mkdir(parents=True, exist_ok=True)
        (repo_dir / "scenarios.json").write_text(json.dumps({
            f"{EPIC}/AC-1.S1": {
                "description": "登入成功",
                "given": "服務已啟動",
                "when": "輸入正確密碼按登入",
                "then": "進入管理頁面",
            }
        }, ensure_ascii=False))
        human_epic = "## 目標\n部署服務並驗證管理登入。\n\n## 驗收\n- AC-1 [ui] 可開啟管理後台並以密碼登入成功\n- AC-2 [manual] 不影響主機上其他服務\n"
        spec = self.df.epic_acceptance_spec("b", EPIC, human_epic)
        self.assertEqual([self.df.spec_problems(a) for a in spec], [[], []])
        self.assertEqual(len(spec[0]["scenarios"]), 1)
        self.assertEqual(spec[0]["scenarios"][0]["id"], f"{EPIC}/AC-1.S1")
        self.assertEqual(spec[0]["scenarios"][0]["then"], "進入管理頁面")

    def test_body_problem_enforces_600_char_human_readable_limit_excluding_fixed_done_section(self) -> None:
        """Cards are for humans to read and judge (<= 600 chars, excluding fixed `## 本卡完成` boilerplate)."""
        self.assertEqual(self.df.CARD_CHARS, 600)
        short_dev = f"## 目標\n{'白話目標。' * 80}\n\n{self.df.DONE_HEADING}\n{self.df.DONE_TEXT}\n\n## 驗收\n覆蓋：AC-1\nEPIC: {EPIC}"
        self.assertIsNone(self.df.body_problem("DEV", "[DEV] d", short_dev))
        bloated_ship = "## 目標\n" + ("技術細節 " * 130)
        self.assertIsNotNone(self.df.body_problem("SHIP", "[SHIP] s", bloated_ship))


class PrExemption(Case):
    def test_base_exemptions_are_judged(self) -> None:
        asked = []
        self.df.decide = lambda content, qs: asked.extend(q["name"] for q in qs) or {q["name"]: {"probability": 0} for q in qs}
        files = [{"filename": "app.py", "status": "modified", "patch": "+x"}]
        for body in (f"Already-met: {A1S2} 首頁在這個變更前就已存在", f"Base-unverifiable: {A1S1} base 沒有 /api/todos 端點"):
            asked.clear()
            self.df.judge({"title": "feat: x", "body": body}, files)
            self.assertIn("weak_exemption", asked)


class ClauseAcceptanceRuntime(CheckAcceptance):
    """P3 deterministic per-clause runtime verification against `test-results.json` & receipts,
    plus advisory Decisions fallback behavior for legacy non-clause automated ACs."""

    def test_default_advisory_mode_warns_without_black_box_veto_on_legacy_automated_acs(self) -> None:
        self.assertEqual(self.df.POLICY["decisions_acceptance_mode"], "advisory")
        # Even with 0.09/0.25 from /v1/decisions on legacy non-clause AC-1/AC-2, deterministic checks pass!
        self.answers = {"assertions_sufficient": 0.09, "met": 0.25}
        code, rep = self.check()
        rows = self.rows(rep)
        # AC-3 is [manual] so met=0.25 still fails AC-3, while AC-1 & AC-2 PASS with advisory warnings!
        self.assertEqual((code, rows["AC-1"]["verdict"], rows["AC-2"]["verdict"], rows["AC-3"]["verdict"]),
                         (1, "PASS", "PASS", "FAIL"))
        self.assertEqual(rows["AC-1"]["verdict_source"], "deterministic_legacy_advisory")
        self.assertTrue(rows["AC-1"].get("advisory"))

        # Even when Decisions API raises DecisionsError, legacy automated ACs pass with advisory (not UNJUDGED).
        def down(content, questions):
            raise self.df.DecisionsError("HTTP 503")
        self.df.decide = down
        code2, rep2 = self.check()
        rows2 = self.rows(rep2)
        self.assertEqual((code2, rows2["AC-1"]["verdict"], rows2["AC-2"]["verdict"], rows2["AC-3"]["verdict"]),
                         (3, "PASS", "PASS", "UNJUDGED"))
        self.assertTrue(rows2["AC-1"].get("advisory"))

    def _setup_clause_runtime_repo(self, scenarios_payload: dict, *, include_base_results: bool = True,
                                   head_tests: dict | None = None, base_tests: dict | None = None,
                                   integ_tests: dict | None = None, pr_body_extra: str = "",
                                   head_receipt: dict | None = None, integ_receipt: dict | None = None) -> None:
        self.body = (
            "## 目標\n結構化條款驗收\n\n## 驗收\n"
            "- AC-1 [lib] 首錯與拒絕保護\n"
            "- AC-2 [manual] 操作者授權\n"
        )
        self.pr["body"] = f"Deterministic clauses.\n\nCovers: {A1S1}\n{pr_body_extra}"
        self.ids = {"pr": [A1S1], "integration": [A1S1]}
        self.base = {A1S1: "red"}
        self.spec = {
            A1S1: {
                "id": A1S1,
                "description": scenarios_payload[A1S1]["description"],
                "given": scenarios_payload[A1S1]["given"],
                "when": scenarios_payload[A1S1]["when"],
                "then": "；".join(c["text"] for c in scenarios_payload[A1S1]["then"]),
            }
        }
        self.gh.contents[(".devflow/scenarios.json", H)] = scenarios_payload
        self.gh.contents[(".devflow/scenarios.json", D)] = scenarios_payload
        self.gh.contents[(".devflow/config.env", H)] = "DEVFLOW_REQUIRE_THEN_CLAUSES=true\n"
        self.gh.contents[(".devflow/config.env", D)] = self.gh.config + "DEVFLOW_REQUIRE_THEN_CLAUSES=true\n"

        default_head = {
            "tests/test_diag.py::DiagTests::test_first_failure": {"status": "passed"},
            "tests/test_diag.py::DiagTests::test_reject_new": {"status": "passed"},
            "tests/test_diag.py::DiagTests::test_reject_preserve": {"status": "passed"},
        }
        default_base = {
            "tests/test_diag.py::DiagTests::test_first_failure": {"status": "failed"},
            "tests/test_diag.py::DiagTests::test_reject_new": {"status": "failed"},
            "tests/test_diag.py::DiagTests::test_reject_preserve": {"status": "passed"},
        }
        ht = head_tests if head_tests is not None else default_head
        bt = base_tests if base_tests is not None else default_base
        it = integ_tests if integ_tests is not None else dict(ht)

        orig_materialize = self.materialize

        def mat() -> None:
            orig_materialize()
            pr_id, int_id = self.pr_run["id"], self.integ_run["id"]
            pr_art = self.gh.artifacts[pr_id][f"devflow-evidence-pr-{H}-1"]
            pr_ident = pr_art["acceptance.json"]["identity"]
            pr_art["test-results.json"] = {"version": 1, "kind": "pr", "identity": pr_ident, "tests": ht}
            if head_receipt is not None:
                pr_art["receipts.json"] = head_receipt
            base_art = self.gh.artifacts[pr_id][f"devflow-evidence-base-{H}-1"]
            if include_base_results:
                base_art["test-results.json"] = {
                    "version": 1, "kind": "base", "identity": base_art["acceptance.json"]["identity"], "tests": bt
                }
            int_art = self.gh.artifacts[int_id][f"devflow-evidence-integration-{D}-1"]
            int_art["test-results.json"] = {
                "version": 1, "kind": "integration", "identity": int_art["acceptance.json"]["identity"], "tests": it
            }
            if integ_receipt is not None:
                int_art["receipts.json"] = integ_receipt

        self.materialize = mat

    def test_clause_verified_acs_bypass_decisions_and_fail_closed_on_missing_mock_skip_or_receipt(self) -> None:
        scenarios_payload = {
            A1S1: {
                "description": "首錯診斷與拒收保護",
                "given": "既有語音通道與合成失效",
                "when": "重放首錯並注入非法欄位",
                "then": [
                    {"id": "T1", "text": "新增首錯診斷", "kind": "changes",
                     "tests": ["tests/test_diag.py::DiagTests::test_first_failure"]},
                    {"id": "T2", "text": "拒收未知事件欄位", "kind": "rejects", "mode": "new",
                     "tests": ["tests/test_diag.py::DiagTests::test_reject_new"]},
                    {"id": "T3", "text": "保留既有越權拒絕", "kind": "rejects", "mode": "preserves",
                     "tests": ["tests/test_diag.py::DiagTests::test_reject_preserve"]},
                    {"id": "T4", "text": "維持原有行為收據", "kind": "preserves",
                     "receipt": {"file": "receipts.json", "key": "behavior"}},
                ],
            }
        }
        # Even when Decisions returns 0.0 / throws, clause-verified AC-1 PASSES with ZERO calls for AC-1!
        self.answers = {"assertions_sufficient": 0.0, "met": 0.95}
        self._setup_clause_runtime_repo(
            scenarios_payload,
            head_receipt={"behavior": ["ok"]},
            integ_receipt={"behavior": ["ok"]},
        )
        code, rep = self.check()
        self.assertEqual(code, 0, rep)
        rows = self.rows(rep)
        self.assertEqual(rows["AC-1"]["verdict"], "PASS")
        self.assertEqual(rows["AC-1"]["verdict_source"], "deterministic_clauses")
        self.assertEqual([ac for ac, _, _ in self.decided], ["AC-2"])  # AC-1 NEVER called Decisions!

        # 1) Skipped test in head fails closed!
        self._setup_clause_runtime_repo(
            scenarios_payload,
            head_tests={
                "tests/test_diag.py::DiagTests::test_first_failure": {"status": "skipped"},
                "tests/test_diag.py::DiagTests::test_reject_new": {"status": "passed"},
                "tests/test_diag.py::DiagTests::test_reject_preserve": {"status": "passed"},
            },
            head_receipt={"behavior": ["ok"]},
            integ_receipt={"behavior": ["ok"]},
        )
        code_skip, rep_skip = self.check()
        self.assertEqual(code_skip, 1)
        self.assertTrue(any("不可跳過" in r for r in self.rows(rep_skip)["AC-1"]["reasons"]), rep_skip)

        # 2) Pure-mock test passing on base WITHOUT Already-met fails closed!
        self._setup_clause_runtime_repo(
            scenarios_payload,
            base_tests={
                "tests/test_diag.py::DiagTests::test_first_failure": {"status": "passed"},
                "tests/test_diag.py::DiagTests::test_reject_new": {"status": "failed"},
                "tests/test_diag.py::DiagTests::test_reject_preserve": {"status": "passed"},
            },
            head_receipt={"behavior": ["ok"]},
            integ_receipt={"behavior": ["ok"]},
        )
        code_mock, rep_mock = self.check()
        self.assertEqual(code_mock, 1)
        self.assertTrue(any("base RED" in r for r in self.rows(rep_mock)["AC-1"]["reasons"]), rep_mock)

        # 3) `rejects` with mode="preserves" failing on base rejects regression/untested prior guard!
        self._setup_clause_runtime_repo(
            scenarios_payload,
            base_tests={
                "tests/test_diag.py::DiagTests::test_first_failure": {"status": "failed"},
                "tests/test_diag.py::DiagTests::test_reject_new": {"status": "failed"},
                "tests/test_diag.py::DiagTests::test_reject_preserve": {"status": "failed"},
            },
            head_receipt={"behavior": ["ok"]},
            integ_receipt={"behavior": ["ok"]},
        )
        code_rpres, rep_rpres = self.check()
        self.assertEqual(code_rpres, 1)
        self.assertTrue(any("mode=preserves" in r for r in self.rows(rep_rpres)["AC-1"]["reasons"]), rep_rpres)

        # 4) Missing / empty receipt in integration fails closed!
        self._setup_clause_runtime_repo(
            scenarios_payload,
            head_receipt={"behavior": ["ok"]},
            integ_receipt={"behavior": []},
        )
        code_rcpt, rep_rcpt = self.check()
        self.assertEqual(code_rcpt, 1)
        self.assertTrue(any("receipts.json" in r and "空值" in r for r in self.rows(rep_rcpt)["AC-1"]["reasons"]), rep_rcpt)

        # 5) Manual clause requires explicit Approved-manual line (>= 10 char reason)!
        scenarios_manual = {
            A1S1: {
                "description": "含人工子句",
                "given": "既有語音通道",
                "when": "執行驗證",
                "then": [
                    {"id": "T1", "text": "新增首錯診斷", "kind": "changes",
                     "tests": ["tests/test_diag.py::DiagTests::test_first_failure"]},
                    {"id": "T2", "text": "真人遠端可聽見語音", "kind": "manual"},
                ],
            }
        }
        self._setup_clause_runtime_repo(scenarios_manual)
        code_m0, rep_m0 = self.check()
        self.assertEqual(code_m0, 1)
        self.assertTrue(any("Approved-manual:" in r for r in self.rows(rep_m0)["AC-1"]["reasons"]), rep_m0)

        self._setup_clause_runtime_repo(
            scenarios_manual,
            pr_body_extra=f"Approved-manual: {A1S1}/T2 真人通話已聽到 B 回覆語音且無迴音干擾\n",
        )
        code_m1, rep_m1 = self.check()
        self.assertEqual(code_m1, 0, rep_m1)


if __name__ == "__main__":
    unittest.main()
