"""Card scope contract parsing, body hygiene checks, and PR goal-diff alignment."""
from __future__ import annotations

import fnmatch
import re
from datetime import date
from pathlib import PurePosixPath
from typing import Any

from . import pipeline as pipeline_lib, policy as policy_lib

ALLOWED_SCOPE_RE = re.compile(r"^\s*Allowed-Scope[：:]\s*(.+)$", re.M | re.I)
OUT_OF_SCOPE_RE = re.compile(r"^\s*Out-of-Scope[：:]\s*(.+)$", re.M | re.I)
NON_GOALS_RE = re.compile(r"^\s*Non-Goals[：:]\s*(.+)$", re.M | re.I)
VERIFY_CMD_RE = re.compile(r"^\s*Verify[：:]\s*(.+)$", re.M | re.I)
MODE_RE = re.compile(r"^\s*Mode[：:][ \t]*(.*?)[ \t]*$", re.M | re.I)
ALLOW_WRITE_RE = re.compile(r"^\s*Allow-Write[：:][ \t]*(.*?)[ \t]*$", re.M | re.I)
KANBAN_TASK_RE = re.compile(r"^\s*Kanban[：:]\s*(t_[0-9A-Za-z]+)\b", re.M | re.I)
EPIC_SECTION_RE = re.compile(r"^##\s*(目標|驗收|使用者原話|使用者決定|不能碰)[ \t]*\n(.*?)(?=^## |\Z)", re.M | re.S)
_PATH_TOKEN_RE = re.compile(r"`([^`\s]+)`|(?<![A-Za-z0-9_])((?:\.[A-Za-z0-9_-]+|[A-Za-z0-9_.-]+)/(?:[A-Za-z0-9_.*?/-]+))")

# Deterministic leaks that must never appear in human-facing card bodies (Item #8).
LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("commit SHA", re.compile(r"\b[0-9a-f]{40}\b")),
    ("CI run URL/ID", re.compile(r"/actions/runs/\d+\b|\brun_id\s*[=:]\s*\d+\b", re.I)),
    ("內部容器/核心旗標", re.compile(r"(?:--no-sandbox|\bCAP_SYS_[A-Z_]+\b|\bseccomp\b|\b(?:uid|gid)=\d+\b)", re.I)),
)


def split_globs(raw: str) -> list[str]:
    return [tok.strip().strip("`") for tok in re.split(r"[,，\s]+", raw or "") if tok.strip().strip("`")]


def parse_card_contract(body: str | None) -> dict:
    """Extract structured scope, non-goals & verification fields from a card body."""
    text = body or ""
    allowed = [g for m in ALLOWED_SCOPE_RE.finditer(text) for g in split_globs(m.group(1))]
    out_of_scope = [g for m in OUT_OF_SCOPE_RE.finditer(text) for g in split_globs(m.group(1))]
    non_goals = [m.group(1).strip() for m in NON_GOALS_RE.finditer(text) if m.group(1).strip()]
    verify = [m.group(1).strip() for m in VERIFY_CMD_RE.finditer(text) if m.group(1).strip()]
    return {
        "allowed_scope": list(dict.fromkeys(allowed)),
        "out_of_scope": list(dict.fromkeys(out_of_scope)),
        "non_goals": non_goals,
        "verify": verify,
    }


def _strip_inline_comment(raw: str | None) -> str:
    """Strip trailing `# ...` inline comments from a header directive value."""
    return (raw or "").split("#", 1)[0].strip()


