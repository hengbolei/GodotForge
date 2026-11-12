"""Autonomy configuration (DESIGN 4.4, AGENT.md 4.2).

Three layers:
  built-in  - DEFAULTS below, and the hard rules (HARD_RULES) that are not levels at all: they are
              code paths in the PolicyEngine and no configuration reaches them;
  project   - <project>/godotforge.toml, table [autonomy]; meant to be committed and shared;
  user      - <data dir>/autonomy.json; this developer's own preferences.
For each kind of operation the effective level is the STRICTER of the project and user values
(never > ask > auto); a layer that does not mention a key has no say; if neither does, the built-in
default applies. Unknown keys and values are ignored and logged - a typo never loosens anything.

Only the developer changes these (control plane, policy.update); the model has no tool for it, and
GODOTFORGE.md / project content can never grant anything."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from .. import logs
from ..config import data_dir

LEVELS = ("auto", "ask", "never")          # loosest to strictest
KEYS = ("read_project", "edit_current_script", "edit_other_script", "create_file", "scene_edit",
        "modify_project_godot", "autoload_change", "delete", "run_game", "repair_after_failure")
DEFAULTS = {"read_project": "auto", "edit_current_script": "ask", "edit_other_script": "ask", "create_file": "ask",
            "scene_edit": "ask", "modify_project_godot": "ask", "autoload_change": "ask", "delete": "never",
            "run_game": "ask", "repair_after_failure": "ask"}
HARD_RULES = ["CP-PLAN", "CP-SCOPE", "CP-EGRESS"]
PROJECT_FILE = "godotforge.toml"
_SECTION = re.compile(r"(?ms)^\[autonomy\][^\n]*\n.*?(?=^\[|\Z)")


def stricter(a: str, b: str) -> str:
    return a if LEVELS.index(a) >= LEVELS.index(b) else b


def clean(levels, source: str) -> dict[str, str]:
    """Only known keys with known levels; everything else is dropped and logged."""
    out = {}
    if not isinstance(levels, dict):
        return out
    for k, v in levels.items():
        if k in KEYS and v in LEVELS:
            out[k] = v
        else:
            logs.get().warning("autonomy: ignoring %r = %r from %s", k, v, source)
    return out


def load_project(project_root: str | None) -> dict[str, str]:
    if not project_root:
        return {}
    path = Path(project_root) / PROJECT_FILE
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        # an unreadable project file must not silently fall back to looser defaults than intended:
        # the defaults are the built-in ones, and the problem is logged
        logs.get().warning("autonomy: %s unreadable (%s); using the built-in defaults", PROJECT_FILE, e)
        return {}
    return clean(data.get("autonomy"), PROJECT_FILE)


def _user_path() -> Path:
    return data_dir() / "autonomy.json"


def load_user() -> dict[str, str]:
    try:
        return clean(json.loads(_user_path().read_text(encoding="utf-8")), "user settings")
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as e:
        logs.get().warning("autonomy: user settings unreadable (%s)", e)
        return {}


def merge(project: dict[str, str], user: dict[str, str]) -> dict[str, str]:
    out = {}
    for k in KEYS:
        set_ = [layer[k] for layer in (project, user) if k in layer]
        level = DEFAULTS[k] if not set_ else set_[0]
        for v in set_[1:]:
            level = stricter(level, v)
        out[k] = level
    return out


def effective_levels(project_root: str | None) -> dict[str, str]:
    return merge(load_project(project_root), load_user())


def describe(project_root: str | None) -> dict:
    """The AutonomyPolicy of policy.get / policy.update."""
    project, user = load_project(project_root), load_user()
    return {"project": project, "user": user, "effective": merge(project, user), "hard_rules": list(HARD_RULES)}


def update(project_root: str | None, scope: str, levels: dict) -> dict:
    """Set the given keys in one layer. Raises ValueError for an unknown key / level or a missing project."""
    bad = {k: v for k, v in levels.items() if k not in KEYS or v not in LEVELS}
    if bad:
        raise ValueError(f"unknown autonomy setting: {bad}")
    if scope == "user":
        merged = {**load_user(), **levels}
        _user_path().write_text(json.dumps({k: merged[k] for k in KEYS if k in merged}, indent=2) + "\n", encoding="utf-8")
    elif scope == "project":
        if not project_root or not Path(project_root).is_dir():
            raise ValueError("project directory not found")
        path = Path(project_root) / PROJECT_FILE
        text = path.read_text(encoding="utf-8") if path.exists() else \
            "# GodotForge project settings (shared; safe to commit). See docs: autonomy levels are auto / ask / never.\n"
        merged = {**load_project(project_root), **levels}
        section = "[autonomy]\n" + "".join(f'{k} = "{merged[k]}"\n' for k in KEYS if k in merged)
        if _SECTION.search(text):
            text = _SECTION.sub(lambda _m: section + "\n", text, count=1).rstrip("\n") + "\n"
        else:
            text = text.rstrip("\n") + "\n\n" + section
        tomllib.loads(text)   # never write a file we could not read back
        path.write_text(text, encoding="utf-8", newline="\n")
    else:
        raise ValueError(f"unknown scope {scope!r}")
    return describe(project_root)
