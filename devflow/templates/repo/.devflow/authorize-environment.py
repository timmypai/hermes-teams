#!/usr/bin/env python3
"""Authorize a new exact-tip dispatch using GitHub's environment review records. No write APIs."""
import json
import os
import re
import subprocess
import sys
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen


def require(condition, reason):
    if not condition:
        raise ValueError(reason)


def authorize():
    env = os.environ
    require(env.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and env.get("GITHUB_RUN_ATTEMPT") == "1",
            "a new workflow_dispatch (not a rerun) is required for a fresh environment approval")
    target = env.get("TARGET_ENVIRONMENT", "").strip()
    require(target, "configure DEVFLOW_DEPLOY_ENVIRONMENT with a protected GitHub environment")
    branch, sha = env["DEFAULT_BRANCH"], env["EXPECTED_SHA"]
    require(branch and env.get("GITHUB_REF") == f"refs/heads/{branch}", "dispatch the default branch")
    require(re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", sha) and sha == env["GITHUB_SHA"],
            "expected_sha must be the full workflow SHA")
    checkout = subprocess.check_output(["git", "rev-parse", "--verify", "HEAD"], text=True).strip()
    require(checkout == sha, "trusted default-branch checkout differs from requested SHA")

    api, token = env["GITHUB_API_URL"], env["GH_TOKEN"]
    require(api.startswith("https://") and token, "GitHub API URL and read token required")
    owner, repo = env["GITHUB_REPOSITORY"].split("/")
    repos = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
    run, actor = int(env["GITHUB_RUN_ID"]), int(env["GITHUB_ACTOR_ID"])

    def get(path):
        request = Request(api.rstrip("/") + path, headers={"Accept": "application/vnd.github+json",
                                                         "Authorization": f"Bearer {token}"})
        with urlopen(request, timeout=15) as response:
            return json.load(response)

    require(get(repos)["default_branch"] == branch, "repository default branch changed after dispatch")
    metadata = get(f"{repos}/environments/{quote(target, safe='')}")
    environment_id = metadata["id"]
    require(type(environment_id) is int and metadata["name"] == target, "unexpected environment identity")
    allowed = [r for rule in metadata["protection_rules"] if rule["type"] == "required_reviewers"
               for r in rule["reviewers"]]
    require(allowed, "configure required reviewers on the target environment")
    reviews = get(f"{repos}/actions/runs/{run}/approvals")
    approvals = [review for review in reviews if any(e["id"] == environment_id for e in review["environments"])]
    require(approvals and all(r["state"] == "approved" for r in approvals),
            "this run has no unambiguous approval for the target environment")

    def eligible(user):
        if user["type"] != "User" or user["id"] == actor:
            return False
        if any(r["type"] == "User" and r["reviewer"]["id"] == user["id"] for r in allowed):
            return True
        for r in allowed:
            if r["type"] == "Team":
                team = quote(r["reviewer"]["slug"], safe="")
                login = quote(user["login"], safe="")
                try:
                    member = get(f"/orgs/{quote(owner, safe='')}/teams/{team}/memberships/{login}")
                except HTTPError as exc:
                    if exc.code == 404:  # not a member, or membership hidden from this token
                        continue
                    raise
                if member["state"] == "active":
                    return True
        return False

    reviewer = next((r["user"] for r in approvals if eligible(r["user"])), None)
    require(reviewer is not None, "approval must match a configured reviewer independent of the dispatch actor")
    require(get(f"{repos}/branches/{quote(branch, safe='')}")["commit"]["sha"] == sha,
            "approved version is no longer the default-branch tip")
    print(f"Authorized {sha}: environment ID {environment_id}, reviewer ID {reviewer['id']}, run {run}")


if __name__ == "__main__":
    try:
        authorize()
    except (KeyError, TypeError, ValueError, URLError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"environment authorization denied: {exc}")
