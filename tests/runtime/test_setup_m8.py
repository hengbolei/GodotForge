"""M8 step 4: the first-run wizard's requests - provider.set_key / delete_key / configure_local. The key goes only
to the credential store (here the in-process test store, never the developer's Credential Manager): no reply,
log, recording or file in the data directory ever contains it."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from godotforge_runtime import credentials, user_settings
from test_sessions import env, run  # noqa: F401  (env is a fixture)

UI = {"kind": "ui", "widget": "dock", "action": "send"}
KEY = "fake-wizard-key-0123456789abcdef"   # a made-up value without any real key prefix


@pytest.fixture
def store(env, monkeypatch):
    monkeypatch.setenv("GODOTFORGE_CREDENTIAL_STORE", "memory")
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("GODOTFORGE_LOCAL_BASE_URL", raising=False)
    monkeypatch.delenv("GODOTFORGE_LOCAL_MODEL", raising=False)
    credentials._MEMORY.clear()
    yield env
    credentials._MEMORY.clear()


def _nowhere(root: Path, secret: str):
    for f in root.rglob("*"):
        if f.is_file():
            assert secret.encode() not in f.read_bytes(), f"the key leaked into {f.name}"


def test_a_key_is_saved_to_the_store_and_never_echoed(store):
    async def body(ed, fake):
        r = await ed.request("provider.set_key", {"provider_id": "deepseek", "api_key": KEY, "origin": UI})
        assert r["result"] == {"provider_id": "deepseek", "available": True, "credential_source": "credential_store"}
        assert credentials.get("DEEPSEEK_API_KEY") == KEY
        listed = (await ed.request("provider.list", {}))["result"]["providers"]
        assert next(p for p in listed if p["id"] == "deepseek")["credential_source"] == "credential_store"
        r = await ed.request("provider.delete_key", {"provider_id": "deepseek", "origin": UI})
        assert r["result"]["deleted"] is True and r["result"]["available"] is False
        assert r["result"]["credential_source"] is None and "DEEPSEEK_API_KEY" in r["result"]["unavailable_reason"]
        r = await ed.request("provider.delete_key", {"provider_id": "deepseek", "origin": UI})
        assert r["result"]["deleted"] is False

    _, lines = run(store, [], body)
    assert "provider.set_key" in json.dumps(lines) and "<redacted:api-key>" in json.dumps(lines), "recorded, without the key"
    _nowhere(store, KEY)


def test_a_bad_key_is_refused_without_quoting_it(store):
    bad = "has space " + KEY

    async def body(ed, fake):
        r = await ed.request("provider.set_key", {"provider_id": "deepseek", "api_key": bad, "origin": UI})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT" and "API Key" in r["error"]["message"]
        assert KEY not in json.dumps(r)
        r = await ed.request("provider.set_key", {"provider_id": "local", "api_key": KEY, "origin": UI})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT" and KEY not in json.dumps(r)
        r = await ed.request("provider.set_key", {"provider_id": "nope", "api_key": KEY, "origin": UI})
        assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT"
        assert credentials._MEMORY == {}

    run(store, [], body)
    _nowhere(store, KEY)


def test_the_environment_still_wins(store, monkeypatch):
    async def body(ed, fake):
        monkeypatch.setenv("DEEPSEEK_API_KEY", "fake-env-value-0000")
        r = await ed.request("provider.set_key", {"provider_id": "deepseek", "api_key": KEY, "origin": UI})
        assert r["result"]["credential_source"] == "env", "the wizard tells which one is used"

    run(store, [], body)


def test_the_local_endpoint_is_saved_and_must_be_this_machine(store):
    async def body(ed, fake):
        r = await ed.request("provider.configure_local",
                             {"base_url": "http://127.0.0.1:18099/v1", "model": "qwen-coder", "origin": UI})
        res = r["result"]
        assert res["base_url"] == "http://127.0.0.1:18099/v1" and res["model"] == "qwen-coder"
        assert res["available"] is False and "18099" in res["unavailable_reason"], "nothing listens there"
        listed = (await ed.request("provider.list", {}))["result"]["providers"]
        assert next(p for p in listed if p["id"] == "local")["model"] == "qwen-coder"
        for remote in ("http://192.168.1.20:8080/v1", "https://api.example.com/v1", "ftp://127.0.0.1/v1", "127.0.0.1:8080"):
            r = await ed.request("provider.configure_local", {"base_url": remote, "model": "m", "origin": UI})
            assert r["error"]["data"]["gf_code"] == "INVALID_ARGUMENT", remote
        assert user_settings.local_endpoint() == ("http://127.0.0.1:18099/v1", "qwen-coder"), "a refused one is not saved"

    run(store, [], body)


def test_local_endpoint_precedence(store, monkeypatch):
    assert user_settings.local_endpoint() == ("http://127.0.0.1:8080/v1", "local")
    user_settings.save_local("http://localhost:9000/v1", "m1")
    assert user_settings.local_endpoint() == ("http://localhost:9000/v1", "m1")
    monkeypatch.setenv("GODOTFORGE_LOCAL_MODEL", "m2")
    assert user_settings.local_endpoint() == ("http://localhost:9000/v1", "m2")
    assert user_settings.local_endpoint_error("http://[::1]:8080/v1") is None
    assert user_settings.local_endpoint_error("http://10.0.0.1:8080/v1")


def test_the_memory_store_is_only_used_when_asked(monkeypatch):
    monkeypatch.delenv("GODOTFORGE_CREDENTIAL_STORE", raising=False)
    assert not credentials._memory()
    monkeypatch.setenv("GODOTFORGE_CREDENTIAL_STORE", "memory")
    assert credentials._memory() and credentials.store_available()
