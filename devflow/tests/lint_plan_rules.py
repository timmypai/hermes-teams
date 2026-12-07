#!/usr/bin/env python3
"""Static lint checks for PLAN_RULE_REGISTRY, immutable-metadata invariants, and no hardcoding."""
from __future__ import annotations

import ast
import importlib.machinery
import importlib.util
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
DEVFLOW_BIN = ROOT / "devflow" / "bin" / "devflow"
KANBAN_ADAPTER = ROOT / "devflow" / "lib" / "kanban_adapter.py"

FORBIDDEN_HARDCODE_PATTERNS = [
    (re.compile(r"/home/[A-Za-z0-9._-]+"), "hardcoded /home/<user> path"),
    (re.compile(r"/Users/[A-Za-z0-9._-]+"), "hardcoded /Users/<user> path"),
    (re.compile(r"\bp_[0-9a-f]{6,}\b"), "hardcoded project ID literal"),
    (re.compile(r"\b(?:auto-ontology|teams-transcription|devflow-smoke)\b"), "hardcoded board/repo slug"),
]

CHECKED_FUNCTIONS_DEVFLOW = frozenset({
    "_board_legacy_project_context",
    "stale_board_card_migrations",
    "migrate_board_open_cards",
    "binding_plan",
    "bind_project",
    "_make_plan_finding",
    "classify_plan_rule_message",
    "plan_rule_findings",
    "plan_rules",
    "operator_escalate_reason",
    "_plan_adj_body",
    "open_plan_adj",
})

CHECKED_FUNCTIONS_ADAPTER = frozenset({
    "list_stale_project_tasks",
    "migrate_open_tasks",
})


def _load_devflow_module():
    import os
    lib = str(ROOT / "devflow" / "lib")
    if lib not in sys.path:
        sys.path.insert(0, lib)
    prev_root = os.environ.get("DEVFLOW_ROOT")
    os.environ["DEVFLOW_ROOT"] = str(ROOT / "devflow")
    try:
        loader = importlib.machinery.SourceFileLoader("devflow_lint_mod", str(DEVFLOW_BIN))
        spec = importlib.util.spec_from_loader("devflow_lint_mod", loader)
        assert spec is not None
        mod = importlib.util.module_from_spec(spec)
        loader.exec_module(mod)
        return mod
    finally:
        if prev_root is None:
            os.environ.pop("DEVFLOW_ROOT", None)
        else:
            os.environ["DEVFLOW_ROOT"] = prev_root


