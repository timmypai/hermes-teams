"""GitHub account verification, protected-file rules, harness hash locks, and exact-head approval."""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from .scope import match_glob

# `.devflow/verify.sh` is intentionally not protected: editing acceptance scenarios is everyday [DEV] work.
_DELIVERY_PATHS = (
    ".devflow/deploy.sh",
    ".devflow/deploy-build.sh",
    ".devflow/deploy-post.sh",
    ".devflow/capture.sh",
    ".devflow/redact.py",
    ".devflow/up.sh",
    ".devflow/playwright.sh",
    ".devflow/operate.sh",
    ".devflow/authorize-environment.py",
    ".devflow/acceptance.py",
    ".devflow/verify-base.sh",
    ".github/workflows/deploy.yml",
    ".github/workflows/operate.yml",
)
_GATE_PATHS = (
    ".devflow/config.env",
    ".devflow/check.py",
    ".devflow/check.sh",
    ".devflow/quality.sh",
    ".devflow/test.sh",
    ".devflow/baseline.json",
)
_GATE_DIRS = (".devflow/rules", ".github/workflows")

DELIVERY_FILES_RE = re.compile(r"^(?:" + "|".join(map(re.escape, _DELIVERY_PATHS)) + r")\Z")
CONFIG_AND_GATE_RE = re.compile(r"^(?:" + "|".join(map(re.escape, (*_GATE_PATHS, *_GATE_DIRS))) + r")(?:/|\Z)")
TRUSTED_HARNESS_RE = re.compile(CONFIG_AND_GATE_RE.pattern + "|" + DELIVERY_FILES_RE.pattern)
CANONICAL_PROTECTED_GLOBS: tuple[str, ...] = (
    *(f"{path}/**" for path in _GATE_DIRS),
    *_GATE_PATHS,
    *(path for path in _DELIVERY_PATHS if not path.startswith(".github/workflows/")),
)


def protected_globs(extra_patterns: list[str] | None = None) -> list[str]:
    """Return canonical protected harness/gate globs plus repo-specific `DEVFLOW_PROTECTED_PATHS`."""
    return list(dict.fromkeys([*CANONICAL_PROTECTED_GLOBS, *(extra_patterns or [])]))

FULL_SHA_RE = re.compile(r"^[0-9a-f]{40}$")
PLAN_HASH_RE = re.compile(r"^[0-9a-f]{12}$")
APPROVAL_REQ_ID_RE = re.compile(r"^[0-9a-f]{12}$")
APPROVAL_REQ_LINE_RE = re.compile(r"核准請求碼[：:]\s*([0-9a-fA-F]{12})\b")


def sha256_text(text: str | bytes) -> str:
    data = text.encode("utf-8", errors="replace") if isinstance(text, str) else text
    return hashlib.sha256(data).hexdigest()[:16]


_GH_ROLES = ("builder", "reviewer")

DEFAULT_ISOLATION_MODE = "os_isolated"

ISOLATION_MODE_REGISTRY: dict[str, dict[str, bool]] = {
    "os_isolated": {
        "allow_pr_review": True,
        "allow_ship_merge": True,
        "allow_deploy": True,
        "require_os_credential_isolation": True,
    },
    "single_user_desktop": {
        "allow_pr_review": True,
        "allow_ship_merge": False,
        "allow_deploy": False,
        "require_os_credential_isolation": False,
    },
}


def isolation_policy(roles: dict[str, Any]) -> dict[str, Any]:
    """Resolve declarative isolation_mode from roles/site config; fail closed on unknown values."""
    raw = roles.get("isolation_mode", DEFAULT_ISOLATION_MODE)
    mode = DEFAULT_ISOLATION_MODE if raw is None else raw
    if not isinstance(mode, str) or mode not in ISOLATION_MODE_REGISTRY:
        allowed = ", ".join(sorted(ISOLATION_MODE_REGISTRY))
        raise ValueError(f"invalid isolation_mode {raw!r}; expected one of: {allowed}")
    return {"mode": mode, **ISOLATION_MODE_REGISTRY[mode]}


def _gh_paths(roles: dict[str, Any]) -> dict[str, Path]:
    directories = roles.get("gh")
    if not isinstance(directories, dict) or directories.keys() != set(_GH_ROLES):
        raise ValueError("configure exactly gh.builder and gh.reviewer; remove any other GitHub roles")
    paths = {}
    for name in _GH_ROLES:
        raw = directories[name]
        if not isinstance(raw, str) or not Path(raw).is_absolute():
            raise ValueError(f"configure gh.{name} with a dedicated absolute credential directory")
        path = Path(raw).resolve()
        if not path.is_dir():
            raise ValueError(f"gh.{name} directory does not exist: {path}")
        paths[name] = path
    builder, reviewer = paths["builder"], paths["reviewer"]
    if builder.is_relative_to(reviewer) or reviewer.is_relative_to(builder):
        raise ValueError("gh.builder and gh.reviewer need separate credential directories")
    return paths


def gh_dir(roles: dict[str, Any], role: str) -> str:
    """Select only the named account, after checking both configured directories."""
    if role not in _GH_ROLES:
        raise ValueError(f"unknown GitHub role: {role}")
    return str(_gh_paths(roles)[role])


def gh_logins(roles: dict[str, Any], login_for_role: Callable[[str], str]) -> dict[str, str]:
    """Read back both authenticated GitHub logins and require different accounts."""
    _gh_paths(roles)
    logins = {role: login_for_role(role).strip() for role in _GH_ROLES}
    if not all(logins.values()) or logins["builder"].casefold() == logins["reviewer"].casefold():
        raise ValueError("builder and reviewer require two distinct authenticated GitHub accounts")
    return logins


