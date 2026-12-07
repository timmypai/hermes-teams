"""Tests for declarative isolation_mode policy, fail-closed merge/operate gates, and static lint."""
from __future__ import annotations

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
from typing import Any
import unittest

from test_judgment import KIT, load_devflow

TESTS_DIR = Path(__file__).resolve().parent
if str(TESTS_DIR) not in sys.path:
    sys.path.insert(0, str(TESTS_DIR))
if str(KIT) not in sys.path:
    sys.path.insert(0, str(KIT))

import lint_isolation_policy  # noqa: E402
from lib import policy as policy_lib  # noqa: E402
from lib import trust as trust_lib  # noqa: E402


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


def _init_git_repo(path: Path, remote_url: str) -> None:
    path.mkdir(parents=True, exist_ok=True)
    subprocess.run(["git", "init", "-q"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=path, check=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=path, check=True)
    (path / "README.md").write_text("hello\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=path, check=True)
    subprocess.run(["git", "commit", "-q", "-m", "init"], cwd=path, check=True)
    subprocess.run(["git", "remote", "add", "origin", remote_url], cwd=path, check=True)


class IsolationPolicyTests(unittest.TestCase):
    def test_isolation_policy_defaults_and_explicit_modes(self) -> None:
        default_pol = trust_lib.isolation_policy({})
        self.assertEqual(default_pol["mode"], "os_isolated")
        self.assertTrue(default_pol["allow_pr_review"])
        self.assertTrue(default_pol["allow_ship_merge"])
        self.assertTrue(default_pol["allow_deploy"])
        self.assertTrue(default_pol["require_os_credential_isolation"])

        none_pol = trust_lib.isolation_policy({"isolation_mode": None})
        self.assertEqual(none_pol, default_pol)

        iso_pol = trust_lib.isolation_policy({"isolation_mode": "os_isolated"})
        self.assertEqual(iso_pol, default_pol)

        desk_pol = trust_lib.isolation_policy({"isolation_mode": "single_user_desktop"})
        self.assertEqual(desk_pol["mode"], "single_user_desktop")
        self.assertTrue(desk_pol["allow_pr_review"])
        self.assertFalse(desk_pol["allow_ship_merge"])
        self.assertFalse(desk_pol["allow_deploy"])
        self.assertFalse(desk_pol["require_os_credential_isolation"])

        # Returned dict must be a fresh copy so callers cannot mutate the registry.
        desk_pol["allow_ship_merge"] = True
        self.assertFalse(trust_lib.ISOLATION_MODE_REGISTRY["single_user_desktop"]["allow_ship_merge"])

    def test_isolation_policy_rejects_invalid_values(self) -> None:
        for bad in ("", "unknown", "OS_ISOLATED", "desktop", 123, True, []):
            with self.subTest(bad=bad):
                with self.assertRaises(ValueError):
                    trust_lib.isolation_policy({"isolation_mode": bad})

    def test_load_roles_validates_optional_isolation_mode(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            shutil.copy(KIT / "roles.json", root / "roles.json")

            # Omitting isolation_mode keeps default os_isolated without error.
            (root / "config.json").write_text(json.dumps({}), encoding="utf-8")
            roles_default = policy_lib.load_roles(root)
            self.assertEqual(trust_lib.isolation_policy(roles_default)["mode"], "os_isolated")

            # Explicit single_user_desktop propagates into roles.
            (root / "config.json").write_text(
                json.dumps({"isolation_mode": "single_user_desktop"}), encoding="utf-8"
            )
            roles_desk = policy_lib.load_roles(root)
            self.assertEqual(roles_desk["isolation_mode"], "single_user_desktop")
            self.assertEqual(trust_lib.isolation_policy(roles_desk)["mode"], "single_user_desktop")

            # Invalid value fails closed in load_roles.
            (root / "config.json").write_text(
                json.dumps({"isolation_mode": "not_a_mode"}), encoding="utf-8"
            )
            with self.assertRaises(ValueError):
                policy_lib.load_roles(root)

    def test_single_user_desktop_still_enforces_distinct_gh_accounts_and_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            b_dir = root / "builder"
            r_dir = root / "reviewer"
            nested = b_dir / "nested"
            b_dir.mkdir()
            r_dir.mkdir()
            nested.mkdir()

            roles = {
                "isolation_mode": "single_user_desktop",
                "gh": {"builder": str(b_dir), "reviewer": str(r_dir)},
            }
            # Identical GitHub logins must still be rejected.
            with self.assertRaises(ValueError):
                trust_lib.gh_logins(roles, lambda _role: "same-account")

            # Distinct logins succeed.
            logins = trust_lib.gh_logins(roles, lambda role: f"{role}-account")
            self.assertEqual(logins, {"builder": "builder-account", "reviewer": "reviewer-account"})

            # Overlapping credential directories must still be rejected.
            overlapping = {
                "isolation_mode": "single_user_desktop",
                "gh": {"builder": str(b_dir), "reviewer": str(nested)},
            }
            with self.assertRaises(ValueError):
                trust_lib.gh_dir(overlapping, "builder")


class IsolationCliGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        shutil.copy(KIT / "roles.json", self.root / "roles.json")

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def _make_df(self, isolation_mode: str | None = None) -> Any:
        cfg_path = self.root / "config.json"
        if isolation_mode is not None:
            cfg_path.write_text(json.dumps({"isolation_mode": isolation_mode}), encoding="utf-8")
        elif cfg_path.exists():
            cfg_path.unlink()
        df = load_devflow(self.root)
        df.DATA = self.root / "data"
        df.BOARDS = self.root / "boards"
        _create_projects_db(df.DATA / "projects.db", [])
        return df

    def test_repo_doctor_exposes_isolation_mode_and_policy(self) -> None:
        for mode_arg, expected_mode, expected_merge in (
            (None, "os_isolated", True),
            ("single_user_desktop", "single_user_desktop", False),
        ):
            with self.subTest(mode_arg=mode_arg):
                df = self._make_df(mode_arg)
                slug = f"svc-{expected_mode}"
                repo = f"acme-org/{slug}"
                repo_dir = df.BOARDS / slug / "repo"
                _init_git_repo(repo_dir, f"https://github.com/{repo}.git")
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
                (df.BOARDS / slug / "board.json").write_text(
                    json.dumps({"slug": slug, "project_id": f"proj-{expected_mode}", "default_workdir": str(repo_dir)}),
                    encoding="utf-8",
                )
                _create_projects_db(df.DATA / "projects.db", [(f"proj-{expected_mode}", slug, str(repo_dir), slug)])
                df.save_state({slug: {
                    "slug": slug, "repo": repo, "path": str(repo_dir), "port": 19001, "default_branch": "main",
                    "github": {"dev": "dev-acct", "reviewer": "rev-acct"},
                }})

                orig_gh_login = df.gh_login
                self.addCleanup(setattr, df, "gh_login", orig_gh_login)
                df.gh_login = lambda role: f"{role}-acct"

                orig_deploy_readiness = df.deploy_readiness
                self.addCleanup(setattr, df, "deploy_readiness", orig_deploy_readiness)
                df.deploy_readiness = lambda _s: [
                    {"id": "contract-files", "ok": True, "detail": ""},
                    {"id": "port", "ok": True, "detail": ""},
                    {"id": "ci-required", "ok": True, "detail": ""},
                ]

                orig_std = df.standard_lib.check_standard_delivery_dir
                self.addCleanup(setattr, df.standard_lib, "check_standard_delivery_dir", orig_std)
                df.standard_lib.check_standard_delivery_dir = lambda *a, **kw: {
                    "ok": True, "checked": [], "missing": [], "drifted": [], "custom_allowed": False, "findings": [],
                }

                buf = io.StringIO()
                with redirect_stdout(buf):
                    df.cmd_repo_doctor(argparse.Namespace(slug=slug))
                out = json.loads(buf.getvalue())
                self.assertTrue(out["github_accounts_verified"])
                self.assertEqual(out["isolation_mode"], expected_mode)
                self.assertEqual(out["isolation_policy"]["mode"], expected_mode)
                self.assertEqual(out["isolation_policy"]["allow_ship_merge"], expected_merge)
                self.assertEqual(out["isolation_policy"]["allow_deploy"], expected_merge)

    def test_ship_merge_fails_closed_under_single_user_desktop_before_github_calls(self) -> None:
        df = self._make_df("single_user_desktop")

        def _forbid(*_a, **_kw):
            raise AssertionError("GitHub or state mutation must not be invoked when isolation_mode blocks ship merge")

        orig_entry = df.entry
        orig_pr_meta = df.pr_meta
        orig_run = df.run
        self.addCleanup(setattr, df, "entry", orig_entry)
        self.addCleanup(setattr, df, "pr_meta", orig_pr_meta)
        self.addCleanup(setattr, df, "run", orig_run)
        df.entry = _forbid
        df.pr_meta = _forbid
        df.run = _forbid

        buf = io.StringIO()
        with redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
            df.cmd_ship_merge(argparse.Namespace(board="demo", pr=7))
        self.assertEqual(cm.exception.code, 5)
        out = json.loads(buf.getvalue())
        self.assertFalse(out["merged"])
        self.assertEqual(out["isolation_mode"], "single_user_desktop")
        self.assertIn("ship merge", out["reason"])

    def test_operate_fails_closed_under_single_user_desktop_before_github_calls(self) -> None:
        df = self._make_df("single_user_desktop")

        def _forbid(*_a, **_kw):
            raise AssertionError("GitHub or workflow dispatch must not be invoked when isolation_mode blocks operate")

        orig_entry = df.entry
        orig_gh_json = df.gh_json
        orig_run = df.run
        self.addCleanup(setattr, df, "entry", orig_entry)
        self.addCleanup(setattr, df, "gh_json", orig_gh_json)
        self.addCleanup(setattr, df, "run", orig_run)
        df.entry = _forbid
        df.gh_json = _forbid
        df.run = _forbid

        buf = io.StringIO()
        with redirect_stdout(buf), self.assertRaises(SystemExit) as cm:
            df.cmd_operate(argparse.Namespace(slug="demo", op="smoke", args=None, arg=[], dir=None, timeout=60))
        self.assertEqual(cm.exception.code, 5)
        out = json.loads(buf.getvalue())
        self.assertFalse(out["operated"])
        self.assertEqual(out["isolation_mode"], "single_user_desktop")
        self.assertIn("deploy/operate", out["reason"])


class IsolationPolicyLintTests(unittest.TestCase):
    def test_lint_passes_on_real_kit(self) -> None:
        self.assertEqual(lint_isolation_policy.check_all(), [])

    def test_lint_catches_weakened_single_user_desktop_ship_merge(self) -> None:
        src = (KIT / "lib" / "trust.py").read_text(encoding="utf-8")
        mutated = src.replace(
            '"single_user_desktop": {\n        "allow_pr_review": True,\n        "allow_ship_merge": False,',
            '"single_user_desktop": {\n        "allow_pr_review": True,\n        "allow_ship_merge": True,',
            1,
        )
        self.assertNotEqual(src, mutated)
        with tempfile.TemporaryDirectory() as tmp:
            fake_trust = Path(tmp) / "trust.py"
            fake_trust.write_text(mutated, encoding="utf-8")
            errs = lint_isolation_policy.check_trust_registry(fake_trust)
            self.assertTrue(any("allow_ship_merge=False" in e for e in errs), errs)

    def test_lint_catches_hardcoded_identifier_in_module_constant(self) -> None:
        src = (KIT / "lib" / "trust.py").read_text(encoding="utf-8")
        mutated = src + '\n_BAD_SITE_PATH = "/home/alice/secret-workspace"\n'
        with tempfile.TemporaryDirectory() as tmp:
            fake_trust = Path(tmp) / "trust.py"
            fake_trust.write_text(mutated, encoding="utf-8")
            errs = lint_isolation_policy.check_no_hardcoded_identifiers(fake_trust)
            self.assertTrue(any("_BAD_SITE_PATH" in e and "/home/alice" in e for e in errs), errs)


if __name__ == "__main__":
    unittest.main()
