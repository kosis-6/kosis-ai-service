from datetime import date

import pytest
from fastapi.testclient import TestClient

from app.agent import multi
from app.agent import plan as planner
from app.core.db import get_session
from app.main import app
from app.services import qa
from app.services.llm import search_llm
from app.services.retrieval import search, synonyms
from app.services.statistics import indicators
from tests.qa.test_qa import _region_trend

TODAY = date(2026, 11, 13)
ALIASES = {"출생아 수": ["출생 수", "태어난 아이"]}


@pytest.fixture(autouse=True)
def fixed_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(indicators, "_alias_map", lambda: ALIASES)


def parsed(**kw) -> dict:
    base = {"type": "value", "indicator": "출생아 수", "regions": [], "year": None, "sex": "계"}
    return {**base, **kw}


@pytest.mark.parametrize(
    "question",
    [
        "2024년 부산 울산 경남 출생아 수 합쳐서 몇 명이야",
        "2024년 부산 울산 경남 출생아 수 총 몇 명",
        "2024년 부산 울산 경남 출생아 수 모두 더하면",
        "2024년 부산 울산 경남 다 해서 출생아 수",
        "2024년 부산이랑 울산 출생아 전부 몇 명",
        "2024년 부산이랑 울산 출생아 모두 몇 명",
        "2024년 부산 울산 경남 통틀어 출생아 수",
    ],
)
@pytest.mark.needs_data
def test_sum_words_for_regions(question: str) -> None:
    p = qa.correct(question, parsed(regions=["부산", "울산", "경남"], year=2024), TODAY)
    assert (p["type"], p.get("aggregate")) == ("value", "sum")


@pytest.mark.needs_data
def test_value_with_several_regions_and_no_sum_is_a_comparison() -> None:
    p = qa.correct("2024년 부산 울산 출생아 수", parsed(regions=["부산", "울산"], year=2024), TODAY)
    assert (p["type"], p["regions"]) == ("compare", ["부산", "울산"])


@pytest.mark.needs_data
def test_compare_with_sum_words_is_summed() -> None:
    q = "2024년 부산 울산 경남 출생아 수 합쳐서"
    p = qa.correct(q, parsed(type="compare", regions=["부산", "울산", "경남"], year=2024), TODAY)
    assert (p["type"], p.get("aggregate")) == ("value", "sum")


@pytest.mark.needs_data
def test_one_region_value_is_left_alone() -> None:
    p = qa.correct("2024년 부산 출생아 수", parsed(regions=["부산"], year=2024), TODAY)
    assert (p["type"], p.get("aggregate")) == ("value", None)


@pytest.mark.parametrize(
    "question",
    [
        "2024년 부산 울산 합계출산율",
        "시도 전부 보여줘 출생아 수",
        "2024년 출생아 수 모두 보여줘",
        "부산과 대구 중 서울보다 합계출산율이 높은 곳은?",
        "서울과 부산 중 어디가 작년보다 합계출산율이 올랐어?",
        "서울 부산 모두 합계출산율이 낮아?",
        "전부 합계출산율 보여줘",
    ],
)
def test_not_a_sum(question: str) -> None:
    assert not qa.SUM_WORDS.search(question)


@pytest.mark.needs_data
def test_comparison_with_boda_stays_a_comparison() -> None:
    q = "부산과 대구 중 서울보다 합계출산율이 높은 곳은?"
    p = qa.correct(
        q, parsed(type="compare", indicator="합계출산율", regions=["부산", "대구", "서울"]), TODAY
    )
    assert (p["type"], p.get("aggregate")) == ("compare", None)


@pytest.mark.parametrize(
    "question",
    [
        "최근 5년 출생아 수 총 몇 명",
        "최근 5년 전국 출생아 수 누적",
        "최근 5년 동안 전국에서 태어난 아이 다 합치면",
    ],
)
@pytest.mark.needs_data
def test_sum_words_for_periods(question: str) -> None:
    p = qa.correct(question, parsed(type="trend", regions=["전국"]), TODAY)
    assert (p["type"], p.get("aggregate")) == ("trend", "sum")


def _period_sum(region: str, value: int) -> dict:
    return {
        "status": "ok",
        "indicator": "출생아 수",
        "kind": "count",
        "unit": "명",
        "region": region,
        "year": "2021~2025",
        "value": value,
        "members": [{"region": "2021년", "value": value}],
        "notes": ["2021~2025년(5개년) 합계"],
    }


