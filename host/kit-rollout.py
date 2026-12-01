#!/usr/bin/env python3
"""Install an authorized kit in an isolated data copy; exchange only verified ext4 trees."""
from __future__ import annotations

import ctypes
from dataclasses import dataclass
import fcntl
import hashlib
import http.client
import io
import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tarfile
import tempfile
import time
from urllib.parse import urlsplit


DATA = Path("/opt/data")
KIT = Path("devflow")
CLI = KIT / "bin/devflow"
SOURCE_RECEIPT = KIT / ".source-sha"
DEFAULT_CONFIG = KIT / "config.json"
DOCKER = "/usr/bin/docker"
GIT = "/usr/bin/git"
CP = "/usr/bin/cp"
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
SAFE_PATH = re.compile(r"(/[A-Za-z0-9._-]+)+")
PRESERVE = ("state", "vendor", "runner", "diagnose")
RUNTIME_ONLY = {*PRESERVE, DEFAULT_CONFIG.name, "roles", SOURCE_RECEIPT.name}
LONG = 600
LIBC = ctypes.CDLL(None, use_errno=True)


class RolloutError(Exception):
    pass


class CommandFailure(RolloutError):
    def __init__(self, message, result):
        super().__init__(message)
        self.result = result


def require(value, message):
    if not value:
        raise RolloutError(message)


def path_setting(name, value):
    require(len(value) <= 512 and SAFE_PATH.fullmatch(value) and not {".", ".."}.intersection(value.split("/")),
            f"invalid {name}")
    return Path(value)


def command(step, args, *, timeout=30, env=None, input_bytes=None, capture=True):
    # Tool output can contain secrets (notably from gh or the installer). Never forward it.
    try:
        result = subprocess.run(args, input=input_bytes, stdin=subprocess.DEVNULL if input_bytes is None else None,
                                stdout=subprocess.PIPE if capture else subprocess.DEVNULL,
                                stderr=subprocess.DEVNULL, timeout=timeout, env=env)
    except subprocess.TimeoutExpired as error:
        raise CommandFailure(f"{step} could not finish", "timeout") from error
    except OSError as error:
        raise CommandFailure(f"{step} could not finish", "spawn-error") from error
    if result.returncode:
        raise CommandFailure(f"{step} failed", f"exit-code={result.returncode}")
    return result.stdout


def atomic_exchange(first, second):
    exchange = getattr(LIBC, "renameat2", None)
    require(exchange is not None, "Linux renameat2 is unavailable")
    exchange.argtypes = (ctypes.c_int, ctypes.c_char_p, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint)
    exchange.restype = ctypes.c_int
    # AT_FDCWD, RENAME_EXCHANGE: the two directories change names in one operation.
    if exchange(-100, os.fsencode(first), -100, os.fsencode(second), 2):
        raise RolloutError(f"atomic directory exchange failed (errno {ctypes.get_errno()})")


def sync_dir(path, *, filesystem=False):
    fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        if filesystem:
            syncfs = getattr(LIBC, "syncfs", None)
            require(syncfs is not None and syncfs(fd) == 0, "staged filesystem sync failed")
        os.fsync(fd)
    finally:
        os.close(fd)


def tree_entries(root):
    initial = root.lstat()
    require(stat.S_ISDIR(initial.st_mode), "data tree root is not a real directory")
    pending = [(root, initial)]
    while pending:
        path, item = pending.pop()
        require(item.st_dev == initial.st_dev, "nested filesystem under data tree")
        require(any(kind(item.st_mode) for kind in (stat.S_ISDIR, stat.S_ISREG, stat.S_ISLNK, stat.S_ISSOCK)),
                "data tree contains an unsupported special file")
        yield path, item
        if stat.S_ISDIR(item.st_mode):
            with os.scandir(path) as children:
                pending.extend((Path(entry.path), entry.stat(follow_symlinks=False))
                               for entry in sorted(children, key=lambda entry: entry.name, reverse=True))


def file_sha256(stream):
    digest = hashlib.sha256()
    while block := stream.read(1024 * 1024):
        digest.update(block)
    return digest.hexdigest()


def fingerprint(root, *, scope=None):
    """Digest content, type, ownership, mode, mtime, xattrs and internal hardlink topology."""
    digest = hashlib.sha256()
    links = {}
    for path, item in tree_entries(root):
        relative = str(path.relative_to(root))
        if scope is not None and scope("allow", relative):
            continue
        attrs = [(key, os.getxattr(path, key, follow_symlinks=False).hex())
                 for key in sorted(os.listxattr(path, follow_symlinks=False))]
        mtime = item.st_mtime_ns
        if scope is not None and stat.S_ISDIR(item.st_mode) and scope("parent", relative):
            mtime = None  # directory entries may change, not permissions, ownership, or xattrs
        details = [relative, item.st_mode, item.st_uid, item.st_gid, mtime, attrs]
        if not stat.S_ISDIR(item.st_mode):
            first, seen, count = links.get(item.st_ino, (relative, 0, item.st_nlink))
            if item.st_nlink > 1:
                links[item.st_ino] = (first, seen + 1, count)
            details.extend((first, item.st_nlink))
            if stat.S_ISLNK(item.st_mode):
                details.append(os.readlink(path))
            elif scope is not None and scope("env", relative):
                lines = path.read_text().splitlines()
                details[4] = None
                details[1] = stat.S_IFREG | 0o600  # installer normalizes permission on .env
                details.append([line for line in lines if not scope("key", line.partition("=")[0].strip())])
            elif stat.S_ISREG(item.st_mode) and first == relative:
                with path.open("rb") as stream:
                    details.append(file_sha256(stream))
        digest.update(json.dumps(details, separators=(",", ":")).encode("ascii"))
        digest.update(b"\n")
    require(all(seen == count for _, seen, count in links.values()), "data tree has an external hardlink")
    return digest.hexdigest()


