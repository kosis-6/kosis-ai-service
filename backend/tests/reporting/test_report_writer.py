"""통합 보고서 생성: 비교 검사 R1~R6 · LLM 출력 검증 · 자리표시자 채우기 · 대체 문장 (명세서 5장)"""

import asyncio

import pytest

from app.core.config import get_settings
from app.services.reporting import report_compare as rc
from app.services.reporting import report_writer as w


def fig(
    label,
    value,
    unit="가구",
    *,
    ind="1인가구",
    region="서울특별시",
    period="2020년",
    population=None,
    tbl="DT_A",
    kind="value",
    proj=False,
    rows=None,
    sex=None,
):
    return {
        "label": label,
        "indicator": ind,
        "value": value,
        "unit": unit,
        "kind": kind,
        "conditions": {
            "region": region,
            "period": period,
            "sex": sex,
            "ages": None,
            "population": population,
        },
        "is_projection": proj,
        "formula": None,
        "operands": [],
        "rows": rows or [],
        "change": None,
        "tbl_ids": [tbl],
    }


def snap(f, headline=None, turn_id=1):
    return {
        "turn_id": turn_id,
        "snapshot": {
            "figure": f,
            "question": "q",
            "summary": {"headline": headline} if headline else None,
            "sources": [{"name": "s"}],
        },
    }


def items(*figs):
    return rc.items_of([snap(f, turn_id=i + 1) for i, f in enumerate(figs)])


# ---- 비교 검사 ------------------------------------------------------------------------


def test_items_numbered_in_order_and_skip_without_figure():
    its = rc.items_of([snap(fig("a", 1)), {"turn_id": 9, "snapshot": {}}, snap(fig("b", 2))])
    assert [i["id"] for i in its] == ["r1", "r2"]


@pytest.mark.parametrize(
    ("a", "b", "rule"),
    [
        (fig("a", 1, population="1인가구"), fig("b", 2, population="1인가구(20세 이상)"), "R1"),
        (fig("a", 1), fig("b", 2, unit="명"), "R2"),
        (fig("a", 1, tbl="DT_A"), fig("b", 2, tbl="DT_B", region="부산"), "R5"),
        (
            fig("a", 1, ind="출생아 수", unit="명"),
            fig("b", 2, ind="사망자 수", unit="명", period="2021년"),
            "R4",
        ),
        (fig("a", 1), fig("b", 2, region="부산광역시", period="2021년"), "R4"),
    ],
)
def test_pair_rules(a, b, rule):
    x, y = items(a, b)
    assert rc.check_pair(x, y)[0] == rule


def test_same_series_over_time_is_change():
    out = rc.compare(items(fig("a", 100), fig("b", 120, period="2025년")))
    assert out["not_comparable"] == []
    (d,) = out["derived"]
    assert d["kind"] == "change" and d["value"] == 20 and d["rate"] == 20.0
    assert d["direction"] == "증가" and d["of"] == ["r1", "r2"]


@pytest.mark.parametrize(
    ("earlier", "later"),
    [("2023년", "2024년"), ("2024년 9월", "2024년 10월")],
)
def test_change_uses_chronological_order(earlier, later):
    first, second = fig("이전", 12866, period=earlier), fig("이후", 13063, period=later)
    (change,) = rc.compare(items(second, first))["derived"]
    assert change["of"] == ["r2", "r1"]
    assert change["direction"] == "증가" and change["value"] == 197 and change["rate"] == 1.5
    assert change["meaning"].startswith(f"{earlier} → {later}")


def test_percent_change_is_percent_point_without_rate():
    out = rc.compare(items(fig("a", 10.0, "%"), fig("b", 12.5, "%", period="2025년")))
    (d,) = out["derived"]
    assert d["unit"] == "%p" and "rate" not in d


def test_region_gap():
    out = rc.compare(items(fig("a", 100), fig("b", 70, region="부산광역시")))
    (d,) = out["derived"]
    assert d["kind"] == "gap" and d["value"] == 30 and d["direction"] == "서울특별시가 더 큼"
    assert (d["larger"], d["smaller"]) == ("r1", "r2")


def test_different_indicators_same_place_no_derived():
    out = rc.compare(items(fig("a", 100), fig("b", 60, ind="여성 1인가구")))
    assert out["derived"] == [] and out["not_comparable"] == []


def test_projection_mixed_and_limits():
    out = rc.compare(items(fig("a", 100), fig("b", 150, period="2040년", proj=True)))
    assert out["projection_mixed"] == [["r1", "r2"]]
    assert any("장래추계" in x for x in out["limits"])


def test_trend_needs_three_periods_or_series():
    two = rc.compare(items(fig("a", 1), fig("b", 2, period="2025년")))
    three = rc.compare(
        items(fig("a", 1), fig("b", 2, period="2015년"), fig("c", 3, period="2010년"))
    )
    series = rc.compare(items(fig("a", 3, kind="series", rows=[{}, {}, {}])))
    assert (two["trend_ok"], three["trend_ok"], series["trend_ok"]) == (False, True, True)
    assert any("추세" in x for x in two["limits"])


def test_value_text_formats():
    (it,) = items(fig("a", 1390701))
    assert rc.value_text(it) == "1,390,701가구"
    assert rc.value_text({"value": 20, "unit": "가구", "rate": 20.0}) == "20가구(+20.0%)"


