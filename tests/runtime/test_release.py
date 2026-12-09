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
    assert version == __version__ == "0.3.1-beta"
    assert "prototype" not in cfg.lower()


def test_product_scripts_never_preload_a_test_suite():
    """The test suites (m0/ ... m7/) are left out of a release; a preload of one would break loading the plugin."""
    for p in ADDON.glob("*.gd"):
        text = p.read_text(encoding="utf-8")
        assert not re.search(r'preload\("res://addons/godotforge/m\d+/', text), p.name
    for p in (ADDON / "probe").glob("*.gd"):
        assert "res://addons/godotforge/m" not in p.read_text(encoding="utf-8"), p.name


def test_resources_are_found_next_to_the_package_in_a_release(tmp_path, monkeypatch):
    """M8 step 3: in a release the schemas, the test driver and the model manifests sit next to the Runtime
    package (addons/godotforge/runtime/...); in the repository at the top level. The release layout wins."""
    import shutil

    from godotforge_runtime import config
    bundle = tmp_path / "addons/godotforge/runtime"
    shutil.copytree(REPO / "runtime/godotforge_runtime", bundle / "godotforge_runtime",
                    ignore=shutil.ignore_patterns("__pycache__", "m0"))
    (bundle / "schemas/v2").mkdir(parents=True)
    fake = bundle / "godotforge_runtime/config.py"
    monkeypatch.setattr(config, "__file__", str(fake))
    assert config.resource_path("schemas", "v2") == bundle / "schemas/v2", "the bundled copy"
    assert config.resource_path("tools", "test_runner", "runner.gd") == tmp_path / "addons/godotforge/tools/test_runner/runner.gd", \
        "not bundled: the layout one level up (the repository's)"


def test_the_bundled_dependencies_are_the_requirements_closure():
    import importlib.util
    spec = importlib.util.spec_from_file_location("bundle_deps", REPO / "scripts/bundle_deps.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    names = set(mod.closure(REPO / "runtime/requirements.txt"))
    assert {"websockets", "httpx", "jsonschema", "anthropic", "pydantic-core", "certifi"} <= names
    assert not {"pytest", "pip", "setuptools"} & names, "no development tools in the release"


def test_the_release_build_strips_editorhost():
    cargo = (REPO / "editor_host/Cargo.toml").read_text(encoding="utf-8")
    dist = cargo[cargo.index("[profile.dist]"):]
    assert 'inherits = "release"' in dist and "strip = true" in dist


def test_the_tester_documents_go_together():
    """M8 step 5: INSTALL / TESTING / FEEDBACK / UNINSTALL ship in the zip next to addons/ (build_release.ps1); they
    link only to each other, name this release's version and Godot, and carry no machine-specific path."""
    docs = REPO / "docs/alpha"
    names = {f"{d}{ext}" for d in ("INSTALL", "TESTING", "FEEDBACK", "UNINSTALL") for ext in (".md", ".en.md")}   # M10: English too
    assert names <= {p.name for p in docs.glob("*.md")}
    for name in names:
        text = (docs / name).read_text(encoding="utf-8")
        for link in re.findall(r"\]\(([^)#]+)\)", text):
            assert link in names, (name, link)
        assert not re.search(r"[A-Za-z]:[\/](Users|GitData|Agent)", text), name
    for install in ((docs / "INSTALL.md").read_text(encoding="utf-8"), (docs / "INSTALL.en.md").read_text(encoding="utf-8")):
        assert f"godotforge-{__version__}.zip" in install and "4.7.2" in install
    build = (REPO / "scripts/build_release.ps1").read_text(encoding="utf-8")
    assert all(n in build for n in names) and r"benchmarks\fixtures\ask_basic" in build


def test_the_sample_project_has_the_bug_the_trial_guide_starts_from():
    """TESTING.md begins with 为什么角色不动？ on sample/ (benchmarks/fixtures/ask_basic)."""
    player = (REPO / "benchmarks/fixtures/ask_basic/scripts/player.gd").read_text(encoding="utf-8")
    assert "velocity = Vector2.ZERO" in player
    assert "velocity = Vector2.ZERO" in (REPO / "docs/alpha/TESTING.md").read_text(encoding="utf-8")
