"""답 판정 (ANSWER_JUDGE=true): 판정에 보여 줄 요약, 다시 계산할 후보, 검토 건너뛰기"""

import asyncio
from datetime import date

import pytest

from app.core.config import get_settings
from app.services.ask import ask_session
from app.services.retrieval import llm_pick
from app.services.review import answer_judge


def trend(first: int, last: int) -> dict:
    return {
        "status": "ok",
        "indicator": "총인구",
        "source": "주민등록인구 (DT_X)",
        "region": "부산광역시",
        "series": [{"year": y, "value": 1} for y in range(first, last + 1)],
        "change": {"diff": 1, "rate": 0.1},
        "unit": "명",
    }


def test_describe_tells_the_shape_of_a_trend() -> None:
    text = answer_judge.describe(trend(2019, 2023))
    # 처음 · 끝 해의 값과 변화량이 답에 있다는 것: '두 해 비교'를 추이로 답해도 막지 않게
    assert (
        "형태: 2019년 값과 2023년 값, 그 사이 변화량 · 증감률 (사이 연도의 값도 함께 보임)" in text
    )
    assert "기간: 2019~2023년 (5개 연도)" in text
    assert "연도:" not in text


def test_describe_ranking_says_how_many_are_shown() -> None:
    result = {
        "status": "ok",
        "indicator": "혼인 건수",
        "level": "시도",
        "order": "낮은 순",
        "total_regions": 17,
        "ranking": [{"region": n} for n in ("세종", "제주", "울산", "광주")],
        "year": 2024,
    }
    text = answer_judge.describe(result, {"top": 3})
    # 낮은 순의 앞 세 곳은 하위 3곳이다 ('상위'로 적으면 판정이 하위를 물은 답을 막는다)
    assert "시도 순위 (낮은 순), 전체 17곳 중 하위 3곳을 답함 (위에서부터 세종, 제주, 울산)" in text
    assert "연도: 2024년" in text
    high = answer_judge.describe({**result, "order": "높은 순"}, {"top": 3})
    assert "전체 17곳 중 상위 3곳을 답함" in high


def test_describe_ranking_of_every_region_is_a_list_of_values() -> None:
    # '시도별 고령인구 비율': 모든 시도 값을 정렬해 보인 답을 '순위'로만 적으면 판정이 막는다
    ranking = [{"region": f"시도{i}"} for i in range(17)]
    result = {
        "status": "ok",
        "indicator": "고령인구 비율",
        "level": "시도",
        "order": "높은 순",
        "total_regions": 17,
        "ranking": ranking,
        "year": 2025,
    }
    text = answer_judge.describe(result)
    assert "형태: 시도별 값 전부 — 17곳 모두의 값을 높은 순으로 정렬해 보임" in text


def test_describe_split_answer_and_single_value() -> None:
    one = {"status": "ok", "indicator": "사망자 수", "year": 2024, "sex": "남", "unit": "명"}
    other = {**one, "sex": "여"}
    text = answer_judge.describe({"status": "ok", "split": [one, other]})
    assert text.startswith("(답을 남 · 여 따로 계산해 함께 보여 줌: 2개)")
    assert text.count("형태: 값 하나") == 2
    assert "성별: 남" in text


def test_split_header_names_the_axis_the_values_differ_on() -> None:
    """지표가 다른 두 값은 성별 칸이 '계'와 빈 값으로 달라도 남녀로 나눈 답이 아니다"""
    birth = {"status": "ok", "indicator": "출생아 수", "sex": "계", "value": 47445, "unit": "명"}
    dogs = {"status": "ok", "indicator": "개 보유 가구", "value": 362646, "unit": "가구"}
    text = answer_judge.describe({"status": "ok", "split": [birth, dogs]})
    assert text.startswith("(답을 지표마다 계산해 함께 보여 줌: 2개)")
    seoul = {**birth, "region": "서울특별시"}
    busan = {**birth, "region": "부산광역시"}
    assert answer_judge.describe({"status": "ok", "split": [seoul, busan]}).startswith(
        "(답을 지역마다 계산해"
    )
    both = [{**seoul, "sex": "남"}, {**seoul, "sex": "여"}, {**busan, "sex": "남"}]
    assert answer_judge.describe({"status": "ok", "split": both}).startswith(
        "(답을 지역 · 남 · 여마다 계산해"
    )


def test_describe_is_none_without_a_value_answer() -> None:
    assert answer_judge.describe(None) is None
    assert answer_judge.describe({"status": "out_of_range"}) is None
    assert answer_judge.user_text("질문", {}, {"status": "missing_data"}) is None


