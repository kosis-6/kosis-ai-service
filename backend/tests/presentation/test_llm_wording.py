import asyncio

import pytest

from app.core.config import get_settings
from app.services.ask.turns.turn_responses import _reuse
from app.services.presentation import llm_wording, wording

TREND = {
    "status": "ok",
    "indicator": "출생아 수",
    "region": "부산광역시",
    "unit": "명",
    "sex": "계",
    "series": [
        {"year": 2022, "value": 14000},
        {"year": 2023, "value": 13000, "diff_from_prev": -1000},
    ],
    "change": {"diff": -1000, "diff_unit": "명", "from_year": 2022, "to_year": 2023},
}

COMPARE = {
    "status": "ok",
    "indicator": "합계출산율",
    "year": 2023,
    "unit": "명",
    "sex": "계",
    "values": [
        {"region": "세종특별자치시", "value": 0.97},
        {"region": "서울특별시", "value": 0.55},
    ],
    "gap": 0.42,
    "gap_unit": "명",
    "highest": "세종특별자치시",
    "lowest": "서울특별시",
}


def test_mask_replaces_numbers_with_units() -> None:
    masked, slots = llm_wording.mask("2023년 부산의 출생아 수는 13,000명, 증감률 -7.1%입니다.")
    assert masked == "{1} 부산의 출생아 수는 {2}, 증감률 {3}입니다."
    assert slots == {"1": "2023년", "2": "13,000명", "3": "-7.1%"}


def test_mask_reuses_slot_for_same_number() -> None:
    masked, slots = llm_wording.mask("2022년 10명, 2023년 10명")
    assert masked == "{1} {2}, {3} {2}"
    assert len(slots) == 3


@pytest.mark.parametrize(
    ("text", "slot"),
    [
        ("2026년 11월 말 인천광역시", "2026년 11월 말"),
        ("2025년 1~6월 대구광역시", "2025년 1~6월"),
        ("2015년→2025년", "2015년"),
    ],
)
def test_mask_keeps_year_and_month_together(text: str, slot: str) -> None:
    assert llm_wording.mask(text)[1]["1"] == slot


@pytest.mark.parametrize(
    ("draft", "want"),
    [
        ("{1}년 기준", "{1} 기준"),
        ("{2}명으로", "{2}으로"),
        ("{3}세", "{3}"),  # 값을 옮겨 적은 '8.1세세'가 remask 뒤 '{3}세'
        ("{1} 년", "{1} 년"),  # 띄어 쓴 것은 고치지 않고 check 가 막는다
        ("{1}{3}세", "{1}{3}"),  # 붙은 자리표시자도 하나씩
        ("{4}입니다", "{4}입니다"),
    ],
)
def test_dedupe_units(draft: str, want: str) -> None:
    slots = {"1": "2010년", "2": "13,000명", "3": "8.1세", "4": "5"}
    assert llm_wording.dedupe_units(draft, slots) == want


def test_rewrite_fixes_doubled_unit_and_past_josa(monkeypatch: pytest.MonkeyPatch) -> None:
    # Gemma 가 실제로 쓴 꼴: 값을 옮겨 적으며 '2022년년' · '14,000명였습니다'
    _enable(
        monkeypatch,
        "부산광역시의 출생아 수는 2023년 13,000명으로 2022년년 대비 1,000명 감소했습니다. "
        "2022년에는 14,000명였습니다.",
    )
    res = _res(TREND)
    asyncio.run(llm_wording.rewrite(res, "부산 출생아 수 얼마나 줄었어?"))
    assert res["trace"]["answer_wording"]["used"] is True
    assert "2022년 대비" in res["answer"]
    assert "14,000명이었습니다" in res["answer"]


def _template(result: dict) -> tuple[str, dict]:
    template = wording.summary(result)
    return template, llm_wording.mask(template)[1]


def test_check_accepts_faithful_rewrite() -> None:
    template, slots = _template(TREND)
    # 템플릿: 부산광역시의 출생아 수는 {1} {2}, {3} {4}입니다. {1} 대비 {5} 감소했습니다.
    draft = "{3} 부산광역시의 출생아 수는 {4}로, {1}({2}) 대비 {5} 감소했습니다."
    assert llm_wording.check(draft, template, slots, TREND) is None


