import hashlib
import importlib.util
import io
import os
import json
from pathlib import Path
import socket
import subprocess
import sys
import tarfile
import tempfile
from types import SimpleNamespace
import unittest


SPEC = importlib.util.spec_from_file_location(
    "kit_rollout", Path(__file__).resolve().parents[1] / "kit-rollout.py"
)
rollout = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = rollout
SPEC.loader.exec_module(rollout)


class RolloutFilesystemTests(unittest.TestCase):
    def test_copy_budget_reserves_time_for_both_fingerprints_and_walks(self):
        site = {"KIT_ARCHIVE_COPY_SECONDS": "1800", "KIT_TREE_VERIFY_SECONDS": "900"}
        self.assertEqual(rollout.FilesystemBudget.load(site).copy_stage, 3720)
        with self.assertRaisesRegex(rollout.RolloutError, "normal rollout budget"):
            rollout.FilesystemBudget.load(site | {"KIT_ARCHIVE_COPY_SECONDS": "3600"})
        with self.assertRaisesRegex(rollout.RolloutError, "recovery budget"):
            rollout.FilesystemBudget.load(site | {"KIT_TREE_VERIFY_SECONDS": "901"})
        with self.assertRaisesRegex(rollout.RolloutError, "KIT_TREE_VERIFY_SECONDS"):
            rollout.FilesystemBudget.load({"KIT_ARCHIVE_COPY_SECONDS": "1800"})

    def test_copy_diagnostic_distinguishes_timeout_and_exit_without_tool_output(self):
        commands = (
            ("import time; time.sleep(5)", 0.1, "timeout"),
            ("import sys; sys.stderr.write('private path'); sys.exit(7)", 2, "exit-code=7"),
        )
        with tempfile.TemporaryDirectory() as directory:
            progress = Path(directory) / "copy-phase"
            for command, timeout, outcome in commands:
                with self.subTest(outcome=outcome):
                    with self.assertRaises(rollout.RolloutError):
                        rollout.copy_archive([sys.executable, "-c", command], progress, 2, timeout)
                    stage = progress.read_bytes()
                    self.assertEqual(stage, f"archive-copy 2 {outcome}\n".encode())
                    self.assertEqual(rollout.copy_failure_summary(stage, 3),
                                     f"copy phase archive-copy entered at +2s; failed at +3s ({outcome})")

    def test_install_checks_reject_unrelated_files_and_credential_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            data = parent / "data"
            kit = data / "devflow"
            kit.mkdir(parents=True)
            roles = Path(__file__).resolve().parents[2] / "devflow" / "roles.json"
            (kit / "roles.json").write_bytes(roles.read_bytes())
            env = data / ".env"
            env.write_text("API_TOKEN=unchanged\nDEVFLOW_ROOT=old\n")
            record = parent / "scope.json"
            baseline = rollout.child_operation(["--fs-scope-plan", data, "20260101T000000", "devflow/config.json"])
            record.write_text(json.dumps(baseline))
            env.write_text("API_TOKEN=unchanged\nDEVFLOW_ROOT=new\n")
            verify = ["--fs-scope-verify", data, record]
            rollout.child_operation(verify)
            unrelated = data / "sessions.json"
            unrelated.write_text("unauthorized addition\n")
            with self.assertRaisesRegex(rollout.RolloutError, "outside its approved write scope"):
                rollout.child_operation(verify)
            unrelated.unlink()
            env.write_text("API_TOKEN=replaced\nDEVFLOW_ROOT=new\n")
            with self.assertRaisesRegex(rollout.RolloutError, "outside its approved write scope"):
                rollout.child_operation(verify)

    def test_candidate_writes_survive_failed_startup_verification(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            live, saved = parent / "live", parent / "saved"
            live.mkdir()
            saved.mkdir()
            (live / "state").write_text("before deployment")
            (saved / "state").write_text("staged")
            deployment = rollout.Rollout(SimpleNamespace(data=live), "a" * 40, "b" * 64)
            deployment.old_inode = live.stat().st_ino
            deployment.candidate_inode = saved.stat().st_ino
            deployment.staged = saved
            deployment.armed = deployment.maintenance_started = deployment.start_attempted = True
            rollout.atomic_exchange(live, saved)
            (live / "state").write_text("accepted after startup")
            with self.assertRaisesRegex(rollout.RolloutError, "retain current data"):
                deployment.recover()
            self.assertEqual((live / "state").read_text(), "accepted after startup")
            self.assertEqual((saved / "state").read_text(), "before deployment")

    def test_verified_copy_can_be_swapped_and_restored_without_touching_original(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            live, stage = parent / "live", parent / "stage"
            live.mkdir()
            stage.mkdir()
            (live / "bin").mkdir(mode=0o750)
            cli = live / "bin" / "devflow"
            cli.write_bytes(b"knownhealthy\n")
            cli.chmod(0o751)
            os.setxattr(cli, "user.kit-note", b"retained")
            (live / "shortcut").symlink_to("bin/devflow")
            os.link(cli, live / "hardlink")
            original = live.stat().st_ino

            digest = rollout.copy_data(live, stage / "candidate", 0, 5)
            candidate = stage / "candidate"
            self.assertEqual(digest, rollout.fingerprint(candidate))
            self.assertEqual((candidate / "shortcut").readlink(), Path("bin/devflow"))
            self.assertEqual((candidate / "hardlink").stat().st_ino,
                             (candidate / "bin" / "devflow").stat().st_ino)
            self.assertEqual(os.getxattr(candidate / "bin" / "devflow", "user.kit-note"), b"retained")
            self.assertEqual((candidate / "bin" / "devflow").stat().st_mode & 0o777, 0o751)

            candidate_cli = candidate / "bin" / "devflow"
            candidate_cli.unlink()
            candidate_cli.write_bytes(b"candidate\n")
            rollout.atomic_exchange(live, candidate)
            self.assertEqual(cli.read_bytes(), b"candidate\n")
            self.assertEqual(candidate.stat().st_ino, original)
            self.assertEqual(rollout.fingerprint(candidate), digest)
            rollout.atomic_exchange(live, candidate)
            self.assertEqual(live.stat().st_ino, original)
            self.assertEqual(rollout.fingerprint(live), digest)

    def test_copy_does_not_publish_stale_unix_endpoints(self):
        with tempfile.TemporaryDirectory() as directory, socket.socket(socket.AF_UNIX) as endpoint:
            root = Path(directory)
            live, candidate = root / "live", root / "candidate"
            live.mkdir()
            (live / "state").write_text("kept")
            endpoint.bind(str(live / "controller.sock"))
            prior = rollout.fingerprint(live)
            self.assertEqual(rollout.copy_data(live, candidate, 0, 5), prior)
            self.assertEqual((candidate / "state").read_text(), "kept")
            self.assertFalse((candidate / "controller.sock").exists())
            self.assertEqual(rollout.fingerprint(live), prior)

    def test_replaces_source_and_preserves_only_approved_kit_data(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data, archive = root / "data", root / "source.tar"
            kit = data / "devflow"
            for relative in ("bin", "state", "vendor", "runner/requests", "runner/status", "diagnose", "roles"):
                (kit / relative).mkdir(parents=True)
                (kit / relative / "old").write_text(relative)
            (kit / "config.json").write_text("site configuration")
            (data / "profile.yaml").write_text("existing profile")
            self.make_archive(archive, "bin/devflow")

            source = "e" * 40
            rollout.child_operation(["--fs-kit", str(data), str(archive), "config.json",
                                     str(os.getuid()), str(os.getgid()), source])
            installed = rollout.child_operation(["--fs-readback", str(data)])
            self.assertEqual(installed["source"], source)
            self.assertEqual(hashlib.sha256((kit / "bin/devflow").read_bytes()).hexdigest(),
                             hashlib.sha256(b"candidate\n").hexdigest())
            self.assertEqual((kit / "bin/devflow").stat().st_mode & 0o777, 0o755)
            self.assertEqual((kit / "config.json").read_text(), "site configuration")
            for relative in ("state", "vendor", "runner/requests", "runner/status", "diagnose"):
                self.assertEqual((kit / relative / "old").read_text(), relative)
            for relative in ("bin/old", "roles"):
                self.assertFalse((kit / relative).exists())
            self.assertEqual((data / "profile.yaml").read_text(), "existing profile")

    def test_candidate_cannot_supply_runtime_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            data, archive = root / "data", root / "source.tar"
            (data / "devflow/state").mkdir(parents=True)
            (data / "devflow/state/keep").write_text("existing state")
            self.make_archive(archive, "state/incoming")

            with self.assertRaises(rollout.RolloutError):
                rollout.replace_kit(data, archive, "config.json", os.getuid(), os.getgid())
            self.assertEqual((data / "devflow/state/keep").read_text(), "existing state")

    def test_git_payload_uses_committed_blobs_without_archive_filters(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            kit = root / "devflow"
            (kit / "bin").mkdir(parents=True)
            cli = kit / "bin/devflow"
            cli.write_text("committed CLI\n")
            cli.chmod(0o755)
            (kit / ".gitattributes").write_text("bin/devflow export-ignore\n")
            (kit / "install.py").write_text("committed installer\n")
            (kit / "roles.json").write_text("{}\n")
            git = ["/usr/bin/git", "-C", str(root)]
            env = rollout.public_git_env(root)
            def git_run(*args):
                return subprocess.check_output([*git, *args], env=env, stderr=subprocess.DEVNULL).decode().strip()
            git_run("init", "--quiet", "--template=")
            git_run("add", "devflow")
            git_run("-c", "user.name=Offline", "-c", "user.email=offline@example.invalid", "commit", "-qm", "kit")
            sha = git_run("rev-parse", "HEAD")
            cli.write_text("uncommitted CLI\n")

            archive, digest = rollout.archive_commit(git, env, sha, root / "exact.tar", Path("config.json"))
            with tarfile.open(archive) as data:
                self.assertEqual(data.extractfile("bin/devflow").read(), b"committed CLI\n")
            self.assertEqual(digest, hashlib.sha256(b"committed CLI\n").hexdigest())

    def test_staged_tree_uses_same_parent_directory_as_live_data(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            live = parent / "data"
            live.mkdir()
            deployment = rollout.Rollout(SimpleNamespace(data=live), "a" * 40, "b" * 64)
            ws = Path(tempfile.mkdtemp(prefix=".kit-rollout-", dir=deployment.parent))
            staged = deployment.parent / (f".{deployment.data.name}.kit-staged-" + ws.name.removeprefix(".kit-rollout-"))
            self.assertEqual(staged.parent, live.parent)
            # Verify atomic_exchange works between sibling paths in the same parent.
            staged.mkdir()
            (live / "v").write_text("old")
            (staged / "v").write_text("new")
            rollout.atomic_exchange(live, staged)
            self.assertEqual((live / "v").read_text(), "new")
            self.assertEqual((staged / "v").read_text(), "old")

    @staticmethod
    def make_archive(path, member):
        with tarfile.open(path, "w") as archive:
            info = tarfile.TarInfo(member)
            content = b"candidate\n"
            info.size = len(content)
            info.mode = 0o755
            archive.addfile(info, io.BytesIO(content))


if __name__ == "__main__":
    unittest.main()
