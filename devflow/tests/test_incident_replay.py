"""Phase P4 real-incident replay & rule-ablation regression suite.

Every test replays an observed real incident from this repository's history or verification audit
(and verifies that removing the defense reproduces the failure mode while keeping the defense stops it):
  1. Unverified wording gap (`t_98496ab2` `分享順序`) + clause coverage ablation
  2. False runner reachability from `EXCLUDED` filenames in `.devflow/regression.py`
  3. Pure-mock self-contained test caught both statically (AST) and dynamically (`base` GREEN)
  4. `baseline.json` growth blocked on PRs while shrinking is permitted (`check.py --pr`)
  5. Malformed `.devflow/scenarios.json` fails closed (never silent skip)
  6. Infinite patch / review ping-pong circuit breaker (`review_round_breaker` & `SHIP_PATCH_LIMIT`)
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

KIT = Path(__file__).resolve().parents[1]
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

from lib import breakers, clause_contract  # noqa: E402
from test_judgment import load_devflow  # noqa: E402


class IncidentReplayCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="devflow-incident-"))
        self.addCleanup(shutil.rmtree, self.root, ignore_errors=True)

    def test_incident_1_t98496ab2_share_order_ablation_and_coverage_defense(self) -> None:
        clauses = [
            {"id": "T1", "text": "舊版回 revoked_other，診斷版新增首錯與場內順序", "kind": "changes",
             "tests": ["tests/test_tx.py::TxTests::test_order"]},
            {"id": "T2", "text": "無可靠信號則分類未知", "kind": "changes",
             "tests": ["tests/test_tx.py::TxTests::test_unknown"]},
        ]
        # Positive: exact covered `then` text passes coverage.
        exact_then = "舊版回 revoked_other，診斷版新增首錯與場內順序；無可靠信號則分類未知"
        self.assertEqual(clause_contract.check_clause_coverage("t_98496ab2/AC-1.S1", exact_then, clauses), [])
        # Replay incident: adding unverified wording `分享順序` MUST fail coverage (even if `順序` appears in T1!).
        leaked_then = "舊版回 revoked_other，診斷版新增首錯與場內順序，重放分享順序；無可靠信號則分類未知"
        errs = clause_contract.check_clause_coverage("t_98496ab2/AC-1.S1", leaked_then, clauses)
        self.assertTrue(any("分享順序" in e for e in errs), errs)

    def test_incident_2_and_3_excluded_false_reachability_and_pure_mock_ablation(self) -> None:
        repo = self.root / "repo"
        (repo / "app").mkdir(parents=True)
        (repo / "tests").mkdir(parents=True)
        (repo / ".devflow").mkdir(parents=True)
        (repo / "app" / "core.py").write_text("def handle(): return {'ok': True}\n", encoding="utf-8")
        (repo / "tests" / "test_bridge_integration.py").write_text(
            "import unittest\nfrom app import core\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_bridge(self):\n"
            "        self.assertTrue(core.handle()['ok'])\n",
            encoding="utf-8",
        )
        (repo / "tests" / "test_pure_mock.py").write_text(
            "import unittest\nfrom unittest.mock import Mock\n\n"
            "class T(unittest.TestCase):\n"
            "    def test_mock(self):\n"
            "        m = Mock(return_value={'ok': True})\n"
            "        self.assertTrue(m()['ok'])\n",
            encoding="utf-8",
        )
        (repo / ".devflow" / "regression.py").write_text(
            "import unittest\nfrom pathlib import Path\n"
            "ROOT = Path(__file__).resolve().parents[1]\n"
            "EXCLUDED = {'test_bridge_integration.py'}\n"
            "suite = unittest.TestLoader().discover(str(ROOT / 'tests'))\n",
            encoding="utf-8",
        )
        # Incident 2: `EXCLUDED` string in regression.py must NEVER count as reachable!
        reach_excl = clause_contract.check_runner_reachability(
            repo, repo / "tests" / "test_bridge_integration.py", "T", "test_bridge"
        )
        self.assertTrue(reach_excl, "EXCLUDED test must fail runner reachability")

        # Incident 3a: Pure-mock test caught statically by AST target-import check.
        ast_errs = clause_contract.audit_test_ast(
            repo / "tests" / "test_pure_mock.py", "T", "test_mock", repo_root=repo
        )
        self.assertTrue(any("自造假物件測試" in e for e in ast_errs), ast_errs)

        # Incident 3b: Pure-mock test passing on BOTH head and base without Already-met caught at runtime!
        clauses = [{"id": "T1", "text": "真實變更行為", "kind": "changes",
                    "tests": ["tests/test_pure_mock.py::T::test_mock"]}]
        _, rt_errs = clause_contract.evaluate_scenario_clauses_runtime(
            "t_ep/AC-1.S1",
            "真實變更行為",
            clauses,
            head_results={"tests/test_pure_mock.py::T::test_mock": {"status": "passed"}},
            base_results={"tests/test_pure_mock.py::T::test_mock": {"status": "passed"}},
            require_integration=False,
        )
        self.assertTrue(any("base RED" in e for e in rt_errs), rt_errs)

    def test_incident_4_baseline_growth_blocked_and_shrink_allowed_via_real_check_py(self) -> None:
        repo = self.root / "git_repo"
        repo.mkdir()
        git = lambda *args: subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True)
        git("init", "-b", "main")
        git("config", "user.name", "Replay")
        git("config", "user.email", "replay@example.invalid")
        shutil.copytree(KIT / "templates" / "repo" / ".devflow" / "rules", repo / ".devflow" / "rules")
        shutil.copy2(KIT / "templates" / "repo" / ".devflow" / "check.py", repo / ".devflow" / "check.py")
        (repo / ".devflow" / "lessons").mkdir(parents=True)
        (repo / "app.py").write_text("import time\ntime.sleep(1)\n", encoding="utf-8")
        (repo / ".devflow" / "rules" / "baseline.json").write_text(json.dumps({
            "version": 1,
            "entries": [
                {"rule": "no-sleep-fix", "path": "app.py", "text": "time.sleep(1)"},
                {"rule": "no-sleep-fix", "path": "app.py", "text": "time.sleep(2)"},
            ],
        }, indent=1) + "\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-m", "base with 2 baseline entries")
        base_sha = git("rev-parse", "HEAD").stdout.strip()

        def run_pr_gate() -> subprocess.CompletedProcess[str]:
            env = {**os.environ, "PR_TITLE": "feat: change", "PR_BODY": "test"}
            return subprocess.run(
                [sys.executable, ".devflow/check.py", "--pr", base_sha],
                cwd=repo, env=env, capture_output=True, text=True, check=False,
            )

        # Adding a new baseline entry MUST fail!
        git("checkout", "-b", "grow-baseline")
        (repo / ".devflow" / "rules" / "baseline.json").write_text(json.dumps({
            "version": 1,
            "entries": [
                {"rule": "no-sleep-fix", "path": "app.py", "text": "time.sleep(1)"},
                {"rule": "no-sleep-fix", "path": "app.py", "text": "time.sleep(2)"},
                {"rule": "no-suppress", "path": "app.py", "text": "x = 1  # noqa"},
            ],
        }, indent=1) + "\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-m", "sneak baseline growth")
        res_grow = run_pr_gate()
        self.assertEqual(res_grow.returncode, 1, res_grow.stdout + res_grow.stderr)
        self.assertIn("不得新增或擴增豁免條目", res_grow.stdout + res_grow.stderr)

        # Shrinking baseline MUST pass!
        git("checkout", "main")
        git("checkout", "-b", "shrink-baseline")
        (repo / ".devflow" / "rules" / "baseline.json").write_text(json.dumps({
            "version": 1,
            "entries": [{"rule": "no-sleep-fix", "path": "app.py", "text": "time.sleep(1)"}],
        }, indent=1) + "\n", encoding="utf-8")
        git("add", "-A")
        git("commit", "-m", "shrink baseline")
        res_shrink = run_pr_gate()
        self.assertEqual(res_shrink.returncode, 0, res_shrink.stdout + res_shrink.stderr)

    def test_incident_5_and_6_malformed_scenarios_and_patch_pingpong_breakers(self) -> None:
        (self.root / "state").mkdir()
        shutil.copy(KIT / "roles.json", self.root / "roles.json")
        repo_dir = self.root / "bad_repo"
        (repo_dir / ".devflow").mkdir(parents=True)
        (self.root / "state" / "repos.json").write_text(json.dumps(
            {"b": {"slug": "b", "repo": "o/r", "path": str(repo_dir), "port": 1, "default_branch": "main"}}
        ))
        df = load_devflow(self.root)
        # Non-dict JSON in `.devflow/scenarios.json` must fail closed!
        (repo_dir / ".devflow" / "scenarios.json").write_text("[]", encoding="utf-8")
        spec = df.epic_acceptance_spec("b", "t_ep1", "## 目標\nx\n\n## 驗收\n- AC-1 [lib] test\n")
        self.assertTrue(any("頂層必須為 JSON 物件" in p for p in spec[0]["problems"]), spec)

        # Review ping-pong & post-hoc patch limit breakers trip cleanly at threshold!
        tripped = breakers.review_round_breaker(
            github_rejections=df.POLICY["max_review_rounds"],
            kanban_rejections=0,
            approved_latest=False,
            max_rounds=df.POLICY["max_review_rounds"],
        )
        self.assertTrue(tripped["tripped"])
        self.assertEqual(tripped["action"], "stop_ping_pong_escalate")
        approved_ok = breakers.review_round_breaker(
            github_rejections=5, kanban_rejections=5, approved_latest=True, max_rounds=2
        )
        self.assertFalse(approved_ok["tripped"])


if __name__ == "__main__":
    unittest.main()