# ---- LLM 출력 검증 --------------------------------------------------------------------


def setup_two():
    its = items(fig("2020년 서울 1인가구", 100), fig("2025년 서울 1인가구", 120, period="2025년"))
    cmp = rc.compare(its)
    return its, cmp, w._allowed_numbers("제목", None, its, cmp)


def only_sentences(problems):
    """문장 하나씩 보는 시험: '값을 한 번씩은 쓰라'는 보고서 전체 규칙은 빼고 본다"""
    return [p for p in problems if not p.startswith("값이 있는 결과는")]


def s(text, refs=("r1",)):
    return {"text": text, "refs": list(refs)}


def test_check_keeps_good_sentences_and_adds_placeholder_refs():
    its, cmp, allowed = setup_two()
    out = {
        "summary": [s("{c1.statement}", [])],
        "analysis": [],
    }
    kept, problems, dropped = w.check(out, its, cmp, allowed)
    assert only_sentences(problems) == [] and dropped == []
    assert kept["summary"][0]["refs"] == ["c1", "r1", "r2"]


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("서울 1인가구는 약 140만입니다.", "숫자를 직접"),
        ("값은 {r9.value}입니다.", "없는 자리표시자"),
        ("고령화 때문에 {r1.value}입니다.", "원인"),
        ("{r1.value}로 증가세입니다.", "비교 · 증감"),
        ("고령화에 대비가 필요합니다.", "추측"),
        ("JSON", "JSON"),
    ],
)
def test_check_problems_cause_retry(text, why):
    its, cmp, allowed = setup_two()
    out = None if text == "JSON" else {"summary": [s(text)], "analysis": []}
    _, problems, _ = w.check(out, its, cmp, allowed)
    assert any(why in p for p in problems)


def test_years_in_labels_are_allowed():
    its, cmp, allowed = setup_two()
    kept, problems, _ = w.check(
        {"summary": [s("2020년 서울 1인가구는 {r1.value}였습니다.")]}, its, cmp, allowed
    )
    assert only_sentences(problems) == [] and kept["summary"]


def test_not_comparable_pair_sentence_dropped():
    its = items(fig("a", 1, population="전체"), fig("b", 2, population="20세 이상"))
    cmp = rc.compare(its)
    both = "{r1.subject}는 {r1.value}, {r2.subject}는 {r2.value}입니다."
    out = {"summary": [s("{r1.value}입니다.", ["r1"]), s(both, [])]}
    kept, problems, dropped = w.check(out, its, cmp, w._allowed_numbers("t", None, its, cmp))
    assert only_sentences(problems) == [] and len(kept["summary"]) == 1
    assert dropped[0]["why"].startswith("비교할 수 없는")


def test_projection_sentence_needs_word():
    its = items(fig("a", 1, proj=True, period="2040년"))
    cmp = rc.compare(its)
    allowed = w._allowed_numbers("t", None, its, cmp)
    _, bad, _ = w.check({"summary": [s("{r1.value}입니다.")]}, its, cmp, allowed)
    _, good, _ = w.check({"summary": [s("{r1.value}로 예상됩니다.")]}, its, cmp, allowed)
    assert bad and not good


def test_null_value_item_cannot_use_placeholder():
    its = items(fig("비교", None, kind="compare"))
    cmp = rc.compare(its)
    _, problems, _ = w.check({"summary": [s("{r1.value}")]}, its, cmp, set())
    assert problems


# ---- write: LLM 흉내 -----------------------------------------------------------------


def run_write(monkeypatch, outputs, figs=None, title="서울 1인 가구", *, compact=False):
    calls = []

    async def ask(messages):
        calls.append(messages)
        out = outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out, "hcx"

    monkeypatch.setattr(w, "_ask", ask)
    figs = figs or [
        fig("2020년 서울특별시 1인가구", 1390701),
        fig("2025년 서울특별시 1인가구", 1500000, period="2025년"),
    ]
    snaps = [
        snap(f, headline=f"{f['label']}는 {f['value']:,}가구입니다.", turn_id=i + 1)
        for i, f in enumerate(figs)
    ]
    content = asyncio.run(w.write(title, "규모", snaps, compact=compact))
    return content, calls


def test_write_fills_values(monkeypatch):
    good = {
        "summary": [s("{c1.statement}", ["c1"])],
        "analysis": [s("2020년 서울특별시 1인가구는 {r1.value}였습니다.")],
    }
    content, calls = run_write(monkeypatch, [good])
    assert len(calls) == 1
    assert content["generated_by"] == "hcx"
    assert (
        content["summary"][0]["text"]
        == "서울특별시 1인가구는 2020년(1,390,701가구)에서 2025년(1,500,000가구)으로 "
        "증가했습니다. 증감은 109,299가구(+7.9%)입니다."
    )
    assert content["items"][0]["value_text"] == "1,390,701가구"
    assert content["derived"][0]["value_text"] == "109,299가구(+7.9%)"
    llm_text = calls[0][1]["content"]
    assert "1390701" not in llm_text and "1,390,701" not in llm_text  # LLM에 값을 주지 않는다