def check_plan_rule_registry() -> list[str]:
    errors: list[str] = []
    mod = _load_devflow_module()
    registry = getattr(mod, "PLAN_RULE_REGISTRY", None)
    if not isinstance(registry, dict) or not registry:
        return ["PLAN_RULE_REGISTRY missing or empty in devflow/bin/devflow"]

    valid_owners = {"orchestrator", "operator"}
    valid_modes = {"adj", "operator_escalate"}

    for key, spec in registry.items():
        if not isinstance(spec, dict):
            errors.append(f"PLAN_RULE_REGISTRY[{key!r}] is not a dict")
            continue
        if spec.get("code") != key:
            errors.append(f"PLAN_RULE_REGISTRY[{key!r}]['code']={spec.get('code')!r} does not match key")
        owner = spec.get("owner")
        mode = spec.get("repair_mode")
        immutable = spec.get("immutable_metadata")
        if owner not in valid_owners:
            errors.append(f"PLAN_RULE_REGISTRY[{key!r}]: invalid owner {owner!r}")
        if mode not in valid_modes:
            errors.append(f"PLAN_RULE_REGISTRY[{key!r}]: invalid repair_mode {mode!r}")
        if not isinstance(immutable, bool):
            errors.append(f"PLAN_RULE_REGISTRY[{key!r}]: immutable_metadata must be bool, got {immutable!r}")
        if immutable and mode == "adj":
            errors.append(
                f"PLAN_RULE_REGISTRY[{key!r}]: immutable-metadata rule MUST NOT have repair_mode='adj'"
            )
        if immutable and owner != "operator":
            errors.append(
                f"PLAN_RULE_REGISTRY[{key!r}]: immutable-metadata rule MUST have owner='operator'"
            )

    outside = registry.get("outside_project")
    if not isinstance(outside, dict):
        errors.append("PLAN_RULE_REGISTRY missing required rule 'outside_project'")
    else:
        if outside.get("owner") != "operator" or outside.get("repair_mode") != "operator_escalate":
            errors.append("outside_project must have owner='operator' and repair_mode='operator_escalate'")
        if not outside.get("immutable_metadata"):
            errors.append("outside_project must declare immutable_metadata=True")
        if outside.get("matcher") is None:
            errors.append("outside_project must declare a compiled regex matcher")

    # AST verification: every finding appended in plan_rule_findings() must go through _make_plan_finding(<code>, ...)
    # with a literal code registered in PLAN_RULE_REGISTRY.
    src = DEVFLOW_BIN.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(DEVFLOW_BIN))
    fn_node = next(
        (n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "plan_rule_findings"),
        None,
    )
    if fn_node is None:
        errors.append("plan_rule_findings() not found in devflow/bin/devflow")
        return errors

    used_codes: set[str] = set()
    for node in ast.walk(fn_node):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            if isinstance(node.func.value, ast.Name) and node.func.value.id == "found":
                if node.func.attr != "append":
                    errors.append(
                        f"plan_rule_findings line {node.lineno}: use found.append(_make_plan_finding(...)), not found.{node.func.attr}()"
                    )
                    continue
                if len(node.args) != 1 or not isinstance(node.args[0], ast.Call):
                    errors.append(
                        f"plan_rule_findings line {node.lineno}: found.append() must wrap _make_plan_finding(code, msg)"
                    )
                    continue
                inner = node.args[0]
                if not (isinstance(inner.func, ast.Name) and inner.func.id == "_make_plan_finding"):
                    errors.append(
                        f"plan_rule_findings line {node.lineno}: found.append() must call _make_plan_finding()"
                    )
                    continue
                if not inner.args or not isinstance(inner.args[0], ast.Constant) or not isinstance(inner.args[0].value, str):
                    errors.append(
                        f"plan_rule_findings line {node.lineno}: _make_plan_finding() first arg must be a string literal code"
                    )
                    continue
                code = inner.args[0].value
                used_codes.add(code)
                if code not in registry:
                    errors.append(
                        f"plan_rule_findings line {node.lineno}: unregistered rule code {code!r}"
                    )
        elif isinstance(node, ast.AugAssign) and isinstance(node.target, ast.Name) and node.target.id == "found":
            errors.append(
                f"plan_rule_findings line {node.lineno}: do not mutate `found += ...` directly; use _make_plan_finding()"
            )

    unused = set(registry) - used_codes
    if unused:
        errors.append(f"PLAN_RULE_REGISTRY has unused rule codes not emitted by plan_rule_findings(): {sorted(unused)}")

    return errors


def check_no_hardcoded_identifiers() -> list[str]:
    errors: list[str] = []
    targets = [
        (DEVFLOW_BIN, CHECKED_FUNCTIONS_DEVFLOW),
        (KANBAN_ADAPTER, CHECKED_FUNCTIONS_ADAPTER),
    ]
    for path, fn_names in targets:
        src = path.read_text(encoding="utf-8")
        lines = src.splitlines()
        tree = ast.parse(src, filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and node.name in fn_names:
                segment = "\n".join(lines[node.lineno - 1 : node.end_lineno])
                for rx, label in FORBIDDEN_HARDCODE_PATTERNS:
                    if m := rx.search(segment):
                        errors.append(
                            f"{path.name}:{node.name}: {label} ({m.group(0)!r})"
                        )
    return errors


def main() -> int:
    errors = check_plan_rule_registry() + check_no_hardcoded_identifiers()
    if errors:
        for err in errors:
            print(f"LINT FAIL: {err}", file=sys.stderr)
        return 1
    print("plan rule registry & no-hardcoding lint passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
