"""Swiss knife sync (src/argus/swiss_sync.py): what goes over, the media
setting gate, the hooks in media_service, batching and the engine's refusals."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from argus import media_service as ms
from argus import swiss_sync
from argus.library import Library

URL = "https://engine.test"
TOKEN = "t0ken"


@pytest.fixture
async def lib(tmp_path):
    library = Library(tmp_path / "lib.sqlite")
    await library.open()
    yield library
    await library.close()


@pytest.fixture
def engine(monkeypatch):
    """A fake engine: records each batch; ``status`` sets its answer."""
    calls: list[dict] = []
    state = {"status": 200}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/ingest/batch"
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(401, json={"error": "token missing or wrong"})
        body = json.loads(request.content)
        calls.append(body)
        if state["status"] != 200:
            return httpx.Response(state["status"], text="nope")
        n = len(body["items"])
        return httpx.Response(200, json={"created": n - 1, "merged_duplicates": 1, "already_had": 0, "errors": []})

    transport = httpx.MockTransport(handler)
    real = httpx.AsyncClient

    monkeypatch.setattr(swiss_sync.httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))
    monkeypatch.setenv("SWISS_KNIFE_URL", URL + "/")
    monkeypatch.setenv("SWISS_KNIFE_TOKEN", TOKEN)
    return calls, state


def _file(tmp: Path, rel: str) -> Path:
    p = tmp / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(b"x" * 100)
    return p


async def _add(lib, tmp, rel, kind="media", **kw) -> int:
    p = _file(tmp, rel)
    return await lib.add_asset(kind=kind, path=str(p), size_bytes=100, title=kw.pop("title", p.stem), **kw)


async def _drain():
    await asyncio.gather(*list(swiss_sync._TASKS))


def test_saves_for_asset_item_repos_and_parts():
    a = {"asset_id": 7, "kind": "media", "title": "RAG talk", "source_url": "https://youtu.be/abc",
         "created_at": "2026-12-01T10:00:00+00:00",
         "meta": {"tags": ["rag", "langgraph"], "group": "AI agents", "suggest": {"summary": "How to build RAG."},
                  "repos": [{"kind": "repo", "key": "o/r", "url": "https://github.com/o/r", "about": "a lib"},
                            {"kind": "tool", "key": "x", "url": "not a url"}]}}
    item, repo = swiss_sync.saves_for_asset(a)
    assert item == {"url": "https://youtu.be/abc", "source": "argus", "source_ref": "argus:7", "collection": "AI agents",
                    "note": "RAG talk\n\nHow to build RAG.", "saved_at": 1796119200000, "tags": ["rag", "langgraph"]}
    assert repo["source_ref"] == "argus:7:repo:o/r" and repo["tags"] == ["rag", "langgraph", "github"]
    assert repo["note"] == "a lib · From: RAG talk"
    # no link: only the attached repos; a part: nothing; untagged: the inbox
    assert [s["source_ref"] for s in swiss_sync.saves_for_asset({**a, "source_url": None})] == ["argus:7:repo:o/r"]
    assert swiss_sync.saves_for_asset({**a, "meta": {"derived_from": 3}}) == []
    bare = swiss_sync.saves_for_asset({"asset_id": 1, "kind": "media", "source_url": "https://x.com/a/status/1", "meta": {}})
    assert bare[0]["collection"] == "Argus inbox" and bare[0]["tags"] == [] and bare[0]["note"] is None


def test_save_for_bookmark():
    b = {"bookmark_id": 4, "kind": "repo", "url": "https://github.com/a/b", "note": "said", "about": "what",
         "created_at": "2026-12-01T10:00:00+00:00"}
    assert swiss_sync.save_for_bookmark(b) == {"url": "https://github.com/a/b", "source": "argus",
                                               "source_ref": "argus:bm:4", "collection": "Argus bookmarks",
                                               "note": "said\n\nwhat", "saved_at": 1796119200000, "tags": ["github"]}
    assert swiss_sync.save_for_bookmark({**b, "url": ""}) is None


async def test_off_by_default_and_needs_both_env(lib, tmp_path, engine, monkeypatch):
    calls, _ = engine
    a = await _add(lib, tmp_path, "y/a.mp4", source_url="https://youtu.be/a")
    assert await swiss_sync.sync_asset(lib, a) is None                      # setting off
    await ms.save_settings(lib, {"swiss_sync": True})
    monkeypatch.delenv("SWISS_KNIFE_TOKEN")
    assert await swiss_sync.sync_asset(lib, a) is None                      # not configured
    assert calls == []
    with pytest.raises(ValueError):
        await ms.save_settings(lib, {"swiss_sync": "yes"})


async def test_hooks_send_new_items_tags_and_bookmarks(lib, tmp_path, engine):
    calls, _ = engine
    await ms.save_settings(lib, {"swiss_sync": True, "auto_tag": False})
    a = await _add(lib, tmp_path, "y/a.mp4", source_url="https://youtu.be/a", title="A talk")
    await ms.maybe_autotag(lib, a, "A talk")                                 # the "new item" hook
    await _drain()
    assert calls[-1]["items"][0]["source_ref"] == f"argus:{a}" and calls[-1]["items"][0]["tags"] == []
    await ms.accept(lib, a, tags=["RAG", "agents"], group="AI")
    await _drain()
    assert calls[-1]["items"][0]["tags"] == ["rag", "agents"] and calls[-1]["items"][0]["collection"] == "AI"
    await ms._bookmark(lib, {"kind": "repo", "key": "o/r", "name": "r", "url": "https://github.com/o/r"}, a)
    await _drain()
    assert calls[-1]["items"][0]["source_ref"].startswith("argus:bm:")
    st = await swiss_sync.status(lib)
    assert st["configured"] and st["on"] and st["url"] == URL and st["last"]["sent"] == 1


async def test_failure_is_recorded_not_raised(lib, tmp_path, engine):
    calls, state = engine
    state["status"] = 500
    await ms.save_settings(lib, {"swiss_sync": True, "auto_tag": False})
    a = await _add(lib, tmp_path, "y/a.mp4", source_url="https://youtu.be/a")
    await ms.maybe_autotag(lib, a, "a")
    await _drain()
    last = (await swiss_sync.status(lib))["last"]
    assert "500" in last["error"]


async def test_sync_all_batches_everything(lib, tmp_path, engine, monkeypatch):
    calls, _ = engine
    monkeypatch.setattr(swiss_sync, "BATCH", 2)
    for i in range(3):
        await _add(lib, tmp_path, f"y/{i}.mp4", source_url=f"https://youtu.be/{i}")
    await _add(lib, tmp_path, "u/local.mp4")                                 # no link: stays local
    await lib.add_bookmark(kind="tool", key="t", name="t", url="https://tool.dev", note="", stars=None, asset_id=None)
    out = await swiss_sync.sync_all(lib)                                    # works with the setting off
    assert out == {"sent": 4, "created": 2, "merged": 2, "repeated": 0, "errors": 0}
    assert [len(c["items"]) for c in calls] == [2, 2]


async def test_wrong_token_and_unreachable(lib, engine, monkeypatch):
    monkeypatch.setenv("SWISS_KNIFE_TOKEN", "wrong")
    with pytest.raises(swiss_sync.SyncError, match="refused the token"):
        await swiss_sync.push([{"url": "https://a.b"}])
    monkeypatch.delenv("SWISS_KNIFE_URL")
    with pytest.raises(swiss_sync.SyncError, match="not both set"):
        await swiss_sync.push([{"url": "https://a.b"}])


def test_parts_give_their_repos_and_unlinked_items_keep_their_title():
    repo = {"kind": "repo", "key": "o/r", "url": "https://github.com/o/r"}
    part = {"asset_id": 9, "kind": "transcript", "title": "t", "source_url": "https://youtu.be/a",
            "meta": {"media_asset_id": 3, "repos": [repo]}}
    assert [s["source_ref"] for s in swiss_sync.saves_for_asset(part)] == ["argus:9:repo:o/r"]
    upload = {"asset_id": 5, "kind": "media", "title": "C:/Users/me/secret plan", "source_url": None,
              "meta": {"tags": ["x"], "repos": [repo]}}
    (only,) = swiss_sync.saves_for_asset(upload)
    assert only["note"] is None and only["tags"] == ["x", "github"]


async def test_https_required_except_localhost(engine, monkeypatch):
    monkeypatch.setenv("SWISS_KNIFE_URL", "http://100.64.0.5:8088")
    with pytest.raises(swiss_sync.SyncError, match="https"):
        await swiss_sync.push([{"url": "https://a.b"}])
    swiss_sync.check_url("http://127.0.0.1:8088")
    with pytest.raises(swiss_sync.SyncError, match="not a valid URL"):
        swiss_sync.check_url("https://[::1")
    swiss_sync.check_url("https://kvm.example.ts.net")


@pytest.mark.parametrize("answer", [{"text": "<html>login</html>"}, {"json": {}}, {"json": [1]},
                                    {"text": '{"created": 1e309, "merged_duplicates": 0, "already_had": 0}'},
                                    {"json": {"created": "1", "merged_duplicates": 0, "already_had": 0, "errors": []}},
                                    {"json": {"created": 1, "merged_duplicates": 0, "already_had": 0}}])
async def test_anything_but_a_batch_answer_is_a_sync_error(monkeypatch, answer):
    transport = httpx.MockTransport(lambda r: httpx.Response(200, **answer))
    real = httpx.AsyncClient
    monkeypatch.setattr(swiss_sync.httpx, "AsyncClient", lambda **kw: real(transport=transport, **kw))
    monkeypatch.setenv("SWISS_KNIFE_URL", URL)
    monkeypatch.setenv("SWISS_KNIFE_TOKEN", TOKEN)
    with pytest.raises(swiss_sync.SyncError, match="did not answer with its JSON"):
        await swiss_sync.push([{"url": "https://a.b"}])