def test_time_read_uses_the_last_year_actually_used() -> None:
    parsed = {"time_refs": [{"expr": "최근 5년", "kind": "recent", "start": 2021, "end": None}]}
    assert answer_judge.time_read(parsed, trend(2022, 2026)) == (
        "'최근 5년' → 가장 최근 자료(2026년)까지"
    )
    assert answer_judge.time_read(parsed, {"status": "ok"}) == (
        "'최근 5년' → 2021년부터 가장 최근 자료까지"
    )
    said = {
        "time_refs": [{"expr": "작년", "year": 2025}, {"expr": "x", "start": 2001, "end": 2005}]
    }
    assert answer_judge.time_read(said, None) == "'작년' → 2025년, 'x' → 2001~2005년"
    assert answer_judge.time_read({}, None) == ""


def test_user_text_has_today_question_and_summary() -> None:
    parsed = {"time_refs": [{"expr": "작년", "year": 2025}]}
    result = {"status": "ok", "indicator": "출생아 수", "year": 2025}
    text = answer_judge.user_text("작년 출생아 수", parsed, result, date(2026, 3, 2))
    lines = text.split("\n")
    assert lines[0] == "오늘: 2026-03-02 (올해 2026년)"
    assert lines[1:4] == [
        "질문: 작년 출생아 수",
        "질문에서 읽은 시점: '작년' → 2025년",
        "결과: 답함",
    ]


def test_user_text_tells_the_data_time_the_answer_used() -> None:
    """연도를 말하지 않아 올해 월별 값으로 답한 경우: 답의 안내 문장을 그대로 넘겨
    판정이 '2025년까지인데 2026년을 썼다'고 막지 않게 한다"""
    result = {
        "status": "ok",
        "indicator": "총인구",
        "year": 2026,
        "as_of": "2026년 10월",
        "notes": ["가장 최근 자료인 2026년 10월 기준으로 답했습니다", "주민등록인구 기준"],
    }
    text = answer_judge.user_text("서울 인구", {}, result, date(2026, 11, 23))
    assert "실제로 쓴 자료 시점: 가장 최근 자료인 2026년 10월 기준으로 답했습니다" in text
    assert "주민등록인구 기준" not in text.split("결과: 답함")[0]  # 시점이 아닌 안내는 넣지 않는다
    assert answer_judge.data_used({"status": "ok", "notes": []}) == ""


def test_verdict_is_none_when_the_llm_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    async def boom(text: str):
        raise RuntimeError("down")

    monkeypatch.setattr(answer_judge, "_ask", boom)
    result = {"status": "ok", "indicator": "출생아 수", "year": 2025}
    assert asyncio.run(answer_judge.verdict("q", {}, result)) is None


def test_verdict_reads_the_llm_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    async def said(text: str):
        return {"reason": "형태가 다름", "missing": "순위를 물었는데 값 하나", "verdict": "retry"}

    monkeypatch.setattr(answer_judge, "_ask", said)
    out = asyncio.run(answer_judge.verdict("q", {}, {"status": "ok", "indicator": "x"}))
    assert (out["verdict"], out["reason"]) == ("retry", "형태가 다름")