@pytest.mark.parametrize(
    ("draft", "why"),
    [
        ("부산광역시 출생아 수는 {3} {4}입니다.", "빠진 자리표시자"),
        ("부산광역시 출생아 수는 {1}{2}{3}{4}{5}{9}", "없는 자리표시자"),
        ("부산광역시 출생아 수는 {1}{2}{3}{4}{5}, 1000명 줄었습니다.", "자리표시자 밖의 숫자"),
        ("부산광역시 출생아 수는 {1}{2}{3}{4} 명 {5} 감소했습니다.", "단위 겹침"),
        ("부산 출생아 수는 {1}{2}{3}{4}{5} 감소했습니다.", "빠진 이름"),
        ("부산광역시의 출생아 수는 {1}{2}{3}{4}{5} 증가했습니다.", "새 방향 말"),
        ("부산광역시의 출생아 수는 {1}{2}{3}{4}{5} 크게 감소했습니다.", "새 해석"),
        ("부산광역시의 출생아 수는 저출산 때문에 {1}{2}{3}{4}{5} 감소했습니다.", "새 해석"),
    ],
)
def test_check_rejects(draft: str, why: str) -> None:
    template, slots = _template(TREND)
    assert (llm_wording.check(draft, template, slots, TREND) or "").startswith(why)


@pytest.mark.parametrize(
    ("draft", "want"),
    [
        ("{1}로", "13,000명으로"),
        ("{1}가", "13,000명이"),
        ("{2}는", "7.1%는"),
        ("{2}으로", "7.1%로"),
        ("{1}과 {2}을", "13,000명과 7.1%를"),
        ("{1}이라는", "13,000명이라는"),
        ("{1}였습니다", "13,000명이었습니다"),
        ("{2}이었습니다", "7.1%였습니다"),
    ],
)
def test_fill_fixes_josa_after_slot(draft: str, want: str) -> None:
    assert llm_wording.fill(draft, {"1": "13,000명", "2": "7.1%"}) == want


def test_check_rejects_flipped_comparison() -> None:
    template, slots = _template(COMPARE)
    assert "서울특별시보다" in template
    draft = template.replace("세종특별자치시가 서울특별시보다", "서울특별시가 세종특별자치시보다")
    draft = llm_wording.mask(draft)[0]
    assert (llm_wording.check(draft, template, slots, COMPARE) or "").startswith("비교 대상")


def test_remask_turns_copied_values_back_into_slots() -> None:
    slots = {"1": "2022년", "2": "14,000명", "3": "4,000명"}
    # 값과 똑같이 옮긴 숫자만 되돌린다: 14,000명 안의 4,000명 · 단위 겹침 · 새 숫자는 남긴다
    out = llm_wording.remask("2022년년에 14,000명, 4,000명, 150 이상", slots)
    assert out == "{1}년에 {2}, {3}, 150 이상"


def test_mask_keeps_density_unit() -> None:
    # '/㎢'가 자리표시자 밖에 남으면 LLM 이 빼도 몰랐다 (P2-044: 인구밀도가 인구수처럼 읽힘)
    assert llm_wording.mask("16,202.2명/㎢")[1] == {"1": "16,202.2명/㎢"}


def test_remask_leaves_existing_slots_alone() -> None:
    # 값이 맨숫자 '1'(1자녀 · 1인 가구)이어도 이미 쓴 '{1}' 은 그대로 (변형셋 v2 P2-091)
    slots = {"1": "2025년", "2": "1", "3": "45.6%"}
    out = llm_wording.remask("{2}자녀 가구 비중은 {1} 기준 {3}입니다.", slots)
    assert out == "{2}자녀 가구 비중은 {1} 기준 {3}입니다."


