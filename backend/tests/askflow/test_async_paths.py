"""병렬 · async 손질 (12/07): 사전 끄기는 요청마다 · HTTP 클라이언트는 루프마다 · 항목 순서"""

import asyncio

from app.askflow import llm
from app.askflow.exec import catalog, fetch
from app.askflow.exec.catalog import Axis, Code
from app.askflow.exec.fetch import CellSpec, Fetched
from app.askflow.exec.frame import Frame, Key
from app.askflow.plan.period import Resolved
from app.services import search_rules
from app.services.retrieval import synonyms


def test_synonym_expansion_off_only_inside_rule(monkeypatch):
    monkeypatch.setattr(synonyms, "load", lambda: {"강아지": "개 반려동물"})
    on = synonyms.keyword_text("강아지 키우는 집")
    with search_rules.disabled(("dictionary", "synonym_expansion")):
        off = synonyms.keyword_text("강아지 키우는 집")
    assert "반려동물" in on and "반려동물" not in off
    # 규칙 밖(다른 요청 · 옛 경로)은 그대로 펼친다
    assert "반려동물" in synonyms.keyword_text("강아지 키우는 집")


def test_rule_reaches_worker_thread():
    """검색 점수 계산을 스레드로 넘겨도 요청의 규칙(ContextVar)이 따라간다"""

    async def main():
        with search_rules.disabled(("synonym_expansion",)):
            return await asyncio.to_thread(search_rules.on, "synonym_expansion")

    assert asyncio.run(main()) is False


def test_http_client_one_per_loop():
    async def twice():
        return llm.http_client(), llm.http_client()

    a, b = asyncio.run(twice())
    c, _ = asyncio.run(twice())
    assert a is b and a is not c


def test_items_keep_item_order(monkeypatch):
    names = {10: "불교", 11: "개신교", 12: "천주교"}
    axes = (Axis(0, "항목", False, tuple(Code(k, n, n, 1) for k, n in names.items())),)
    monkeypatch.setattr(catalog, "axes", lambda t: axes)

    def one(spec, today=None):
        return Fetched(
            Frame({Key("전국", 2025, ""): float(spec.item)}, unit="명"),
            Resolved("year", [2025]),
            "A",
        )

    monkeypatch.setattr(fetch, "_fetch_latest", one)
    got = fetch.fetch(CellSpec("T", 12, {}, {"kind": "latest"}, items=(12, 10, 11)))
    assert [k.label for k in got.frame.cells] == ["천주교", "불교", "개신교"]
