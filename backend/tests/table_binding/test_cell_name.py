"""표 경로 지표 이름: 규칙(끝말 · 합계 칸)과 HCX-DASH-002 다시 짓기 (11/30 시험)"""

import asyncio

import pytest

from app.services.table_binding import cell_name
from app.services.table_binding import dynamic_indicator as d


def _named(labels: dict, dim_name: str, pick: str, unit: str, tbl_nm: str, other=None):
    dims = [d.Dim(0, "항목", labels), *(other or [])]
    plan = d.Plan(pick={0: pick}, matched={0: pick})
    for x in other or []:
        code = next(iter(x.codes))
        plan.pick[x.no] = plan.matched[x.no] = code
    return d._name_joined({}, dims, plan, True, unit=unit, tbl_nm=tbl_nm)


def test_count_name_ends_with_what_the_table_counts() -> None:
    sex = d.Dim(1, "성별", {"2": "여자", "1": "남자"})
    name, _ = _named(
        {"A": "40대", "B": "50대"}, "항목", "A", "건", "시도/성/연령별 이혼(발생기준)", [sex]
    )
    assert name == "40대 여자 이혼 건수"
    name, _ = _named(
        {"A": "외국인-사별", "B": "외국인-미혼"}, "항목", "A", "명", "혼인상태별 인구(15세 이상)"
    )
    assert name == "외국인-사별 인구"


def test_no_second_su_and_total_of_the_dimension_is_dropped() -> None:
    dest = d.Dim(2, "전입지별", {"51": "강원특별자치도", "11": "서울특별시"})
    name, joined = _named(
        {"A": "이동자수", "B": "순이동"}, "항목", "A", "명", "시도별 이동자수", [dest]
    )
    assert name == "이동자수 강원특별자치도" and joined
    kinds = d.Dim(3, "출생지 유형별", {"0": "출생지 유형-계", "1": "같은 시도"})
    name, _ = _named({"A": "사별", "B": "미혼"}, "항목", "A", "명", "출생지 유형별 인구", [kinds])
    assert name == "사별 인구"


def test_llm_name_is_used_only_when_it_fits(monkeypatch: pytest.MonkeyPatch) -> None:
    cell_name.NAMES.clear()
    replies = iter(["전출지별 강원특별자치도로 옮겨 간 이동자 수", "2024년 서울 이동자 수"])

    async def chat(text: str) -> str:
        return next(replies)

    monkeypatch.setattr(cell_name, "_chat", chat)
    got = asyncio.run(cell_name.name("표1", "칸1", "전출지별", "명", "규칙 이름", "부산"))
    assert got == "강원특별자치도로 옮겨 간 이동자 수"  # 분류 이름은 뺀다
    bad = asyncio.run(cell_name.name("표2", "칸2", "전출지별", "명", "규칙 이름", "서울"))
    assert bad == "규칙 이름"  # 연도 · 지역 이름이 들어가면 규칙 이름


def test_llm_is_asked_only_for_joined_names_or_role_axes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cell_name, "get_settings", lambda: type("S", (), {"cell_name_llm": True})())
    assert cell_name.needs(True, "시도별")
    assert cell_name.needs(False, "전출지별")
    assert not cell_name.needs(False, "행정구역별(시군구)")


AGES = {"T1": "남편의 연령-총계", "T2": "20 - 24세", "T3": "25 - 29세", "T4": "30 - 34세"}


@pytest.fixture
def no_region_lookup(monkeypatch):
    """이름 짓기가 지표 말이 지역 이름인지 보는 조회(지역 마스터 DB)를 빈 결과로"""
    monkeypatch.setattr(d.indicators, "find_regions", lambda *a, **k: [])


def _divorce_name(nat_name: str, question: str) -> str:
    dims = [d.Dim(0, "항목", AGES), d.Dim(1, nat_name, {"0": "계", "1": "중국", "2": "일본"})]
    plan = d.Plan(pick={0: "T1", 1: "0"}, matched={0: "T1", 1: "0"})
    name, _ = d._name_joined(
        {"indicator": "이혼 건수"},
        dims,
        plan,
        True,
        unit="건",
        target="이혼",
        tbl_nm="연령/국적별 이혼",
        question=question,
    )
    return name


@pytest.mark.usefixtures("no_region_lookup")
def test_age_total_is_not_a_condition_and_the_asked_axis_names_the_total() -> None:
    # 연령 축의 '-총계'는 모든 연령: 이름에 '남편의 연령'이 남지 않는다.
    # 질문의 말이 든 축('외국인 남편의 국적별')의 '계'는 그 축이 말하는 대상을 이름에 넣는다
    assert (
        _divorce_name("외국인 남편의 국적별", "외국인 남편과의 이혼 건수")
        == "외국인 남편 이혼 건수"
    )


@pytest.mark.usefixtures("no_region_lookup")
def test_axis_head_needs_the_question_words_and_more_than_one_word() -> None:
    assert _divorce_name("외국인 남편의 국적별", "이혼 건수") == "이혼 건수"
    assert _divorce_name("남편의 국적별", "남편과의 이혼 건수") == "이혼 건수"
