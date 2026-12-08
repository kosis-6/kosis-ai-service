import os

import httpx
import numpy as np

from app.askflow.llm import _primary, http_client
from app.services.retrieval import vector_search

TIMEOUT = httpx.Timeout(10.0, connect=3.0)


def _url() -> tuple[str, str]:
    base, key, _ = _primary()
    url = os.environ.get("ASKFLOW_EMBED_URL") or (
        base.replace(":8000", ":8001").removesuffix("/v1") + "/v1/embeddings" if base else ""
    )
    return url, key


async def bge(text: str) -> np.ndarray | None:
    url, key = _url()
    if not url:
        return None
    try:
        r = await http_client().post(
            url,
            json={"input": text, "model": "bge-m3"},
            headers={"Authorization": f"Bearer {key}"} if key else {},
            timeout=TIMEOUT,
        )
        r.raise_for_status()
        v = np.asarray(r.json()["data"][0]["embedding"], dtype=np.float32)
    except (httpx.HTTPError, KeyError, IndexError, ValueError):
        return None
    return v / np.linalg.norm(v)


async def embed(text: str) -> tuple[np.ndarray | None, str]:
    """(벡터, 어디서) — bge-m3 서버 → 안 되면 HCX → 둘 다 안 되면 (None, 'none')."""
    v = await bge(text)
    if v is not None:
        return v, "bge-m3"
    v = await vector_search.embed_query(text)
    return (v, "hcx") if v is not None else (None, "none")
