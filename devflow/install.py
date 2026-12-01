#!/usr/bin/env python3
"""Install devflow into the Hermes container (run as the hermes user).

Idempotent. Configures the 7 profiles (default = Hermes) from roles.json:
SOUL, profile description, skills (team + mattpocock + pstack allowlist),
config keys, profile .env, developer Codex launcher, and removes the
superseded seven-bot skills/cron (moved to a timestamped backup).
"""
from __future__ import annotations

import fnmatch
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from ruamel.yaml import YAML

os.umask(0o022)


def _site_path(name: str) -> Path:
    path = Path(os.environ.get(name, ""))
    if not path.is_absolute():
        sys.exit(f"set {name} to the absolute path in the Hermes runtime")
    return path


def _executable(variable: str, name: str) -> str:
    command = os.environ.get(variable, name)
    path = shutil.which(command)
    if not path:
        sys.exit(f"{command!r} is not executable; set {variable}")
    return os.path.abspath(path)


DATA = _site_path("DEVFLOW_HERMES_DATA")
ROOT = _site_path("DEVFLOW_ROOT")
_KIT_DIR = Path(__file__).resolve().parent
if str(_KIT_DIR) not in sys.path:
    sys.path.insert(0, str(_KIT_DIR))
from lib import lint_engine, policy, prompt_audit, trust, vendor as vendor_lib  # noqa: E402

ROLES = policy.load_roles(ROOT)
VENDOR = ROOT / "vendor" / "mattpocock-skills"
MP_REPO = policy.required_setting(ROLES, "mattpocock_skills", "repo")
MP_SHA = policy.required_setting(ROLES, "mattpocock_skills", "sha")
STAMP = os.environ.get("DEVFLOW_INSTALL_STAMP", time.strftime("%Y%m%dT%H%M%S"))
if not re.fullmatch(r"[0-9]{8}T[0-9]{6}", STAMP):
    sys.exit("invalid DevFlow installer backup timestamp")
BACKUP = DATA / "devflow-backup" / STAMP
HERMES = _executable("DEVFLOW_HERMES_BIN", "hermes")
CODEX = _executable("DEVFLOW_CODEX_BIN", "codex")
MARK_BEGIN, MARK_END = "<!-- devflow:begin -->", "<!-- devflow:end -->"
log_lines: list[str] = []


def log(msg: str) -> None:
    print(msg)
    log_lines.append(msg)


def home_of(role: str) -> Path:
    return DATA if role == "default" else DATA / "profiles" / role


def sh(cmd: list[str], *, home: Path | None = None, check: bool = True, gh_role: str | None = None) -> str:
    env = trust.gh_env(ROLES, gh_role) if gh_role is not None else os.environ.copy()
    env = {k: v for k, v in env.items() if not k.startswith("HERMES_KANBAN")}
    if home is not None:
        env["HERMES_HOME"] = str(home)
    p = subprocess.run(cmd, env=env, text=True, capture_output=True)
    if check and p.returncode != 0:
        sys.exit(f"FAILED {' '.join(cmd)}\n{p.stdout}\n{p.stderr}")
    return p.stdout


def backup(path: Path) -> None:
    if not path.exists():
        return
    dest = BACKUP / path.relative_to(DATA)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if path.is_dir():
        shutil.copytree(path, dest, symlinks=True, dirs_exist_ok=True)
    else:
        shutil.copy2(path, dest)


def retire(path: Path) -> None:
    """Move a superseded file/dir into the backup."""
    dest = BACKUP / "retired" / path.relative_to(DATA)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.move(str(path), str(dest))
    log(f"retired {path}")


# --- skills -----------------------------------------------------------------

def vendor_mattpocock() -> dict[str, Path]:
    try:
        vendor_lib.sync_pinned_git_repo(VENDOR, MP_REPO, MP_SHA, log_fn=log)
    except (ValueError, RuntimeError) as err:
        sys.exit(f"FAILED vendor_mattpocock: {err}")
    return vendor_lib.discover_mattpocock_skills(VENDOR)


