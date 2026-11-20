"""M8 step 2 (G8-1): what a release build relies on. The full build and its clean-project check are
scripts/build_release.ps1 (a CI step); these are the cheap rules behind it."""

from __future__ import annotations

import re
from pathlib import Path

from godotforge_runtime import __version__

REPO = Path(__file__).resolve().parents[2]
ADDON = REPO / "editor/addons/godotforge"


def test_one_version_for_the_plugin_and_the_runtime():
    cfg = (ADDON / "plugin.cfg").read_text(encoding="utf-8")
    version = re.search(r'^version="([^"]+)"', cfg, re.M).group(1)
    assert version == __version__ == "0.1.0-alpha"
    assert "prototype" not in cfg.lower()


def test_product_scripts_never_preload_a_test_suite():
    """The test suites (m0/ ... m7/) are left out of a release; a preload of one would break loading the plugin."""
    for p in ADDON.glob("*.gd"):
        text = p.read_text(encoding="utf-8")
        assert not re.search(r'preload\("res://addons/godotforge/m\d+/', text), p.name
    for p in (ADDON / "probe").glob("*.gd"):
        assert "res://addons/godotforge/m" not in p.read_text(encoding="utf-8"), p.name


def test_the_release_build_strips_editorhost():
    cargo = (REPO / "editor_host/Cargo.toml").read_text(encoding="utf-8")
    dist = cargo[cargo.index("[profile.dist]"):]
    assert 'inherits = "release"' in dist and "strip = true" in dist