def test_write_retries_once_with_problems(monkeypatch):
    bad = {"summary": [s("약 140만 가구입니다.")], "analysis": []}
    good = {"summary": [s("{r1.value}입니다.")], "analysis": []}
    content, calls = run_write(monkeypatch, [bad, good])
    assert len(calls) == 2 and "숫자를 직접" in calls[1][-1]["content"]
    assert content["generated_by"] == "hcx" and content["warnings"] == []


def test_compact_report_keeps_values_in_the_comparison(monkeypatch):
    output = {
        "summary": [
            s("2020년에는 {r1.value}였습니다."),
            s("2025년에는 {r2.value}였습니다.", ["r2"]),
        ],
        "analysis": [s("{c1.statement}", ["c1"])],
    }
    original, _ = run_write(monkeypatch, [output])
    compact, _ = run_write(monkeypatch, [output], compact=True)

    assert compact["summary"] == original["analysis"]
    assert compact["analysis"] == []
    assert compact["items"] == original["items"] and compact["derived"] == original["derived"]
    assert w.body_length(compact) < w.body_length(original)


def test_write_replaces_the_reproduced_reversed_sentence(monkeypatch):
    figs = [
        fig("2024년 부산 출생아 수", 13063, "명", ind="출생아 수", region="부산", period="2024년"),
        fig("2023년 부산 출생아 수", 12866, "명", ind="출생아 수", region="부산", period="2023년"),
    ]
    bad = s("2024년 {r1.value}는 2023년 {r2.value}에 비해 감소했습니다.", ["c1"])
    content, calls = run_write(monkeypatch, [{"summary": [bad]}], figs)
    assert len(calls) == 1
    assert content["generated_by"] == "hcx" and content["warnings"] == []
    assert content["summary"][0]["text"] == (
        "부산 출생아 수는 2023년(12,866명)에서 2024년(13,063명)으로 "
        "증가했습니다. 증감은 197명(+1.5%)입니다."
    )
    assert content["summary"][0]["refs"] == ["c1", "r1", "r2"]


def test_write_falls_back_after_two_failures(monkeypatch):
    bad = {"summary": [s("약 140만 가구입니다.")], "analysis": []}
    content, calls = run_write(monkeypatch, [bad, dict(bad)])
    assert len(calls) == 2 and content["generated_by"] == "fallback"
    assert content["summary"][0]["text"] == "2020년 서울특별시 1인가구는 1,390,701가구입니다."
    assert content["warnings"]


def test_write_falls_back_when_llm_down(monkeypatch):
    content, calls = run_write(monkeypatch, [RuntimeError("hcx down")])
    assert len(calls) == 1 and content["generated_by"] == "fallback"
    assert len(content["summary"]) == 2
    assert content["analysis"][0]["refs"] == ["c1", "r1", "r2"]
    assert "증감은 109,299가구(+7.9%)" in content["analysis"][0]["text"]


def test_write_without_items_raises(monkeypatch):
    with pytest.raises(ValueError):
        asyncio.run(w.write("t", None, [{"turn_id": 1, "snapshot": {}}]))


def test_gemma_setting_picks_gemma_client(monkeypatch):
    used = []

    class Fake:
        def __init__(self, *a, **k):
            used.append(type(self).__name__)

        async def chat(self, *a, **k):
            from types import SimpleNamespace

            return SimpleNamespace(content='{"summary": [], "analysis": []}', usage={})

    monkeypatch.setattr(w.search_llm, "GemmaClient", type("GemmaClient", (Fake,), {}))
    monkeypatch.setattr(w.search_llm, "HcxClient", type("HcxClient", (Fake,), {}))
    monkeypatch.setenv("REPORT_LLM", "gemma")
    get_settings.cache_clear()
    try:
        _, how = asyncio.run(w._ask([{"role": "user", "content": "x"}]))
    finally:
        get_settings.cache_clear()
    assert used == ["GemmaClient"]
    assert how == "gemma"


@pytest.mark.parametrize(
    ("gemma_url", "gemma_fails", "expected", "how"),
    [
        ("http://gemma", False, ["GemmaClient"], "gemma"),
        ("http://gemma", True, ["GemmaClient", "HcxClient"], "hcx"),
        ("", False, ["HcxClient"], "hcx"),
    ],
)
def test_auto_setting_falls_back_to_hcx(monkeypatch, gemma_url, gemma_fails, expected, how):
    """기본(auto): Gemma 를 먼저 쓰고, 오류거나 주소가 없으면 HCX-007"""
    from types import SimpleNamespace

    from app.services.llm.hcx_client import HcxError

    used = []

    class Fake:
        def __init__(self, *a, **k):
            used.append(type(self).__name__)

        async def chat(self, *a, **k):
            if type(self).__name__ == "GemmaClient" and gemma_fails:
                raise HcxError("gemma_unreachable", "down")
            return SimpleNamespace(content='{"summary": [], "analysis": []}', usage={})

    monkeypatch.setattr(w.search_llm, "GemmaClient", type("GemmaClient", (Fake,), {}))
    monkeypatch.setattr(w.search_llm, "HcxClient", type("HcxClient", (Fake,), {}))
    monkeypatch.setattr(w.search_llm, "_down_until", 0.0)
    monkeypatch.delenv("REPORT_LLM", raising=False)
    monkeypatch.setenv("GEMMA_BASE_URL", gemma_url)
    get_settings.cache_clear()
    try:
        assert get_settings().report_llm == "auto"
        _, got = asyncio.run(w._ask([{"role": "user", "content": "x"}]))
    finally:
        get_settings.cache_clear()
    assert used == expected
    assert got == how