def install_scope(root, stamp, config="devflow/config.json"):
    """Return a closed set of installer-managed paths and dotenv keys."""
    policy = json.loads((root / KIT / "roles.json").read_text())
    roles = set(policy["roles"]) - {"default"}
    require(all(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", role) for role in roles),
            "invalid installer profile name")
    role_files = {"SOUL.md", "config.yaml", "profile.yaml", "shell-hooks-allowlist.json", "cron/jobs.json",
                  ".skills_prompt_snapshot.json"}
    homes = {".", *(f"profiles/{role}" for role in roles)}
    site_path = real_path(root, config, stat.S_ISREG, optional=True)
    site = json.loads(site_path.read_text()) if site_path is not None else {}
    obsolete = policy["obsolete_skills"]
    keys = {"GH_CONFIG_DIR", "GIT_CONFIG_GLOBAL", "DEVFLOW_ROOT", "DEVFLOW_HERMES_DATA", "DEVFLOW_CONFIG",
            "DEVFLOW_HERMES_PY", "DEVFLOW_HERMES_BIN", "GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
            "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL", "DEVFLOW_CODEX_BIN", "DEVFLOW_CODEX_HOME"}
    keys.update(policy["common_env"])
    keys.update(policy["worker_env"])
    exact = {str(PurePosixPath(home) / file) for home in homes for file in role_files}
    envs = {str(PurePosixPath(home) / ".env") for home in homes}
    exact.update((".local/bin/devflow", "profiles/developer/codex/AGENTS.md"))
    exact.update(name for name in ("devflow/state", "devflow/runner", "devflow/runner/requests",
                                   "devflow/runner/status") if not (root / name).exists())
    prefixes = {"devflow/roles", "devflow/vendor/mattpocock-skills"}
    for home in homes:
        role = home.rsplit("/", 1)[-1] if home != "." else "default"
        exact.update(str(PurePosixPath(home) / "plugins" / name)
                     for name in ("pstack", *site.get("profiles", {}).get(role, {}).get("plugins", []))
                     if re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", name))
        for pattern in obsolete["root" if home == "." else "profiles"]:
            entries = (root / home / "skills").rglob(pattern) if home == "." else (root / home / "skills").glob(pattern)
            for entry in entries:
                if home == "." and not (entry / "SKILL.md").exists():
                    continue
                prefixes.add(str(entry.relative_to(root)))
    codex = PurePosixPath("profiles/developer/codex/skills")
    for pattern in obsolete["codex"]:
        prefixes.update(str(entry.relative_to(root)) for entry in (root / codex).glob(pattern))
    for name in policy["roles"]["developer"]["codex_skills"]:
        prefixes.add(str(codex / name))
    prefixes.add(f"devflow-backup/{stamp}")
    require(not (root / "devflow-backup" / stamp).exists(), "installer backup slot already exists")
    parents = {str(parent) for path in exact | prefixes | envs for parent in PurePosixPath(path).parents}
    exact.update(parent for parent in parents if not (root / parent).exists())
    return {kind: sorted(values) for kind, values in (
        ("key", keys), ("env", envs), ("parent", parents), ("allow", exact), ("prefix", prefixes))}


def scope_fingerprint(root, policy):
    def select(kind, name):
        return name in policy[kind] or (kind == "allow" and any(
            name == prefix or name.startswith(prefix + "/") for prefix in policy["prefix"]))
    return fingerprint(root, scope=select)


def check_space(source, destination_parent, source_bytes):
    size = inodes = 0
    for _, item in tree_entries(source):
        size += max(item.st_blocks * 512, item.st_size)
        inodes += 1
    free = os.statvfs(destination_parent)
    # Allow an independent full copy and up to another tree's worth of installer backups.
    need = 2 * size + source_bytes + 512 * 1024**2
    require(free.f_bavail * free.f_frsize >= need and free.f_favail >= 2 * inodes + 4096,
            "insufficient free blocks or inodes for the staged copy and backups")


def copy_archive(args, progress, offset, timeout):
    try:
        command("archive-preserving filesystem copy", args, timeout=timeout)
    except CommandFailure as error:
        progress.write_text(f"archive-copy {offset} {error.result}\n", encoding="ascii")
        raise


def copy_failure_summary(stage, elapsed):
    match = re.fullmatch(
        rb"(capacity|source-fingerprint|archive-copy|copy-fingerprint|remove-stale-sockets|complete)"
        rb" ([0-9]{1,8})(?: (timeout|spawn-error|exit-code=-?[0-9]{1,8}))?\n", stage)
    if not match or (match[3] and match[1] != b"archive-copy"):
        return "filesystem copy did not report a valid phase"
    phase, offset, result = (field.decode("ascii") if field else "" for field in match.groups())
    detail = f" ({result})" if result else ""
    return f"copy phase {phase} entered at +{offset}s; failed at +{elapsed}s{detail}"


def copy_data(source, destination, source_bytes, archive_timeout, *, progress_path=None):
    started = time.monotonic()
    progress = Path(progress_path) if progress_path is not None else destination.with_name(f".{destination.name}.copy-phase")

    def enter(phase):
        progress.write_text(f"{phase} {int(time.monotonic() - started)}\n", encoding="ascii")

    enter("capacity")
    check_space(source, destination if destination.exists() else destination.parent, source_bytes)
    enter("source-fingerprint")
    before = fingerprint(source)
    offset = int(time.monotonic() - started)
    progress.write_text(f"archive-copy {offset}\n", encoding="ascii")
    # When destination is a pre-created mountpoint (same-parent sibling staging dir), copy source/. into it
    # so root ownership, mode, xattrs and mtime are preserved without mounting the live data parent dir.
    if destination.is_dir():
        require(not any(destination.iterdir()), "staged data destination is not empty")
        cp_source = f"{source}/."
    else:
        cp_source = source
    copy_archive([CP, "-a", "--one-file-system", "--reflink=never", "--sparse=always",
                  "--", cp_source, destination], progress, offset, archive_timeout)
    enter("copy-fingerprint")
    require(fingerprint(destination) == before, "staged data does not match stopped controller data")
    enter("remove-stale-sockets")
    # A socket has no persistent payload. Retain the original inode for
    # rollback, but let the new controller create fresh endpoints.
    for path, item in tree_entries(destination):
        if stat.S_ISSOCK(item.st_mode):
            path.unlink()
    enter("complete")
    return before

def real_path(root, relative, kind, *, optional=False):
    path = root
    parts = PurePosixPath(relative).parts
    require(parts and not PurePosixPath(relative).is_absolute() and not {"..", "."}.intersection(parts),
            "unsafe relative kit path")
    for index, part in enumerate(parts):
        path /= part
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            if optional:
                return None
            raise RolloutError("required kit path is missing") from None
        test = kind if index == len(parts) - 1 else stat.S_ISDIR
        require(test(mode), "kit path is not a real directory or regular file")
    return path


def cli_digest(data):
    cli = real_path(data, CLI, stat.S_ISREG)
    require(cli.stat().st_mode & 0o111, "installed CLI is not executable")
    with cli.open("rb") as stream:
        return file_sha256(stream)


def source_path(value, config):
    path = PurePosixPath(value)
    require(str(path) == value and not path.is_absolute() and len(path.parts) > 0 and not
            {"..", ".git"}.intersection(part.casefold() for part in path.parts), "invalid Git kit path")
    require(path.parts[0] not in RUNTIME_ONLY and (not config or not
            (path == config or config in path.parents or path in config.parents)),
            "Git source supplies a reserved runtime path")
    return path


def replace_kit(data, archive, config, uid, gid):
    old = real_path(data, KIT, stat.S_ISDIR)
    config = PurePosixPath(config) if config else None
    with tempfile.TemporaryDirectory(prefix=".kit-source-", dir=data) as workspace:
        workspace = Path(workspace)
        new = workspace / "candidate"
        new.mkdir()
        with tarfile.open(archive, "r:") as payload:
            for member in payload:
                name = source_path(member.name, config)
                require(member.isreg() and member.mode in (0o644, 0o755), "unsupported Git kit member")
                target = new / name
                target.parent.mkdir(parents=True, exist_ok=True)
                with payload.extractfile(member) as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst)
                target.chmod(member.mode)
        for current, _, files in os.walk(new):
            os.chown(current, uid, gid)
            for name in files:
                os.chown(Path(current) / name, uid, gid)
        keep = [(path, stat.S_ISDIR, True) for path in PRESERVE]
        keep.append((Path(DEFAULT_CONFIG.name), stat.S_ISREG, True))
        if config and config != Path(DEFAULT_CONFIG.name):
            keep.append((config, stat.S_ISREG, False))
        found = [(path, real_path(old, path, kind, optional=optional)) for path, kind, optional in keep]
        for path, existing in found:
            if existing is None:
                continue
            target = new / path
            target.parent.mkdir(parents=True, exist_ok=True)
            # New parents contain approved runtime paths and must be writable by the installer.
            for parent in target.parents:
                if parent == new:
                    break
                os.chown(parent, uid, gid)
            os.rename(existing, target)
        os.rename(old, workspace / "retired")
        os.rename(new, old)


@dataclass(frozen=True)
class FilesystemBudget:
    archive: int
    verify: int

    @property
    def copy_stage(self):
        # One archive operation, two fingerprints, and capacity/socket walks.
        return self.archive + 2 * self.verify + 120

    @classmethod
    def load(cls, env):
        def duration(name):
            value = env.get(name, "")
            require(re.fullmatch(r"[1-9][0-9]{0,3}", value), f"set {name} in seconds")
            return int(value)

        budget = cls(duration("KIT_ARCHIVE_COPY_SECONDS"), duration("KIT_TREE_VERIFY_SECONDS"))
        # Four further filesystem phases plus reserve for fetch, installer,
        # Docker operations and cutover. systemd still caps stalled host I/O.
        require(budget.copy_stage + 4 * budget.verify + 40 * 60 <= 180 * 60,
                "normal rollout budget exceeds 180 minutes")
        # Recovery can fingerprint the retained original and discard the
        # failed candidate; leave ten minutes for restart and readback.
        require(2 * budget.verify + 10 * 60 <= 40 * 60,
                "recovery budget exceeds 40 minutes")
        return budget


@dataclass(frozen=True)
class Settings:
    repository: str
    container: str
    data: Path
    host: str
    user: str
    python: Path
    config: Path
    port: int
    health_path: str

    @classmethod
    def load(cls):
        environ = os.environ
        repo = environ.get("KIT_REPOSITORY", "")
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}", repo)
                and repo.split("/")[1] not in {".", ".."}, "invalid KIT_REPOSITORY")
        container = environ.get("KIT_CONTAINER", "")
        require(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}", container), "invalid KIT_CONTAINER")
        data = path_setting("KIT_DATA_PATH", environ.get("KIT_DATA_PATH", ""))
        host = environ.get("KIT_DOCKER_HOST", "")
        require(host == f"unix:///run/user/{os.geteuid()}/docker.sock" and os.geteuid() > 0,
                "KIT_DOCKER_HOST must be the current non-root owner's local socket")
        socket = Path(host.removeprefix("unix://")).lstat()
        require(stat.S_ISSOCK(socket.st_mode) and socket.st_uid == os.geteuid(), "Docker socket owner differs")
        user = environ.get("KIT_CONTAINER_USER", "")
        require(re.fullmatch(r"(?:[a-z_][a-z0-9_-]{0,31}|[1-9][0-9]{0,9})", user) and user != "root",
                "invalid non-root KIT_CONTAINER_USER")
        python = path_setting("KIT_HERMES_PY", environ.get("KIT_HERMES_PY", ""))
        config = path_setting("KIT_DEVFLOW_CONFIG", environ.get("KIT_DEVFLOW_CONFIG", str(DATA / DEFAULT_CONFIG)))
        require(DATA in config.parents and config != DATA / KIT, "KIT_DEVFLOW_CONFIG must be inside /opt/data")
        if config.is_relative_to(DATA / KIT) and config != DATA / DEFAULT_CONFIG:
            relative = config.relative_to(DATA / KIT)
            require(relative.parts[0] not in RUNTIME_ONLY, "KIT_DEVFLOW_CONFIG conflicts with kit runtime paths")
        raw_health_url = environ.get("KIT_HEALTH_URL", "")
        url = urlsplit(raw_health_url)
        port = url.port
        require(port and url.scheme == "http" and url.netloc == f"127.0.0.1:{port}" and
                len(url.path) <= 256 and re.fullmatch(r"/[a-zA-Z0-9/_\-.]*", url.path) and
                url.geturl() == raw_health_url and not url.query and not url.fragment,
                "KIT_HEALTH_URL must be a concrete loopback HTTP endpoint")
        return cls(repo, container, data, host, user, python, config, port, url.path)

    @property
    def explicit_config(self):
        return self.config != DATA / DEFAULT_CONFIG

    @property
    def config_in_kit(self):
        return self.config.relative_to(DATA / KIT) if self.config.is_relative_to(DATA / KIT) else None


