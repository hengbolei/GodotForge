"""M8 step 1 (I8-1): the Alpha compatibility promise - within one major version an editor and a Runtime of
different minor versions connect, and each side uses only the protocol features both support (registry.json
"features"; PROTOCOL 9)."""

from __future__ import annotations

import asyncio
import json
import re
from pathlib import Path

from godotforge_runtime import PROTOCOL_VERSION, schemas
from godotforge_runtime.ipc.server import amain
from godotforge_runtime.providers import FakeProvider
from godotforge_runtime.providers import registry as provider_registry
from test_sessions import done, env, run  # noqa: F401  (env is a fixture; it also puts tests/ on the path)
from support.mock_editor import MockEditor  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
UI = {"kind": "ui", "widget": "dock", "action": "send"}


def test_protocol_version():
    assert PROTOCOL_VERSION == schemas.registry()["protocol_version"] == "2.16.0-m9"
    assert f'PROTOCOL_VERSION := "{PROTOCOL_VERSION}"' in (REPO / "editor/addons/godotforge/ipc_client.gd").read_text(encoding="utf-8")


def test_the_feature_table_is_complete_and_the_editor_has_the_same():
    feats = schemas.features()
    current = schemas.version_tuple(PROTOCOL_VERSION)
    assert feats and all(schemas.version_tuple(f["since"])[0] == current[0] and schemas.version_tuple(f["since"])[1] <= current[1]
                         for f in feats.values()), "every feature exists in this major version, at or before this one"
    used = {s["feature"] for s in schemas.registry()["tools"].values() if "feature" in s}
    assert used <= set(feats), "every tool's feature is in the table"
    src = (REPO / "editor/addons/godotforge/ipc_client.gd").read_text(encoding="utf-8")
    block = src[src.index("const FEATURE_SINCE := {"):]
    block = block[:block.index("}") + 1]
    editor = {k: int(v) for k, v in re.findall(r'"(\w+)":\s*(\d+)', block)}
    assert editor == {n: schemas.version_tuple(f["since"])[1] for n, f in feats.items()}, "the editor's copy (FEATURE_SINCE) equals the registry"


def test_common_features_are_those_of_the_lower_minor_version():
    every = set(schemas.features())
    assert schemas.common_features(PROTOCOL_VERSION) == every
    old = schemas.common_features("2.9.0-m5")
    assert {"suggest", "execute", "batch", "validation"} <= old and not {"running_game", "touchpoints", "negotiation"} & old
    assert "touchpoints" not in schemas.common_features(PROTOCOL_VERSION, runtime_version="2.10.0"), "an older Runtime limits it too"
    assert schemas.common_features("3.0.0") == set() and schemas.common_features("not a version") == set()


def test_an_older_editor_is_offered_only_what_it_supports(env):
    """An editor of protocol 2.9 (no running game): the handshake lists the shared features, the model is not
    offered game.* / runtime.* tools, and a call made anyway is refused with a reason - the editor never gets it."""
    script = [{"tool_calls": [{"name": "runtime.inspect", "arguments": {"node_path": "."}}]}, {"text": "好。"}]

    async def body(ed, fake):
        feats = set(ed.hello_result["features"])
        assert "validation" in feats and "running_game" not in feats and "touchpoints" not in feats
        await ed.start_task("运行中的游戏里 Player 在哪？")
        await ed.wait_event(done)
        tools = set(fake.calls[0]["tools"])
        assert not any(t.startswith(("runtime__", "game__")) for t in tools) and "scene__inspect" in tools
        refused = [m for m in fake.calls[1]["messages"] if m["role"] == "tool"][-1]["content"]
        assert "UNSUPPORTED_OPERATION" in refused and "running_game" in refused
        assert not any(t.startswith("runtime.") for t, _ in ed.tool_calls)

    run(env, script, body, protocol_version="2.9.0-m5")


def test_the_current_editor_gets_every_feature(env):
    async def body(ed, fake):
        assert set(ed.hello_result["features"]) == set(schemas.features())

    run(env, [], body)


def test_a_mode_the_editor_does_not_know_is_refused(env):
    async def body(ed, fake):
        r = await ed.start_task("修一下", mode="suggest")
        assert r["error"]["data"]["gf_code"] == "UNSUPPORTED_OPERATION" and "suggest" in r["error"]["message"]
        assert fake.calls == []

    run(env, [], body, protocol_version="2.3.0")


def test_another_major_version_is_refused_at_the_handshake(env):
    provider_registry.install(FakeProvider([]))

    async def main():
        rt = asyncio.create_task(amain("serve", "test", None))
        ed = MockEditor(env, "test", protocol_version="3.0.0")

        async def no_context(*_a, **_k):   # the Runtime closes the connection after refusing it
            return None
        ed.notify = no_context
        try:
            hello = await ed.connect()
            assert hello["error"]["data"]["gf_code"] == "PROTOCOL_INCOMPATIBLE"
        finally:
            rt.cancel()
            await asyncio.gather(rt, return_exceptions=True)

    asyncio.run(main())