# ---- 실제 HCX 시험에서 나온 문제 ------------------------------------------------------


def test_fill_drops_unit_written_again():
    text = w.fill(
        "차이는 {c1.value} 가구입니다. {r1.value}가구",
        {"c1": "9가구", "r1": "1가구"},
        {"c1": "가구", "r1": "가구"},
    )
    assert text == "차이는 9가구입니다. 1가구"


def rows(*vals):
    return [{"label": f"{2015 + i}년", "value": v} for i, v in enumerate(vals)]


@pytest.mark.parametrize(
    ("vals", "direction", "steady"),
    [
        ((10, 12, 15), "증가", True),
        ((10, 9, 15), "증가", False),
        ((5, 4, 3), "감소", True),
    ],
)
def test_series_change(vals, direction, steady):
    out = rc.compare(items(fig("추이", vals[-1], "%", kind="series", rows=rows(*vals))))
    (d,) = out["derived"]
    assert (d["kind"], d["direction"], d["steady"], d["unit"]) == (
        "series_change",
        direction,
        steady,
        "%p",
    )


def test_limits_name_results_not_ids():
    out = rc.compare(
        items(
            fig("서울 1인가구", 1, population="전체"),
            fig("서울 1인가구(20세 이상)", 2, population="20세 이상"),
            fig("서울 고령인구 비율", 3, "%"),
        )
    )
    assert out["limits"][0].startswith(
        "'서울 1인가구'와 '서울 1인가구(20세 이상)'는 직접 비교하지 않았습니다: 모집단이 다릅니다"
    )
    assert not any("고령인구" in x for x in out["limits"])  # 단위가 다른 쌍은 적지 않는다
    assert "r1" not in " ".join(out["limits"])


def test_comparison_needs_derived_ref():
    its, cmp, allowed = setup_two()
    _, bad, _ = w.check({"summary": [s("{r2.value}로 늘었습니다.", ["r2"])]}, its, cmp, allowed)
    _, good, _ = w.check({"summary": [s("{c1.statement}", ["c1"])]}, its, cmp, allowed)
    assert only_sentences(bad) and not only_sentences(good)


def test_count_suffix_same_indicator():
    a, b = items(fig("a", 1, ind="1인 가구 수"), fig("b", 2, ind="1인가구", period="2025년"))
    assert rc.check_pair(a, b) == (None, None)


def test_second_try_keeps_good_sentences(monkeypatch):
    mixed = {"summary": [s("{r1.value}입니다."), s("약 140만 가구입니다.")], "analysis": []}
    content, calls = run_write(monkeypatch, [mixed, dict(mixed)])
    assert len(calls) == 2 and content["generated_by"] == "hcx"
    assert [x["text"] for x in content["summary"]] == ["1,390,701가구입니다."]
    assert content["dropped"][0]["text"] == "약 140만 가구입니다."
    assert content["warnings"] == ["검증을 통과하지 못한 문장 1개는 뺐습니다."]


def test_fallback_marks_projection():
    its = items(fig("2040년 서울 1인가구", 1842002, period="2040년", proj=True))
    assert w._fallback(its)["summary"][0]["text"].endswith("(장래추계 예상값)")


def test_series_change_uses_answer_change():
    f = fig("추이", 20.43, "%", kind="series", rows=rows(12.6, 15.0, 20.43))
    f["change"] = {"diff": 7.84}
    (d,) = rc.compare(items(f))["derived"]
    assert d["value"] == 7.84


def test_every_value_must_appear_once():
    its, cmp, allowed = setup_two()
    _, problems, _ = w.check({"summary": [s("{r1.value}입니다.")]}, its, cmp, allowed)
    assert problems == ["값이 있는 결과는 {rN.value}로 한 번씩은 쓰세요. 빠진 것: r2"]


def test_missing_values_filled_from_summaries_on_second_try(monkeypatch):
    empty = {"summary": [s("서울 1인가구 결과를 담았습니다.")], "analysis": []}
    content, calls = run_write(monkeypatch, [empty, dict(empty)])
    assert len(calls) == 2 and content["generated_by"] == "hcx"
    assert [x["text"] for x in content["analysis"][:2]] == [
        "2020년 서울특별시 1인가구는 1,390,701가구입니다.",
        "2025년 서울특별시 1인가구는 1,500,000가구입니다.",
    ]


def test_actual_values_not_written_as_forecast():
    its, cmp, allowed = setup_two()
    out = {"summary": [s("{r2.value}가 될 것으로 보입니다.", ["r2"])]}
    _, problems, _ = w.check(out, its, cmp, allowed)
    assert any("예상 · 전망처럼" in p for p in problems)