def public_git_env(home):
    return {"PATH": "/usr/bin:/bin", "HOME": str(home), "XDG_CONFIG_HOME": str(home),
            "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_TERMINAL_PROMPT": "0",
            "GIT_ALLOW_PROTOCOL": "https", "LC_ALL": "C"}


def public_remote(settings):
    return f"https://github.com/{settings.repository}.git"


def check_default_tip(settings, sha, empty):
    response = command("recheck public default branch tip", [GIT, "-C", empty, "-c", "credential.helper=",
                       "-c", "http.followRedirects=false", "ls-remote",
                       "--symref", "--exit-code", public_remote(settings), "HEAD"],
                       env=dict(public_git_env(empty), GIT_CEILING_DIRECTORIES=str(empty.parent)), timeout=45).splitlines()
    require(len(response) == 2 and response[0].startswith(b"ref: refs/heads/") and
            response[0].endswith(b"\tHEAD") and response[1] == sha.encode() + b"\tHEAD",
            "authorized commit is no longer the public default branch tip")


def fetch_source(settings, sha, workspace):
    """Create the source tar from Git blobs, not a working tree, export filter or runner artifact."""
    gitdir = workspace / "objects"
    empty = workspace / "empty"
    empty.mkdir(mode=0o700)
    check_default_tip(settings, sha, empty)
    env = public_git_env(empty)
    command("initialize isolated Git repository", [GIT, "init", "--bare", "--template=", gitdir], env=env)
    git = [GIT, "--git-dir", gitdir, "-c", "credential.helper=", "-c", "transfer.fsckObjects=true",
           "-c", "http.followRedirects=false"]
    command("fetch authorized public commit", [*git, "fetch", "--no-tags", "--no-recurse-submodules", "--depth=1",
            public_remote(settings), sha], env=env, timeout=180)
    resolved = command("verify fetched commit", [*git, "rev-parse", "--verify", "FETCH_HEAD^{commit}"], env=env)
    require(resolved.strip() == sha.encode(), "public Git commit differs from authorization")
    return archive_commit(git, env, sha, workspace / "source.tar", settings.config_in_kit)


