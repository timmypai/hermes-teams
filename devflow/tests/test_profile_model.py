"""Verify site model settings against the YAML Hermes reads, without credentials."""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


KIT = Path(__file__).resolve().parents[1]


class ProfileModel(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.data = self.root / "hermes"
        self.home = self.data / "profiles" / "reviewer"
        self.home.mkdir(parents=True)
        self.config = self.home / "config.yaml"
        shutil.copyfile(KIT / "roles.json", self.root / "roles.json")
        self.site = self.root / "config.json"
        self.env = {
            "HOME": str(self.root),
            "HERMES_HOME": str(self.home),
            "DEVFLOW_HERMES_DATA": str(self.data),
            "DEVFLOW_ROOT": str(self.root),
            "DEVFLOW_HERMES_BIN": sys.executable,
            "DEVFLOW_CODEX_BIN": sys.executable,
            "PYTHONDONTWRITEBYTECODE": "1",
        }

    def write_profile(self, **site_settings: str) -> subprocess.CompletedProcess[str]:
        self.site.write_text(json.dumps({"profiles": {"reviewer": site_settings}}), encoding="utf-8")
        # Isolate the installer's import-time env, sys.path and umask from other tests.
        return subprocess.run(
            [sys.executable, "-c", """
import json
import runpy
import sys

install = runpy.run_path(sys.argv[1])
role = 'reviewer'
home = install['home_of'](role)
install['_write_model_config'](home, install['_profile_settings'](role))
print(json.dumps(install['raw_config'](home)))
""", str(KIT / "install.py")],
            env=self.env, capture_output=True, text=True, timeout=5,
        )

    def test_auto_keeps_saved_model_and_disables_fallbacks(self) -> None:
        self.config.write_text("""\
model:
  default: gpt-5.4
  provider: openai-codex
  context_length: 128000
  base_url: https://stale.invalid/v1
fallback_providers:
  - provider: openrouter
    model: anthropic/claude-sonnet-4.6
fallback_model: {provider: openrouter, model: openrouter/auto}
""", encoding="utf-8")
        result = self.write_profile(model=" AUTO ", provider="openai-codex", api_mode="codex_responses")
        self.assertEqual(result.returncode, 0, result.stderr)
        config = json.loads(result.stdout)
        self.assertEqual(config["model"], {
            "default": "gpt-5.4", "provider": "openai-codex", "context_length": 128000,
            "api_mode": "codex_responses",
        })
        self.assertEqual(config["fallback_providers"], [])
        self.assertNotIn("fallback_model", config)

    def test_auto_preserves_legacy_saved_model(self) -> None:
        for saved in ("model: gpt-5.4\n", "model: {model: gpt-5.4}\n"):
            with self.subTest(saved=saved):
                self.config.write_text(saved, encoding="utf-8")
                result = self.write_profile(model="auto", provider="openai-codex")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(json.loads(result.stdout)["model"]["default"], "gpt-5.4")

    def test_auto_without_saved_model_requires_explicit_setup(self) -> None:
        for saved in ("model: ''\n", "model: {default: auto}\n", "model: {default: 42}\n"):
            with self.subTest(saved=saved):
                self.config.write_text(saved, encoding="utf-8")
                result = self.write_profile(model="auto", provider="openai-codex")
                self.assertNotEqual(result.returncode, 0)
                self.assertIn("profiles.reviewer.model=auto requires a saved Hermes model", result.stderr)
                self.assertIn("hermes -p reviewer model", result.stderr)
                self.assertEqual(self.config.read_text(encoding="utf-8"), saved)

    def test_explicit_model_replaces_saved_model(self) -> None:
        self.config.write_text("model: {default: gpt-5.4}\n", encoding="utf-8")
        result = self.write_profile(model="claude-sonnet-4-6", provider="anthropic")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["model"], {
            "default": "claude-sonnet-4-6", "provider": "anthropic",
        })

    def test_model_auto_does_not_enable_provider_auto_or_make_model_optional(self) -> None:
        self.config.write_text("model: {default: gpt-5.4}\n", encoding="utf-8")
        for settings, error in (
            ({"model": "auto", "provider": "auto"}, "configure an explicit reviewer.provider, not auto"),
            ({"provider": "openai-codex"}, "site configuration requires reviewer.model"),
        ):
            with self.subTest(settings=settings):
                result = self.write_profile(**settings)
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(error, result.stderr)
