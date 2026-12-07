import asyncio
import logging
from collections import OrderedDict
from typing import Any

import httpx
import numpy as np
from sqlalchemy import text

from app.core.config import get_settings

logger = logging.getLogger(__name__)

LOCAL_MODEL = "BAAI/bge-m3"
ADAPTER_FILE = "data/embeddings/hyper_adapter.npz"
_adapter: dict[str, Any] | None = None
CLOVA_MODEL = "v2"
REMOTE_MODEL = "bge-m3"
VECTORS_SQL = "SELECT tbl_id, embedding::real[] AS embedding FROM catalog.table_embeddings"
QUERY_TIMEOUT = 3.0
CACHE_SIZE = 1000

_encoder: Any = None
_cache: OrderedDict[tuple[str, str], np.ndarray] = OrderedDict()


async def load_matrix(conn: Any, ids: list[str]) -> np.ndarray | None:
    found = await conn.execute(text("SELECT to_regclass('catalog.table_embeddings')"))
    if found.scalar() is None:
        logger.warning("table_embeddings 없음 → 키워드 검색만 (pipeline.build_embeddings 실행)")
        return None
    rows = {r.tbl_id: r.embedding for r in (await conn.execute(text(VECTORS_SQL))).all()}
    missing = [i for i in ids if i not in rows]
    if missing:
        logger.warning("표 벡터 %d개 빠짐 → 키워드 검색만 (예: %s)", len(missing), missing[:3])
        return None
    return np.array([rows[i] for i in ids], dtype=np.float32)


def _local_encode(question: str) -> list[float]:
    global _encoder
    if _encoder is None:
        from sentence_transformers import SentenceTransformer

        _encoder = SentenceTransformer(LOCAL_MODEL)
    return _encoder.encode([question], normalize_embeddings=True)[0]


async def _remote_encode(question: str) -> list[float]:
    """GPU 서버의 bge-m3 (OpenAI 호환 /embeddings). 표 벡터와 같은 모델이라 그대로 비교된다"""
    s = get_settings()
    base = s.embedding_remote_url.rstrip("/")
    if not base:
        raise RuntimeError("EMBEDDING_REMOTE_URL 없음")
    key = s.embedding_remote_key or getattr(s, "gemma_api_key", "")
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    async with httpx.AsyncClient(timeout=QUERY_TIMEOUT) as client:
        r = await client.post(
            f"{base}/embeddings",
            json={"model": REMOTE_MODEL, "input": [question], "encoding_format": "float"},
            headers=headers,
        )
    r.raise_for_status()
    return r.json()["data"][0]["embedding"]


async def warm_up() -> None:
    if get_settings().embedding_backend == "local":
        await asyncio.to_thread(_local_encode, "준비")


async def embed_query(question: str) -> np.ndarray | None:
    backend = get_settings().embedding_backend
    if backend == "off":
        return None
    key = (backend, question.strip())
    if key in _cache:
        _cache.move_to_end(key)
        return _cache[key]
    try:
        if backend == "local":
            vector = await asyncio.to_thread(_local_encode, question)
        elif backend == "remote":
            vector = await _remote_encode(question)
        else:
            from app.services.llm import embedding

            vector = await embedding.embed_once(question, CLOVA_MODEL, QUERY_TIMEOUT)
    except Exception as e:
        logger.warning("질문 임베딩 실패 → 키워드 검색만: %s: %s", type(e).__name__, e)
        return None
    v = np.asarray(vector, dtype=np.float32)
    v = v / np.linalg.norm(v)
    _cache[key] = v
    if len(_cache) > CACHE_SIZE:
        _cache.popitem(last=False)
    return v


def load_adapter(ids: list[str], vectors: np.ndarray) -> bool:
    """검색 보정 값.

    보정 파일을 만든 뒤 목록에 들어온 표는 표 벡터에 같은 변환을 해서 채운다.
    """
    global _adapter
    from pathlib import Path

    path = Path(__file__).resolve().parents[3] / ADAPTER_FILE
    if not path.exists():
        _adapter = None
        return False
    z = np.load(path, allow_pickle=True)
    pos = {t: i for i, t in enumerate(z["ids"].tolist())}
    weight, bias = z["W"].astype(np.float32), z["b"].astype(np.float32)
    scale = float(np.exp(float(z["log_scale"])))
    base, hyper = z["base"], z["hyper"]
    _adapter = {
        "base": np.stack(
            [base[pos[t]] if t in pos else v for t, v in zip(ids, vectors, strict=True)]
        ).astype(np.float32),
        "hyper": np.stack(
            [
                hyper[pos[t]] if t in pos else _expmap0((weight @ v + bias) * scale)
                for t, v in zip(ids, vectors, strict=True)
            ]
        ).astype(np.float32),
        "W": weight,
        "b": bias,
        "scale": scale,
    }
    return True


def adapter_loaded() -> bool:
    return _adapter is not None


def _expmap0(v: np.ndarray) -> np.ndarray:
    n = max(float(np.linalg.norm(v)), 1e-6)
    return np.concatenate([[np.cosh(n)], np.sinh(n) * v / n])


def adapter_scores(query: np.ndarray) -> list[float]:
    assert _adapter is not None
    base = _adapter["base"] @ query
    h = _expmap0((_adapter["W"] @ query + _adapter["b"]) * _adapter["scale"])
    hx = _adapter["hyper"]
    inner = -h[0] * hx[:, 0] + hx[:, 1:] @ h[1:]
    d = -np.arccosh(np.maximum(-inner, 1.0 + 1e-6))
    lo, hi = d.min(), d.max()
    return (base.min() + (d - lo) / max(hi - lo, 1e-9) * (base.max() - base.min())).tolist()


def scores(matrix: np.ndarray, query: np.ndarray) -> list[float]:
    if _adapter is not None:
        return adapter_scores(query)
    return (matrix @ query).tolist()
