import asyncio
import json
from types import SimpleNamespace

import httpx
import numpy as np

from app.services.llm import embedding
from app.services.llm.hcx_client import HcxError
from app.services.retrieval import vector_search as vs


def _setup(monkeypatch, backend: str = "clova") -> list[str]:
    calls: list[str] = []
    monkeypatch.setattr(vs, "get_settings", lambda: SimpleNamespace(embedding_backend=backend))
    monkeypatch.setattr(vs, "_cache", vs.OrderedDict())
    return calls


def test_query_embedding_is_normalized_and_cached(monkeypatch) -> None:
    calls = _setup(monkeypatch)

    async def fake(text, model, timeout):
        calls.append(text)
        return [3.0, 4.0]

    monkeypatch.setattr(embedding, "embed_once", fake)
    first = asyncio.run(vs.embed_query("돌아가신 분 수"))
    assert np.allclose(first, [0.6, 0.8])
    asyncio.run(vs.embed_query(" 돌아가신 분 수 "))
    assert calls == ["돌아가신 분 수"]


def test_query_embedding_failure_falls_back_and_is_not_cached(monkeypatch) -> None:
    calls = _setup(monkeypatch)

    async def rate_limited(text, model, timeout):
        calls.append(text)
        raise HcxError("42901", "Too many requests", 429)

    monkeypatch.setattr(embedding, "embed_once", rate_limited)
    assert asyncio.run(vs.embed_query("q")) is None
    assert asyncio.run(vs.embed_query("q")) is None
    assert len(calls) == 2


def test_cache_keeps_recent_questions(monkeypatch) -> None:
    _setup(monkeypatch)
    monkeypatch.setattr(vs, "CACHE_SIZE", 2)

    async def fake(text, model, timeout):
        return [1.0, 0.0]

    monkeypatch.setattr(embedding, "embed_once", fake)
    for q in ("a", "b", "c"):
        asyncio.run(vs.embed_query(q))
    assert list(vs._cache) == [("clova", "b"), ("clova", "c")]


def test_off_backend_skips_embedding(monkeypatch) -> None:
    _setup(monkeypatch, backend="off")
    assert asyncio.run(vs.embed_query("q")) is None


def test_adapter_fills_tables_added_after_the_file(tmp_path, monkeypatch) -> None:
    rng = np.random.default_rng(1)
    base = rng.normal(size=(3, 8)).astype(np.float32)
    base /= np.linalg.norm(base, axis=1, keepdims=True)
    weight, bias = rng.normal(size=(2, 8)).astype(np.float32), np.ones(2, dtype=np.float32)
    hyper = np.stack([vs._expmap0((weight @ x + bias) * 0.5) for x in base])
    path = tmp_path / "adapter.npz"
    np.savez(
        path, ids=np.array(["A", "B"]), base=base[:2], hyper=hyper[:2], W=weight, b=bias,
        log_scale=np.log(0.5),
    )  # fmt: skip
    monkeypatch.setattr(vs, "ADAPTER_FILE", str(path))
    monkeypatch.setattr(vs, "_adapter", None)
    assert vs.load_adapter(["B", "NEW", "A"], base[[1, 2, 0]]) is True
    assert np.allclose(vs._adapter["hyper"], hyper[[1, 2, 0]], atol=1e-5)
    assert np.allclose(vs._adapter["base"], base[[1, 2, 0]])


def _remote(monkeypatch, url="http://gpu:8001/v1/", key="", gemma_key="k") -> None:
    settings = SimpleNamespace(
        embedding_backend="remote",
        embedding_remote_url=url,
        embedding_remote_key=key,
        gemma_api_key=gemma_key,
    )
    monkeypatch.setattr(vs, "get_settings", lambda: settings)
    monkeypatch.setattr(vs, "_cache", vs.OrderedDict())


def test_remote_backend_calls_gpu_server(monkeypatch) -> None:
    _remote(monkeypatch)
    seen: dict = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["auth"] = request.headers.get("authorization")
        seen["body"] = json.loads(request.content)
        return httpx.Response(200, json={"data": [{"embedding": [3.0, 4.0]}]})

    real = httpx.AsyncClient
    monkeypatch.setattr(
        vs.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    v = asyncio.run(vs.embed_query("서울 인구"))
    assert np.allclose(v, [0.6, 0.8])
    assert seen["url"] == "http://gpu:8001/v1/embeddings"
    assert seen["auth"] == "Bearer k"  # 키가 비면 GEMMA_API_KEY
    assert seen["body"]["input"] == ["서울 인구"]
    assert list(vs._cache) == [("remote", "서울 인구")]


def test_remote_backend_failure_falls_back_to_keywords(monkeypatch) -> None:
    _remote(monkeypatch, key="own")

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authorization") == "Bearer own"
        return httpx.Response(503)

    real = httpx.AsyncClient
    monkeypatch.setattr(
        vs.httpx, "AsyncClient", lambda **kw: real(transport=httpx.MockTransport(handler), **kw)
    )
    assert asyncio.run(vs.embed_query("q")) is None
    assert not vs._cache


def test_remote_backend_without_url_falls_back(monkeypatch) -> None:
    _remote(monkeypatch, url="")
    assert asyncio.run(vs.embed_query("q")) is None