def pstack_names() -> list[str]:
    d = DATA / "plugins" / "pstack" / "skills"
    return sorted(p.name for p in d.iterdir() if (p / "SKILL.md").exists())


def build_role_dir(role: str, spec: dict, mp: dict[str, Path]) -> Path:
    d = ROOT / "roles" / role
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    for name in spec["team"]:
        (d / name).symlink_to(ROOT / "skills" / name)
    for name in spec["mattpocock"]:
        if name not in mp:
            sys.exit(f"mattpocock skill {name!r} not found in {VENDOR}")
        (d / name).symlink_to(mp[name])
    return d


def retire_obsolete_skills() -> None:
    patterns = ROLES["obsolete_skills"]["root"]
    for skill_md in list((DATA / "skills").rglob("SKILL.md")):
        skill = skill_md.parent
        if skill.exists() and any(fnmatch.fnmatch(skill.name, pat) for pat in patterns):
            retire(skill)
    homes = [home_of(role) for role in sorted(ROLES["roles"])]
    for prof in homes:
        if prof == DATA:
            continue
        sk = prof / "skills"
        if not sk.is_dir():
            continue
        for child in sorted(sk.iterdir()):
            if any(fnmatch.fnmatch(child.name, pat) for pat in ROLES["obsolete_skills"]["profiles"]):
                retire(child)
    for snap in (home / ".skills_prompt_snapshot.json" for home in homes):
        if snap.exists():
            snap.unlink()


def audit_worker_profile_skills() -> list[dict[str, str]]:
    """Report agent/curator-created or mutated skills left in managed worker profiles."""
    findings = prompt_audit.audit_managed_profile_skills(DATA / "profiles", ROLES)
    for item in findings:
        log(f"WARNING managed profile skill drift: {item['role']}/{item['skill']} ({item['path']}): {item['detail']}")
    return findings


# --- per-profile ----------------------------------------------------------------

def base_persona() -> str:
    text = (DATA / "SOUL.md").read_text() if (DATA / "SOUL.md").exists() else ""
    first = text.split("\n", 1)[0].strip()
    return first if first.startswith("You are Hermes Agent") else (
        "You are Hermes Agent, built by Nous Research. Be direct and concise.")


def write_soul(role: str, home: Path, persona: str) -> None:
    body = (ROOT / "souls" / f"{role}.md").read_text().strip()
    (home / "SOUL.md").write_text(f"{persona}\n\n{MARK_BEGIN}\n{body}\n{MARK_END}\n")


def write_profile_yaml(home: Path, spec: dict) -> None:
    path = home / "profile.yaml"
    yaml = YAML()
    yaml.width = 4096
    data = yaml.load(path.read_text()) if path.exists() else {}
    data = data or {}
    data["description"] = spec["description"]
    data["description_auto"] = False
    with path.open("w") as fh:
        yaml.dump(data, fh)


def _parse_config_value(value: str):
    """Decode roles.json CLI-style strings into native YAML values."""
    try:
        return json.loads(value)
    except ValueError:
        pass
    s = value.strip()
    if s.startswith("[") and s.endswith("]"):
        inner = s[1:-1].strip()
        if not inner:
            return []
        return [item.strip().strip("'\"") for item in inner.split(",") if item.strip()]
    return value


def _apply_config_updates(home: Path, updates: dict[str, str], unsets: list[str]) -> None:
    """Atomically apply dotted config.yaml updates/unsets without invoking `hermes config` CLI
    (which bootstraps logs/, backups/config/, cache/scratch/.last_prune, .env.lock outside rollout scope)."""
    if not updates and not unsets:
        return
    path = home / "config.yaml"
    yaml = YAML()
    yaml.width = 4096
    cfg = (yaml.load(path.read_text()) if path.exists() else None) or {}
    for key, raw_val in updates.items():
        parts = key.split(".")
        node = cfg
        for part in parts[:-1]:
            nxt = node.get(part)
            if not isinstance(nxt, dict):
                nxt = {}
                node[part] = nxt
            node = nxt
        node[parts[-1]] = _parse_config_value(raw_val)
    for key in unsets:
        parts = key.split(".")
        node = cfg
        for part in parts[:-1]:
            if not isinstance(node, dict) or part not in node:
                node = None
                break
            node = node[part]
        if isinstance(node, dict):
            node.pop(parts[-1], None)
    with tempfile.NamedTemporaryFile(mode="w", dir=home, delete=False) as tmp:
        replacement = Path(tmp.name)
        try:
            yaml.dump(cfg, tmp)
            tmp.flush()
            replacement.replace(path)
        finally:
            replacement.unlink(missing_ok=True)
    path.chmod(0o600)
