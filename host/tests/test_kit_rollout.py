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

    def test_init_staging_uses_sibling_dir_never_mounts_parent_and_copies_into_precreated_dir(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            live = parent / "data"
            live.mkdir(mode=0o700)
            (live / ".hidden").write_text("secret")
            (live / "sub").mkdir(mode=0o750)
            (live / "sub" / "file").write_text("payload")
            os.utime(live, (1700000000, 1700000000))

            deployment = rollout.Rollout(SimpleNamespace(data=live), "a" * 40, "b" * 64)
            deployment._init_staging()

            # Sibling staging directory shares parent with live data (enables same-parent renameat2).
            self.assertEqual(deployment.staged.parent, live.parent)
            self.assertTrue(deployment.staged.is_dir())
            # Never mount self.parent into any helper container; live data is read-only only.
            for mount_set in (deployment.file_mounts, deployment.stage_mounts):
                for host_path, _target, readonly in mount_set:
                    self.assertNotEqual(host_path, parent, f"parent dir must not be mounted: {mount_set}")
                    if host_path == live:
                        self.assertTrue(readonly, f"live data must stay read-only: {mount_set}")

            # Copy into pre-created sibling staging directory preserves root mode, mtime, and contents.
            progress = deployment.workspace / ".data.copy-phase"
            before = rollout.copy_data(live, deployment.staged, 1024, 60, progress_path=progress)
            self.assertEqual(rollout.fingerprint(deployment.staged), before)
            self.assertTrue(progress.is_file())
            self.assertEqual((deployment.staged / ".hidden").read_text(), "secret")
            self.assertEqual((deployment.staged / "sub" / "file").read_text(), "payload")
            # Non-empty pre-created destination must be rejected.
            with self.assertRaisesRegex(rollout.RolloutError, "not empty"):
                rollout.copy_data(live, deployment.staged, 1024, 60, progress_path=progress)

            # Cleanup on failure discards staged contents (keeping mountpoint contract), removes staged & workspace.
            deployment.armed = False
            deployment.succeeded = False
            deployment.fs_budget = rollout.FilesystemBudget(archive=60, verify=60)
            discard_calls = []
            def fake_files(op, *args, mounts=None, timeout=30):
                discard_calls.append((op, args, mounts))
                return rollout.child_operation([op, str(deployment.staged)])
            deployment.files = fake_files
            deployment.cleanup()
            self.assertEqual(len(discard_calls), 1)
            self.assertEqual(discard_calls[0][0], "--fs-discard")
            self.assertEqual(discard_calls[0][2], ((deployment.staged, "/kit-staged", False),))
            self.assertFalse(deployment.staged.exists())
            self.assertFalse(deployment.workspace.exists())
            self.assertTrue(live.is_dir())

    def test_recover_before_start_verifies_staged_mount_and_restores_original_tree(self):
        with tempfile.TemporaryDirectory() as directory:
            parent = Path(directory)
            live = parent / "data"
            live.mkdir()
            (live / "state").write_text("knownhealthy")
            deployment = rollout.Rollout(SimpleNamespace(data=live, container="c"), "a" * 40, "b" * 64)
            deployment._init_staging()
            (deployment.staged / "state").write_text("candidate")
            deployment.old_inode = live.stat().st_ino
            deployment.candidate_inode = deployment.staged.stat().st_ino
            deployment.old_fingerprint = rollout.fingerprint(live)
            deployment.controller_id = "cid"
            deployment.armed = deployment.maintenance_started = True
            deployment.start_attempted = False
            deployment.fs_budget = rollout.FilesystemBudget(archive=60, verify=60)

            # Exchange into candidate state (before start_attempted).
            rollout.atomic_exchange(live, deployment.staged)
            self.assertEqual((live / "state").read_text(), "candidate")

            calls = []
            deployment.inspect = lambda cid: {"running": False}
            deployment.docker = lambda step, *args, timeout=30: calls.append((step, args))
            deployment.wait_health = lambda: calls.append(("wait_health", ()))
            deployment.readback = lambda inode, sha: calls.append(("readback", (inode, sha)))
            def fake_files(op, *args, mounts=None, timeout=30):
                calls.append((op, args, mounts))
                self.assertEqual(mounts, ((deployment.staged, "/kit-staged", True),))
                return rollout.fingerprint(deployment.staged)
            deployment.files = fake_files

            deployment.recover()
            self.assertEqual(live.stat().st_ino, deployment.old_inode)
            self.assertEqual((live / "state").read_text(), "knownhealthy")
            self.assertFalse(deployment.armed)
            self.assertTrue(any(c[0] == "--fs-fingerprint" for c in calls))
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
