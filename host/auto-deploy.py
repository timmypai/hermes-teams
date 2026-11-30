#!/usr/bin/python3
"""One timer tick for a root-owned site's GitHub Actions deployment policy."""
import argparse
from contextlib import closing, contextmanager
from datetime import datetime
import fcntl
from http.client import HTTPException
import json
import os
from pathlib import Path
import re
import runpy
import sqlite3
import stat
import subprocess
import sys
import time
from urllib import error, request
from urllib.parse import quote, urlencode

import jwt


API = "https://api.github.com"
# This version always returns the dispatch run ID in HTTP 200; the old
# return_run_details request parameter was removed in this version.
API_VERSION = "2026-03-10"
SOURCE_GATE = Path(__file__).resolve().with_name("kit-deploy-source.py")
MAX_RESPONSE = 16 * 1024 * 1024
READ_PERMISSIONS = {"actions": "read", "contents": "read", "pull_requests": "read"}
COMMAND_ENV = {"PATH": "/usr/sbin:/usr/bin:/sbin:/bin", "LANG": "C.UTF-8"}
IDS = {"repository_id", "owner_id", "app_id", "installation_id", "app_actor_id", "runner_group_id"}
KEYS = IDS | {"repository", "private_key", "state_dir", "workflow", "required_ci_workflows",
              "source_job", "deploy_job", "runner_label_prefix", "read_current", "start_runner"}


class Denied(Exception):
    pass


def require(condition, message):
    if not condition:
        raise Denied(message)


def positive_id(value):
    return type(value) is int and 0 < value < 2**63


def matches(pattern, value):
    return isinstance(value, str) and re.fullmatch(pattern, value) is not None


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, "duplicate JSON key")
        result[key] = value
    return result


def trusted_path(path, *, directory=False, private=False):
    for parent in reversed(path.parents):
        info = parent.lstat()
        require(stat.S_ISDIR(info.st_mode) and info.st_uid == 0 and not info.st_mode & 0o022,
                "path must be under root-controlled directories")
    info = path.lstat()
    require(info.st_uid == 0 and (stat.S_ISDIR if directory else stat.S_ISREG)(info.st_mode)
            and not info.st_mode & (0o077 if private else 0o022), "untrusted file or directory permissions")
    return info


def read_config(path, gate):
    trusted_path(path)
    config = json.loads(path.read_bytes(), object_pairs_hook=unique_object)
    require(type(config) is dict and config.keys() == KEYS, "invalid site config keys")
    require(all(positive_id(config[key]) for key in IDS), "GitHub IDs must be positive integers")
    require(matches(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9_.-]{1,100}", config["repository"])
            and config["repository"].split("/")[1] not in {".", ".."}, "invalid repository")
    require(matches(gate["WORKFLOW_FILE"], config["workflow"]), "invalid deployment workflow filename")
    ci = config["required_ci_workflows"]
    require(type(ci) is list and all(matches(gate["WORKFLOW_FILE"], workflow) for workflow in ci),
            "invalid required CI workflow filenames")
    config["required_ci_workflows"] = gate["required_workflows"](" ".join(ci))
    require(all(matches(r"[^\x00-\x1f\x7f]{1,100}", config[key]) for key in ("source_job", "deploy_job"))
            and config["source_job"] != config["deploy_job"], "invalid source and deploy job names")
    require(matches(r"[a-z0-9][a-z0-9-]{0,39}-", config["runner_label_prefix"]), "invalid run-specific label prefix")
    for key in ("private_key", "state_dir"):
        require(isinstance(config[key], str) and Path(config[key]).is_absolute(), "key and state paths must be absolute")
        config[key] = Path(config[key])
    pem = trusted_path(config["private_key"], private=True)
    require(stat.S_IMODE(pem.st_mode) in (0o400, 0o600), "private key mode must be 0400 or 0600")
    for key in ("read_current", "start_runner"):
        argv = config[key]
        require(type(argv) is list and argv and all(isinstance(arg, str) and "\0" not in arg for arg in argv)
                and Path(argv[0]).is_absolute(), "adapter argv must start with an absolute executable")
        executable = Path(argv[0]).resolve(strict=True)
        require(trusted_path(executable).st_mode & 0o100, "adapter must be root-executable")
        argv[0] = str(executable)
    return config


class NoRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class GitHub:
    def __init__(self, config):
        self.config = config
        self.repo_path = "/repos/" + config["repository"]
        self.opener = request.build_opener(request.ProxyHandler({}), NoRedirect())

    def call(self, token, path, *, data=None, expected=200, version=API_VERSION, **query):
        url = API + path + ("?" + urlencode(query) if query else "")
        req = request.Request(url, data=None if data is None else json.dumps(data).encode(), headers={
            "Accept": "application/vnd.github+json", "Content-Type": "application/json",
            "Authorization": f"Bearer {token}", "X-GitHub-Api-Version": version, "User-Agent": "auto-deploy",
        })
        try:
            with self.opener.open(req, timeout=10) as response:
                require(response.status == expected, "unexpected GitHub response status")
                body = response.read(MAX_RESPONSE + 1)
                require(len(body) <= MAX_RESPONSE, "GitHub response exceeds size limit")
                return json.loads(body, object_pairs_hook=unique_object)
        except error.HTTPError as exc:
            code = exc.code
            exc.close()
            raise Denied(f"GitHub API HTTP {code}") from None
        except (OSError, HTTPException, ValueError):
            raise Denied("GitHub API unavailable or returned invalid JSON") from None

    def token(self, permissions):
        config = self.config
        now = int(time.time())
        signed = jwt.encode({"iss": str(config["app_id"]), "iat": now - 60, "exp": now + 480},
                            config["private_key"].read_bytes(), algorithm="RS256")
        result = self.call(signed, f"/app/installations/{config['installation_id']}/access_tokens", expected=201,
                           data={"repository_ids": [config["repository_id"]], "permissions": permissions})
        token = result["token"]
        require(matches(r"[A-Za-z0-9_.-]{1,4096}", token), "invalid installation token")
        expires = datetime.fromisoformat(result["expires_at"].replace("Z", "+00:00"))
        require(expires.tzinfo is not None and time.time() < expires.timestamp() <= now + 3700,
                "installation token must be short-lived")
        granted = result["permissions"]
        require(all(granted.get(key) == level for key, level in permissions.items())
                and all(key in permissions or (key == "metadata" and level == "read")
                        for key, level in granted.items()), "unexpected installation token permissions")
        # Verify effective scope even when the token creation response omits `repositories`.
        scope = self.call(token, "/installation/repositories", per_page=2)
        require(scope["total_count"] == 1 and len(scope["repositories"]) == 1, "unexpected installation token scope")
        self.require_repo(scope["repositories"][0])
        return token

    def require_repo(self, repo):
        require(repo["id"] == self.config["repository_id"] and repo["owner"]["id"] == self.config["owner_id"]
                and repo["full_name"].lower() == self.config["repository"].lower(), "GitHub repository identity mismatch")

    def repo(self, token, path="", **kwargs):
        result = self.call(token, self.repo_path + path, **kwargs)
        if not path:
            self.require_repo(result)
        return result

    def tip(self, token):
        branch = self.repo(token)["default_branch"]
        require(matches(r"[^\x00-\x20\x7f]{1,1024}", branch), "invalid repository default branch")
        sha = self.repo(token, f"/branches/{quote(branch, safe='')}")["commit"]["sha"]
        require(matches(r"[0-9a-f]{40}", sha), "invalid default-branch commit SHA")
        return branch, sha