def test_period_sum_over_several_regions_adds_every_region(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sums = {"서울": 200, "인천": 80, "경기": 400}
    monkeypatch.setattr(qa.indicators, "_data_years", lambda: (2008, 2025))
    monkeypatch.setattr(qa.indicators, "spec", lambda name: {"name": name, "method": "lookup"})
    monkeypatch.setattr(
        qa.figures, "_compute_lookup", lambda q, sp, kind, rs, *a: _period_sum(rs[0], sums[rs[0]])
    )
    q = {
        "type": "trend",
        "indicator": "출생아 수",
        "regions": ["서울", "인천", "경기"],
        "group": "수도권",
        "aggregate": "sum",
    }
    r = qa.compute(q)
    assert (r["status"], r["region"], r["value"]) == ("ok", "수도권", 680)
    assert [m["region"] for m in r["members"]] == ["서울", "인천", "경기"]


def test_period_without_sum_per_region_is_shown_per_region(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(qa.indicators, "_data_years", lambda: (2008, 2025))
    monkeypatch.setattr(qa.indicators, "spec", lambda name: {"name": name, "method": "lookup"})
    monkeypatch.setattr(
        qa.figures, "_compute_lookup", lambda q, sp, kind, rs, *a: _region_trend(rs[0], [10, 9])
    )
    q = {"type": "trend", "indicator": "출생아 수", "regions": ["서울", "인천"], "aggregate": "sum"}
    r = qa.compute(q)
    assert r["split_by"] == "region" and [p["region"] for p in r["split"]] == ["서울", "인천"]


FUTURE_VS_NOW = "2050년 총인구 전망을 지금 주민등록인구와 비교해 줘"


def _plan(*spans: str) -> dict:
    return {
        "shared": {"region_level": "없음", "year_from": 2050, "year_to": 2050},
        "indicators": [
            {"span": s, "search": s, "scope": "in", "role": "measure", "override": {}}
            for s in spans
        ],
    }


def _conditions(p: dict) -> dict:
    return {
        i["span"]: planner.merged_conditions(
            p["shared"], i.get("override"), i.get("no_inherit") or ()
        )
        for i in p["indicators"]
    }


def test_present_indicator_does_not_inherit_the_future_year() -> None:
    p = planner.correct(FUTURE_VS_NOW, _plan("현재 주민등록인구", "2050년 총인구 전망"), TODAY)
    cond = _conditions(p)
    assert "year_from" not in cond["현재 주민등록인구"]
    assert (cond["2050년 총인구 전망"]["year_from"], cond["2050년 총인구 전망"]["year_to"]) == (
        2050,
        2050,
    )


def test_present_word_right_before_the_span_counts() -> None:
    q = "2050년에 고령인구 비중이 가장 높을 것으로 예상되는 시도 3곳의 현재 평균 초혼 연령은"
    p = planner.correct(q, _plan("고령인구 비중", "평균 초혼 연령"), TODAY)
    cond = _conditions(p)
    assert "year_from" not in cond["평균 초혼 연령"]
    assert cond["고령인구 비중"]["year_from"] == 2050


def test_indicators_without_present_word_still_inherit_the_year() -> None:
    q = "2050년 총인구 전망과 고령인구 비중"
    p = planner.correct(q, _plan("총인구 전망", "고령인구 비중"), TODAY)
    assert all(c.get("year_from") == 2050 for c in _conditions(p).values())


def test_indicators_with_different_years_are_not_merged() -> None:
    inds = [
        {"span": "현재 주민등록인구", "conditions": {}, "candidates": [{"family_id": "F_PROJ"}]},
        {
            "span": "2050년 총인구 전망",
            "conditions": {"year_from": 2050, "year_to": 2050},
            "candidates": [{"family_id": "F_PROJ"}],
        },
    ]
    kept, merged = multi.merge_same(inds)
    assert [i["span"] for i in kept] == ["현재 주민등록인구", "2050년 총인구 전망"]
    assert merged == []


def test_indicators_with_same_years_are_still_merged() -> None:
    cond = {"year_from": 2024, "year_to": 2024}
    inds = [
        {"span": "합의 이혼", "conditions": cond, "candidates": [{"family_id": "F1"}]},
        {"span": "재판 이혼", "conditions": dict(cond), "candidates": [{"family_id": "F1"}]},
    ]
    kept, merged = multi.merge_same(inds)
    assert [i["span"] for i in kept] == ["합의 이혼"] and merged == [["합의 이혼", "재판 이혼"]]


def test_without_kiwi_text_is_left_as_is(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(synonyms, "_KIWI", None)
    assert synonyms.kiwi_clean("시도별로 혼자 사는 1인가구") == "시도별로 혼자 사는 1인가구"


class CatalogReady:
    async def scalar(self, _statement: object) -> bool:
        return True


@pytest.mark.parametrize(("kiwi", "expected"), [(object(), "kiwi"), (None, "regex")])
def test_health_search_reports_morph_analyzer(
    monkeypatch: pytest.MonkeyPatch, kiwi: object, expected: str
) -> None:
    async def one_table() -> list:
        return [{"tbl_id": "DT_TEST"}]

    async def gemma_not_used() -> str:
        return "not_used"

    monkeypatch.setattr(search, "load_tables", one_table)
    monkeypatch.setattr(search_llm, "connection", gemma_not_used)
    monkeypatch.setattr(synonyms, "_KIWI", kiwi)
    app.dependency_overrides[get_session] = CatalogReady
    try:
        body = TestClient(app).get("/health/search").json()
    finally:
        app.dependency_overrides.clear()
    assert body["morph"] == expected