def test_rewrite_accepts_values_copied_instead_of_slots(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(
        monkeypatch,
        "2023년 부산광역시의 출생아 수는 13,000명으로, 2022년(14,000명)보다 1,000명 감소했습니다.",
    )
    res = _res(TREND)
    asyncio.run(llm_wording.rewrite(res, "부산 출생아 수 얼마나 줄었어?"))
    assert res["trace"]["answer_wording"]["used"] is True


def _enable(monkeypatch: pytest.MonkeyPatch, reply: str | Exception) -> None:
    monkeypatch.setattr(get_settings(), "answer_llm", "gemma")
    monkeypatch.setattr(get_settings(), "gemma_base_url", "http://gemma.test")

    async def fake(text: str) -> str:
        if isinstance(reply, Exception):
            raise reply
        return reply

    monkeypatch.setattr(llm_wording, "_ask", fake)


def _res(result: dict) -> dict:
    answer = f"{wording.summary(result)}\n\n{wording.render(result)}".strip()
    return {"status": "ok", "result": result, "answer": answer, "trace": {}}


def test_rewrite_replaces_only_the_sentence(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch, "{3} 부산광역시의 출생아 수는 {4}로, {1}({2})보다 {5} 감소했습니다.")
    res = _res(TREND)
    body = wording.render(TREND)
    asyncio.run(llm_wording.rewrite(res, "부산 작년 출생아 수 얼마나 줄었어?"))
    assert res["trace"]["answer_wording"]["used"] is True
    # LLM 이 고른 조사(명로)는 값에 맞춰 고친다
    want = "2023년 부산광역시의 출생아 수는 13,000명으로, 2022년(14,000명)보다"
    assert res["answer"].startswith(want)
    assert res["answer"].endswith(body)


def test_rewrite_keeps_chart_response_from_existing_result(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch, AssertionError("기존 차트를 다시 보여줄 때는 모델을 호출하지 않는다"))
    chart = {"view": "bar", "rows": [{"label": "서울", "value": 39456}]}
    sources = [{"tbl_id": "DT_1B8000H"}]
    state = {"last": {"status": "ok", "sources": sources}, "conditions": {}}
    res = _reuse(state, "막대그래프로 바꿨습니다.", chart, "chart")

    asyncio.run(llm_wording.rewrite(res, "막대그래프로 보여줘."))

    assert res["answer"] == "막대그래프로 바꿨습니다."
    assert res["chart"] == chart
    assert res["sources"] == sources
    assert res["trace"] == {}


def test_rewrite_keeps_template_when_check_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch, "부산 출생아는 1만 3천 명입니다.")
    res = _res(TREND)
    before = res["answer"]
    asyncio.run(llm_wording.rewrite(res, "부산 출생아 수"))
    assert res["answer"] == before
    assert res["trace"]["answer_wording"]["used"] is False


def test_rewrite_keeps_template_when_llm_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    _enable(monkeypatch, TimeoutError())
    res = _res(TREND)
    before = res["answer"]
    asyncio.run(llm_wording.rewrite(res, "부산 출생아 수"))
    assert res["answer"] == before
    assert res["trace"]["answer_wording"]["why"] == "LLM 실패: TimeoutError"


def test_rewrite_off_does_nothing() -> None:
    """테스트는 conftest가 ANSWER_LLM=off로 둔다."""
    res = _res(TREND)
    before = res["answer"]
    asyncio.run(llm_wording.rewrite(res, "부산 출생아 수"))
    assert res["answer"] == before
    assert "answer_wording" not in res["trace"]


@pytest.mark.parametrize(
    ("backend", "url", "key", "on"),
    [
        ("gemma", "http://gemma.test", "", True),
        ("gemma", "", "k", False),
        ("claude", "", "k", True),
        ("claude", "http://gemma.test", "", False),
        ("off", "http://gemma.test", "k", False),
    ],
)
def test_enabled_needs_chosen_llm_address(
    monkeypatch: pytest.MonkeyPatch, backend: str, url: str, key: str, on: bool
) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "answer_llm", backend)
    monkeypatch.setattr(settings, "gemma_base_url", url)
    monkeypatch.setattr(settings, "anthropic_api_key", key)
    assert llm_wording.enabled() is on


def test_default_backend_is_gemma() -> None:
    from app.core.config import Settings

    assert Settings.model_fields["answer_llm"].default == "gemma"


@pytest.mark.parametrize(
    ("raw", "want"),
    [("true", "gemma"), ("false", "off"), ("GEMMA", "gemma"), ("claude", "claude"), ("off", "off")],
)
def test_answer_llm_accepts_old_true_false(
    monkeypatch: pytest.MonkeyPatch, raw: str, want: str
) -> None:
    from app.core.config import Settings

    monkeypatch.setenv("ANSWER_LLM", raw)
    assert Settings(_env_file=None).answer_llm == want