@contextmanager
def site_state(config, initialize):
    path = config["state_dir"]
    require(stat.S_IMODE(trusted_path(path, directory=True, private=True).st_mode) == 0o700,
            "state directory mode must be 0700")
    lock = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            require(not initialize, "site timer is already running")
            yield None
            return
        database = path / "state.sqlite3"
        if initialize:
            fd = os.open(database, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            os.close(fd)
        require(stat.S_IMODE(trusted_path(database, private=True).st_mode) == 0o600, "state database mode must be 0600")
        # mode=rw prevents a missing database from silently resetting deployment history.
        with closing(sqlite3.connect(database.as_uri() + "?mode=rw", uri=True, timeout=0)) as db:
            db.row_factory = sqlite3.Row
            require(db.execute("PRAGMA journal_mode = DELETE").fetchone()[0] == "delete", "invalid state journal mode")
            db.execute("PRAGMA synchronous = EXTRA")
            binding = json.dumps([config[key] for key in ("repository_id", "owner_id", "workflow", "app_actor_id",
                                  "source_job", "deploy_job", "runner_label_prefix", "runner_group_id")])
            if initialize:
                with db:
                    db.execute("CREATE TABLE site (binding TEXT NOT NULL)")
                    db.execute("INSERT INTO site VALUES (?)", (binding,))
                    db.execute("""
                        CREATE TABLE deployments (
                            sha TEXT PRIMARY KEY NOT NULL, branch TEXT NOT NULL, workflow_id INTEGER NOT NULL,
                            expected_current TEXT NOT NULL, run_id INTEGER UNIQUE, runner_id INTEGER UNIQUE,
                            phase TEXT NOT NULL CHECK (phase IN
                                ('dispatching', 'dispatched', 'starting', 'started', 'succeeded', 'failed'))
                        )
                    """)
                    db.execute("CREATE UNIQUE INDEX site_active ON deployments ((1)) "
                               "WHERE phase NOT IN ('succeeded', 'failed')")
                os.fsync(lock)
            require([row[0] for row in db.execute("SELECT binding FROM site")] == [binding],
                    "state belongs to a different site policy")
            yield db
    finally:
        os.close(lock)


def transition(db, sha, before, after, *, run_id=None, runner_id=None):
    with db:
        updated = db.execute("""
            UPDATE deployments SET phase = ?, run_id = COALESCE(?, run_id), runner_id = COALESCE(?, runner_id)
            WHERE sha = ? AND phase = ?
        """, (after, run_id, runner_id, sha, before))
        require(updated.rowcount == 1, "deployment state transition refused")


def command(argv, *, jit=None, timeout):
    try:
        if jit is None:
            return subprocess.run(argv, cwd="/", env=COMMAND_ENV, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL, check=True, timeout=timeout).stdout
        subprocess.run(argv, cwd="/", env=COMMAND_ENV, input=jit, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, check=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        raise Denied("site adapter failed") from None


def dispatch(github, config, read_token, db, gate):
    branch, sha = github.tip(read_token)
    if db.execute("SELECT 1 FROM deployments WHERE sha = ?", (sha,)).fetchone() is not None:
        return
    get = lambda path, **query: github.repo(read_token, path, version=gate["API_VERSION"], **query)
    try:
        gate["require_reviewed_tip"](get, sha, branch, config["required_ci_workflows"])
    except ValueError as exc:
        # The shared gate uses ValueError for a denied source; transport failures are Denied instead.
        print(f"Waiting for deployable source: {exc}")
        return
    workflow = get(f"/actions/workflows/{config['workflow']}")
    require(workflow["state"] == "active" and workflow["path"] == f".github/workflows/{config['workflow']}"
            and positive_id(workflow["id"]), "configured deploy workflow is not active")
    current = command(config["read_current"], timeout=30)
    require(re.fullmatch(rb"[0-9a-f]{64}\n?", current), "read_current must produce exactly one SHA-256 digest line")
    digest = current.rstrip(b"\n").decode("ascii")
    dispatch_token = github.token({"actions": "write"})
    if github.tip(read_token) != (branch, sha):
        print("Default tip changed; waiting for the next timer tick")
        return
    with db:
        db.execute("INSERT INTO deployments (sha, branch, workflow_id, expected_current, phase) "
                   "VALUES (?, ?, ?, ?, 'dispatching')", (sha, branch, workflow["id"], digest))
    try:
        result = github.repo(dispatch_token, f"/actions/workflows/{workflow['id']}/dispatches", data={
            "ref": branch, "inputs": {"expected_sha": sha, "expected_current_cli_sha256": digest},
        })
        run_id = result["workflow_run_id"]
        require(positive_id(run_id), "missing workflow run ID")
    except (Denied, KeyError, TypeError) as exc:
        detail = str(exc) if isinstance(exc, Denied) else "invalid GitHub response"
        raise Denied(f"workflow dispatch outcome is ambiguous ({detail}); no automatic re-dispatch") from None
    transition(db, sha, "dispatching", "dispatched", run_id=run_id)
    print(f"Dispatched GitHub run {run_id} for {sha}")


def run_status(github, token, config, row, path):
    run = github.repo(token, path)
    actor = run["actor"]["id"]
    triggering_actor = run["triggering_actor"]
    require(run["id"] == row["run_id"] and run["workflow_id"] == row["workflow_id"]
            and run["path"] == f".github/workflows/{config['workflow']}" and run["head_sha"] == row["sha"]
            and run["head_branch"] == row["branch"] and run["event"] == "workflow_dispatch"
            and type(run["run_attempt"]) is int and run["run_attempt"] == 1
            and positive_id(actor) and actor == config["app_actor_id"] and run["actor"]["type"] == "Bot"
            and triggering_actor["id"] == actor and triggering_actor["type"] == "Bot", "GitHub run identity or attempt mismatch")
    github.require_repo(run["repository"])
    github.require_repo(run["head_repository"])
    require(run["status"] in {"requested", "waiting", "pending", "queued", "in_progress", "completed"},
            "unexpected GitHub run status")
    return run


def check_job(job, row):
    require(positive_id(job["id"]) and job["run_id"] == row["run_id"] and job["head_sha"] == row["sha"]
            and type(job["run_attempt"]) is int and job["run_attempt"] == 1, "GitHub job identity mismatch")


def jobs_for(github, token, config, row, path):
    result = github.repo(token, path + "/attempts/1/jobs", per_page=100)
    jobs = result["jobs"]
    require(type(jobs) is list and len(jobs) == result["total_count"] <= 100, "incomplete GitHub jobs inventory")
    selected = {}
    names = {config["source_job"], config["deploy_job"]}
    for job in jobs:
        if job["name"] in names:
            check_job(job, row)
            require(job["name"] not in selected, "ambiguous GitHub job name")
            selected[job["name"]] = job
    return selected.get(config["source_job"]), selected.get(config["deploy_job"])


def successful(job):
    return job is not None and job["status"] == "completed" and job["conclusion"] == "success"


def awaiting_runner(job, label):
    if job is None or job["status"] != "queued":
        return False
    require(job["labels"] == [label], "deploy job must use only its run-specific runner label")
    return job["runner_id"] in (None, 0)


def poll(github, config, token, db, row):
    sha, run_id, phase = row["sha"], row["run_id"], row["phase"]
    require(positive_id(run_id), "invalid run ID in site state")
    path = f"/actions/runs/{run_id}"
    label = f"{config['runner_label_prefix']}{run_id}"
    run = run_status(github, token, config, row, path)
    if run["status"] == "completed":
        result = "failed"
        if phase == "started" and run["conclusion"] == "success":
            source, deploy = jobs_for(github, token, config, row, path)
            require(successful(source) and successful(deploy) and deploy["labels"] == [label]
                    and positive_id(row["runner_id"]) and deploy["runner_id"] == row["runner_id"],
                    "completed run lacks the expected deployment runner evidence")
            result = "succeeded"
        transition(db, sha, phase, result)
        require(result == "succeeded", f"deployment run {run_id} did not succeed on its coordinator runner; no automatic retry")
        print(f"GitHub deployment run {run_id} succeeded for {sha}")
        return
    if phase == "started":
        return
    source, deploy = jobs_for(github, token, config, row, path)
    if not successful(source) or not awaiting_runner(deploy, label):
        return
    require(github.tip(token) == (row["branch"], sha), f"queued deployment run {run_id} is stale; cancel it in GitHub")
    jit_token = github.token({"administration": "write"})
    # Token creation may take time; recheck the current attempt and exact queued job before the irreversible POST.
    if run_status(github, token, config, row, path)["status"] not in {"in_progress", "queued"}:
        return
    current_job = github.repo(token, f"/actions/jobs/{deploy['id']}")
    check_job(current_job, row)
    require(current_job["id"] == deploy["id"] and current_job["name"] == config["deploy_job"], "GitHub deploy job changed")
    if not awaiting_runner(current_job, label):
        return
    require(github.tip(token) == (row["branch"], sha), f"queued deployment run {run_id} is stale; cancel it in GitHub")
    transition(db, sha, "dispatched", "starting")
    try:
        response = github.repo(jit_token, "/actions/runners/generate-jitconfig", expected=201, data={
            "name": label, "runner_group_id": config["runner_group_id"], "labels": [label],
        })
        runner = response["runner"]
        require(positive_id(runner["id"]) and runner["name"] == label, "unexpected JIT runner identity")
        transition(db, sha, "starting", "starting", runner_id=runner["id"])
        jit = response["encoded_jit_config"]
        # GitHub requires the group in the create request but makes it optional in the runner response.
        group_matches = "runner_group_id" not in runner or runner["runner_group_id"] == config["runner_group_id"]
        require(matches(r"[A-Za-z0-9+/_=-]{1,65536}", jit) and group_matches
                and [item["name"] for item in runner["labels"]] == [label], "unexpected JIT runner configuration")
        command(config["start_runner"] + [str(run_id)], jit=(jit + "\n").encode("ascii"), timeout=120)
    except (Denied, KeyError, TypeError) as exc:
        detail = str(exc) if isinstance(exc, Denied) else "invalid GitHub response"
        raise Denied(f"runner startup for run {run_id} is ambiguous ({detail}); no automatic retry") from None
    transition(db, sha, "starting", "started")
    print(f"Started the JIT runner for GitHub run {run_id}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--initialize", action="store_true", help="create empty site state once; does not contact GitHub")
    parser.add_argument("config", type=Path)
    args = parser.parse_args()
    try:
        require(os.geteuid() == 0, "coordinator must run as root")
        os.umask(0o077)
        trusted_path(SOURCE_GATE)
        gate = runpy.run_path(str(SOURCE_GATE))
        config = read_config(args.config.absolute(), gate)
        with site_state(config, args.initialize) as db:
            if args.initialize or db is None:
                return 0
            active = db.execute("SELECT * FROM deployments WHERE phase NOT IN ('succeeded', 'failed')").fetchone()
            if active is not None:
                require(active["phase"] not in {"dispatching", "starting"},
                        f"recorded {active['phase']} outcome is ambiguous; operator reconciliation required before continuing")
            github = GitHub(config)
            token = github.token(READ_PERMISSIONS)
            if active is None:
                dispatch(github, config, token, db, gate)
            else:
                poll(github, config, token, db, active)
    except Denied as exc:
        print(f"auto-deploy: {exc}", file=sys.stderr)
        return 1
    except (AttributeError, KeyError, OSError, OverflowError, TypeError, ValueError, jwt.PyJWTError, sqlite3.Error):
        # Do not print exception data: responses, subprocess exceptions, and key errors can contain secrets.
        print("auto-deploy: invalid site configuration, state, credential, or GitHub response", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