# ---- #246 리뷰 -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "refs"),
    [
        ("{r2.value}는 {r1.value}보다 {c1.direction}했습니다.", ["c1"]),
        ("{r1.value}보다 {r2.value}가 감소했습니다.", []),
        ("변화는 {c1.statement}입니다.", []),
    ],
)
def test_time_comparison_is_replaced_with_a_complete_statement(text, refs):
    its, cmp, allowed = setup_two()
    out = {"summary": [s(text, refs)], "analysis": [s("{c1.statement}", [])]}
    kept, problems, dropped = w.check(out, its, cmp, allowed)
    assert problems == [] and dropped == []
    assert kept["summary"][0]["text"].endswith("증가했습니다. 증감은 {c1.value}입니다.")
    assert kept["summary"][0]["refs"] == ["c1", "r1", "r2"]
    assert kept["analysis"] == []


def test_unknown_time_comparison_is_dropped():
    its, cmp, allowed = setup_two()
    kept, problems, dropped = w.check({"summary": [s("{c9.statement}")]}, its, cmp, allowed)
    assert not kept["summary"] and dropped and any("{cN.statement}" in p for p in problems)


def test_different_ages_and_regions_not_a_gap():
    """서울 20대와 부산 30대를 지역 차이로 계산하지 않는다"""
    a = fig("서울 20대 1인가구", 100)
    a["conditions"]["ages"] = "20~29세"
    b = fig("부산 30대 1인가구", 70, region="부산광역시")
    b["conditions"]["ages"] = "30~39세"
    out = rc.compare(items(a, b))
    assert out["derived"] == []
    assert out["not_comparable"][0]["rule"] == "R1"
    assert "연령 조건" in out["not_comparable"][0]["why"]


def test_two_regions_and_sexes_differ_not_a_gap():
    out = rc.compare(items(fig("a", 100, sex="여"), fig("b", 70, region="부산광역시", sex="남")))
    assert out["derived"] == []


def test_invalid_json_twice_falls_back(monkeypatch):
    """모델이 두 번 연속 JSON 을 주지 않아도 500 이 아니라 대체 요약"""
    content, calls = run_write(monkeypatch, [None, "not json"])
    assert len(calls) == 2 and content["generated_by"] == "fallback"
    assert content["summary"]


# ---- 추이 결과 하나: 코드가 문장을 쓴다 (11/29) ------------------------------------------
# 대표 값({rN.value})은 마지막 시점 값뿐이다. 전에는 LLM이 "처음~끝 구간의 값은 {r1.value}"로 썼다.


def series_items(*vals, unit="명", period=None):
    labels = [f"{2015 + i}년" for i in range(len(vals))]
    f = fig(
        f"{labels[0]}~{labels[-1]} 서울특별시 인구",
        vals[-1],
        unit,
        ind="인구",
        period=period or f"{labels[0]}~{labels[-1]}",
        kind="series",
        rows=rows(*vals),
    )
    its = items(f)
    cmp = rc.compare(its)
    return its, cmp, w._allowed_numbers("t", None, its, cmp)


def filled(line, its, cmp):
    values = {it["id"]: rc.value_text(it) for it in its}
    values |= {d["id"]: rc.value_text(d) for d in cmp["derived"]}
    return w.fill(line["text"], values)


def test_series_statement_names_every_period_and_the_change():
    its, cmp, _ = series_items(300, 200, 100)
    (line,) = w._change_statements(its, cmp).values()
    assert filled(line, its, cmp) == (
        "서울특별시 인구는 2015년(300명)에서 2016년(200명)을 거쳐 2017년(100명)으로"
        " 감소했습니다. 증감은 -200명(-66.7%)입니다."
    )
    assert line["refs"] == ["c1", "r1"]


def test_long_series_names_only_both_ends():
    vals = list(range(100, 100 + w.MAX_LISTED_ROWS + 1))
    its, cmp, _ = series_items(*vals)
    (line,) = w._change_statements(its, cmp).values()
    assert "거쳐" not in line["text"] and "2015년(100명)에서" in line["text"]


@pytest.mark.parametrize(
    ("text", "refs"),
    [
        ("2015년부터 2017년까지 서울특별시 인구는 {r1.value}였습니다.", ["r1"]),  # 구간 = 끝 값
        ("{r1.value}로 늘었습니다.", ["r1", "c1"]),  # 방향 반대
        ("꾸준히 늘어 {r1.value}입니다.", ["r1", "c1"]),
        ("{c1.value} 줄어 감소세입니다.", ["c1"]),
        ("{c1.statement}", []),
        ("2015년부터 2017년까지 서울특별시 인구는 변동하였습니다.", ["r1"]),  # 값 없이 근거만
    ],
)
def test_sentences_about_a_series_become_the_code_statement(text, refs):
    its, cmp, allowed = series_items(300, 200, 100)
    kept, problems, dropped = w.check({"summary": [s(text, refs)]}, its, cmp, allowed)
    assert problems == [] and dropped == []
    (line,) = kept["summary"]
    assert line == w._change_statements(its, cmp)["c1"]


def test_series_and_its_other_sentences_written_once(monkeypatch):
    f = fig(
        "2015~2017년 서울특별시 인구",
        100,
        "명",
        ind="인구",
        period="2015~2017년",
        kind="series",
        rows=rows(300, 200, 100),
    )
    out = {
        "summary": [s("2015년부터 2017년까지 서울특별시 인구는 {r1.value}였습니다.")],
        "analysis": [s("서울특별시 인구가 {c1.direction}했습니다.", ["c1", "r1"])],
    }
    content, _ = run_write(monkeypatch, [out], figs=[f])
    texts = [x["text"] for x in content["summary"] + content["analysis"]]
    assert texts == [
        "서울특별시 인구는 2015년(300명)에서 2016년(200명)을 거쳐 2017년(100명)으로"
        " 감소했습니다. 증감은 -200명(-66.7%)입니다."
    ]
    assert content["warnings"] == []