def parse_epic_mode(epic_body: str | None, valid_modes: set[str] | frozenset[str] | None = None) -> tuple[str, str | None]:
    """Return `(resolved_mode, invalid_or_conflict_raw)` from an EPIC's `Mode:` line (defaults to `deliver`).

    Parses every declaration line (supporting inline `# ...` comments) and fails closed on
    invalid syntax or conflicting duplicates.
    """
    matches = list(MODE_RE.finditer(epic_body or ""))
    if not matches:
        return "deliver", None
    allowed = valid_modes or frozenset({"deliver", "investigate", "review"})
    modes: list[str] = []
    invalids: list[str] = []
    for m in matches:
        raw = _strip_inline_comment(m.group(1)).lower()
        if not raw:
            invalids.append("<empty>")
        elif raw not in allowed:
            invalids.append(raw)
        else:
            modes.append(raw)
    if invalids:
        return "deliver", ", ".join(dict.fromkeys(invalids))
    unique_modes = list(dict.fromkeys(modes))
    if len(unique_modes) > 1:
        return "deliver", " vs ".join(unique_modes)
    return unique_modes[0], None


def parse_epic_allow_write(epic_body: str | None) -> tuple[bool | None, str | None]:
    """Return `(allow_write_override, invalid_or_conflict_raw)` from an EPIC's `Allow-Write:` lines.

    Parses every declaration line (supporting inline `# ...` comments) and fails closed to `False`
    whenever any declaration is invalid or contradictory duplicates are present.
    """
    matches = list(ALLOW_WRITE_RE.finditer(epic_body or ""))
    if not matches:
        return None, None
    values: list[bool] = []
    invalids: list[str] = []
    for m in matches:
        raw = _strip_inline_comment(m.group(1)).lower()
        if raw in ("true", "yes", "on", "1"):
            values.append(True)
        elif raw in ("false", "no", "off", "0"):
            values.append(False)
        else:
            invalids.append(raw or "<empty>")
    if invalids:
        return False, ", ".join(dict.fromkeys(invalids))
    if len(set(values)) > 1:
        return False, "conflicting declarations (true vs false)"
    return values[0], None


_ROOT_FILENAME_RE = re.compile(r"^[A-Za-z0-9_.-]+$")


def extract_do_not_touch_paths(do_not_touch: str | None) -> list[str]:
    """Extract explicit repo-relative path/glob patterns from EPIC `## 不能碰` for deterministic
    `Out-of-Scope` inheritance (ignores URLs and plain prose)."""
    out: list[str] = []
    text = re.sub(r"https?://\S+", " ", do_not_touch or "")
    for m in _PATH_TOKEN_RE.finditer(text):
        tok = (m.group(1) or m.group(2) or "").strip().strip(",;:()[]\"'").rstrip(".")
        if not tok or "://" in tok or tok.startswith(("http", "/", "-")) or tok in (".", "..") or tok.isdigit():
            continue
        if "/" in tok or "*" in tok:
            out.append(tok)
        elif m.group(1) and _ROOT_FILENAME_RE.fullmatch(tok):
            out.append(tok)
    return list(dict.fromkeys(out))


def parse_epic_sections(body: str | None) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in EPIC_SECTION_RE.finditer(body or ""):
        out[m.group(1).strip()] = m.group(2).strip()
    return out


def match_glob(path: str, pattern: str) -> bool:
    """Match a POSIX repo-relative file path against a glob or directory prefix."""
    p = path.lstrip("./")
    pat = pattern.lstrip("./")
    if not pat:
        return False
    if pat.endswith("/"):
        return p.startswith(pat)
    if "**" in pat:
        # PurePosixPath.match handles leading wildcards; also support dir/**/*.py via fnmatch fallback
        prefix, _, suffix = pat.partition("**")
        prefix = prefix.rstrip("/")
        suffix = suffix.lstrip("/")
        if prefix and not (p == prefix or p.startswith(prefix + "/")):
            return False
        if not suffix:
            return True
        return fnmatch.fnmatch(p, f"*{suffix}") or PurePosixPath(p).match(pat)
    return fnmatch.fnmatch(p, pat) or p == pat or p.startswith(pat.rstrip("/") + "/")


def touched_paths(files: list[dict]) -> list[str]:
    """Return every repo-relative path touched by `files`, preserving exact `filename` and `previous_filename`."""
    paths: list[str] = []
    for f in files:
        if prev := f.get("previous_filename"):
            paths.append(prev)
        if name := f.get("filename"):
            paths.append(name)
    return sorted(set(paths))


