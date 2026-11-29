"""Developer preflight CLI gate (`devflow preflight`): deterministic local checks before PR/review."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
from collections import Counter
from io import BytesIO
from pathlib import Path
from typing import Any

from . import lint_engine
from .policy import (
    env_values,
    repo_artifact_paths,
    repo_max_diff_files,
    repo_protected_paths,
    repo_require_allowed_scope,
    repo_test_paths,
)
from .scope import (
    allowed_scope_problems,
    check_files_against_scope,
    extract_do_not_touch_paths,
    parse_card_contract,
    parse_epic_sections,
    touched_paths,
)
from .standard import check_standard_delivery_contents, dependent_standard_paths
from .trust import is_protected_file, protected_file_changes, sha256_text

FIX_TITLE_RE = re.compile(r"^\s*(fix|revert)(\([^)]*\))?!?:", re.I)
LESSON_LINE_RE = re.compile(r"^\s*(Lesson:\s*L-\d+|No-lesson:\s*\S.{9,})", re.M)
COVERS_RE = re.compile(r"^\s*Covers:\s*(.+)$", re.M)
SCENARIO_ID_RE = re.compile(r"^(t_[0-9A-Za-z]+)/(AC-\d+)\.(S\d+)$")


def _git(repo_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo_dir), *args], text=True, errors="replace", capture_output=True)


def _git_bytes(repo_dir: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", "-C", str(repo_dir), *args], capture_output=True)


def _git_numstat(repo_dir: Path, base_sha: str, head_sha: str) -> dict[str, int]:
    """Return `{repo_rel_path: added_lines}` from the same comparison as the preflight diff."""
    p = _git_bytes(repo_dir, "diff", "--no-ext-diff", "--no-textconv", "--no-renames",
                   "--numstat", "-z", f"{base_sha}...{head_sha}")
    if p.returncode:
        raise ValueError("無法讀取已提交變更的新增行數")
    stats: dict[str, int] = {}
    for raw_entry in p.stdout.split(b"\x00"):
        if not raw_entry or b"\t" not in raw_entry:
            continue
        rec = os.fsdecode(raw_entry)
        parts = rec.split("\t", 2)
        if len(parts) == 3 and parts[0].isdigit():
            stats[lint_engine._strip_rel_prefix(parts[2])] = int(parts[0])
    return stats


def _parse_status_porcelain_z(raw: bytes) -> list[str]:
    """Parse `git status --porcelain -z` records without C-quoting or line splitting."""
    if not raw:
        return []
    tokens = raw.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens.pop()
    entries: list[str] = []
    i = 0
    while i < len(tokens):
        rec = os.fsdecode(tokens[i])
        if rec:
            entries.append(rec)
            # In porcelain v1 -z, renames/copies (XY has R or C) emit an extra orig_path token.
            if len(rec) >= 2 and ("R" in rec[:2] or "C" in rec[:2]):
                i += 2
                continue
        i += 1
    return entries


def _parse_name_status_z(raw: bytes) -> list[dict]:
    """Parse `git diff --name-status -z` NUL-delimited records, preserving exact paths (Unicode/tabs/newlines)."""
    if not raw:
        return []
    tokens = raw.split(b"\x00")
    if tokens and tokens[-1] == b"":
        tokens.pop()
    status_map = {"A": "added", "M": "modified", "D": "removed", "R": "renamed", "C": "copied"}
    files: list[dict] = []
    i = 0
    while i < len(tokens):
        code = os.fsdecode(tokens[i])
        if not code:
            i += 1
            continue
        st = code[0]
        if st in ("R", "C") and i + 2 < len(tokens):
            files.append({
                "previous_filename": os.fsdecode(tokens[i + 1]),
                "filename": os.fsdecode(tokens[i + 2]),
                "status": status_map[st],
            })
            i += 3
        elif i + 1 < len(tokens):
            files.append({
                "filename": os.fsdecode(tokens[i + 1]),
                "status": status_map.get(st, "modified"),
            })
            i += 2
        else:
            break
    return files


def _git_blob_hash(repo_dir: Path, rev: str, path: str) -> str | None:
    """Hash raw git blob bytes at `rev:path` without text decoding or newline normalization."""
    p = _git_bytes(repo_dir, "show", f"{rev}:{path}")
    return sha256_text(p.stdout) if p.returncode == 0 else None


def _isolated_checks(repo_dir: Path, sha: str, commands: list[tuple[str, list[str]]]) -> list[dict]:
    """Send only the committed tree to a fresh offline container per check; never mount the worktree."""
    image = os.environ.get("DEVFLOW_PREFLIGHT_IMAGE", "")
    if not re.fullmatch(r"sha256:[0-9a-f]{64}", image):
        raise ValueError("DEVFLOW_PREFLIGHT_IMAGE 必須是本機已載入且不含秘密的可信 image ID (sha256:<64 hex>)")
    endpoint = os.environ.get("DOCKER_HOST", "")
    if not endpoint.startswith("unix:///"):
        raise ValueError("set DOCKER_HOST to the authorized local preflight daemon's Unix socket")
    docker = shutil.which("docker", path=os.defpath)
    if not docker:
        raise ValueError("preflight requires a local Docker client and daemon")
    prepare = 'cd "$(mktemp -d)" && tar -xf - && git init -q && git add -f -- . && exec "$@"'
    results = []
    with tempfile.TemporaryDirectory(prefix="devflow-preflight-") as tmp, tempfile.TemporaryFile() as snapshot:
        # An empty client HOME/config also prevents Docker proxy credentials from being injected.
        client_env = {"HOME": tmp, "DOCKER_CONFIG": tmp, "PATH": os.defpath}
        tree = _git_bytes(repo_dir, "ls-tree", "-rtz", sha)
        if tree.returncode:
            raise ValueError(f"cannot enumerate committed tree {sha}")
        paths = []
        for entry in tree.stdout.split(b"\0"):
            if entry:
                mode, _, path = entry.partition(b"\t")
                if mode.startswith(b"160000 "):
                    raise ValueError("preflight archive cannot verify a submodule checkout")
                paths.append(path)
        attrs = subprocess.run(["git", "-C", str(repo_dir), "check-attr", f"--source={sha}", "-z", "--stdin",
                                "export-ignore", "export-subst"], input=b"\0".join(paths) + b"\0", capture_output=True)
        if attrs.returncode or any(v not in (b"unset", b"unspecified") for v in attrs.stdout.split(b"\0")[2::3]):
            raise ValueError("cannot verify a faithful Git archive: unsupported export attributes or git check-attr")
        archive = subprocess.run(["git", "-C", str(repo_dir), "archive", "--format=tar", sha],
                                 stdout=snapshot, stderr=subprocess.PIPE)
        if archive.returncode:
            raise ValueError(f"git archive {sha} failed: {archive.stderr.decode(errors='replace')[-240:]}")
        for name, args in commands:
            snapshot.seek(0)
            with tempfile.TemporaryFile() as log:
                p = subprocess.run([
                    docker, "--host", endpoint, "run", "--rm", "-i", "--pull=never", "--network=none",
                    "--read-only", "--cap-drop=ALL", "--security-opt=no-new-privileges", "--pids-limit=512",
                    "--user=65534:65534", "--tmpfs=/tmp:rw,exec,nosuid,nodev,mode=1777",
                    "--env=HOME=/tmp", "--entrypoint=/bin/bash", image, "-euc", prepare, "devflow", *args,
                ], stdin=snapshot, stdout=log, stderr=subprocess.STDOUT, env=client_env)
                log.seek(max(0, log.tell() - 1600))
                tail = log.read().decode(errors="replace").strip()[-400:]
            results.append({"name": name, "returncode": p.returncode, "tail": tail})
            if p.returncode == 125:  # daemon could not start the container: don't repeat for each check
                break
    return results


def _committed_tree(repo_dir: Path, sha: str, *paths: str) -> dict[str, tuple[bytes, bytes, int]]:
    """Return committed file metadata (mode, object ID, size), without following symlinks."""
    tree = _git_bytes(repo_dir, "ls-tree", "-rlz", "--full-tree", sha, "--", *paths)
    if tree.returncode:
        raise ValueError(f"無法讀取已提交的檔案樹 {sha}")
    entries = {}
    for entry in tree.stdout.split(b"\0"):
        if entry:
            metadata, path = entry.split(b"\t", 1)
            mode, kind, oid, size = metadata.split()
            if kind == b"blob":
                entries[os.fsdecode(path)] = mode, oid, int(size)
    return entries


def _read_blobs(repo_dir: Path, paths: dict[str, bytes]) -> dict[str, bytes]:
    """Read selected objects in one Git invocation, even if paths contain control characters."""
    if not paths:
        return {}
    ids = dict.fromkeys(paths.values())
    p = subprocess.run(["git", "-C", str(repo_dir), "cat-file", "--batch"],
                       input=b"".join(oid + b"\n" for oid in ids), capture_output=True)
    if p.returncode:
        raise ValueError("無法讀取已提交的規則或檔案內容")
    stream = BytesIO(p.stdout)
    blobs = {}
    for oid in ids:
        header = stream.readline().split()
        if len(header) != 3 or header[:2] != [oid, b"blob"]:
            raise ValueError(f"無法讀取 Git blob {oid.decode('ascii')}")
        size = int(header[2])
        blob = stream.read(size)
        if len(blob) != size or stream.read(1) != b"\n":
            raise ValueError(f"Git blob {oid.decode('ascii')} 內容不完整")
        blobs[oid] = blob
    return {path: blobs[oid] for path, oid in paths.items()}


def _load_repo_baseline(repo_dir: Path, base_sha: str) -> Counter[tuple[str, str, str]]:
    """Only exemptions already committed to the trusted base can suppress a finding."""
    for path in (".devflow/rules/baseline.json", ".devflow/baseline.json"):
        result = _git_bytes(repo_dir, "show", f"{base_sha}:{path}")
        if result.returncode == 0:
            break
    else:
        return Counter()
    try:
        data = json.loads(result.stdout)
        return Counter(
            (str(entry["rule"]), str(entry["path"]), str(entry["text"]).strip())
            for entry in data.get("entries") or []
            if isinstance(entry, dict) and {"rule", "path", "text"} <= entry.keys()
        )
    except (ValueError, TypeError, AttributeError):
        return Counter()


def _check_repo_rules(
    repo_dir: Path,
    base_sha: str,
    head_sha: str,
    files: list[dict],
    all_touched: list[str],
) -> dict[str, list[str]]:
    """Run declarative rules directly on Git blobs, without trusting a worktree or gate script."""
    directory = ".devflow/rules"
    tree = _committed_tree(repo_dir, head_sha, directory)
    if directory in tree:
        raise ValueError(f"{directory} 不是已提交的規則目錄")
    rule_paths = {}
    for path, (mode, oid, size) in tree.items():
        parent, _, name = path.rpartition("/")
        if parent != directory or not name.endswith(".toml"):
            continue
        if mode not in (b"100644", b"100755") or size > lint_engine.MAX_FILE_BYTES:
            raise ValueError(f"規則檔 {path} 不是一般文字檔或已超過大小限制")
        rule_paths[path] = oid
    if not rule_paths:
        return {}

    rules_by_check: dict[str, list[lint_engine.LintRule]] = {"diff_policy": [], "static_rules": []}
    findings: dict[str, list[str]] = {"diff_policy": [], "static_rules": []}
    with tempfile.TemporaryDirectory(prefix="devflow-rules-") as scratch:
        for path, raw in sorted(_read_blobs(repo_dir, rule_paths).items()):
            try:
                kind = str(tomllib.loads(raw.decode("utf-8")).get("kind") or "regex").strip().lower()
            except (UnicodeDecodeError, tomllib.TOMLDecodeError) as err:
                findings["diff_policy"].append(f"規則檔 {path} 無法解析：{err}")
                continue
            check = "diff_policy" if kind in lint_engine.DIFF_KINDS else "static_rules"
            rule_path = Path(scratch) / Path(path).name
            rule_path.write_bytes(raw)
            try:
                rules_by_check[check].append(lint_engine.load_rule(rule_path))
            except lint_engine.LintConfigError as err:
                findings[check].append(str(err).replace(str(rule_path), path, 1))

    if dp_rules := rules_by_check["diff_policy"]:
        for hit in lint_engine.evaluate_diff_policy(
            dp_rules, changed_files=[f["filename"] for f in files], numstat=_git_numstat(repo_dir, base_sha, head_sha)
        ):
            findings["diff_policy"].append(hit["detail"])

    if static_rules := rules_by_check["static_rules"]:
        tree = _committed_tree(repo_dir, head_sha)
        touched = set(all_touched)
        need_paths = {lint_engine._strip_rel_prefix(c["path"]) for r in static_rules for c in r.when}
        required = {
            path: oid for path, (mode, oid, size) in tree.items()
            if mode in (b"100644", b"100755") and size <= lint_engine.MAX_FILE_BYTES
            and (path in need_paths or (
                lint_engine.DEFAULT_SKIP_DIRS.isdisjoint(path.split("/")[:-1])
                and any((path in touched or r.kind == "cross_file") and r.applies(path) for r in static_rules)
            ))
        }
        source = {
            path: raw.decode("utf-8", errors="replace").replace("\r\n", "\n").replace("\r", "\n")
            for path, raw in _read_blobs(repo_dir, required).items()
        }
        baseline = _load_repo_baseline(repo_dir, base_sha)
        line_cache: dict[str, list[str]] = {}
        for hit in lint_engine.scan_files(static_rules, source):
            path = hit["file"]
            if hit["kind"] != "cross_file":
                if path not in touched:
                    continue
                if path not in line_cache:
                    line_cache[path] = source[path].splitlines()
                lines = line_cache[path]
                line = hit["line"]
                key = hit["id"], path, lines[line - 1].strip() if 0 < line <= len(lines) else ""
                if baseline[key] > 0:
                    baseline[key] -= 1
                    continue
            findings["static_rules"].append(f"{path}:{hit['line']} [{hit['id']}] {hit['detail']} ({hit['match']})")

    return {key: hits for key, hits in findings.items() if hits or rules_by_check[key]}


def run_preflight(
    repo_dir: Path,
    *,
    policy: dict[str, Any],
    base_ref: str = "HEAD~1",
    card_body: str | None = None,
    epic_id: str | None = None,
    epic_body: str | None = None,
    valid_scenarios: set[str] | None = None,
    pr_title: str | None = None,
    pr_body: str | None = None,
    run_tests: bool = True,
    template_dir: Path | None = None,
    review_loop: dict[str, Any] | None = None,
    extra_findings: list[str] | None = None,
    require_scope_for_card: bool = True,
) -> dict[str, Any]:
    """Inspect committed Git objects locally; execute project and card commands only in isolated containers."""
    findings: list[str] = []
    checks: dict[str, str] = {}

    if not (repo_dir / ".git").exists():
        return {
            "ok": False,
            "checks": {"git_repo": "fail"},
            "findings": [f"{repo_dir} 不是 git worktree/repo 根目錄"],
            "files": [],
            "protected_changes": [],
        }

    rev = _git(repo_dir, "rev-parse", "--verify", "HEAD^{commit}")
    if rev.returncode:
        return {"ok": False, "checks": {"git_repo": "fail"}, "findings": ["無法解析已提交的 HEAD"],
                "files": [], "protected_changes": []}
    head_sha = rev.stdout.strip()
    # 1. Clean worktree check (NUL-delimited, handles non-ASCII and control characters)
    status_p = _git_bytes(repo_dir, "-c", "core.fsmonitor=false", "status", "--porcelain", "-z", "--untracked-files=all")
    dirty_entries = _parse_status_porcelain_z(status_p.stdout) if status_p.returncode == 0 else []
    if status_p.returncode != 0:
        checks["clean_worktree"] = "fail"
        findings.append(f"讀取 git status 失敗（exit {status_p.returncode}）")
    elif dirty_entries:
        checks["clean_worktree"] = "fail"
        findings.append(f"worktree 有 {len(dirty_entries)} 個未提交變更，請先 commit 或清除暫存檔再送審")
    else:
        checks["clean_worktree"] = "ok"

    # 2. Resolve changed files relative to base_ref using -z (no C-quoting; preserves exact paths & renames)
    base = _git(repo_dir, "rev-parse", "--verify", "--end-of-options", f"{base_ref}^{{commit}}")
    base_sha = base.stdout.strip()
    diff_p = None if base.returncode else _git_bytes(
        repo_dir, "diff", "--no-ext-diff", "--no-textconv", "--name-status", "-z", f"{base_sha}...{head_sha}"
    )
    files: list[dict] = []
    if diff_p is not None and diff_p.returncode == 0:
        files = _parse_name_status_z(diff_p.stdout)
        checks["git_diff"] = "ok"
    else:
        checks["git_diff"] = "fail"
        err = (diff_p.stderr.decode("utf-8", errors="replace") if diff_p is not None else base.stderr).strip()[-200:]
        findings.append(f"無法比對 base ref {base_ref!r}：{err}")

    # 3. Scope contract + diff file count cap (checks BOTH rename source and destination paths)
    cfg = _git(repo_dir, "show", f"{head_sha}:.devflow/config.env")
    repo_cfg = env_values(cfg.stdout) if cfg.returncode == 0 else {}
    contract = parse_card_contract(card_body)
    max_files = repo_max_diff_files(repo_cfg, policy)
    test_paths = repo_test_paths(repo_cfg, policy)
    artifact_paths = repo_artifact_paths(repo_cfg, policy)
    epic_oos = extract_do_not_touch_paths(parse_epic_sections(epic_body).get("不能碰")) if epic_body else []
    merged_oos = list(dict.fromkeys([*contract["out_of_scope"], *epic_oos]))
    all_touched = touched_paths(files)
    scope_findings: list[str] = []
    if card_body is not None:
        scope_findings.extend(allowed_scope_problems(
            contract["allowed_scope"],
            required=require_scope_for_card and repo_require_allowed_scope(repo_cfg, policy) and bool(card_body.strip()),
        ))
    scope_findings.extend(check_files_against_scope(
        all_touched,
        allowed_scope=contract["allowed_scope"],
        out_of_scope=merged_oos,
        test_paths=test_paths,
        exempt_paths=artifact_paths,
        max_diff_files=max_files,
        file_count=len(files),
    ))
    findings.extend(scope_findings)
    checks["scope"] = "fail" if scope_findings else "ok"

    if review_loop is not None:
        if review_loop.get("tripped"):
            checks["review_loop"] = "fail"
            findings.append(review_loop.get("reason") or "review 退件已達熔斷上限，請先由 orchestrator／architect 介入")
        else:
            checks["review_loop"] = "ok"

    if extra_findings:
        checks["scenarios"] = "fail"
        findings.extend(extra_findings)

    # 4. Protected / trusted harness hash lock (raw bytes, only for protected paths)
    extra_protected = repo_protected_paths(repo_cfg)
    base_hashes: dict[str, str | None] = {}
    head_hashes: dict[str, str | None] = {}
    for f in files:
        old_path = f.get("previous_filename") or f["filename"]
        new_path = f["filename"]
        if is_protected_file(old_path, extra_protected) or is_protected_file(new_path, extra_protected):
            base_hashes[old_path] = _git_blob_hash(repo_dir, base_sha, old_path)
            head_hashes[new_path] = _git_blob_hash(repo_dir, head_sha, new_path)
    protected = protected_file_changes(
        files,
        extra_patterns=extra_protected,
        base_hashes=base_hashes,
        head_hashes=head_hashes,
    )
    checks["protected_files"] = "warn" if protected else "ok"

    # 4b. Standard delivery template compliance (enforces canonical devflow delivery scripts across all repos)
    standard_delivery: dict[str, Any] = {"ok": True, "checked": [], "missing": [], "drifted": [], "findings": []}
    base_cfg_p = _git(repo_dir, "show", f"{base_sha}:.devflow/config.env") if base_sha else None
    base_cfg = env_values(base_cfg_p.stdout) if base_cfg_p is not None and base_cfg_p.returncode == 0 else {}
    target_standard = dependent_standard_paths(all_touched, base_cfg=base_cfg, head_cfg=repo_cfg)
    if (template_dir is None and target_standard) or (template_dir is not None and not template_dir.is_dir()):
        checks["standard_delivery"] = "fail"
        standard_delivery["ok"] = False
        standard_delivery["findings"].append("缺少標準交付範本，無法驗證 preflight")
        findings.extend(standard_delivery["findings"])
    elif template_dir is not None and target_standard:
        actual = {}
        for rel in target_standard:
            blob = _git(repo_dir, "show", f"{head_sha}:{rel}")
            actual[rel] = blob.stdout if blob.returncode == 0 else None
        # Only the already-trusted base can authorize custom delivery, not the commit being reviewed.
        delivery_cfg = {**repo_cfg, "DEVFLOW_ALLOW_CUSTOM_DELIVERY": base_cfg.get("DEVFLOW_ALLOW_CUSTOM_DELIVERY", "")}
        standard_delivery = check_standard_delivery_contents(actual, template_dir, repo_cfg=delivery_cfg, only_paths=target_standard)
        findings.extend(standard_delivery["findings"])
        checks["standard_delivery"] = "ok" if standard_delivery["ok"] else "fail"
    else:
        checks["standard_delivery"] = "not_applicable"

    # 4c. Declarative rules run even when project commands are disabled, on the committed tree only.
    if checks["git_diff"] == "ok":
        try:
            for key, hits in _check_repo_rules(repo_dir, base_sha, head_sha, files, all_touched).items():
                checks[key] = "fail" if hits else "ok"
                findings.extend(hits)
        except (ValueError, OSError) as err:
            checks["rules"] = "fail"
            findings.append(f"無法檢查已提交的規則：{err}")

    # 5. PR title & body checks (fix -> Lesson, Covers -> valid scenario IDs)
    pr_findings: list[str] = []
    if pr_title and FIX_TITLE_RE.match(pr_title):
        if not LESSON_LINE_RE.search(pr_body or ""):
            pr_findings.append("fix/revert PR 說明缺少 `Lesson: L-NNNN` 或至少 10 字的 `No-lesson: <理由>`")
    if pr_body:
        covers = [x for m in COVERS_RE.finditer(pr_body) for x in re.split(r"[,，\s]+", m.group(1)) if x]
        for cid in covers:
            m = SCENARIO_ID_RE.match(cid)
            if not m:
                pr_findings.append(f"PR Covers: {cid!r} 格式錯誤（應為 <EPIC>/AC-n.Sm）")
            elif epic_id and m.group(1) != epic_id:
                pr_findings.append(f"PR Covers: {cid} 所屬 EPIC ({m.group(1)}) 與本卡 EPIC ({epic_id}) 不符")
            elif valid_scenarios is not None and cid not in valid_scenarios:
                pr_findings.append(f"PR Covers: {cid} 不在 EPIC 驗收情境清單中")
    findings.extend(pr_findings)
    checks["pr_metadata"] = "fail" if pr_findings else "ok"

    # 6. Rules, native lint and native tests are required; explicit card Verify checks are additional.
    test_outputs: list[dict] = []
    mandatory = {"check.sh": None, "quality.sh": "DEVFLOW_LINT_CMD", "test.sh": "DEVFLOW_TEST_CMD"}
    gates = (*mandatory, *(f"verify_{i}" for i in range(1, len(contract["verify"]) + 1)))
    checks.update(dict.fromkeys(gates, "skipped"))
    if run_tests and checks["clean_worktree"] == "ok" and checks["git_diff"] == "ok":
        commands: list[tuple[str, list[str]]] = []
        try:
            committed_gates = _committed_tree(repo_dir, head_sha, *(f".devflow/{label}" for label in mandatory))
        except (ValueError, OSError) as err:
            committed_gates = {}
            findings.append(f"無法驗證已提交的必過檢查：{err}")
        for label, key in mandatory.items():
            path = f".devflow/{label}"
            if path not in committed_gates or committed_gates[path][0] not in (b"100644", b"100755"):
                checks[label] = "fail"
                findings.append(f"缺少必過檢查的一般檔案 {path}")
                continue
            if key and not repo_cfg.get(key, "").strip():
                checks[label] = "fail"
                findings.append(f"缺少必要設定 .devflow/config.env: {key}")
                continue
            commands.append((label, ["bash", path]))
        commands.extend((f"verify_{i}", ["bash", "-euo", "pipefail", "-c", cmd])
                        for i, cmd in enumerate(contract["verify"], 1))
        try:
            test_outputs = _isolated_checks(repo_dir, head_sha, commands) if commands else []
        except (ValueError, OSError) as e:
            checks["isolation"] = "fail"
            findings.append(f"無法執行隔離 preflight：{e}")
        for result in test_outputs:
            label = result["name"]
            if result["returncode"] != 0:
                checks[label] = "fail"
                findings.append(f"隔離檢查 `{label}` 失敗（exit {result['returncode']}）：{result['tail'][-240:]}")
            else:
                checks[label] = "ok"
        if any(checks[label] == "skipped" for label, _ in commands) and not findings:
            findings.append("隔離 preflight 未回傳所有必過檢查的結果")
        final_rev = _git(repo_dir, "rev-parse", "--verify", "HEAD^{commit}")
        final_status = _git_bytes(repo_dir, "-c", "core.fsmonitor=false", "status", "--porcelain", "-z", "--untracked-files=all")
        if final_rev.returncode or final_rev.stdout.strip() != head_sha or final_status.returncode or final_status.stdout:
            checks["clean_worktree"] = "fail"
            findings.append("preflight 期間 HEAD 或工作樹已改變；結果不能套用於目前版本")
    elif not run_tests:
        findings.append("未執行必過的本機檢查；--no-test 僅能用於診斷，不算 preflight 通過")

    return {
        "ok": not findings,
        "head_sha": head_sha,
        "checks": checks,
        "findings": findings,
        "files": [f["filename"] for f in files],
        "touched_files": all_touched,
        "file_count": len(files),
        "max_diff_files": max_files,
        "protected_changes": protected,
        "standard_delivery": standard_delivery,
        "needs_human_approval": bool(protected) or bool(standard_delivery.get("custom_allowed")),
        "tests": test_outputs,
        **({"review_loop": review_loop} if review_loop is not None else {}),
    }
