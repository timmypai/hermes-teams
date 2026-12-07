#!/usr/bin/env python3
"""Static AST lint checks for declarative isolation_mode policy, fail-closed gates, and no hardcoding."""
from __future__ import annotations

import ast
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[2]
TRUST_PY = ROOT / "devflow" / "lib" / "trust.py"
DEVFLOW_BIN = ROOT / "devflow" / "bin" / "devflow"

REQUIRED_MODES = frozenset({"os_isolated", "single_user_desktop"})
REQUIRED_POLICY_KEYS = frozenset({
    "allow_pr_review",
    "allow_ship_merge",
    "allow_deploy",
    "require_os_credential_isolation",
})
REQUIRED_GATED_COMMANDS = ("cmd_ship_merge", "cmd_operate")

FORBIDDEN_HARDCODE_PATTERNS = [
    (re.compile(r"/home/[A-Za-z0-9._-]+"), "hardcoded /home/<user> path"),
    (re.compile(r"/Users/[A-Za-z0-9._-]+"), "hardcoded /Users/<user> path"),
    (re.compile(r"[A-Za-z]:\\\\Users\\\\[A-Za-z0-9._-]+"), "hardcoded Windows user path"),
    (re.compile(r"\bp_[0-9a-f]{6,}\b"), "hardcoded project ID literal"),
    (re.compile(r"https?://github\.com/[A-Za-z0-9._-]+/[A-Za-z0-9._-]+"), "hardcoded GitHub repository URL"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{10,}\b"), "hardcoded GitHub token"),
    (re.compile(r"\b[A-Za-z0-9._-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "hardcoded email/account identifier"),
]


def _module_assignment(tree: ast.Module, name: str) -> ast.AST | None:
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == name:
                    return node.value
        elif isinstance(node, ast.AnnAssign):
            if isinstance(node.target, ast.Name) and node.target.id == name and node.value is not None:
                return node.value
    return None


def check_trust_registry(trust_path: Path = TRUST_PY) -> list[str]:
    errors: list[str] = []
    src = trust_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(trust_path))

    default_node = _module_assignment(tree, "DEFAULT_ISOLATION_MODE")
    if default_node is None:
        errors.append(f"{trust_path.name}: DEFAULT_ISOLATION_MODE is missing")
    else:
        try:
            default_val = ast.literal_eval(default_node)
        except (ValueError, SyntaxError) as exc:
            errors.append(f"{trust_path.name}: DEFAULT_ISOLATION_MODE must be a string literal ({exc})")
        else:
            if default_val != "os_isolated":
                errors.append(
                    f"{trust_path.name}: DEFAULT_ISOLATION_MODE must be 'os_isolated', got {default_val!r}"
                )

    reg_node = _module_assignment(tree, "ISOLATION_MODE_REGISTRY")
    if reg_node is None:
        errors.append(f"{trust_path.name}: ISOLATION_MODE_REGISTRY is missing")
        return errors

    try:
        registry = ast.literal_eval(reg_node)
    except (ValueError, SyntaxError) as exc:
        errors.append(f"{trust_path.name}: ISOLATION_MODE_REGISTRY must be a static literal dict ({exc})")
        return errors

    if not isinstance(registry, dict) or not registry:
        errors.append(f"{trust_path.name}: ISOLATION_MODE_REGISTRY must be a non-empty dict")
        return errors

    missing_modes = sorted(REQUIRED_MODES - set(registry))
    if missing_modes:
        errors.append(f"{trust_path.name}: ISOLATION_MODE_REGISTRY missing required modes: {missing_modes}")

    for mode, spec in registry.items():
        if not isinstance(mode, str) or not mode:
            errors.append(f"{trust_path.name}: ISOLATION_MODE_REGISTRY key must be non-empty str, got {mode!r}")
            continue
        if not isinstance(spec, dict):
            errors.append(f"{trust_path.name}: ISOLATION_MODE_REGISTRY[{mode!r}] must be a dict")
            continue
        keys = set(spec.keys())
        if keys != REQUIRED_POLICY_KEYS:
            errors.append(
                f"{trust_path.name}: ISOLATION_MODE_REGISTRY[{mode!r}] keys must be "
                f"{sorted(REQUIRED_POLICY_KEYS)}, got {sorted(keys)}"
            )
            continue
        for key, val in spec.items():
            if type(val) is not bool:
                errors.append(
                    f"{trust_path.name}: ISOLATION_MODE_REGISTRY[{mode!r}][{key!r}] must be bool, got {val!r}"
                )

    desktop = registry.get("single_user_desktop")
    if isinstance(desktop, dict):
        if desktop.get("allow_ship_merge") is not False:
            errors.append(
                f"{trust_path.name}: single_user_desktop MUST declare allow_ship_merge=False"
            )
        if desktop.get("allow_deploy") is not False:
            errors.append(
                f"{trust_path.name}: single_user_desktop MUST declare allow_deploy=False"
            )
        if desktop.get("require_os_credential_isolation") is not False:
            errors.append(
                f"{trust_path.name}: single_user_desktop MUST declare require_os_credential_isolation=False"
            )

    isolated = registry.get("os_isolated")
    if isinstance(isolated, dict):
        if isolated.get("require_os_credential_isolation") is not True:
            errors.append(
                f"{trust_path.name}: os_isolated MUST declare require_os_credential_isolation=True"
            )

    return errors


def _calls_isolation_policy(fn_node: ast.FunctionDef) -> bool:
    for node in ast.walk(fn_node):
        if isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id == "isolation_policy":
                return True
            if isinstance(func, ast.Attribute) and func.attr == "isolation_policy":
                return True
    return False


def check_command_enforcement(devflow_bin_path: Path = DEVFLOW_BIN) -> list[str]:
    errors: list[str] = []
    src = devflow_bin_path.read_text(encoding="utf-8")
    tree = ast.parse(src, filename=str(devflow_bin_path))
    fns = {
        node.name: node
        for node in tree.body
        if isinstance(node, ast.FunctionDef)
    }
    for cmd_name in REQUIRED_GATED_COMMANDS:
        fn_node = fns.get(cmd_name)
        if fn_node is None:
            errors.append(f"{devflow_bin_path.name}: required handler {cmd_name}() not found")
            continue
        if not _calls_isolation_policy(fn_node):
            errors.append(
                f"{devflow_bin_path.name}:{cmd_name}: must enforce trust_lib.isolation_policy() fail-closed"
            )
    return errors


def check_no_hardcoded_identifiers(trust_path: Path = TRUST_PY) -> list[str]:
    errors: list[str] = []
    src = trust_path.read_text(encoding="utf-8")
    lines = src.splitlines()
    tree = ast.parse(src, filename=str(trust_path))

    def _scan_node(node: ast.AST, scope_label: str) -> None:
        start = getattr(node, "lineno", None)
        end = getattr(node, "end_lineno", None)
        if start is not None and end is not None:
            segment = "\n".join(lines[start - 1 : end])
            for rx, label in FORBIDDEN_HARDCODE_PATTERNS:
                if m := rx.search(segment):
                    errors.append(f"{trust_path.name}:{scope_label}: {label} ({m.group(0)!r})")
                    return
        for child in ast.walk(node):
            if isinstance(child, ast.Constant) and isinstance(child.value, str):
                for rx, label in FORBIDDEN_HARDCODE_PATTERNS:
                    if m := rx.search(child.value):
                        errors.append(f"{trust_path.name}:{scope_label}: {label} ({m.group(0)!r})")
                        return

    for node in tree.body:
        if isinstance(node, ast.Assign):
            names = [t.id for t in node.targets if isinstance(t, ast.Name)]
            label = ",".join(names) or f"line_{node.lineno}"
            _scan_node(node, label)
        elif isinstance(node, ast.AnnAssign):
            label = node.target.id if isinstance(node.target, ast.Name) else f"line_{node.lineno}"
            _scan_node(node, label)
        elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            _scan_node(node, node.name)

    return errors


def check_all(trust_path: Path = TRUST_PY, devflow_bin_path: Path = DEVFLOW_BIN) -> list[str]:
    return (
        check_trust_registry(trust_path)
        + check_command_enforcement(devflow_bin_path)
        + check_no_hardcoded_identifiers(trust_path)
    )


def main() -> int:
    errors = check_all()
    if errors:
        for err in errors:
            print(f"LINT FAIL: {err}", file=sys.stderr)
        return 1
    print("isolation policy registry, fail-closed gates & no-hardcoding lint passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