_BROAD_WILDCARD_RE = re.compile(r"^(?:\*+(?:/\*+)*|\*\*+(?:/\*+(?:\.\*)?)?)$")


def is_overly_broad_scope(pattern: str) -> bool:
    """True when an `Allowed-Scope` pattern matches the entire repo (e.g. `*`, `**`, `**/*`, `.`)."""
    p = (pattern or "").strip().strip("`").lstrip("./").rstrip("/")
    if p in ("", ".", "*", "**", "**/*", "**/*.*"):
        return True
    return bool(_BROAD_WILDCARD_RE.fullmatch(p))


def allowed_scope_problems(allowed_scope: list[str] | None, *, required: bool = True) -> list[str]:
    """Validate declared `Allowed-Scope:` entries on a work card."""
    items = [p.strip() for p in (allowed_scope or []) if p and p.strip()]
    if not items:
        if required:
            return ["缺少 `Allowed-Scope:` 宣告（請列出本卡預期改動的目錄或檔案 glob，避免範圍外擴）"]
        return []
    broad = [p for p in items if is_overly_broad_scope(p)]
    if broad:
        return [
            f"`Allowed-Scope:` 過寬（{', '.join(broad)}），不得使用全專案萬用模式；請縮小到實際要改動的目錄或檔案"
        ]
    return []


def classify_paths_against_scope(
    filenames: list[str],
    *,
    allowed_scope: list[str] | None = None,
    out_of_scope: list[str] | None = None,
    test_paths: list[str] | None = None,
    exempt_paths: list[str] | None = None,
) -> dict[str, list[str]]:
    """Classify repo-relative paths into effective scope buckets (Out-of-Scope always wins)."""
    files = sorted(set(filenames))
    oos_pats = [p.strip() for p in (out_of_scope or []) if p and p.strip()]
    allow_pats = [p.strip() for p in (allowed_scope or []) if p and p.strip()]
    test_pats = [p.strip() for p in (test_paths or []) if p and p.strip()]
    exempt_pats = [p.strip() for p in (exempt_paths or []) if p and p.strip()]
    buckets: dict[str, list[str]] = {
        "out_of_scope": [],
        "allowed": [],
        "exempt_test": [],
        "exempt_artifact": [],
        "outside": [],
    }
    for f in files:
        is_oos = bool(oos_pats and any(match_glob(f, pat) for pat in oos_pats))
        if is_oos:
            buckets["out_of_scope"].append(f)
        in_allow = not allow_pats or any(match_glob(f, pat) for pat in allow_pats)
        in_test = any(match_glob(f, pat) for pat in test_pats)
        in_exempt = any(match_glob(f, pat) for pat in exempt_pats)
        if not in_allow and not in_test and not in_exempt:
            buckets["outside"].append(f)
        elif not is_oos:
            if in_allow:
                buckets["allowed"].append(f)
            elif in_test:
                buckets["exempt_test"].append(f)
            else:
                buckets["exempt_artifact"].append(f)
    return buckets


def check_files_against_scope(
    filenames: list[str],
    *,
    allowed_scope: list[str] | None = None,
    out_of_scope: list[str] | None = None,
    test_paths: list[str] | None = None,
    exempt_paths: list[str] | None = None,
    max_diff_files: int | None = None,
    file_count: int | None = None,
) -> list[str]:
    """Deterministic diff scope checks: Out-of-Scope forbidden, Allowed-Scope bounded, file count capped.
    Declared `test_paths` (`DEVFLOW_TEST_PATHS`) and `exempt_paths` (`DEVFLOW_ARTIFACT_PATHS` /
    `policy.default_artifact_paths`) are exempted alongside `allowed_scope` but NEVER override `out_of_scope`."""
    findings: list[str] = []
    files = sorted(set(filenames))
    cls = classify_paths_against_scope(
        files,
        allowed_scope=allowed_scope,
        out_of_scope=out_of_scope,
        test_paths=test_paths,
        exempt_paths=exempt_paths,
    )
    if violated := cls["out_of_scope"]:
        findings.append(
            f"改動觸及卡片禁止範圍（Out-of-Scope）：{', '.join(violated[:10])}"
            + (f" 等共 {len(violated)} 檔" if len(violated) > 10 else "")
        )
    if outside := cls["outside"]:
        findings.append(
            f"改動超出卡片宣告範圍（Allowed-Scope={', '.join(allowed_scope or [])}）：{', '.join(outside[:10])}"
            + (f" 等共 {len(outside)} 檔" if len(outside) > 10 else "")
        )
    effective_count = len(files) if file_count is None else int(file_count)
    if max_diff_files and max_diff_files > 0 and effective_count > max_diff_files:
        findings.append(
            f"單一 PR 改動 {effective_count} 個檔案，超過上限 {max_diff_files} 檔（請拆小或確認是否夾帶無關重構）"
        )
    return findings