def test_series_sentence_with_a_gap_keeps_the_usual_checks():
    """추이 결과와 다른 지역 값의 차이(gap)를 함께 단 문장은 추이 문장으로 바꾸지 않는다"""
    a = fig(
        "2015~2017년 서울특별시 인구",
        100,
        "명",
        ind="인구",
        period="2017년",
        kind="series",
        rows=rows(300, 200, 100),
    )
    b = fig("2017년 부산광역시 인구", 80, "명", ind="인구", region="부산광역시", period="2017년")
    its = items(a, b)
    cmp = rc.compare(its)
    gap = next(d["id"] for d in cmp["derived"] if d["kind"] == "gap")
    text = f"서울특별시와 부산광역시의 인구 차이는 {{{gap}.value}}입니다."
    kept, _, _ = w.check(
        {"summary": [s(text, ["r1", "r2", gap])]}, its, cmp, w._allowed_numbers("t", None, its, cmp)
    )
    # 차이 문장은 코드가 쓴다 (어느 쪽이 큰지를 LLM이 글로 묶지 않게)
    assert kept["summary"][0]["text"] == (
        f"2017년 인구는 서울특별시가 부산광역시보다 {{{gap}.value}} 많습니다 "
        "(서울특별시 {r1.value}, 부산광역시 {r2.value})."
    )


# ---- 숫자 검증 우회 막기 (11/29 PR 검토 #256) ----------------------------------------------


def two_regions():
    its = items(
        fig("2020년 서울특별시 1인가구", 100),
        fig("2020년 부산광역시 1인가구", 80, region="부산광역시"),
    )
    cmp = rc.compare(its)
    return its, cmp


def test_title_numbers_other_than_years_are_not_allowed() -> None:
    its, cmp = two_regions()
    allowed = w._allowed_numbers("서울 1인가구 1,000만 시대 2020년", "목적 30%", its, cmp)
    assert "2020" in allowed and "1,000" not in allowed and "30" not in allowed
    _, problems, _ = w.check(
        {"summary": [s("서울 1인가구는 1,000만입니다.", ["r1"])]}, its, cmp, allowed
    )
    assert any("숫자를 직접" in p for p in problems)


@pytest.mark.parametrize(
    "text", ["서울은 부산의 두 배입니다.", "부산은 서울의 절반입니다.", "1.25배입니다."]
)
def test_multiples_in_words_are_rejected(text) -> None:
    its, cmp = two_regions()
    allowed = w._allowed_numbers("t", None, its, cmp)
    _, problems, _ = w.check({"summary": [s(text, ["r1", "r2"])]}, its, cmp, allowed)
    assert any("배수" in p or "숫자를 직접" in p for p in problems)
    kept, _, _ = w.check({"summary": [s(text, ["r1", "r2", "c1"])]}, its, cmp, allowed)
    assert "배" not in kept["summary"][0]["text"]  # 차이를 단 문장은 코드가 쓴 차이 문장


@pytest.mark.parametrize(
    ("text", "ok"),
    [
        ("2020년 서울특별시 1인가구는 {r1.value}였습니다.", True),
        ("2025년 서울특별시 1인가구는 {r1.value}였습니다.", False),  # 근거에 없는 연도
        ("2020년 부산 1인가구는 {r1.value}였습니다.", False),  # 다른 결과(r2)의 지역
        ("2020년 부산광역시 1인가구는 {r2.value}였습니다.", True),
    ],
)
def test_placeholder_sentence_must_match_its_result(text, ok) -> None:
    its, cmp = two_regions()
    allowed = w._allowed_numbers("t", None, its, cmp) | {"2025"}
    refs = ["r1"] if "{r1" in text else ["r2"]
    kept, problems, _ = w.check({"summary": [s(text, refs)]}, its, cmp, allowed)
    assert bool(kept["summary"]) is ok
    if not ok:
        assert any("근거 결과" in p for p in problems)


def test_single_result_rejects_a_geography_absent_from_the_report(monkeypatch) -> None:
    monkeypatch.setattr(w.indicators, "find_regions", lambda text: [])
    its = items(fig("2020년 서울특별시 총인구", 100, unit="명", ind="총인구"))
    cmp = rc.compare(its)
    kept, problems, _ = w.check(
        {"summary": [s("제주특별자치도 총인구는 {r1.value}입니다.", ["r1"])]}, its, cmp, set()
    )
    assert not kept["summary"]
    assert any("근거 결과" in problem and "제주" in problem for problem in problems)


@pytest.mark.parametrize(("name", "said"), [("서울특별시", "서울시"), ("경기도 하남시", "하남")])
def test_report_accepts_the_grounded_regional_alias(monkeypatch, name, said) -> None:
    monkeypatch.setattr(w.indicators, "find_regions", lambda text: [said] if said in text else [])
    its = items(fig(f"2020년 {name} 총인구", 100, region=name, unit="명", ind="총인구"))
    cmp = rc.compare(its)
    kept, problems, _ = w.check(
        {"summary": [s(f"{said} 총인구는 {{r1.value}}입니다.", ["r1"])]}, its, cmp, set()
    )
    assert kept["summary"] and not problems


