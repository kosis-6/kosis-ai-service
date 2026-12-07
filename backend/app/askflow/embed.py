"""질문 임베딩 (12/05 세진: HCX 대신 bge-m3).

- 기본: GCP 서버의 bge-m3 API (OpenAI 호환 /v1/embeddings, 포트 8001). 주소는 ASKFLOW_EMBED_URL,
  없으면 LLM 주소(ASKFLOW_LLM_BASE_URL · GEMMA_BASE_URL)의 :8000 을 :8001 로. 키는 LLM 키와 같음.
- 닿지 않으면 HCX CLOVA 임베딩 v2 로 넘긴다. 둘은 같은 모델(bge-m3)이라 벡터가 같다
  (코사인 0.99999, 검색단계 실험기록 6-7) → 품질이 그대로라 주의 문구는 붙이지 않고 기록만.
- 표 벡터(catalog.table_embeddings)도 bge-m3 라 그대로 비교할 수 있다.
"""

import os

import httpx
import numpy as np

from app.askflow.llm import _primary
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
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            r = await client.post(
                url,
                json={"input": text, "model": "bge-m3"},
                headers={"Authorization": f"Bearer {key}"} if key else {},
            )
        r.raise_for_status()
        v = np.asarray(r.json()["data"][0]["embedding"], dtype=np.float32)
    except (httpx.HTTPError, KeyError, IndexError, ValueError):
        return None
    return v / np.linalg.norm(v)


async def embed(text: str) -> tuple[np.ndarray | None, str]:
    """(벡터, 어디서) — bge-m3 서버 → 안 되면 HCX → 둘 다 안 되면 (None, 'none')"""
    v = await bge(text)
    if v is not None:
        return v, "bge-m3"
    v = await vector_search.embed_query(text)
    return (v, "hcx") if v is not None else (None, "none")