def body_hygiene_leaks(text: str) -> list[str]:
    """Return labels of technical leaks found in human-facing card body text."""
    return [label for label, pat in LEAK_PATTERNS if pat.search(text or "")]


_CARD_SECTION_HEAD_RE = re.compile(r"^##[ \t]+(.+?)[ \t]*$", re.M)
_CLAUSE_SPLIT_RE = re.compile(r"[\n。；;]+")
_USER_SECTION_RE = re.compile(r"^##[ \t]+(?:使用者原話|使用者決定)[ \t]*\n.*?(?=^## |\Z)", re.M | re.S)
IMMUTABLE_DECISION_LINE_RE = re.compile(r"^-\s*\[E#(\d+)\s+(\d{4}-\d{2}-\d{2})\]\s+(.+?)\s*$")
_DECISION_EID_LOOSE_RE = re.compile(r"\[\s*E#\s*(\d+)\b")


def strip_user_sections(body: str | None) -> str:
    """Remove verbatim user sections (`## 使用者原話`, `## 使用者決定`) before leak checks on an EPIC."""
    return _USER_SECTION_RE.sub("", body or "")


def _parse_immutable_decision_entries(body: str | None) -> tuple[dict[int, str], list[int]]:
    """Return `(entries_by_eid, duplicate_eids)` inside `## 使用者決定` sections."""
    entries: dict[int, str] = {}
    duplicates: list[int] = []
    for heading, raw in parse_card_sections(body):
        if heading != "使用者決定":
            continue
        for line in raw.splitlines():
            m = IMMUTABLE_DECISION_LINE_RE.match(line.strip())
            if not m:
                continue
            eid = int(m.group(1))
            clean_line = line.strip()
            if eid in entries:
                duplicates.append(eid)
            else:
                entries[eid] = clean_line
    return entries, duplicates


def extract_immutable_user_decisions(body: str | None) -> dict[int, str]:
    """Extract event-keyed verbatim user decision lines (`- [E#<id> YYYY-MM-DD] ...`)."""
    entries, _ = _parse_immutable_decision_entries(body)
    return entries


def append_verbatim_user_decision(
    body: str | None,
    event_id: int,
    text: str,
    *,
    date_str: str | None = None,
) -> str:
    """Idempotently append an immutable `- [E#<id> YYYY-MM-DD] <verbatim>` entry under `## 使用者決定`."""
    raw_body = body or ""
    eid = int(event_id)
    if eid in extract_immutable_user_decisions(raw_body):
        return raw_body
    norm_text = re.sub(r"\s*\n+\s*", " / ", (text or "").strip()) or "(empty)"
    stamp = (date_str or date.today().isoformat()).strip()
    entry_line = f"- [E#{eid} {stamp}] {norm_text}"

    head_m = re.search(r"^##[ \t]+使用者決定[ \t]*\r?$", raw_body, re.M)
    if not head_m:
        base = raw_body.rstrip()
        if not base:
            return f"## 使用者決定\n{entry_line}\n"
        return f"{base}\n\n## 使用者決定\n{entry_line}\n"

    sec_start = head_m.end()
    next_m = re.search(r"^##[ \t]+", raw_body[sec_start:], re.M)
    sec_end = sec_start + next_m.start() if next_m else len(raw_body)
    sec_content = raw_body[sec_start:sec_end].rstrip()
    prefix = raw_body[:sec_start] + (sec_content if sec_content else "")
    suffix = raw_body[sec_end:]
    if suffix:
        return f"{prefix}\n{entry_line}\n\n{suffix.lstrip()}"
    return f"{prefix}\n{entry_line}\n"