def gh_env(roles: dict[str, Any], role: str) -> dict[str, str]:
    """Do not let gh's ambient token precedence override the requested identity."""
    env = os.environ.copy()
    for key in ("GH_TOKEN", "GITHUB_TOKEN", "GH_ENTERPRISE_TOKEN", "GITHUB_ENTERPRISE_TOKEN"):
        env.pop(key, None)
    env["GH_CONFIG_DIR"] = gh_dir(roles, role)
    env["GH_HOST"] = "github.com"
    env["GH_PROMPT_DISABLED"] = "1"
    return env


def is_protected_file(filename: str, extra_patterns: list[str] | None = None) -> bool:
    if TRUSTED_HARNESS_RE.match(filename):
        return True
    return any(match_glob(filename, pat) for pat in (extra_patterns or []))


def protected_file_changes(
    files: list[dict],
    *,
    extra_patterns: list[str] | None = None,
    base_hashes: dict[str, str | None] | None = None,
    head_hashes: dict[str, str | None] | None = None,
) -> list[dict]:
    """Inspect changed files (including rename source paths) against trusted harness + repo protected paths."""
    out: list[dict] = []
    for f in sorted(files, key=lambda x: (x.get("previous_filename") or "", x["filename"])):
        name = f["filename"]
        prev = f.get("previous_filename") or None
        name_protected = is_protected_file(name, extra_patterns)
        prev_protected = bool(prev and is_protected_file(prev, extra_patterns))
        if not (name_protected or prev_protected):
            continue
        item: dict[str, Any] = {"filename": name, "status": f.get("status", "modified")}
        if prev:
            item["previous_filename"] = prev
        old_key = prev or name
        if base_hashes is not None and old_key in base_hashes:
            item["base_sha256"] = base_hashes[old_key]
        if head_hashes is not None and name in head_hashes:
            item["head_sha256"] = head_hashes[name]
        if prev and prev != name:
            # Moving a file into or out of a protected path always alters the protected tree.
            item["hash_changed"] = True
        elif item.get("base_sha256") and item.get("head_sha256"):
            item["hash_changed"] = item["base_sha256"] != item["head_sha256"]
        else:
            item["hash_changed"] = True
        out.append(item)
    return out


def load_human_approvals(path: Path) -> dict[str, dict[str, Any]]:
    if not path.is_file():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def record_pending_approval(
    path: Path,
    *,
    repo: str,
    pr_number: int,
    head_sha: str,
    protected_files: list[str] | None = None,
) -> dict[str, Any]:
    """Durably bind an approval prompt to the exact `head_sha` presented to the user, returning a
    12-char `request_id` so a late reply can never silently approve a newer replacement commit."""
    head = (head_sha or "").strip().lower()
    if not FULL_SHA_RE.fullmatch(head):
        raise ValueError(f"head_sha must be a full 40-char lowercase hex SHA, got {head_sha!r}")
    req_id = hashlib.sha256(f"{repo}#{int(pr_number)}:{head}".encode("utf-8")).hexdigest()[:12]
    data = load_human_approvals(path)
    pending = data.get("_pending") if isinstance(data.get("_pending"), dict) else {}
    rec: dict[str, Any] = {
        "request_id": req_id,
        "repo": repo,
        "pr": int(pr_number),
        "head_sha": head,
        "protected_files": sorted(set(protected_files or [])),
        "asked_at": int(time.time()),
    }
    pending[req_id] = rec
    data["_pending"] = pending
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return rec


def get_pending_approval(path: Path, request_id: str) -> dict[str, Any] | None:
    rid = (request_id or "").strip().lower()
    if not APPROVAL_REQ_ID_RE.fullmatch(rid):
        return None
    pending = load_human_approvals(path).get("_pending")
    if not isinstance(pending, dict):
        return None
    rec = pending.get(rid)
    return rec if isinstance(rec, dict) else None


def extract_approval_request_id(text: str | None) -> str | None:
    m = APPROVAL_REQ_LINE_RE.search(text or "")
    return m.group(1).lower() if m else None


def record_human_approval(
    path: Path,
    *,
    repo: str,
    pr_number: int,
    head_sha: str,
    note: str = "",
    approved_by: str = "operator",
) -> dict[str, Any]:
    """Atomically record exact-head human approval for a PR touching protected files."""
    head = (head_sha or "").strip().lower()
    if not FULL_SHA_RE.fullmatch(head):
        raise ValueError(f"head_sha must be a full 40-char lowercase hex SHA, got {head_sha!r}")
    if not isinstance(approved_by, str) or not approved_by.strip():
        raise ValueError("approved_by is required")
    key = f"{repo}#{pr_number}"
    data = load_human_approvals(path)
    rec: dict[str, Any] = {
        "repo": repo,
        "pr": int(pr_number),
        "head_sha": head,
        "approved_at": int(time.time()),
        "approved_by": approved_by.strip(),
        "note": note,
    }
    data[key] = rec
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)
    return rec


def is_human_approved(
    approvals_path: Path,
    *,
    repo: str,
    pr_number: int,
    head_sha: str,
) -> tuple[bool, str]:
    """Require a completed approval record for this exact repository, PR and head."""
    head = (head_sha or "").strip().lower()
    if not FULL_SHA_RE.fullmatch(head):
        return False, ""
    rec = load_human_approvals(approvals_path).get(f"{repo}#{pr_number}")
    if (isinstance(rec, dict) and rec.get("repo") == repo and rec.get("pr") == pr_number
            and rec.get("head_sha") == head and type(rec.get("approved_at")) is int and rec["approved_at"] > 0
            and isinstance(rec.get("approved_by"), str) and rec["approved_by"].strip()):
        return True, "state/human-approvals.json"
    return False, ""