def archive_commit(git, env, sha, archive, config):
    entries = command("read authorized kit tree", [*git, "ls-tree", "-r", "-z", "-l", sha, "--", KIT], env=env)
    blobs = []
    paths = set()
    cli_sha = None
    size = 0
    for entry in entries.rstrip(b"\0").split(b"\0"):
        require(entry and b"\t" in entry, "authorized commit contains no kit")
        meta, raw_name = entry.split(b"\t", 1)
        mode, typ, oid, length = meta.split()
        path = source_path(raw_name.decode("utf-8").removeprefix("devflow/"), config)
        require(raw_name.startswith(b"devflow/") and typ == b"blob" and mode in {b"100644", b"100755"},
                "authorized kit contains links, submodules, or an unsupported Git file type")
        size += int(length)
        require(size <= 64 * 1024**2, "authorized kit exceeds source size limit")
        paths.add(path)
        blobs.append((path, oid, length, int(mode, 8) & 0o777))
    require({PurePosixPath("bin/devflow"), PurePosixPath("install.py"), PurePosixPath("roles.json")}.issubset(paths),
            "authorized commit does not contain the complete kit entry points")
    with subprocess.Popen([*git, "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL, env=env) as gitcat, tarfile.open(archive, "w") as payload:
        try:
            for path, oid, length, mode in blobs:
                gitcat.stdin.write(oid + b"\n")
                gitcat.stdin.flush()
                require(gitcat.stdout.readline().split() == [oid, b"blob", length], "unexpected Git blob")
                info = tarfile.TarInfo(str(path))
                info.size = int(length)
                info.mode = mode
                if info.name == "bin/devflow":
                    require(info.mode == 0o755, "authorized CLI is not executable")
                    content = gitcat.stdout.read(info.size)
                    cli_sha = hashlib.sha256(content).hexdigest()
                    payload.addfile(info, io.BytesIO(content))
                else:
                    payload.addfile(info, gitcat.stdout)
                require(gitcat.stdout.read(1) == b"\n", "truncated Git blob")
            gitcat.stdin.close()
            require(gitcat.wait(timeout=30) == 0, "Git blob export failed")
        finally:
            if gitcat.poll() is None:
                gitcat.kill()
    return archive, cli_sha


def mount_entries():
    for line in Path("/proc/self/mountinfo").read_text().splitlines():
        before, after = line.split(" - ", 1)
        mount = Path(re.sub(r"\\([0-7]{3})", lambda m: chr(int(m[1], 8)), before.split()[4]))
        yield mount, after.split()[0]


def child_operation(args):
    mode, *args = args
    if mode == "--fs-plan":
        source, stage, size, inode, config, sdk_path = args
        require(Path(source).stat().st_ino == int(inode), "sidecar bind does not identify original data")
        if config:
            config_path = Path(config).relative_to(DATA)
            real_path(Path(source), config_path, stat.S_ISREG, optional=config_path == DEFAULT_CONFIG)
        check_space(Path(source), Path(stage), int(size))
        command("check filesystem copy tool", [CP, "--version"])
        require(os.access("/usr/bin/env", os.X_OK) and
                all(shutil.which(tool, path=sdk_path) for tool in ("git", "gh", "hermes", "codex", "tar", "flock")),
                "the local controller image does not provide the required SDK tools")
        return None
    if mode == "--fs-copy":
        source, stage, size, old_cli, archive_timeout, *rest = args
        require(cli_digest(Path(source)) == old_cli, "stopped controller CLI differs from knownhealthy authorization")
        progress_path = rest[0] if rest else None
        return copy_data(Path(source), Path(stage), int(size), int(archive_timeout), progress_path=progress_path)
    if mode == "--fs-fingerprint":
        return fingerprint(Path(args[0]))
    if mode == "--fs-scope-plan":
        root, stamp, config = args
        root = Path(root)
        scope = install_scope(root, stamp, config)
        return {"policy": scope, "digest": scope_fingerprint(root, scope)}
    if mode == "--fs-scope-verify":
        root, record = args
        baseline = json.loads(Path(record).read_text())
        require(scope_fingerprint(Path(root), baseline["policy"]) == baseline["digest"],
                "installer changed data outside its approved write scope")
        return None
    if mode == "--fs-kit":
        data, archive, config, uid, gid, source = args
        require(SHA.fullmatch(source), "invalid kit source receipt")
        root = Path(data)
        replace_kit(root, Path(archive), config, int(uid), int(gid))
        with (root / SOURCE_RECEIPT).open("x", encoding="ascii") as receipt:
            receipt.write(source + "\n")
            os.fchown(receipt.fileno(), int(uid), int(gid))
        return None
    if mode == "--fs-discard":
        path = Path(args[0])
        if path.is_dir():
            for child in list(path.iterdir()):
                if child.is_dir() and not child.is_symlink():
                    shutil.rmtree(child)
                else:
                    child.unlink()
        elif path.exists():
            path.unlink()
        return None
    if mode == "--fs-readback":
        data = Path(args[0])
        require(not any(data in mount.parents for mount, _ in mount_entries()), "the bind has nested mounts")
        receipt = real_path(data, SOURCE_RECEIPT, stat.S_ISREG, optional=True)
        return {"inode": data.stat().st_ino, "sha": cli_digest(data), "uid": os.geteuid(), "gid": os.getegid(),
                "source": receipt.read_text(encoding="ascii").strip() if receipt is not None else None,
                "path": os.environ.get("PATH", ""), "home": os.environ.get("HOME", "")}
    raise RolloutError("unknown filesystem operation")


INSPECT = ('{"id":{{json .Id}},"name":{{json .Name}},"image":{{json .Image}},"mounts":{{json .Mounts}},'
           '"running":{{json .State.Running}},"status":{{json .State.Status}},"ports":{{json .NetworkSettings.Ports}},'
           '"bindings":{{json .HostConfig.PortBindings}},"userns":{{json .HostConfig.UsernsMode}}}')


class Rollout:
    def __init__(self, settings, source, previous):
        self.settings = settings
        self.source = source
        self.previous = previous
        self.data = settings.data
        self.parent = self.data.parent
        self.pending = self.parent / f".{self.data.name}.kit-rollout.pending"
        self.old_inode = None
        self.old_fingerprint = None
        self.candidate_inode = None
        self.start_attempted = False
        self.workspace = None
        self.script = Path(__file__).read_bytes()
        self.armed = False
        self.maintenance_started = False
        self.succeeded = False
        self.docker_env = {"PATH": "/usr/bin:/bin", "DOCKER_CONFIG": "/nonexistent", "LC_ALL": "C"}

    def docker(self, step, *args, timeout=30, input_bytes=None, capture=True):
        return command(step, [DOCKER, "--host", self.settings.host, *args], timeout=timeout, env=self.docker_env,
                       input_bytes=input_bytes, capture=capture)

    def inspect(self, container):
        return json.loads(self.docker("inspect configured container", "container", "inspect", "--format", INSPECT,
                                      container))

    def watchers(self):
        units = ("devflow-runner-requests.path", "devflow-runner-requests.service")
        state = command("check host request watcher", ["/usr/bin/systemctl", "list-units", "--system",
                        "--all", "--plain", "--no-legend", "--no-pager", *units])
        require(all(line.split()[2] == b"inactive" for line in state.splitlines() if line.strip()),
                "stop the host request watcher for the maintenance window")

    def validate_bind(self, metadata):
        mounts = metadata["mounts"]
        require(metadata["name"] == "/" + self.settings.container and len(mounts) == 1
                and not metadata["userns"], "controller name or mount isolation differs from site binding")
        mount = mounts[0]
        require(mount["Destination"] == str(DATA) and mount["Source"] == str(self.data) and
                mount["Type"] == "bind" and mount["RW"] and mount["Propagation"] in {"rprivate", "private"},
                "controller data is not the configured private read/write bind")
        ports = [key for key, binding in (metadata["bindings"] or {}).items()
                 if key.endswith("/tcp") and binding == [{"HostIp": "127.0.0.1", "HostPort": str(self.settings.port)}]]
        require(len(ports) == 1, "health endpoint does not identify a unique controller loopback port")
        if metadata["running"]:
            require(metadata["ports"].get(ports[0]) == metadata["bindings"][ports[0]],
                    "controller did not publish the configured loopback health port")

    def check_other_mounts(self):
        running = self.docker("list running containers", "container", "ls", "--quiet", "--no-trunc").splitlines()
        for container in running:
            if container.decode() == self.controller_id:
                continue
            other = self.inspect(container.decode())
            for mount in other["mounts"]:
                if mount.get("Source", "").startswith("/"):
                    source = Path(mount["Source"]).resolve()
                    require(not (source.is_relative_to(self.data) or self.data.is_relative_to(source)),
                            "a second running container can access controller data")

    def preflight(self):
        parent_meta = self.parent.stat()
        require(self.parent.resolve(strict=True) == self.parent and self.data.resolve(strict=True) == self.data and
                parent_meta.st_uid == os.geteuid() and not parent_meta.st_mode & 0o022 and
                os.access(self.parent, os.W_OK | os.X_OK), "data parent must be a private writable directory of the Docker owner")
        item = self.data.lstat()
        require(stat.S_ISDIR(item.st_mode) and parent_meta.st_dev == item.st_dev, "data is not a same-filesystem directory")
        fs = []
        for mount, filesystem in mount_entries():
            require(not mount.is_relative_to(self.data), "data path contains a mountpoint and cannot be exchanged")
            if self.parent.is_relative_to(mount):
                fs.append((len(mount.parts), filesystem))
        require(fs and max(fs)[1] == "ext4", "the live and staged directories must be on ext4")
        options = json.loads(self.docker("verify owner rootless Docker", "info", "--format", "{{json .SecurityOptions}}"))
        require("name=rootless" in options, "Docker daemon is not rootless")
        meta = self.inspect(self.settings.container)
        self.validate_bind(meta)
        require(meta["running"] and meta["status"] == "running" and DIGEST.fullmatch(meta["id"]) and
                re.fullmatch(r"sha256:[0-9a-f]{64}", meta["image"]), "configured controller is not a running fixed image")
        self.controller_id, self.image_id = meta["id"], meta["image"]
        implicit_volumes = json.loads(self.docker("inspect SDK image volume declarations", "image", "inspect", "--format",
                                                 "{{json .Config.Volumes}}", self.image_id))
        require(not set(implicit_volumes or {}) - {str(DATA)}, "SDK image declares unisolated volumes")
        self.old_inode = item.st_ino
        self.watchers()
        self.check_other_mounts()
        readback = self.readback(self.old_inode, self.previous)
        self.uid, self.gid = readback["uid"], readback["gid"]
        require(isinstance(self.uid, int) and self.uid > 0 and isinstance(self.gid, int) and self.gid >= 0,
                "configured container user resolves to an invalid identity")
        self.path, self.home = readback["path"], readback["home"]
        path_setting("controller HOME", self.home)
        for entry in self.path.split(":"):
            path_setting("controller PATH", entry)
        self.wait_health(20)

    def current_digest(self):
        meta = self.inspect(self.settings.container)
        self.validate_bind(meta)
        require(meta["running"] and meta["status"] == "running" and DIGEST.fullmatch(meta["id"]) and
                re.fullmatch(r"sha256:[0-9a-f]{64}", meta["image"]), "configured controller is not a running fixed image")
        self.controller_id, self.image_id = meta["id"], meta["image"]
        self.wait_health(20)
        return self.readback(self.data.lstat().st_ino, None)["sha"]

    def readback(self, inode, digest, *, source=None):
        meta = self.inspect(self.controller_id)
        self.validate_bind(meta)
        require(meta["image"] == self.image_id and meta["running"], "original controller image is not running")
        result = json.loads(self.docker("read controller CLI digest and data identity", "exec", "--interactive", "--user",
                                        self.settings.user, self.controller_id, self.settings.python, "-I", "-",
                                        "--fs-readback", DATA, input_bytes=self.script))
        require(result["inode"] == inode and DIGEST.fullmatch(result["sha"]) and
                (digest is None or result["sha"] == digest),
                "controller's mounted data identity or CLI digest differs")
        require(source is None or result["source"] == source, "controller did not read back the installed source revision")
        return result

    def healthy(self):
        link = http.client.HTTPConnection("127.0.0.1", self.settings.port, timeout=3)
        try:
            link.request("GET", self.settings.health_path, headers={"Connection": "close"})
            response = link.getresponse()
            if response.status != 200 or response.headers.get_content_type() != "application/json":
                return False
            body = response.read(4097)
            payload = json.loads(body) if len(body) <= 4096 else None
            return isinstance(payload, dict) and payload.get("ok") is True
        except (OSError, ValueError, http.client.HTTPException):
            return False
        finally:
            link.close()

    def wait_health(self, timeout=90):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.healthy():
                return
            time.sleep(1)
        raise RolloutError("configured controller health did not return HTTP 200 with ok:true")

    def stop(self):
        self.docker("stop selected controller", "stop", "--time", "30", self.controller_id, timeout=60)
        require(not self.inspect(self.controller_id)["running"], "selected controller did not stop")

    def wait_port_down(self):
        end = time.monotonic() + 10
        while time.monotonic() < end:
            try:
                with socket.create_connection(("127.0.0.1", self.settings.port), timeout=1):
                    time.sleep(0.25)
            except ConnectionRefusedError:
                return
        raise RolloutError("loopback health port remains in use with the controller stopped")

    def sidecar(self, step, *args, mounts, installer=False, timeout=30):
        role = "install" if installer else "files"
        name = f"kit-{role}-{self.workspace.name.removeprefix('.kit-rollout-')}"
        flags = ["run", "--name", name, "--pull", "never", "--network",
                 self.network if installer else "none", "--ipc", "private", "--no-healthcheck", "--log-driver", "none",
                 "--security-opt", "no-new-privileges=true", "--read-only", "--cap-drop", "ALL", "--tmpfs",
                 "/tmp:rw,nosuid,nodev,mode=1777", "--workdir", str(DATA) if installer else "/"]
        for src, destination, readonly in mounts:
            flags.extend(("--mount", f"type=bind,source={src},target={destination},bind-recursive=disabled" +
                          (",readonly" if readonly else "")))
        if installer:
            flags.extend(("--user", f"{self.uid}:{self.gid}", "--entrypoint", "/usr/bin/env"))
        else:
            flags.extend(("--interactive", "--user", "0:0", "--entrypoint", self.settings.python))
            for cap in ("CHOWN", "DAC_OVERRIDE", "FOWNER", "FSETID", "SETFCAP"):
                flags.extend(("--cap-add", cap))
        try:
            return self.docker(step, *flags, self.image_id, *args, timeout=timeout,
                               input_bytes=None if installer else self.script, capture=not installer)
        finally:
            remaining = self.docker("verify temporary container has exited", "container", "ls", "--all", "--quiet",
                                    "--filter", f"name=^/{name}$").strip()
            if remaining:
                self.docker("remove temporary container", "container", "rm", "--force", name)

    def files(self, operation, *args, mounts=None, timeout=30):
        result = self.sidecar("filesystem " + operation.removeprefix("--fs-"), "-I", "-", operation, *args,
                              mounts=self.file_mounts if mounts is None else mounts, timeout=timeout)
        return json.loads(result)

    def journal(self, candidate=None):
        values = {"source_sha": self.source, "controller": self.settings.container, "container_id": self.controller_id,
                  "image_id": self.image_id, "live": str(self.data), "retained": str(self.staged),
                  "original_inode": self.old_inode, "original_data_sha256": self.old_fingerprint,
                  "original_cli_sha256": self.previous, "candidate_inode": self.candidate_inode,
                  "candidate_cli_sha256": candidate, "start_attempted": self.start_attempted}
        # Atomic replace rather than truncation; either complete record is useful after an interruption.
        with tempfile.NamedTemporaryFile(mode="w", prefix=".rollout-journal-", dir=self.workspace, delete=False) as temp:
            try:
                json.dump(values, temp)
                temp.write("\n")
                temp.flush()
                os.fsync(temp.fileno())
                os.replace(temp.name, self.pending)
                sync_dir(self.parent)
            finally:
                Path(temp.name).unlink(missing_ok=True)

    def finish_journal(self, *, committed=False):
        signals = (signal.SIGTERM, signal.SIGINT)
        prior = signal.pthread_sigmask(signal.SIG_BLOCK, signals)
        try:
            self.pending.unlink(missing_ok=True)
            sync_dir(self.parent)
            self.armed = False
            if committed:
                self.succeeded = True
                for sig in signals:
                    signal.signal(sig, signal.SIG_IGN)
        finally:
            signal.pthread_sigmask(signal.SIG_SETMASK, prior)

    def _init_staging(self):
        self.workspace = Path(tempfile.mkdtemp(prefix=".kit-rollout-", dir=self.parent))
        self.staged = self.parent / (f".{self.data.name}.kit-staged-" + self.workspace.name.removeprefix(".kit-rollout-"))
        self.staged.mkdir(mode=0o700)
        self.network = "kit-install-" + self.workspace.name.removeprefix(".kit-rollout-")
        self.file_mounts = ((self.data, DATA, True), (self.staged, "/kit-staged", False), (self.workspace, "/kit-stage", False))
        self.stage_mounts = ((self.staged, "/kit-staged", False), (self.workspace, "/kit-stage", False))

    def perform(self):
        self.preflight()
        self._init_staging()
        first = self.workspace / "probe1"
        second = self.workspace / "probe2"
        first.mkdir()
        second.mkdir()
        atomic_exchange(first, second)
        first.rmdir()
        second.rmdir()
        archive, cli_sha = fetch_source(self.settings, self.source, self.workspace)
        self.files("--fs-plan", DATA, "/kit-stage", str(archive.stat().st_size), str(self.old_inode),
                   self.settings.config, self.path, timeout=self.fs_budget.verify)
        try:
            self.docker("create isolated installer bridge", "network", "create", "--driver", "bridge", self.network)
            self.watchers()
            self.check_other_mounts()
            self.readback(self.old_inode, self.previous)
            self.armed = True
            self.journal()
            self.maintenance_started = True
            self.stop()
            self.wait_port_down()
            copy_started = time.monotonic()
            try:
                self.old_fingerprint = self.files("--fs-copy", DATA, "/kit-staged", str(archive.stat().st_size),
                                                   self.previous, str(self.fs_budget.archive),
                                                   "/kit-stage/.data.copy-phase",
                                                   timeout=self.fs_budget.copy_stage)
            except RolloutError:
                try:
                    with (self.workspace / ".data.copy-phase").open("rb") as progress:
                        stage = progress.read(96)
                except OSError:
                    stage = b""
                print("kit rollout: " + copy_failure_summary(stage, int(time.monotonic() - copy_started)),
                      file=sys.stderr)
                raise
            self.candidate_inode = self.staged.stat().st_ino
            self.journal(cli_sha)
            self.files("--fs-kit", "/kit-staged", "/kit-stage/source.tar",
                       str(self.settings.config_in_kit or ""), str(self.uid), str(self.gid), self.source,
                       mounts=self.stage_mounts, timeout=LONG)
            stamp = time.strftime("%Y%m%dT%H%M%S", time.gmtime())
            scope = self.files("--fs-scope-plan", "/kit-staged", stamp, self.settings.config.relative_to(DATA),
                               mounts=self.stage_mounts, timeout=self.fs_budget.verify)
            (self.workspace / "install-scope.json").write_text(json.dumps(scope), encoding="utf-8")
            env = ["-i", f"PATH={self.path}", f"HOME={self.home}", f"HERMES_HOME={DATA}",
                   f"DEVFLOW_HERMES_DATA={DATA}", f"DEVFLOW_ROOT={DATA / KIT}", "DBUS_SESSION_BUS_ADDRESS=disabled:",
                   "GIT_CONFIG_NOSYSTEM=1", "GIT_CONFIG_GLOBAL=/dev/null", "GIT_TERMINAL_PROMPT=0",
                   "PYTHONDONTWRITEBYTECODE=1", f"DEVFLOW_INSTALL_STAMP={stamp}"]
            if self.settings.explicit_config:
                env.append(f"DEVFLOW_CONFIG={self.settings.config}")
            self.sidecar("run real SDK installer", *env, self.settings.python, DATA / KIT / "install.py",
                         mounts=((self.staged, DATA, False),), installer=True, timeout=LONG)
            self.files("--fs-scope-verify", "/kit-staged", "/kit-stage/install-scope.json",
                       mounts=self.stage_mounts, timeout=self.fs_budget.verify)
        finally:
            network = self.docker("verify isolated installer bridge", "network", "ls", "--quiet",
                                  "--filter", f"name=^{self.network}$").strip()
            if network:
                self.docker("remove isolated installer bridge", "network", "rm", self.network)
        self.watchers()
        self.check_other_mounts()
        require(not self.inspect(self.controller_id)["running"] and self.data.lstat().st_ino == self.old_inode,
                "controller did not stay quiescent on its original data")
        require(self.files("--fs-fingerprint", DATA, timeout=self.fs_budget.verify) == self.old_fingerprint,
                "knownhealthy data changed during maintenance")
        readback = self.files("--fs-readback", "/kit-staged", mounts=self.stage_mounts)
        require(readback["inode"] == self.candidate_inode and readback["sha"] == cli_sha and readback["source"] == self.source,
                "staged installed kit does not match authorized source")
        check_default_tip(self.settings, self.source, self.workspace / "empty")
        sync_dir(self.parent, filesystem=True)
        atomic_exchange(self.data, self.staged)
        sync_dir(self.parent)
        require(self.data.stat().st_ino == self.candidate_inode and self.staged.stat().st_ino == self.old_inode,
                "atomic exchange did not retain the original tree")
        # Docker start can succeed even if its API call errors or times out.
        # Once attempted, this tree is authoritative for any new writes.
        self.start_attempted = True
        self.journal(cli_sha)
        self.docker("start selected controller", "start", self.controller_id, timeout=60)
        self.wait_health()
        self.readback(self.candidate_inode, cli_sha, source=self.source)
        self.finish_journal(committed=True)
        return {"source_sha": self.source, "previous_cli_sha256": self.previous, "cli_sha256": cli_sha,
                "controller": self.settings.container, "image_id": self.image_id,
                "recovery": {"data_path": str(self.staged), "data_sha256": self.old_fingerprint, "verified": True}}

    def recover(self):
        if not self.armed:
            return
        if not self.maintenance_started:
            self.finish_journal()
            return
        require(not self.start_attempted, "startup attempted; retain current data and reconcile without snapshot rollback")
        inode = self.data.lstat().st_ino
        if self.candidate_inode and inode == self.candidate_inode:
            require(self.staged.lstat().st_ino == self.old_inode, "original data is not at the recorded recovery path")
            if self.inspect(self.controller_id)["running"]:
                self.stop()
            if self.old_fingerprint:
                require(self.files("--fs-fingerprint", "/kit-staged",
                                   mounts=((self.staged, "/kit-staged", True),),
                                   timeout=self.fs_budget.verify) == self.old_fingerprint,
                        "retained original data no longer matches knownhealthy fingerprint")
            atomic_exchange(self.data, self.staged)
            sync_dir(self.parent)
        require(self.data.lstat().st_ino == self.old_inode, "cannot locate original controller data")
        if not self.inspect(self.controller_id)["running"]:
            self.docker("restart original controller", "start", self.controller_id, timeout=60)
        self.wait_health()
        self.readback(self.old_inode, self.previous)
        self.finish_journal()

    def cleanup(self):
        if self.workspace is None or self.armed:
            return
        if not self.succeeded and self.staged.exists():
            self.files("--fs-discard", "/kit-staged",
                       mounts=((self.staged, "/kit-staged", False),),
                       timeout=self.fs_budget.verify)
            self.staged.rmdir()
        shutil.rmtree(self.workspace)
    def run(self):
        self.fs_budget = FilesystemBudget.load(os.environ)
        lock = self.parent / f".{self.data.name}.kit-rollout.lock"
        fd = os.open(lock, os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise RolloutError("a host rollout is already in progress") from None
            require(not self.pending.exists() and not self.pending.is_symlink(),
                    "unresolved rollout journal: reconcile current and retained data before another deployment")
            try:
                receipt = self.perform()
            except BaseException:
                signal.signal(signal.SIGTERM, signal.SIG_IGN)
                signal.signal(signal.SIGINT, signal.SIG_IGN)
                try:
                    self.recover()
                except Exception as recovery:
                    raise RolloutError("automatic recovery incomplete; preserve and reconcile the pending journal") from recovery
                if self.maintenance_started:
                    print("kit rollout: original controller data and health verified after recovery", file=sys.stderr)
                raise
            finally:
                try:
                    self.cleanup()
                except Exception:
                    print("kit rollout: private workspace cleanup failed", file=sys.stderr)
            return receipt
        finally:
            os.close(fd)


def interrupt(_signum, _frame):
    raise RolloutError("interrupted rollout")


def main():
    os.umask(0o077)
    try:
        args = sys.argv[1:]
        if args and args[0].startswith("--fs-"):
            result = child_operation(args)
        elif args == ["--read-current"]:
            print(Rollout(Settings.load(), None, None).current_digest())
            return 0
        else:
            require(len(args) == 2 and SHA.fullmatch(args[0]) and DIGEST.fullmatch(args[1]),
                    "expected a full authorized commit SHA and knownhealthy CLI SHA-256")
            signal.signal(signal.SIGTERM, interrupt)
            signal.signal(signal.SIGINT, interrupt)
            result = Rollout(Settings.load(), *args).run()
        print(json.dumps(result, separators=(",", ":")))
        return 0
    except RolloutError as error:
        print(f"kit rollout: {error}", file=sys.stderr)
    except Exception:
        print("kit rollout: unsupported environment or operation failed", file=sys.stderr)
    return 1


if __name__ == "__main__":
    sys.exit(main())