def immutable_user_decision_problems(old_body: str | None, new_body: str | None) -> list[str]:
    """Fail closed when `new_body` deletes, alters, duplicates, or forges `[E#<id>]` decision entries."""
    old_map, _ = _parse_immutable_decision_entries(old_body)
    new_map, dup_eids = _parse_immutable_decision_entries(new_body)
    findings: list[str] = []
    for eid in sorted(set(dup_eids)):
        findings.append(f"`## 使用者決定` 中事件 E#{eid} 不可重複出現")
    for eid, old_line in sorted(old_map.items()):
        if eid not in new_map:
            findings.append(f"禁止刪除 `## 使用者決定` 中已鎖定的事件 E#{eid} 原文")
        elif new_map[eid] != old_line:
            findings.append(f"禁止改寫 `## 使用者決定` 中已鎖定的事件 E#{eid} 原文")
    for eid in sorted(set(new_map) - set(old_map)):
        findings.append(f"禁止透過卡片編輯偽造或新增 `[E#{eid}]` 使用者決定；僅可由 `devflow answer` 寫入")
    # Also reject malformed/mangled E#<id> tags in ## 使用者決定 that aren't exact existing lines
    valid_lines = set(old_map.values())
    for heading, raw in parse_card_sections(new_body):
        if heading != "使用者決定":
            continue
        for raw_line in raw.splitlines():
            s = raw_line.strip()
            if not s or IMMUTABLE_DECISION_LINE_RE.match(s):
                continue
            if (lm := _DECISION_EID_LOOSE_RE.search(s)) and s not in valid_lines:
                findings.append(
                    f"`## 使用者決定` 中的 `[E#{lm.group(1)}]` 格式受損或遭改寫；請完整保留原始 `- [E#...] YYYY-MM-DD` 行"
                )
    return findings


def parse_card_sections(body: str | None) -> list[tuple[str, str]]:
    """Split a card body into ordered `(heading, content)` pairs (`""` for leading preamble)."""
    text = body or ""
    matches = list(_CARD_SECTION_HEAD_RE.finditer(text))
    if not matches:
        stripped = text.strip()
        return [("", stripped)] if stripped else []
    sections: list[tuple[str, str]] = []
    preamble = text[:matches[0].start()].strip()
    if preamble:
        sections.append(("", preamble))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        sections.append((m.group(1).strip(), text[m.end():end].strip()))
    return sections


def strip_excluded_card_fields(text: str, excluded_fields: list[str] | tuple[str, ...]) -> str:
    """Drop single-line structured directive fields (`Field: ...`) exempt from handoff checks."""
    fields = [re.escape(str(f).strip()) for f in (excluded_fields or ()) if str(f).strip()]
    if not fields:
        return text or ""
    field_re = re.compile(rf"^\s*(?:{'|'.join(fields)})[：:]", re.I)
    return "\n".join(line for line in (text or "").splitlines() if not field_re.match(line))


def _compile_patterns(raw_patterns: list[str] | tuple[str, ...], *, flags: int = 0) -> list[re.Pattern[str]]:
    compiled: list[re.Pattern[str]] = []
    for pat in raw_patterns or ():
        if not isinstance(pat, str) or not pat.strip():
            continue
        try:
            compiled.append(re.compile(pat, flags))
        except re.error:
            continue
    return compiled