@pytest.mark.parametrize(
    ("text", "why"),
    [
        ("{r1.subject}는 {r1.value}, {r2.subject}는 {r2.value}입니다.", None),
        ("{r1.subject}는 {r2.value}, {r2.subject}는 {r1.value}입니다.", "{r2.subject}"),
        ("{r1.value}로 {r1.subject}가 많고 {r2.subject}는 {r2.value}입니다.", "{r1.subject}"),
        # 결과가 둘인 문장에 글로 쓴 지역 · 연도는 어느 값의 것인지 코드가 알 수 없다
        ("2020년 서울특별시 1인가구는 {r1.value}, 부산광역시는 {r2.value}였습니다.", "글로"),
        ("2020년 1인가구는 {r1.value}(서울특별시), {r2.value}(부산광역시)였습니다.", "글로"),
        ("{r1.value}로 서울특별시였고 {r2.value}로 부산광역시였습니다.", "글로"),
    ],
)
def test_values_of_two_results_are_bound_by_subject_placeholders(text, why) -> None:
    """결과가 둘 이상 걸린 문장은 값마다 같은 번호의 주어 자리표시자 뒤에 쓴다:
    지역 · 연도와 값을 코드가 묶는다 ('{r1.value}(부산), {r2.value}(서울)'처럼 바꿔 붙일 수 없다)"""
    its, cmp = two_regions()
    allowed = w._allowed_numbers("t", None, its, cmp)
    kept, problems, _ = w.check({"summary": [s(text, ["r1", "r2"])]}, its, cmp, allowed)
    assert bool(kept["summary"]) is (why is None), problems
    if why:
        assert any(why in p for p in problems), problems


def test_subject_placeholder_is_filled_with_its_result_and_josa() -> None:
    its, cmp = two_regions()
    subjects = {it["id"]: w.subject_of(it) for it in its}
    assert subjects == {"r1": "2020년 서울특별시 1인가구", "r2": "2020년 부산광역시 1인가구"}
    text = "{r1.subject}는 {r1.value}, {r2.subject}가 {r2.value}입니다."
    assert w.fill(text, {"r1": "100가구", "r2": "80가구"}, None, subjects) == (
        "2020년 서울특별시 1인가구는 100가구, 2020년 부산광역시 1인가구가 80가구입니다."
    )
    ratio = {"r1": "2024년 서울특별시 고령인구 비율"}
    assert w.fill("{r1.subject}는", {}, None, ratio) == "2024년 서울특별시 고령인구 비율은"


def test_gap_sentence_is_written_by_code() -> None:
    """지역 차이는 어느 쪽이 큰지를 LLM이 글로 쓰면 바꿔 쓸 수 있다: 코드가 쓴 문장으로 바꾼다"""
    its, cmp = two_regions()
    allowed = w._allowed_numbers("t", None, its, cmp)
    wrong = s("{r2.subject}가 {r1.subject}보다 {c1.value} 많습니다.", ["c1"])
    kept, problems, _ = w.check({"summary": [wrong]}, its, cmp, allowed)
    assert kept["summary"][0]["text"] == (
        "2020년 1인가구는 서울특별시가 부산광역시보다 {c1.value} 많습니다 "
        "(서울특별시 {r1.value}, 부산광역시 {r2.value})."
    )


def test_gap_between_total_and_one_sex_is_written_with_named_sides() -> None:
    its = items(fig("전체 인구", 100, ind="총인구"), fig("여성 인구", 50, ind="총인구", sex="여"))
    cmp = rc.compare(its)
    kept, problems, _ = w.check({"summary": [{"text": "{c1.statement}"}]}, its, cmp, set())
    assert not problems
    assert "전체가 여성보다" in kept["summary"][0]["text"]


def test_two_years_in_words_are_not_bound_to_values() -> None:
    its = items(
        fig("2020년 서울특별시 1인가구", 100, period="2020년"),
        fig("2025년 부산광역시 1인가구", 80, region="부산광역시", period="2025년"),
    )
    cmp = rc.compare(its)
    allowed = w._allowed_numbers("t", None, its, cmp)
    text = "1인가구는 2025년 {r1.value}, 2020년 {r2.value}였습니다."
    _, problems, _ = w.check({"summary": [s(text, ["r1", "r2"])]}, its, cmp, allowed)
    assert any("글로 썼습니다" in p for p in problems), problems


def test_a_base_year_sentence_is_the_code_change_statement() -> None:
    """'2025년 서울특별시 인구는 2020년보다 줄어든 {r2.value}': 두 결과를 근거로 달면 코드가 쓴
    변화 문장이 되고, 한 결과만 달면 근거에 없는 연도로 걸린다 (값을 다른 해에 붙일 수 없다)"""
    its = items(
        fig("2020년 서울특별시 인구", 120, "명", ind="인구", period="2020년"),
        fig("2025년 서울특별시 인구", 100, "명", ind="인구", period="2025년"),
    )
    cmp = rc.compare(its)
    allowed = w._allowed_numbers("t", None, its, cmp)
    text = "2025년 서울특별시 인구는 2020년보다 줄어든 {r2.value}입니다."
    kept, _, _ = w.check({"summary": [s(text, ["r1", "r2"])]}, its, cmp, allowed)
    assert kept["summary"][0]["text"].startswith("서울특별시 인구는 2020년({r1.value})에서")
    _, problems, _ = w.check({"summary": [s(text, ["r2"])]}, its, cmp, allowed)
    assert any("근거 결과에 없는 연도(2020)" in p for p in problems), problems


