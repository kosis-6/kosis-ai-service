import asyncio
import threading

from app.askflow import llm
from app.askflow.nodes import search as node
from app.services import search_rules
from app.services.retrieval import synonyms

SLOTS_OUT = {
    "topic": "외국인 주민 수",
    "search_query": "시도별 외국인주민 현황",
    "target": None,
    "exclude": ["유학생"],
    "conditions": {"classes": [], "items": [], "region_level": "시도"},
    "query_type": "find_table",
}


def setup(monkeypatch, embed_ok=True):
    seen = {}

    async def chat_json(system, user, schema, **kw):
        return llm.LLMResult(dict(SLOTS_OUT), "fake", [])

    async def embed(text):
        return [1.0] if embed_ok else None

    async def load_tables():
        return [{"tbl_id": "A"}, {"tbl_id": "B"}]

    def find(tables, slots, allow_clarify, dense, scope_by_llm):
        seen.update(
            exclude=slots["exclude"],
            allow_clarify=allow_clarify,
            dense=dense,
            rules_on=[r for r in search_rules.RULES if search_rules.on(r)],
            keyword=synonyms.keyword_text("외국인 주민"),
            dictionary=search_rules.on("dictionary") or search_rules.on("synonym_expansion"),
            thread=threading.current_thread() is not threading.main_thread(),
        )
        slots["conditions"]["classes"].append("바뀜")  # find 가 제자리에서 고쳐도
        return {
            "status": "ok",
            "candidates": [
                {"tbl_id": "B", "table_name": "b", "score": 0.9, "keyword": 0.1, "dense": 0.8}
            ],
        }

    monkeypatch.setattr(synonyms, "load", lambda: {"외국인 주민": "회귀검증어"})
    monkeypatch.setattr(node, "chat_json", chat_json)
    monkeypatch.setattr(node.vector_search, "embed_query", embed)
    monkeypatch.setattr(node.embed, "bge", no_bge)  # bge-m3 서버 없음 → HCX 경로를 시험
    monkeypatch.setattr(node.vector_search, "scores", lambda m, v: [0.2, 0.8])
    monkeypatch.setattr(node.core, "load_tables", load_tables)
    monkeypatch.setattr(node.core, "_vectors", [[0], [0]])
    monkeypatch.setattr(node.core, "find", find)
    monkeypatch.setattr(node, "EMBED_WAITS", (0.0,))
    return seen


async def no_bge(text):
    return None


STATE = {"route": {"question_full": "수도권 말고 외국인 주민, 유학생은 빼고"}}


def test_search_node_wiring(monkeypatch):
    seen = setup(monkeypatch)
    out = asyncio.run(node.search(dict(STATE)))
    s = out["search"]
    assert seen["exclude"] == ["유학생"]  # llm_exclude → exclude
    assert seen["allow_clarify"] is False
    assert "회귀검증어" not in seen["keyword"]
    assert "회귀검증어" in synonyms.keyword_text("외국인 주민")
    # 사전(동의어 펼치기 · 사전 통과)만 끄고 다른 글자 규칙은 그대로 켬 — 요청마다 끄는 규칙으로
    # (12/07: 예전에는 synonyms.load 를 프로세스 전체에서 바꿔치기)
    off = ("dictionary", "synonym_expansion")
    assert seen["rules_on"] == [r for r in search_rules.RULES if r not in off]
    assert seen["dictionary"] is False
    assert seen["thread"]  # 검색 점수 계산은 이벤트 루프가 아닌 스레드에서
    assert seen["dense"] == [0.2, 0.8]
    assert s["candidates"][0]["tbl_id"] == "B" and not s["degraded"]
    assert s["slots"]["conditions"]["classes"] == []  # 복사본을 넘겨 원본은 그대로
    assert all(search_rules.on(r) for r in search_rules.RULES)  # 끝나면 규칙 원래대로


def test_embedding_failure_is_not_silent(monkeypatch):
    seen = setup(monkeypatch, embed_ok=False)
    out = asyncio.run(node.search(dict(STATE)))
    assert seen["dense"] is None
    assert out["search"]["degraded"] is True
    assert node.DEGRADED_NOTICE in out["notices"]


def test_dense_extra_adds_missing_top_tables(monkeypatch):
    from app.askflow.nodes import search as node

    monkeypatch.setattr(node, "DENSE_ADD", 2)
    tables = [{"tbl_id": t, "table_name": t} for t in ("A", "B", "C", "D")]
    dense = [0.1, 0.9, 0.8, 0.2]
    got = node._dense_extra(tables, dense, have={"B"})
    assert [c["tbl_id"] for c in got] == ["C"]  # 임베딩 상위 2개(B · C) 중 없는 것만
    assert got[0]["via"] == "dense" and got[0]["score"] is None


def test_bge_first_then_hcx(monkeypatch):
    import numpy as np

    from app.askflow import embed

    async def bge(text):
        return np.ones(2, dtype=np.float32) / 2**0.5

    async def hcx(text):
        raise AssertionError("bge-m3가 되면 HCX를 부르지 않음")

    monkeypatch.setattr(embed, "bge", bge)
    monkeypatch.setattr(embed.vector_search, "embed_query", hcx)
    v, where = asyncio.run(embed.embed("q"))
    assert where == "bge-m3" and v is not None


def test_embed_url_from_llm_base(monkeypatch):
    from app.askflow import embed

    monkeypatch.delenv("ASKFLOW_EMBED_URL", raising=False)
    monkeypatch.setattr(embed, "_primary", lambda: ("http://h:8000/v1", "k", "m"))
    assert embed._url() == ("http://h:8001/v1/embeddings", "k")
    monkeypatch.setenv("ASKFLOW_EMBED_URL", "http://x/v1/embeddings")
    assert embed._url()[0] == "http://x/v1/embeddings"