def test_enabled_needs_the_switch_and_a_gemma_address(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = get_settings()
    monkeypatch.setattr(settings, "answer_judge", True)
    monkeypatch.setattr(settings, "gemma_base_url", "")
    assert answer_judge.enabled() is False
    monkeypatch.setattr(settings, "gemma_base_url", "http://gemma/v1")
    assert answer_judge.enabled() is True
    monkeypatch.setattr(settings, "answer_judge", False)
    assert answer_judge.enabled() is False


def found_with(*ids: str, targets: int = 1) -> dict:
    cands = [
        {"tbl_id": i, "picked": n == 0, "review": {"match": "exact"}} for n, i in enumerate(ids)
    ]
    return {"handoff": {"targets": [{"candidates": list(cands)} for _ in range(targets)]}}


def test_without_tables_drops_the_used_table_and_the_pick() -> None:
    found = found_with("A", "B", "C")
    out = ask_session.without_tables(found, {"A"})
    rest = out["handoff"]["targets"][0]["candidates"]
    assert [c["tbl_id"] for c in rest] == ["B", "C"]
    assert all(c["picked"] is False and c["review"] is None for c in rest)
    assert len(found["handoff"]["targets"][0]["candidates"]) == 3  # 원래 꾸러미는 그대로


def test_without_tables_gives_up_when_nothing_changes() -> None:
    assert ask_session.without_tables(found_with("A"), {"A"}) is None  # 남는 후보 없음
    assert ask_session.without_tables(found_with("A", "B"), {"Z"}) is None  # 쓴 표가 후보에 없음
    assert ask_session.without_tables(found_with("A", "B", targets=2), {"A"}) is None
    assert ask_session.without_tables({}, {"A"}) is None


def test_judgeable_only_value_answers_to_whole_questions() -> None:
    ok = {"status": "ok", "request_type": ask_session.NEW, "result": {"status": "ok"}}
    assert ask_session.judgeable(ok)
    assert ask_session.judgeable({**ok, "request_type": ask_session.REPLY})
    assert not ask_session.judgeable({**ok, "request_type": ask_session.CHANGE})
    assert not ask_session.judgeable({**ok, "status": "tables"})
    assert not ask_session.judgeable({**ok, "clarification": {"kind": "table_cell"}})


def searched(gap: float, checks: dict, status: str = "ok", family: str = "F1") -> tuple[dict, list]:
    cands = [{"tbl_id": "A", "family_id": "F1"}, {"tbl_id": "B", "family_id": "F2"}]
    result = {
        "status": status,
        "table": {"tbl_id": "A", "family_id": family},
        "candidates": [
            {"tbl_id": "A", "score": 1.0, "checks": checks},
            {"tbl_id": "B", "score": 1.0 - gap, "checks": {}},
        ],
    }
    return result, cands


def test_sure_first_needs_all_checks_and_a_clear_gap() -> None:
    yes = {"region_level": True, "year": True}
    assert llm_pick.sure_first(*searched(0.2, yes))
    assert not llm_pick.sure_first(*searched(0.1, yes))  # 점수 차가 작음
    assert not llm_pick.sure_first(*searched(0.2, {**yes, "sex": False}))  # 조건 ✘
    assert not llm_pick.sure_first(*searched(0.2, {}))  # 확인한 조건이 없음
    assert not llm_pick.sure_first(*searched(0.2, yes, status="partial_match"))
    assert not llm_pick.sure_first(*searched(0.2, yes, family="F9"))  # 정한 표가 1위가 아님
    result, cands = searched(0.2, yes)
    assert llm_pick.sure_first(result, cands[:1])  # 후보가 하나
    assert not llm_pick.sure_first(result, [])


def test_describe_says_summed_values_were_added() -> None:
    # 두 지역을 더한 답은 "지역: A + B"만이 아니라 더했다는 말이 있어야
    # 판정이 "더해야 함"으로 막지 않는다
    res = {
        "status": "ok",
        "indicator": "출생아 수",
        "region": "전라남도 + 전라북도",
        "value": 30,
        "members": [{"region": "전라남도", "value": 10}, {"region": "전라북도", "value": 20}],
        "year": 2024,
    }
    text = answer_judge.describe(res)
    assert "합계" in text and "전라남도, 전라북도를 더한 값 (2개)" in text


def test_describe_shows_compare_line_of_split_answer() -> None:
    # 두 지표를 나란히 비교한 답: 결과의 notes(비교 한 줄)가 요약에 들어가야
    # "비교해야 함"으로 막지 않는다
    a = {"status": "ok", "indicator": "혼인 건수", "year": 2024, "unit": "건"}
    b = {"status": "ok", "indicator": "이혼 건수", "year": 2024, "unit": "건"}
    res = {"status": "ok", "split": [a, b], "notes": ["혼인 건수가 이혼 건수보다 100건 많습니다"]}
    text = answer_judge.describe(res)
    assert "지표마다" in text and "함께 적은 것: 혼인 건수가 이혼 건수보다 100건 많습니다" in text


def test_describe_shows_which_larger_verdict() -> None:
    a = {"status": "ok", "indicator": "출생아 수", "year": 2024, "unit": "명"}
    b = {"status": "ok", "indicator": "사망자 수", "year": 2024, "unit": "명"}
    verdict = {"larger": "사망자 수", "line": "사망자 수가 많습니다"}
    res = {"status": "ok", "split": [a, b], "verdict": verdict}
    assert "형태: 두 값 비교 — 큰 쪽 판정 (사망자 수가 많습니다)" in answer_judge.describe(res)


def test_describe_orders_categories_by_value_and_says_top_n() -> None:
    # 분류 순위 답: 구분이 표 순서대로 들어 있어도 값이 큰 순으로, 상위 몇 개를 답했는지 적는다
    res = {
        "status": "ok",
        "indicator": "x",
        "categories": [
            {"label": "가", "value": 1},
            {"label": "나", "value": 30},
            {"label": "다", "value": 20},
        ],
    }
    text = answer_judge.describe(res, {"top": 2})
    assert "형태: 구분별 순위 (값이 큰 순), 3개 중 상위 2개를 답함 (나, 다)" in text
    assert "값이 큰 순으로 (나, 다, 가)" in answer_judge.describe(res)


def test_describe_says_cells_were_summed() -> None:
    # 11/30 S-16: 걸어서 + 자전거를 더한 답이 '구분별 값'으로 보여 판정이 "합산해야 함"으로 막았다
    res = {
        "status": "ok",
        "indicator": "통근 통학 인구",
        "value": 7525077,
        "parts_op": {"op": "sum", "labels": ["걸어서", "자전거"]},
        "categories": [
            {"label": "걸어서", "value": 7083654},
            {"label": "자전거", "value": 441423},
        ],
    }
    text = answer_judge.describe(res)
    assert "형태: 합계 — 걸어서, 자전거를 더한 값" in text
    assert "구분별 값" not in text


def test_describe_composition_lists_its_parts_not_one_value() -> None:
    # 11/29 점검: 구성비 답이 '형태: 값 하나'로 보여 판정이 "값 하나로 답함"으로 막았다
    res = {
        "status": "ok",
        "indicator": "인구 구성",
        "region": "서울특별시",
        "year": 2020,
        "by": "age",
        "parts": [
            {"label": "유소년인구(0~14세)", "share": 10.3},
            {"label": "생산연령인구(15~64세)", "share": 73.56},
            {"label": "고령인구(65세 이상)", "share": 16.15},
        ],
    }
    text = answer_judge.describe(res, {"type": "composition"})
    assert "형태: 값 하나" not in text
    assert (
        "형태: 구성비 — 전체를 3개 항목으로 나눈 비중 (유소년인구(0~14세) 10.3%,"
        " 생산연령인구(15~64세) 73.56%, 고령인구(65세 이상) 16.15%)"
    ) in text


def test_describe_composition_shows_the_counts_the_answer_shows() -> None:
    """답은 '807,478명 (8.68%)'인데 비중만 보이면 '연령별 인구'를 물은 답이 막힌다"""
    res = {
        "status": "ok",
        "indicator": "인구 구성",
        "unit": "%",
        "by": "age",
        "parts": [
            {"label": "유소년인구(0~14세)", "count": 807478, "share": 8.68},
            {"label": "고령인구(65세 이상)", "count": 1900102, "share": 20.43},
        ],
    }
    text = answer_judge.describe(res, {"type": "composition"})
    assert "항목마다 수(명)와 비중(%)을 함께 답함 (유소년인구(0~14세) 807,478명 · 8.68%" in text
    assert "단위: 명, %" in text


def test_describe_age_bands_by_sex_as_people_not_shares() -> None:
    """비중으로 적으면 판정이 "인구 수를 물었는데 구성비로 답함"으로 막는다"""
    part = {
        "indicator": "연령대별 인구",
        "unit": "명",
        "region": "전국",
        "year": 2025,
        "by": "age",
        "parts": [
            {"label": "0~4세", "count": 642614, "share": 2.53},
            {"label": "5~9세", "count": 874056, "share": 3.44},
        ],
    }
    res = {"status": "ok", "split": [{**part, "sex": sex} for sex in ("남", "여")]}
    text = answer_judge.describe(res, {"type": "composition", "by": "age_sex"})
    assert "2개 구분마다의 사람 수 (0~4세 642,614명, 5~9세 874,056명)" in text
    assert "구성비" not in text and "%" not in text


def test_describe_month_sum_says_all_months_were_added() -> None:
    # 달 묶음 합: 달 이름을 넷만 적으면 판정이 "1~4월만 더함"으로 봤다 → 범위와 달 수를 적는다
    res = {
        "status": "ok",
        "indicator": "혼인 건수",
        "year": 2025,
        "months": [1, 6],
        "members": [{"region": f"{m}월", "value": 1} for m in range(1, 7)],
    }
    assert "형태: 합계 — 1~6월 6개 달의 값을 모두 더한 값" in answer_judge.describe(res)


def test_describe_says_which_of_two_split_values_is_larger() -> None:
    # 남 · 여를 따로 계산한 답: 결과에 비교 줄이 없어도 요약이 큰 쪽과 차이를 적는다
    part = {"status": "ok", "indicator": "이혼 건수", "unit": "건", "year": 2025}
    split = [{**part, "sex": "남", "value": 120}, {**part, "sex": "여", "value": 300}]
    assert (
        "형태: 두 값을 각각 답하고 비교도 덧붙임 — 큰 쪽 여성 (차이 180건)"
        in answer_judge.describe({"status": "ok", "split": split})
    )
    split = [{**part, "region": "가", "value": 5}, {**part, "region": "나", "value": 5}]
    assert "가와 나가 같음" in answer_judge.describe({"status": "ok", "split": split})


def test_two_different_indicators_are_not_described_as_a_comparison():
    """'2020년 서울 출생아 수랑 외국인주민 수': 둘 다 '명'이라 '큰 쪽 서울특별시 (차이 396,998명)'이
    붙어 판정이 '형태가 다름'으로 걸었다 (11/29). 대상이 같을 때(남 · 여, 지역 둘)만 비교한다"""
    from app.services.review import answer_judge

    base = {"status": "ok", "region": "서울특별시", "year": 2020, "unit": "명", "kind": "count"}
    two = {
        "status": "ok",
        "split_by": "indicator",
        "split": [
            {**base, "indicator": "출생아 수", "value": 47445},
            {**base, "indicator": "외국인주민 수", "value": 444443},
        ],
    }
    assert answer_judge.BOTH_AND_COMPARE not in answer_judge.describe(two)
    sexes = {
        "status": "ok",
        "split": [
            {**base, "indicator": "출생아 수", "sex": "남", "value": 2},
            {**base, "indicator": "출생아 수", "sex": "여", "value": 1},
        ],
    }
    assert (
        "형태: 두 값을 각각 답하고 비교도 덧붙임 — 큰 쪽 남성 (차이 1명)"
        in answer_judge.describe(sexes)
    )


def test_describe_explains_couple_table_totals() -> None:
    # 부부 혼인 표에서 남편 · 아내 총계 두 칸을 고른 답: 둘이 같은 전체 건수라는 것을 요약에 적는다
    res = {
        "status": "ok",
        "indicator": "혼인",
        "formula": "KOSIS 공표 값 (남편의 혼인종류별 총계, 아내의 혼인종류별 총계)",
        "value": 100,
        "unit": "건",
        "year": 2025,
    }
    assert "참고: 부부 단위 표라 남편 쪽과 아내 쪽 총계는 같은 전체 건수" in answer_judge.describe(
        res
    )


def test_describe_does_not_call_a_measured_value_a_projection() -> None:
    """총인구 기준 안내('…장래추계인구(7월 1일 기준)와는 값이 다릅니다')가 붙은 실측값 (11/29)"""
    note = (
        "인구는 기준이 여럿입니다. 주민등록인구(내국인)로 답했습니다. 외국인을 포함하는 "
        "인구총조사 인구(11월 1일 기준)나 장래추계인구(7월 1일 기준)와는 값이 다릅니다"
    )
    base = {"status": "ok", "indicator": "총인구", "region": "서울특별시", "unit": "명"}
    measured = answer_judge.describe({**base, "year": 2023, "value": 9386034, "notes": [note]})
    assert measured and "추계값" not in measured
    projected = answer_judge.describe(
        {**base, "year": 2040, "value": 8000000, "scenario": "중위", "notes": []}
    )
    assert projected and "장래추계 통계표의 추계값" in projected


def test_describe_couple_count_rewrites_the_sex_formula() -> None:
    """성별 '계'가 없는 부부 단위 표의 남자 칸: 계산 줄 자체가 전체 건수라고 말한다 (11/29)"""
    note = "말하지 않은 구분은 합계·기본값으로 계산했습니다 (성별: 남자 기준 (부부 단위 건수))"
    res = {
        "status": "ok",
        "indicator": "이혼 건수",
        "formula": "KOSIS 공표 값 (성별 남자)",
        "notes": [note],
        "value": 10,
        "unit": "건",
        "year": 2021,
    }
    text = answer_judge.describe(res)
    assert "계산: 전체 이혼 건수 (부부 단위 표라 남자 칸이 곧 전체 건수, 성별 구분 아님)" in text
    assert "(성별 남자)" not in text and "참고: 부부" not in text


def test_describe_change_ranking_names_its_two_years() -> None:
    """변화량 순위: '연도: 끝 해' 대신 두 해의 차이로 매긴 순위라는 것"""
    res = {
        "status": "ok",
        "indicator": "총인구 변화량",
        "level": "시도",
        "order": "증가 폭이 큰 순",
        "total_regions": 17,
        "year": 2024,
        "change_from": 2019,
        "unit": "명",
        "ranking": [
            {"region": "가", "rank": 1, "value": 5},
            {"region": "나", "rank": 2, "value": 3},
        ],
    }
    text = answer_judge.describe(res)
    assert "기간: 2019년 → 2024년 변화량(두 해 값의 차이)으로 매긴 순위" in text
    assert "연도: 2024년" not in text
    plain = {k: v for k, v in res.items() if k != "change_from"}
    assert "연도: 2024년" in answer_judge.describe(plain)


def test_describe_says_the_region_that_did_not_exist_that_year() -> None:
    """그 해에 없던 지역을 빼고 답한 것: 판정이 조건 누락으로 보지 않게 요약에 밝힌다"""
    result = {
        "status": "ok", "indicator": "총인구", "region": "대전광역시", "value": 1503664,
        "year": 2010, "unit": "명", "absent_regions": [{"region": "세종특별자치시", "born": 2012}],
    }  # fmt: skip
    text = answer_judge.describe(result, {"type": "compare"})
    assert "자료 없는 지역: 세종특별자치시 — 2012년에 생겨 2010년 값이 없어" in text


def test_describe_shows_the_age_band_the_table_path_summed() -> None:
    """표 경로가 연령 칸을 묶어 더한 답: 계산 줄에 연령이 없어도 요약에 연령 줄을 적는다"""
    result = {
        "status": "ok", "indicator": "30대 혼인한 남자 수", "region": "전국", "value": 65458,
        "year": 1978, "sex": "남", "unit": "건", "formula": "KOSIS 공표 값 (성별 남자)",
        "age_cells": {"band": [30, 39], "count": 10},
    }  # fmt: skip
    text = answer_judge.describe(result, {"type": "value"})
    assert "연령: 30~39세 (연령 칸 10개를 더함)" in text
    older = {**result, "age_cells": {"band": [65, None], "count": 4}}
    assert "연령: 65세 이상 (연령 칸 4개를 더함)" in answer_judge.describe(older, {})


def test_describe_shows_the_threshold_the_plan_chose() -> None:
    """'많은 편': 기준이 없어 3곳으로 정한 답은 판정이 조건 누락 · 임의 해석으로 걸지 않게"""
    result = {
        "status": "ok", "indicator": "출생아 수", "region": "경기도", "value": 76309,
        "year": 2025, "unit": "명",
        "assumed": ["질문에 정해진 기준이 없어 17곳 중 값이 많은 3곳으로 보았습니다"],
    }  # fmt: skip
    text = answer_judge.describe(result, {"type": "rank"})
    assert "정한 기준: 질문에 정해진 기준이 없어 17곳 중 값이 많은 3곳" in text


def test_describe_says_the_years_were_aligned() -> None:
    note = "두 자료가 함께 있는 가장 최근 해인 2020년 값으로 맞춰 계산했습니다"
    result = {
        "status": "ok", "indicator": "x", "region": "서울", "value": 9.0, "year": 2020,
        "unit": "%", "times": [note],
    }  # fmt: skip
    assert f"시점: {note}" in answer_judge.describe(result, {"type": "rank"})


def test_describe_says_two_year_compare_is_answered_as_trend() -> None:
    # 11/30 S-50: "2010년과 2025년 비교"를 추이로 답했는데 판정이 "기간이 다름"으로 막았다
    series = [{"year": y, "value": 10 - (y - 2010)} for y in range(2010, 2026)]
    res = {"status": "ok", "indicator": "총인구", "region": "서울특별시", "series": series}
    text = answer_judge.describe(res, {"two_points": [2010, 2025]})
    assert "2010년과 2025년 두 시점을 견준 질문은 그 사이 연도를 함께 보여 주는 추이로" in text
    assert "형태 설명" not in answer_judge.describe(res, {})
    assert "형태 설명" not in answer_judge.describe(res, {"two_points": [2015, 2025]})


def test_describe_sum_names_only_the_cells_it_added() -> None:
    # #291 리뷰: 한 칸이 비어도 '걸어서, 자전거를 더한 값'으로 적었다
    res = {
        "status": "ok",
        "indicator": "통근 통학 인구",
        "value": 7083654,
        "parts_op": {"op": "sum", "labels": ["걸어서"], "missing": ["자전거"]},
        "categories": [
            {"label": "걸어서", "value": 7083654},
            {"label": "자전거", "value": None},
        ],
    }
    text = answer_judge.describe(res)
    assert "형태: 합계 — 걸어서를 더한 값. 자전거은(는) 자료가 없어 더하지 않음" in text


def test_two_points_line_needs_both_years_in_the_series() -> None:
    # #291 리뷰: 첫해(2010)가 비어 실제로는 2011 → 2012 를 계산했는데 2010 → 2012 로 전하면 안 된다.
    # 추이는 빈 해를 series 에 넣지 않으므로 처음 해가 달라 설명 줄을 붙이지 않는다
    series = [{"year": 2011, "value": 10}, {"year": 2012, "value": 9}]
    res = {"status": "ok", "indicator": "총인구", "region": "서울특별시", "series": series}
    assert "형태 설명" not in answer_judge.describe(res, {"two_points": [2010, 2012]})


def test_total_item_cell_shows_its_sibling_cells(monkeypatch) -> None:
    """(12/01) 표에서 바로 계산한 답이 항목 축의 합계 칸을 골랐으면 판정 입력에 같은 축의 다른 칸
    이름을 더한다 (조건을 버린 전체 값인지 판정이 알 수 있게). 합계 칸이 아니면 더하지 않는다"""
    from app.services.table_binding import dynamic_indicator as di

    items = di.Dim(0, "항목", {"T0": "가구-계", "T1": "갑 보유가구-계", "T2": "갑 미보유가구-계"})
    monkeypatch.setattr(di, "schema", lambda tbl_id: ([items], 1, "시도"))

    def result(code: str) -> dict:
        cell = {"table": "T", "filters": {"item_key": [code]}}
        return {"status": "ok", "method": "dynamic", "value": 1, "source_cell": cell}

    line = answer_judge.total_cell_siblings(result("T0"))
    assert "'가구-계'" in line and "갑 보유가구-계, 갑 미보유가구-계" in line
    plain = di.Dim(0, "항목", {"A": "총인구", "B": "남자", "C": "여자"})
    monkeypatch.setattr(di, "schema", lambda tbl_id: ([plain], 1, "시도"))
    assert answer_judge.total_cell_siblings(result("B")) == ""
    assert (
        answer_judge.total_cell_siblings({"status": "ok", "value": 1}) == ""
    )  # 사전 답은 해당 없음


def test_describe_ranking_shows_values_of_each_category() -> None:
    # 지표 이름이 '인구'뿐이라 판정이 "신자 수를 물었으나 전체 인구수로 답함"으로 막았다:
    # 순위 값이 구분마다의 수라는 것과 그 값을 보인다
    res = {
        "status": "ok",
        "indicator": "인구",
        "value": 10726463,
        "parts_op": {
            "op": "rank",
            "dim": "종교",
            "top": 2,
            "of": 9,
            "labels": ["불교", "기독교(개신교)"],
            "values": ["10,726,463명", "8,616,438명"],
        },  # fmt: skip
        "categories": [
            {"label": "불교", "value": 10726463},
            {"label": "기독교(개신교)", "value": 8616438},
        ],
    }
    text = answer_judge.describe(res)
    assert "값은 종교 칸마다의 수 (전체 합계 아님)" in text
    assert "(불교 10,726,463명, 기독교(개신교) 8,616,438명)" in text


def test_describe_aging_index_shows_times() -> None:
    res = {"status": "ok", "indicator": "노령화지수", "value": 1157.87, "year": 2025,
           "unit": "유소년인구 100명당 명"}  # fmt: skip
    text = answer_judge.describe(res)
    assert "배수: 65세 이상 인구가 0~14세 인구의 약 11.6배입니다." in text


def test_table_scope_line_for_an_answer_computed_from_a_table(monkeypatch) -> None:
    """(12/01) 표에서 바로 계산한 답은 그 통계표의 집계 대상(통계표 주석)을 판정 입력에 더한다:
    판정이 표 이름만 보고 기준이 다른 표의 값을 통과시키지 않게. 사전 답 · 주석에 집계 대상이
    없는 표 · 설정을 끈 경우는 더하지 않는다"""
    import asyncio

    from app.services.retrieval import search

    note = (
        "장기국제인구이동은 체류기간 1년을 초과하여 상주지를 옮긴 내·외국인 입국자와 출국자를 "
        "대상으로 집계합니다."
    )
    tables = [
        {"tbl_id": "T_SCOPE", "comments": [{"lines": [note]}]},
        {"tbl_id": "T_PLAIN", "comments": [{"lines": ["단위: 명"]}]},
    ]

    async def load_tables():
        return tables

    monkeypatch.setattr(search, "load_tables", load_tables)

    def scope(result: dict) -> str:
        return asyncio.run(answer_judge.table_scope(result))

    dynamic = {"status": "ok", "method": "dynamic", "tbl_id": "T_SCOPE", "value": 1, "unit": "명"}
    line = scope(dynamic)
    assert line == f"이 통계표가 세는 대상 (통계표 주석): {note}"
    assert scope({**dynamic, "tbl_id": "T_PLAIN"}) == ""
    assert scope({**dynamic, "tbl_id": "T_NONE"}) == ""
    assert scope({**dynamic, "method": None}) == ""  # 사전 답
    text = answer_judge.user_text(
        "질문", {"type": "value"}, {**dynamic, "indicator": "입국자 수"}, scope=line
    )
    assert text.splitlines()[-1] == line
    monkeypatch.setattr(get_settings(), "judge_table_scope", False)
    assert scope(dynamic) == ""


def test_table_scope_line_for_each_part_of_a_split_answer(monkeypatch) -> None:
    """지표마다 나눠 답한 결과는 표가 부분마다 있다: 표에서 계산한 부분의 집계 대상 줄을 어느
    지표의 표인지와 함께 더한다. 맨 위만 보면 다른 지표와 함께 물은 답에서 빠진다 (#302 리뷰)"""
    import asyncio

    from app.services.retrieval import search

    note = "체류기간 1년을 초과하여 상주지를 옮긴 내·외국인 입국자와 출국자를 대상으로 집계합니다."

    async def load_tables():
        return [{"tbl_id": "T_SCOPE", "comments": [{"lines": [note]}]}]

    monkeypatch.setattr(search, "load_tables", load_tables)
    dynamic = {"status": "ok", "method": "dynamic", "tbl_id": "T_SCOPE", "indicator": "입국자 수"}
    births = {"status": "ok", "tbl_id": "T_DICT", "indicator": "출생아 수"}
    split = {"status": "ok", "split_by": "indicator", "split": [births, dynamic, dict(dynamic)]}
    line = asyncio.run(answer_judge.table_scope(split))
    assert line == f"[입국자 수] 이 통계표가 세는 대상 (통계표 주석): {note}"
    # 사전 답만 나눈 결과에는 더하지 않는다
    assert asyncio.run(answer_judge.table_scope({"status": "ok", "split": [births]})) == ""


def test_describe_shows_both_values_and_tables_of_a_divided_answer() -> None:
    """두 통계표의 값을 나눈 답: 분모 쪽 값과 표도 적는다 (분자 표만 보이면 '분모를 가져와야 함')"""
    result = {
        "status": "ok", "indicator": "인구 중 등록외국인 수 비율", "unit": "%", "value": 1.11,
        "method": "cross", "formula": "등록외국인 수 ÷ 인구 × 100",
        "source": "법무부, 등록외국인 현황 (DT_A)", "tbl_id": "DT_A",
        "extra_sources": [{"source": "행정안전부, 인구수 (DT_B)", "tbl_id": "DT_B"}],
        "operands": [
            {"label": "등록외국인 수", "value": 6178, "unit": "명", "tbl_id": "DT_A"},
            {"label": "인구", "value": 556330, "unit": "명", "tbl_id": "DT_B"},
        ],
    }  # fmt: skip
    text = answer_judge.describe(result)
    assert "이미 가져와 나눈 두 값: 등록외국인 수 6,178명 (DT_A) ÷ 인구 556,330명 (DT_B)" in text
    assert "사용한 통계표: 법무부, 등록외국인 현황 (DT_A) / 행정안전부, 인구수 (DT_B)" in text
    assert "이미 가져와 나눈" not in answer_judge.describe({**result, "method": "lookup"})
    # 계산은 답이 한 그대로 적는다: 차이 · 합을 '÷'로 적지 않는다
    marriages = {"label": "혼인 건수", "value": 30, "unit": "건", "tbl_id": "DT_A"}
    divorces = {"label": "이혼 건수", "value": 12, "unit": "건", "tbl_id": "DT_B"}
    gap = {**result, "unit": "건", "value": 18, "operands": [marriages, divorces]}
    text = answer_judge.describe({**gap, "cross": {"form": "diff"}})
    assert "이미 가져와 뺀 두 값: 혼인 건수 30건 (DT_A) − 이혼 건수 12건 (DT_B)" in text
    text = answer_judge.describe({**gap, "value": 42, "cross": {"form": "sum"}})
    assert "이미 가져와 더한 두 값: 혼인 건수 30건 (DT_A) + 이혼 건수 12건 (DT_B)" in text


def test_describe_shows_the_stage_the_answer_states() -> None:
    """단계를 물은 말에 값이 든 단계를 답 문장에 적었으면 요약에도 적는다 (없으면 판정이 '단계로
    답해야 함'으로 건다)"""
    result = {
        "status": "ok", "indicator": "고령인구 비율", "value": 20.03, "unit": "%", "year": 2024,
        "region": "전국", "stage": "초고령 사회(20% 이상)에 해당합니다",
    }  # fmt: skip
    text = answer_judge.describe(result)
    assert "단계: 20.03%는 초고령 사회(20% 이상)에 해당합니다" in text
    assert "단계:" not in answer_judge.describe({**result, "stage": None})