def test_a_series_and_a_single_year_are_not_a_change_between_two_points() -> None:
    """같은 지표 · 지역의 한 해 값과 추이(2021~2025년)는 두 시점의 변화가 아니다
    (추이의 마지막 값과 한 해 값을 견주면 '2024년에서 2021~2025년으로 증가'가 된다)"""
    rows = [
        {"label": f"{y}년", "value": v} for y, v in ((2021, 14446), (2024, 13063), (2025, 14010))
    ]
    its = items(
        fig("2024년 부산 출생아 수", 13063, "명", ind="출생아 수", region="부산", period="2024년"),
        fig("부산 출생아 수 추이", 14010, "명", ind="출생아 수", region="부산",
            period="2021~2025년", kind="series", rows=rows),
    )  # fmt: skip
    cmp = rc.compare(its)
    assert not [d for d in cmp["derived"] if d["kind"] == "change" and set(d["of"]) == {"r1", "r2"}]


def test_same_month_spans_of_two_years_are_a_change() -> None:
    """'2024년 1~3월'과 '2025년 1~3월'은 같은 모양의 두 시점이다: 변화를 계산한다.
    달 범위가 다르면('1~3월' · '1~6월') 견주지 않는다"""

    def two(second: str) -> list:
        return items(
            fig("2024년 1~3월 서울 출생아 수", 100, "명", ind="출생아 수", period="2024년 1~3월"),
            fig("서울 출생아 수", 120, "명", ind="출생아 수", period=second),
        )

    changes = [d for d in rc.compare(two("2025년 1~3월"))["derived"] if d["kind"] == "change"]
    assert changes and changes[0]["value"] == 20 and changes[0]["direction"] == "증가"
    other = rc.compare(two("2025년 1~6월"))["derived"]
    assert not [d for d in other if d["kind"] == "change"]


def test_answer_with_two_indicators_is_two_results_without_repeating_its_headline():
    """지표 여럿을 함께 물은 답 하나 → 결과 r1 · r2. LLM 없이 쓸 때 답의 요약 첫 문장(두 지표를
    다 말함)을 결과마다 되풀이하지 않는다"""
    a, b = fig("2020년 서울 출생아 수", 47445, "명"), fig("2020년 서울 1인가구", 1390701)
    body = {"figures": [a, b], "summary": {"headline": "출생아 수는 47,445명, 1인 가구는 …"}}
    its = rc.items_of([{"turn_id": 7, "snapshot": body}])
    assert [(i["id"], i["turn_id"], i["shared"]) for i in its] == [("r1", 7, True), ("r2", 7, True)]
    lines = [x["text"] for x in w._fallback(its)["summary"]]
    assert lines == ["2020년 서울 출생아 수: 47,445명", "2020년 서울 1인가구: 1,390,701가구"]


@pytest.mark.parametrize(
    ("error", "skips_gemma"),
    [
        (("gemma_400", "bad request", 400), False),
        (("gemma_bad_response", "not json", 200), False),
        (("gemma_unreachable", "ReadTimeout", None), True),
        (("gemma_503", "busy", 503), True),
        (("gemma_429", "rate", 429), True),
    ],
)
def test_auto_marks_gemma_down_only_when_gemma_itself_fails(monkeypatch, error, skips_gemma):
    """이 요청만의 오류(400 · 이상한 응답)는 HCX 로 넘기되, 다른 질문의 Gemma 사용은 막지 않는다"""
    from types import SimpleNamespace

    from app.services.llm.hcx_client import HcxError

    timeouts = []

    class Gemma:
        def __init__(self, *a, timeout=None, **k):
            timeouts.append(timeout)

        async def chat(self, *a, **k):
            raise HcxError(*error)

    class Hcx:
        async def chat(self, *a, **k):
            return SimpleNamespace(content='{"summary": [], "analysis": []}', usage={})

    monkeypatch.setattr(w.search_llm, "GemmaClient", Gemma)
    monkeypatch.setattr(w.search_llm, "HcxClient", Hcx)
    monkeypatch.setattr(w.search_llm, "_down_until", 0.0)
    monkeypatch.delenv("REPORT_LLM", raising=False)
    monkeypatch.setenv("GEMMA_BASE_URL", "http://gemma")
    monkeypatch.setenv("GEMMA_TIMEOUT", "30")
    monkeypatch.setenv("REPORT_TIMEOUT", "30")
    get_settings.cache_clear()
    try:
        _, how = asyncio.run(w._ask([{"role": "user", "content": "x"}]))
    finally:
        get_settings.cache_clear()
    assert how == "hcx"
    # 보고서 생성 제한 30초 안에 HCX 로 넘어갈 시간을 남긴다
    assert timeouts == [10.0]
    assert (w.search_llm._down_until > 0) is skips_gemma
