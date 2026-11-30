"""Read-only GitHub gate for a deployment of a reviewed, successful default-branch tip."""
import json
import os
import re
import subprocess
import sys
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


# This REST version includes merge_commit_sha in the commit-to-PR records.
API_VERSION = "2022-11-28"
SHA = re.compile(r"[0-9a-f]{40}\Z")
DIGEST = re.compile(r"[0-9a-f]{64}\Z")
REVIEW_STATES = {"APPROVED", "CHANGES_REQUESTED", "DISMISSED"}
WORKFLOW_FILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]*\.ya?ml\Z")


def require(condition, message):
    if not condition:
        raise ValueError(message)

def required_workflows(value):
    names = value.split()
    require(names and len(names) == len(set(names)) and all(WORKFLOW_FILE.fullmatch(name) for name in names),
            "set a nonempty list of distinct required CI workflow filenames")
    return names



def check_source(env):
    sha, branch = env["EXPECTED_SHA"], env["DEFAULT_BRANCH"]
    workflows = required_workflows(env["REQUIRED_CI_WORKFLOWS"])
    require(SHA.fullmatch(sha) and DIGEST.fullmatch(env["EXPECTED_CURRENT_CLI_SHA256"]), "full source and installed CLI digests required")
    require(env["GITHUB_EVENT_NAME"] == "workflow_dispatch" and env["GITHUB_RUN_ATTEMPT"] == "1", "dispatch a new run, not a rerun")
    require(env["GITHUB_REF"] == f"refs/heads/{branch}" and env["GITHUB_SHA"] == sha, "dispatch the approved default-branch tip")
    require(subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip() == sha, "source checkout mismatch")
    owner, repo = env["GITHUB_REPOSITORY"].split("/")
    repos = f"/repos/{quote(owner, safe='')}/{quote(repo, safe='')}"
    api = env["GITHUB_API_URL"].rstrip("/")
    require(api.startswith("https://") and env["GH_TOKEN"], "GitHub API and read token required")

    def get(path, **query):
        url = api + repos + path + ("?" + urlencode(query) if query else "")
        req = Request(url, headers={"Accept": "application/vnd.github+json", "Authorization": f"Bearer {env['GH_TOKEN']}",
                                    "X-GitHub-Api-Version": API_VERSION})
        with urlopen(req, timeout=10) as response:
            return json.load(response)

    pr = require_reviewed_tip(get, sha, branch, workflows)
    print(f"Approved default-branch source {sha}; PR #{pr} and required push CI verified: {', '.join(workflows)}")


def require_reviewed_tip(get, sha, branch, workflows):
    """Verify deployment evidence independently of the trigger and runner transport."""
    def pages(path):
        # Bound audit work, never accept a truncated review inventory.
        for page in range(1, 21):
            rows = get(path, per_page=100, page=page)
            yield from rows
            if len(rows) < 100:
                return
        raise ValueError("GitHub review inventory exceeds audit bound")

    require(get("")["default_branch"] == branch, "default branch changed")
    require(get(f"/branches/{quote(branch, safe='')}")["commit"]["sha"] == sha, "source is no longer the default-branch tip")
    prs = [p for p in pages(f"/commits/{sha}/pulls") if p["merged_at"] and p["merge_commit_sha"] == sha and p["base"]["ref"] == branch]
    require(len(prs) == 1, "source must be the merge result of one default-branch PR")
    pr = prs[0]
    effective = {}
    for review in sorted(pages(f"/pulls/{pr['number']}/reviews"), key=lambda r: (r.get("submitted_at") or "", r["id"])):
        user = review["user"]
        if (review["state"] in REVIEW_STATES and user and user["type"] == "User" and user["id"] != pr["user"]["id"]
                and review["author_association"] in {"OWNER", "MEMBER", "COLLABORATOR"}):
            effective[user["id"]] = review
    require(effective and any(r["state"] == "APPROVED" and r["commit_id"] == pr["head"]["sha"] for r in effective.values())
            and not any(r["state"] == "CHANGES_REQUESTED" for r in effective.values()), "missing effective independent approval of the merged PR head")
    for workflow in workflows:
        runs = get(f"/actions/workflows/{workflow}/runs", event="push", branch=branch, head_sha=sha, per_page=1)["workflow_runs"]
        require(len(runs) == 1 and runs[0]["head_sha"] == sha and runs[0]["head_branch"] == branch
                and runs[0]["event"] == "push" and runs[0]["conclusion"] == "success", f"missing successful push CI: {workflow}")
    return pr["number"]


if __name__ == "__main__":
    try:
        check_source(os.environ)
    except (KeyError, TypeError, ValueError, OSError, subprocess.CalledProcessError) as exc:
        sys.exit(f"kit deployment source denied: {exc}")