def _compile_clause_rules(
    raw_clauses: list[dict[str, Any]] | tuple[dict[str, Any], ...] | None,
    *,
    default_label: str,
) -> list[tuple[str, str, list[re.Pattern[str]]]]:
    compiled: list[tuple[str, str, list[re.Pattern[str]]]] = []
    for item in raw_clauses or ():
        if not isinstance(item, dict):
            continue
        stage = str(item.get("stage") or "downstream").strip()
        label = str(item.get("label") or item.get("id") or default_label).strip()
        pats = _compile_patterns(item.get("patterns") or (), flags=re.I)
        if pats:
            compiled.append((stage, label, pats))
    return compiled


def _scan_clause_rules(
    body: str | None,
    compiled_rules: list[tuple[str, str, list[re.Pattern[str]]]],
    *,
    excluded_sections: set[str] | None = None,
    excluded_fields: list[str] | tuple[str, ...] = (),
    negations: list[re.Pattern[str]] = (),
) -> list[tuple[str, str, str, str]]:
    """Scan body sections against compiled clause rules, deduplicating `(sec_label, stage, label)`."""
    if not compiled_rules:
        return []
    skip_secs = excluded_sections or set()
    hits: list[tuple[str, str, str, str]] = []
    seen: set[tuple[str, str, str]] = set()
    for heading, raw_section in parse_card_sections(body):
        if heading in skip_secs:
            continue
        cleaned = strip_excluded_card_fields(raw_section, excluded_fields)
        if not cleaned.strip():
            continue
        sec_label = f"`## {heading}`" if heading else "卡片前言"
        for clause in _CLAUSE_SPLIT_RE.split(cleaned):
            clause_str = clause.strip()
            if not clause_str:
                continue
            for stage, label, pats in compiled_rules:
                for pat in pats:
                    m = pat.search(clause_str)
                    if not m:
                        continue
                    if negations:
                        prefix = clause_str[max(0, m.start() - 28):m.start()]
                        if any(neg.search(prefix) for neg in negations):
                            continue
                    sig = (sec_label, stage, label)
                    if sig in seen:
                        break
                    seen.add(sig)
                    hits.append((sec_label, stage, label, m.group(0).strip()))
                    break
    return hits


def post_handoff_problems(kind: str | None, body: str | None, handoff_rules: dict | None) -> list[str]:
    """Detect post-handoff lifecycle criteria (review/approval, merge/deploy, live acceptance)
    leaked into author-stage card sections before handoff, driven declaratively by policy rules."""
    if not isinstance(handoff_rules, dict):
        return []
    target_cards = {str(k).strip().upper() for k in (handoff_rules.get("cards") or ()) if str(k).strip()}
    if not kind or kind.strip().upper() not in target_cards:
        return []
    excluded_sections = {str(s).strip() for s in (handoff_rules.get("excluded_sections") or ()) if str(s).strip()}
    if done_heading := str(handoff_rules.get("done_heading") or "").strip():
        excluded_sections.add(done_heading.lstrip("#").strip())
    excluded_fields = list(handoff_rules.get("excluded_fields") or ())
    negations = _compile_patterns(handoff_rules.get("negation_prefixes") or (), flags=re.I)
    compiled_rules = _compile_clause_rules(
        handoff_rules.get("post_handoff_clauses"), default_label="下游階段條件"
    )
    findings: list[str] = []
    for sec_label, stage, label, snippet in _scan_clause_rules(
        body,
        compiled_rules,
        excluded_sections=excluded_sections,
        excluded_fields=excluded_fields,
        negations=negations,
    ):
        findings.append(
            f"{sec_label} 不可要求{label}（「{snippet}」屬於送審後 `{stage}` 階段）："
            "goal_mode 會在送審前卡死；請只寫送審前可驗證交付，或移入 `Non-Goals` / repo 政策 / `[SHIP]` / EPIC"
        )
    return findings


