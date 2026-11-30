#!/usr/bin/python3
"""Single-request kit deployment broker (systemd Accept=yes, socket stdio)."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import fcntl
import http.client
import json
import os
from pathlib import Path
import re
import runpy
import socket
import sqlite3
import stat
import struct
import subprocess
import sys
import time
from urllib import request
from urllib.parse import quote, urlencode

import jwt


ISSUER = "https://token.actions.githubusercontent.com"
JWKS_URL = ISSUER + "/.well-known/jwks"
API = "https://api.github.com"
WORKFLOW = ".github/workflows/deploy-devflow-kit.yml"
MAX_REQUEST = 16 * 1024
MAX_RESPONSE = 4096
IO_TIMEOUT = 5
UPSTREAM_LIMIT = 256 * 1024
ROLLOUT = Path(__file__).resolve().with_name("kit-rollout.py")
SHA = re.compile(r"[0-9a-f]{40}")
DIGEST = re.compile(r"[0-9a-f]{64}")
TOKEN = re.compile(r"[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+\.[A-Za-z0-9_-]+")
ID = re.compile(r"[1-9][0-9]{0,17}")
IDENTIFIER = re.compile(r"[!-~]{1,128}")
CONTAINER = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,127}")
REQUIRED_CLAIMS = ("iss", "aud", "sub", "exp", "iat", "nbf", "jti", "repository",
                   "repository_id", "repository_owner_id", "ref", "sha", "workflow_ref",
                   "workflow_sha", "environment", "event_name", "run_attempt", "run_id", "run_number")


class Rejected(Exception):
    def __init__(self, code):
        super().__init__(code)
        self.code = code


@dataclass(frozen=True)
class Config:
    repository: str
    repository_id: str
    owner_id: str
    branch: str
    environment: str
    audience: str
    state_dir: Path
    container: str
    dispatch_actor_id: int

    @property
    def ref(self):
        return f"refs/heads/{self.branch}"

    @property
    def subject(self):
        owner, repo = self.repository.split("/")
        environment = self.environment.replace(":", "%3A")
        return f"repo:{owner}@{self.owner_id}/{repo}@{self.repository_id}:environment:{environment}"


@dataclass(frozen=True)
class Grant:
    sha: str
    run_id: str
    run_number: int
    jti: str
    expires_at: int


def matches(pattern, value):
    return isinstance(value, str) and pattern.fullmatch(value) is not None


def read_config(env):
    def setting(name, limit):
        value = env.get(f"KIT_{name}", "")
        if not (0 < len(value) <= limit and value == value.strip() and value.isprintable()):
            raise Rejected("misconfigured")
        return value

    repo = setting("REPOSITORY", 140)
    if (not re.fullmatch(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9_.-]{1,100}", repo)
            or repo.split("/")[1] in (".", "..")):
        raise Rejected("misconfigured")
    repo_id = setting("REPOSITORY_ID", 18)
    owner_id = setting("REPOSITORY_OWNER_ID", 18)
    actor_id = setting("DISPATCH_ACTOR_ID", 18)
    branch = setting("DEFAULT_BRANCH", 250)
    if (not matches(ID, repo_id) or not matches(ID, owner_id) or not matches(ID, actor_id)
            or branch == "@" or branch.startswith("-") or branch.endswith(".")
            or ".." in branch or "@{" in branch or re.search(r"[\s~^:?*\[\\]", branch)
            or any(not part or part.startswith(".") or part.endswith(".lock") for part in branch.split("/"))):
        raise Rejected("misconfigured")
    state = Path(setting("STATE_DIR", 4096))
    container = setting("CONTAINER", 128)
    if not state.is_absolute() or ".." in state.parts or not matches(CONTAINER, container):
        raise Rejected("misconfigured")
    return Config(repo, repo_id, owner_id, branch, setting("ENVIRONMENT", 255),
                  setting("OIDC_AUDIENCE", 1024), state, container, int(actor_id))


def json_object(pairs):
    obj = {}
    for name, value in pairs:
        if name in obj:
            raise ValueError("duplicate JSON key")
        obj[name] = value
    return obj


def load_json(body):
    return json.loads(body.decode("utf-8"), object_pairs_hook=json_object)


def read_request(conn):
    deadline = time.monotonic() + IO_TIMEOUT
    line = bytearray()
    try:
        while len(line) < MAX_REQUEST:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise Rejected("request_timeout")
            conn.settimeout(remaining)
            chunk = conn.recv(min(4096, MAX_REQUEST - len(line)))
            if not chunk:
                break
            end = chunk.find(b"\n")
            if end == -1:
                line.extend(chunk)
                continue
            line.extend(chunk[:end])
            data = load_json(line)
            if (isinstance(data, dict) and data.keys() == {"token", "expected_current_cli_sha256"}
                    and matches(TOKEN, data["token"]) and matches(DIGEST, data["expected_current_cli_sha256"])):
                return data["token"], data["expected_current_cli_sha256"]
            break
    except TimeoutError:
        raise Rejected("request_timeout") from None
    except (OSError, ValueError, RecursionError):
        pass
    raise Rejected("invalid_request")


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def public_json(url, *, version=None):
    # This client never sends the job token or GitHub credentials to either endpoint.
    opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
    req = request.Request(url, headers={"Accept": "application/json", "User-Agent": "devflow-kit-broker",
                                        "Cache-Control": "no-cache"})
    if version is not None:
        req.add_header("X-GitHub-Api-Version", version)
    try:
        with opener.open(req, timeout=IO_TIMEOUT) as response:
            body = response.read(UPSTREAM_LIMIT + 1)
        if len(body) > UPSTREAM_LIMIT:
            raise Rejected("github_unavailable")
        return load_json(body)
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise Rejected("github_unavailable") from None


def token_key_id(token):
    try:
        header = jwt.get_unverified_header(token)
    except (jwt.InvalidTokenError, ValueError, RecursionError):
        raise Rejected("unauthorized") from None
    if header.get("alg") != "RS256" or not matches(IDENTIFIER, header.get("kid")):
        raise Rejected("unauthorized")
    return header["kid"]


def authorize(token, config, jwks=None):
    kid = token_key_id(token)
    if jwks is None:
        jwks = public_json(JWKS_URL)
    if not isinstance(jwks, dict) or not isinstance(jwks.get("keys"), list):
        raise Rejected("github_unavailable")
    keys = [key for key in jwks["keys"] if isinstance(key, dict) and key.get("kid") == kid]
    if not keys:
        raise Rejected("unauthorized")
    if len(keys) != 1:
        raise Rejected("github_unavailable")
    key = keys[0]
    if key.get("kty") != "RSA" or key.get("use") not in (None, "sig") or key.get("alg") not in (None, "RS256"):
        raise Rejected("unauthorized")
    try:
        public_key = jwt.PyJWK.from_dict(key, algorithm="RS256").key
    except (jwt.PyJWTError, KeyError, TypeError, ValueError):
        raise Rejected("github_unavailable") from None
    try:
        claims = jwt.decode(token, public_key, algorithms=["RS256"], issuer=ISSUER, audience=config.audience,
                            options={"require": REQUIRED_CLAIMS, "verify_exp": True, "verify_nbf": True,
                                     "verify_iat": True})
    except (jwt.InvalidTokenError, TypeError, ValueError, OverflowError, RecursionError):
        raise Rejected("unauthorized") from None
    exact = {"aud": config.audience, "repository": config.repository, "repository_id": config.repository_id,
             "repository_owner_id": config.owner_id, "ref": config.ref,
             "workflow_ref": f"{config.repository}/{WORKFLOW}@{config.ref}",
             "environment": config.environment, "sub": config.subject,
             "event_name": "workflow_dispatch", "run_attempt": "1"}
    if (any(claims[name] != expected for name, expected in exact.items())
            or any(type(claims[name]) is not int for name in ("iat", "nbf", "exp"))
            or not (0 < claims["iat"] < claims["exp"] and 0 < claims["nbf"] < claims["exp"])
            or claims["iat"] > time.time()
            or not matches(SHA, claims["sha"]) or claims["workflow_sha"] != claims["sha"]
            or not matches(ID, claims["run_id"]) or not matches(ID, claims["run_number"])
            or not matches(IDENTIFIER, claims["jti"])):
        raise Rejected("unauthorized")
    return Grant(claims["sha"], claims["run_id"], int(claims["run_number"]), claims["jti"], claims["exp"])


def require_current_tip(config, sha):
    repo_url = f"{API}/repos/{config.repository}"
    repo = public_json(repo_url)
    if (not isinstance(repo, dict) or repo.get("full_name") != config.repository
            or repo.get("id") != int(config.repository_id) or not isinstance(repo.get("owner"), dict)
            or repo["owner"].get("id") != int(config.owner_id) or repo.get("private") is not False
            or repo.get("default_branch") != config.branch):
        raise Rejected("repository_binding_changed")
    # List commits with no ref: GitHub resolves the actual current default branch.
    commits = public_json(repo_url + "/commits?per_page=1")
    if (not isinstance(commits, list) or len(commits) != 1 or not isinstance(commits[0], dict)
            or not matches(SHA, commits[0].get("sha"))):
        raise Rejected("github_unavailable")
    if commits[0]["sha"] != sha:
        raise Rejected("stale_revision")


def require_app_run(config, grant, run, environment, jobs):
    """Verify the exact signed run was dispatched by the configured GitHub App bot."""
    try:
        repo_id = int(config.repository_id)
        if (run["id"] != int(grant.run_id) or run["run_number"] != grant.run_number or run["run_attempt"] != 1
                or run["event"] != "workflow_dispatch" or run["path"] != WORKFLOW or run["head_sha"] != grant.sha
                or run["head_branch"] != config.branch or run["repository"]["id"] != repo_id
                or run["head_repository"]["id"] != repo_id):
            raise Rejected("run_binding_changed")
        for actor in (run["actor"], run["triggering_actor"]):
            if (not isinstance(actor, dict) or type(actor.get("id")) is not int
                    or actor["id"] != config.dispatch_actor_id or actor.get("type") != "Bot"):
                raise Rejected("dispatch_actor_unauthorized")
        policy = environment["deployment_branch_policy"]
        if (type(environment["id"]) is not int or environment["name"] != config.environment
                or environment["can_admins_bypass"] is not False or not isinstance(policy, dict)
                or policy.get("protected_branches") is not False or policy.get("custom_branch_policies") is not True):
            raise Rejected("environment_unprotected")
        source = [job for job in jobs["jobs"] if job["name"] == "source"]
        if (jobs["total_count"] != len(jobs["jobs"]) or len(source) != 1
                or source[0]["conclusion"] != "success"):
            raise Rejected("source_validation_missing")
    except (KeyError, TypeError, ValueError):
        raise Rejected("github_unavailable") from None


def require_default_branch_policy(config, policies):
    if (not isinstance(policies, dict) or type(policies.get("total_count")) is not int
            or policies["total_count"] != 1 or not isinstance(policies.get("branch_policies"), list)
            or len(policies["branch_policies"]) != 1):
        raise Rejected("environment_unprotected")
    rule = policies["branch_policies"][0]
    if not isinstance(rule, dict) or rule.get("type") != "branch" or rule.get("name") != config.branch:
        raise Rejected("environment_unprotected")


def require_dispatched_run(config, grant):
    # Use GitHub records fetched by the host, not assertions supplied by the runner.
    api = f"{API}/repos/{config.repository}"
    run = f"{api}/actions/runs/{grant.run_id}"
    environment = f"{api}/environments/{quote(config.environment, safe='')}"
    require_app_run(config, grant, public_json(run), public_json(environment),
                    public_json(run + "/jobs?filter=latest&per_page=100"))
    require_default_branch_policy(config, public_json(environment + "/deployment-branch-policies?per_page=2"))


def require_reviewed_source(config, grant):
    """Recheck the source using host policy, not a runner-provided CI list."""
    gate = runpy.run_path(str(Path(__file__).resolve().with_name("kit-deploy-source.py")))
    base = f"{API}/repos/{config.repository}"

    def get(path, **query):
        return public_json(base + path + ("?" + urlencode(query) if query else ""), version=gate["API_VERSION"])

    try:
        workflows = gate["required_workflows"](os.environ["KIT_REQUIRED_CI_WORKFLOWS"])
    except (KeyError, ValueError):
        raise Rejected("misconfigured") from None
    try:
        gate["require_reviewed_tip"](get, grant.sha, config.branch, workflows)
    except (KeyError, TypeError, ValueError):
        raise Rejected("source_validation_missing") from None


@contextmanager
def install_lock(state_dir):
    try:
        fd = os.open(state_dir, os.O_RDONLY | os.O_NOFOLLOW | os.O_DIRECTORY | os.O_CLOEXEC)
    except OSError:
        raise Rejected("state_unavailable") from None
    try:
        metadata = os.fstat(fd)
        if metadata.st_uid != os.geteuid() or stat.S_IMODE(metadata.st_mode) != 0o700:
            raise Rejected("misconfigured")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise Rejected("busy") from None
        yield fd
    finally:
        # Do not explicitly unlock: an already-started rollout retains this open
        # file description even if the broker is interrupted during recovery.
        os.close(fd)


def consume_run(config, state_fd, grant):
    try:
        with closing(sqlite3.connect(config.state_dir / "runs.sqlite3", timeout=0)) as db, db:
            db.execute("PRAGMA synchronous = FULL")
            db.execute("CREATE TABLE IF NOT EXISTS runs (run_number INTEGER PRIMARY KEY, "
                       "run_id TEXT NOT NULL UNIQUE, jti TEXT NOT NULL UNIQUE)")
            if db.execute("SELECT 1 FROM runs WHERE run_id = ? OR jti = ?", (grant.run_id, grant.jti)).fetchone():
                raise Rejected("duplicate_run")
            latest = db.execute("SELECT MAX(run_number) FROM runs").fetchone()[0]
            if latest is not None and grant.run_number <= latest:
                raise Rejected("stale_run")
            db.execute("INSERT INTO runs VALUES (?, ?, ?)", (grant.run_number, grant.run_id, grant.jti))
        os.fsync(state_fd)
    except (sqlite3.Error, OSError):
        raise Rejected("state_unavailable") from None


def rollout(config, grant, expected, state_fd):
    try:
        # The helper bounds Docker phases and emits only sanitized diagnostics
        # to the host journal; its actual receipt is the only workflow output.
        with subprocess.Popen(["/usr/bin/python3", "-I", str(ROLLOUT), grant.sha, expected],
                              stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              pass_fds=(state_fd,)) as child:
            with child.stdout:
                body = child.stdout.read(MAX_RESPONSE + 1)
            if child.wait() != 0:
                raise Rejected("rollout_failed")
        if len(body) > MAX_RESPONSE:
            raise Rejected("invalid_receipt")
        receipt = load_json(body)
    except OSError:
        raise Rejected("rollout_failed") from None
    except (ValueError, RecursionError):
        raise Rejected("invalid_receipt") from None
    fields = {"source_sha", "previous_cli_sha256", "cli_sha256", "controller", "image_id", "recovery"}
    if (not isinstance(receipt, dict) or receipt.keys() != fields
            or receipt["source_sha"] != grant.sha or receipt["previous_cli_sha256"] != expected
            or receipt["controller"] != config.container or not matches(DIGEST, receipt["cli_sha256"])
            or not isinstance(receipt["image_id"], str) or not receipt["image_id"].startswith("sha256:")
            or not matches(DIGEST, receipt["image_id"][len("sha256:"):])):
        raise Rejected("invalid_receipt")
    recovery = receipt["recovery"]
    if (not isinstance(recovery, dict) or recovery.keys() != {"data_path", "data_sha256", "verified"}
            or not isinstance(recovery["data_path"], str) or not Path(recovery["data_path"]).is_absolute()
            or recovery["verified"] is not True or not matches(DIGEST, recovery["data_sha256"])):
        raise Rejected("invalid_receipt")
    return receipt | {"repository": config.repository, "run_id": grant.run_id, "run_attempt": "1",
                      "recovery": {"verified": True, "data_sha256": recovery["data_sha256"]}}


def handle(conn, config):
    token, expected = read_request(conn)
    grant = authorize(token, config)
    with install_lock(config.state_dir) as state_fd:
        require_current_tip(config, grant.sha)
        require_dispatched_run(config, grant)
        require_reviewed_source(config, grant)
        if grant.expires_at <= time.time():
            raise Rejected("unauthorized")
        # A run is spent before invoking any install, even if it later fails.
        consume_run(config, state_fd, grant)
        return {"ok": True, "receipt": rollout(config, grant, expected, state_fd)}


def main():
    try:
        with socket.socket(fileno=0) as conn:
            if conn.family != socket.AF_UNIX or conn.type != socket.SOCK_STREAM:
                raise OSError("expected Unix stream")
            # The socket permissions gate transport access; the OIDC token
            # independently authenticates the deployment identity.
            peer_uid = None
            if hasattr(socket, "SO_PEERCRED"):
                credentials = struct.Struct("iII")
                _, peer_uid, _ = credentials.unpack(conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED,
                                                                    credentials.size))
            try:
                response = handle(conn, read_config(os.environ))
            except Rejected as error:
                response = {"ok": False, "error": error.code}
            except Exception:
                response = {"ok": False, "error": "internal_error"}
            if not response["ok"]:
                print(f"kit-broker: UID {peer_uid}: {response['error']}", file=sys.stderr)
            body = json.dumps(response, separators=(",", ":")).encode("utf-8") + b"\n"
            if len(body) > MAX_RESPONSE:
                body = b'{"ok":false,"error":"internal_error"}\n'
            conn.settimeout(IO_TIMEOUT)
            conn.sendall(body)
    except OSError:
        print("kit-broker: socket unavailable", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