MISSING = object()


def raw_config(home: Path) -> dict:
    path = home / "config.yaml"
    return (YAML(typ="safe").load(path.read_text()) if path.exists() else None) or {}


def config_value(cfg: dict, key: str):
    node = cfg
    for part in key.split("."):
        if not isinstance(node, dict) or part not in node:
            return MISSING
        node = node[part]
    return node


def as_yaml_value(value: str):
    """roles.json values are CLI strings; decode them to compare with config.yaml."""
    return _parse_config_value(value)

def enabled_plugins(cfg: dict) -> list[str]:
    return [str(x) for x in ((cfg.get("plugins") or {}).get("enabled") or [])]


def set_env(home: Path, values: dict[str, str]) -> None:
    path = home / ".env"
    lines = path.read_text().splitlines() if path.exists() else []
    seen = set()
    out = []
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in values:
            out.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in values.items() if k not in seen]
    path.write_text("\n".join(out) + "\n")
    path.chmod(0o600)


def gh_login(role: str) -> str:
    return sh(["gh", "api", "user", "--jq", ".login"], gh_role=role).strip()


def _profile_settings(role: str) -> dict:
    profiles = ROLES["profiles"]
    result = {
        "model": policy.required_setting(profiles, role, "model", allow_auto_model=True),
        "provider": policy.required_setting(profiles, role, "provider"),
    }
    spec = profiles[role]
    unsupported = spec.keys() - {"model", "provider", "plugins", "base_url", "api_mode"}
    if unsupported:
        raise ValueError(f"unknown profiles.{role} settings: {', '.join(sorted(unsupported))}")
    for key in ("base_url", "api_mode"):
        if key in spec:
            result[key] = policy.required_setting(profiles, role, key)
    plugins = spec.get("plugins", [])
    if not isinstance(plugins, list) or any(
        not isinstance(p, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", p) for p in plugins
    ):
        raise ValueError(f"profiles.{role}.plugins must be an array of plugin names")
    result["plugins"] = plugins
    if result["model"].casefold() == "auto":
        # Hermes uses provider:auto for credential discovery, not as a main-model setting.
        # Retain the model selected in Hermes rather than relying on surface-specific defaults.
        cfg = raw_config(home_of(role))
        saved = cfg.get("model") if isinstance(cfg, dict) else None
        if isinstance(saved, dict):
            saved = saved.get("default") or saved.get("model")
        if not isinstance(saved, str) or not saved.strip() or saved.strip().casefold() == "auto":
            command = "hermes model" if role == "default" else f"hermes -p {role} model"
            raise ValueError(
                f"profiles.{role}.model=auto requires a saved Hermes model; "
                f"run `{command}` or set an explicit profiles.{role}.model"
            )
        result["model"] = saved.strip()
    return result


def _write_model_config(home: Path, profile: dict) -> None:
    # Use native YAML types, not `config unset` (which can re-expose inherited defaults)
    # or CLI string coercion. Install the primary and clear the old provider chain together.
    path = home / "config.yaml"
    yaml = YAML()
    cfg = (yaml.load(path.read_text()) if path.exists() else None) or {}
    model = cfg.get("model")
    if not isinstance(model, dict):
        cfg["model"] = model = {}
    model.update(default=profile["model"], provider=profile["provider"])
    for key in ("base_url", "api_mode"):
        if key in profile:
            model[key] = profile[key]
        else:
            model.pop(key, None)
    cfg["fallback_providers"] = ROLES["fallback_providers"]
    cfg.pop("fallback_model", None)
    with tempfile.NamedTemporaryFile(mode="w", dir=home, delete=False) as tmp:
        replacement = Path(tmp.name)
        try:
            yaml.dump(cfg, tmp)
            tmp.flush()
            replacement.replace(path)
        finally:
            replacement.unlink(missing_ok=True)


def configure_role(role: str, spec: dict, mp: dict[str, Path], pstack: list[str], persona: str,
                   logins: dict[str, str], profile: dict) -> None:
    home = home_of(role)
    for f in ("SOUL.md", "config.yaml", "profile.yaml"):
        backup(home / f)
    _write_model_config(home, profile)
    role_dir = build_role_dir(role, spec, mp)
    write_soul(role, home, persona)
    write_profile_yaml(home, spec)

    keep = set(spec["pstack"]) - set(ROLES["pstack_always_off"])
    disabled = [f"pstack:{n}" for n in pstack if n not in keep]
    settings = {
        "skills.external_dirs": json.dumps([str(role_dir)]),
        "skills.auto_load": json.dumps(spec["auto_load"]),
        "skills.disabled": json.dumps(disabled),
    }
    wanted = ["pstack", *profile["plugins"]]
    for name in wanted:
        link = home / "plugins" / name
        if not (link.exists() or link.is_symlink()):
            link.parent.mkdir(exist_ok=True)
            link.symlink_to(DATA / "plugins" / name)
    cfg = raw_config(home)
    if obsolete_hooks := policy.obsolete_hooks(ROLES):
        policy.retire_obsolete_hooks(
            home,
            obsolete_hooks,
            yaml_cls=YAML,
            backup_fn=backup,
            log_fn=log,
        )
        cfg = raw_config(home)
    names = enabled_plugins(cfg)
    if any(n not in names for n in wanted):
        settings["plugins.enabled"] = json.dumps([*names, *(n for n in wanted if n not in names)])
    if spec.get("worker", True):
        settings.update(ROLES["worker_config"])
        settings.update(ROLES["kanban_other"])
    else:
        settings.update(ROLES["kanban_dispatcher"])
    settings.update(spec.get("config", {}))
    if role == "default":
        settings["hooks.on_kanban_dispatch_tick"] = json.dumps([{
            "command": shlex.join([str(ROOT / "bin" / "devflow"), "tick", "--hook"]), "timeout": 30,
        }])
    if role == "developer":
        settings["model.codex_bin"] = str(ROOT / "bin" / "codex-developer")
    # Apply config.yaml changes directly so rollout does not trigger Hermes CLI bootstrap side effects
    # (logs/, backups/config/, cache/scratch/.last_prune, .env.lock) outside kit-rollout's write scope.
    changed = [k for k, v in settings.items() if config_value(cfg, k) != as_yaml_value(v)]
    unset = [k for k in [*ROLES["kanban_unset"], *spec.get("unset", [])] if config_value(cfg, k) is not MISSING]
    _apply_config_updates(home, {k: settings[k] for k in changed}, unset)
    login = logins[spec["gh"]]
    env = {
        "GH_CONFIG_DIR": trust.gh_dir(ROLES, spec["gh"]),
        "GIT_CONFIG_GLOBAL": str(ROOT / "gitconfig"),
        "DEVFLOW_ROOT": str(ROOT), "DEVFLOW_HERMES_DATA": str(DATA),
        "DEVFLOW_CONFIG": os.environ.get("DEVFLOW_CONFIG", str(ROOT / "config.json")),
        "DEVFLOW_HERMES_PY": sys.executable, "DEVFLOW_HERMES_BIN": HERMES,
        "GIT_AUTHOR_NAME": spec["git_name"], "GIT_COMMITTER_NAME": spec["git_name"],
        "GIT_AUTHOR_EMAIL": f"{login}@users.noreply.github.com",
        "GIT_COMMITTER_EMAIL": f"{login}@users.noreply.github.com",
    }
    env.update(ROLES["common_env"])
    if role == "developer":
        env["DEVFLOW_CODEX_BIN"] = CODEX
        env["DEVFLOW_CODEX_HOME"] = str(home / "codex")
    if spec.get("worker", True):
        env.update(ROLES["worker_env"])
    backup(home / ".env")
    set_env(home, env)
    log(f"configured {role}: {len(spec['team'])} team + {len(spec['mattpocock'])} mattpocock + {len(keep)} pstack skills; "
        f"config {len(changed)} set / {len(unset)} unset")


def retire_obsolete_cron() -> None:
    for role in ROLES["roles"]:
        home = home_of(role)
        jobs = home / "cron" / "jobs.json"
        if not jobs.exists():
            continue
        data = json.loads(jobs.read_text())
        items = data.get("jobs", data) if isinstance(data, dict) else data
        for job in list(items):
            if job.get("name") in ROLES["obsolete_cron_names"]:
                backup(jobs)
                sh([HERMES, "cron", "remove", job["id"]], home=home, check=False)
                log(f"removed cron {job['name']} ({role})")


def install_developer_codex() -> None:
    codex_home = DATA / "profiles" / "developer" / "codex"
    codex_home.mkdir(parents=True, exist_ok=True)
    backup(codex_home / "AGENTS.md")
    shutil.copy2(ROOT / "codex" / "AGENTS.md", codex_home / "AGENTS.md")
    for f in ("codex-developer", "devflow"):
        (ROOT / "bin" / f).chmod(0o755)
    link = DATA / ".local" / "bin" / "devflow"
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink() or link.exists():
        link.unlink()
    link.symlink_to(ROOT / "bin" / "devflow")
    # Retire only named skills: the old seven-bot contract, plus Codex copies whose rules ub-mode
    # now owns (TDD, root causes, behavior tests). Everything else in $CODEX_HOME/skills stays.
    names = ROLES["roles"]["developer"]["codex_skills"]
    skills = codex_home / "skills"
    skills.mkdir(exist_ok=True)
    for pat in ROLES["obsolete_skills"]["codex"]:
        for path in sorted(skills.glob(pat)):
            retire(path)
    # Copied, not symlinked: Codex scans $CODEX_HOME/skills itself.
    for name in names:
        dest = skills / name
        if dest.exists():
            backup(dest)
            shutil.rmtree(dest)
        shutil.copytree(ROOT / "skills" / name, dest)
    log(f"developer Codex skills: {', '.join(names)}")


def main() -> None:
    if (ROOT / "rules" / "workflow").is_dir():
        if errs := lint_engine.self_test_dir(ROOT / "rules" / "workflow"):
            sys.exit("FAILED rules/workflow self-test:\n" + "\n".join(errs))
    profiles = {role: _profile_settings(role) for role in ROLES["roles"]}
    for role in profiles:
        if not home_of(role).is_dir():
            sys.exit(f"missing Hermes profile {role}: {home_of(role)}")
        for plugin in ["pstack", *profiles[role]["plugins"]]:
            if not (DATA / "plugins" / plugin).is_dir():
                sys.exit(f"profiles.{role} requires an installed plugin: {plugin}")
    logins = trust.gh_logins(ROLES, gh_login)
    BACKUP.mkdir(parents=True, exist_ok=True)
    for d in ("state", "runner/requests", "runner/status"):
        (ROOT / d).mkdir(parents=True, exist_ok=True)
    mp = vendor_mattpocock()
    pstack = pstack_names()
    persona = base_persona()
    retire_obsolete_skills()
    audit_worker_profile_skills()
    for role, spec in ROLES["roles"].items():
        configure_role(role, spec, mp, pstack, persona, logins, profiles[role])
    retire_obsolete_cron()
    install_developer_codex()
    (BACKUP / "install.log").write_text("\n".join(log_lines) + "\n")
    print(f"devflow installed; backup + log in {BACKUP}")


if __name__ == "__main__":
    try:
        main()
    except ValueError as exc:
        sys.exit(str(exc))