def ship_contract_problems(
    kind: str | None,
    body: str | None,
    *,
    epic_body: str | None = None,
    repo_cfg: dict[str, str] | None = None,
    ship_rules: dict[str, Any] | None = None,
) -> list[str]:
    """Detect self-contradictory anti-merge / anti-auto-deploy directives on `[SHIP]` cards
    under active `deliver` EPICs."""
    rules = ship_rules if isinstance(ship_rules, dict) else policy_lib.ship_contract_rules()
    target_cards = {str(k).strip().upper() for k in (rules.get("cards") or ()) if str(k).strip()}
    if not kind or kind.strip().upper() not in target_cards:
        return []
    if epic_body is not None:
        epic_mode, _ = parse_epic_mode(epic_body)
        allow_write_override, _ = parse_epic_allow_write(epic_body)
        mode_cfg = policy_lib.mode_config(None, epic_mode)
        pipe_spec = pipeline_lib.parse_epic_pipeline(epic_body, epic_mode=epic_mode)
        effective_allow_write = bool(mode_cfg.get("allow_write", True)) and (allow_write_override is not False)
        if (not effective_allow_write) or (not pipeline_lib.requires_ship_for_epic(pipe_spec, mode_cfg)):
            return []

    excluded_fields = list(rules.get("excluded_fields") or ())
    merge_rules = _compile_clause_rules(rules.get("forbid_merge_clauses"), default_label="禁止或擱置標準合併")
    findings: list[str] = []
    for sec_label, _stage, label, snippet in _scan_clause_rules(
        body, merge_rules, excluded_fields=excluded_fields
    ):
        findings.append(
            f"{sec_label} 違反交付契約（{label}：「{snippet}」）："
            "在 `Mode: deliver`（且未設 `Stop-After: review`）下，`[SHIP]` 通過既有審查與 CI 閘門後必須執行標準 `devflow ship merge`"
        )

    if repo_cfg is not None and policy_lib.repo_deploys(repo_cfg) and not policy_lib.repo_deploy_manual_only(repo_cfg):
        deploy_rules = _compile_clause_rules(
            rules.get("forbid_auto_deploy_clauses"), default_label="禁止標準自動部署"
        )
        for sec_label, _stage, label, snippet in _scan_clause_rules(
            body, deploy_rules, excluded_fields=excluded_fields
        ):
            findings.append(
                f"{sec_label} 與 repo 部署宣告衝突（{label}：「{snippet}」）："
                "本 repo 設為 `DEVFLOW_DEPLOY=true` 且 `DEVFLOW_DEPLOY_MANUAL_ONLY=false`，標準合併即依契約自動部署，不可在 `[SHIP]` 卡禁止觸發部署"
            )
    return findings


def extract_kanban_task_id(pr_body: str | None) -> str | None:
    m = KANBAN_TASK_RE.search(pr_body or "")
    return m.group(1) if m else None


def build_goal_context(
    *,
    epic_id: str | None,
    epic_title: str | None,
    epic_body: str | None,
    card_id: str | None = None,
    card_title: str | None = None,
    card_body: str | None = None,
) -> dict | None:
    """Assemble structured goal context passed into `check_pr` / `judge()` for scope-diff verification."""
    if not epic_body and not card_body:
        return None
    epic_secs = parse_epic_sections(epic_body)
    epic_mode, _ = parse_epic_mode(epic_body)
    contract = parse_card_contract(card_body)
    raw_do_not_touch = epic_secs.get("不能碰") or ""
    do_not_touch = raw_do_not_touch[:1000]
    merged_oos = list(dict.fromkeys([*contract["out_of_scope"], *extract_do_not_touch_paths(raw_do_not_touch)]))
    ctx = {
        "epic_id": epic_id,
        "epic_title": epic_title or "",
        "epic_mode": epic_mode,
        "user_said": (epic_secs.get("使用者原話") or "")[:2000],
        "user_decisions": (epic_secs.get("使用者決定") or "")[:1500],
        "epic_goal": (epic_secs.get("目標") or "")[:1000],
        "epic_ac": (epic_secs.get("驗收") or "")[:2500],
        "do_not_touch": do_not_touch,
        "card_id": card_id,
        "card_title": card_title or "",
        "card_body": (card_body or "")[:1500],
        "allowed_scope": contract["allowed_scope"],
        "out_of_scope": merged_oos,
        "non_goals": contract["non_goals"],
    }
    return ctx
