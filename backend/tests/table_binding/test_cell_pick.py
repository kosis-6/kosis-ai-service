import asyncio

import pytest

from app.prompts import cell_pick as prompt
from app.services.table_binding import cell_pick
from app.services.table_binding.cell_pick import Group


@pytest.mark.parametrize(
    "why, expected",
    [
        ("질문의 말과 맞는 칸이 없음", True),
        ("항목에서 칸을 고르지 못함", True),
        ("통계표 찾기 조건 불충족 (target)", False),
        ("표에 성별 구분이 없음", False),
        (None, False),
    ],
)
def test_needs_llm_only_for_cell_failures(why, expected) -> None:
    assert cell_pick.needs_llm(why) is expected


def test_needs_llm_ignores_asks() -> None:
    from app.services.table_binding.dynamic_indicator import Ask

    assert not cell_pick.needs_llm(Ask(1, "항목", [("a", "가"), ("b", "나")]))


def test_narrow_keeps_total_and_cells_sharing_words() -> None:
    cells = [("00", "계")] + [(f"{i:03}", f"업종{i}") for i in range(100)] + [("X", "음식점업")]
    out = cell_pick.narrow("작년 음식점 수", cells)
    assert out == [("00", "계"), ("X", "음식점업")]
    small = cells[:10]
    assert cell_pick.narrow("아무 말", small) == small


GROUPS = [
    Group(0, "항목", [("T1", "혼인"), ("T2", "이혼")], 2),
    Group(2, "혼인종류", [("00", "총계"), ("01", "초혼")], 2),
]


def test_decide_maps_numbers_to_codes_and_keeps_real_readings() -> None:
    raw = {
        "fits": "예",
        "picks": {"항목": "1", "혼인종류": "1"},
        "read_as": [{"질문": "결혼", "표": "혼인"}, {"질문": "결혼", "표": "출생"}],
        "reason": "r",
    }
    picked = cell_pick.decide(raw, GROUPS)
    assert picked.forced == {0: "T1", 2: "00"}
    assert picked.unsure == []
    assert picked.read_as == [("결혼", "혼인")]
    assert picked.notice() == "질문의 '결혼'을(를) 표의 '혼인'(으)로 보고 계산했습니다"


@pytest.mark.parametrize("value", ["정할 수 없음", "9", "", None])
def test_decide_unsure_or_out_of_list(value) -> None:
    raw = {"fits": "예", "picks": {"항목": "1", "혼인종류": value}, "reason": "r"}
    picked = cell_pick.decide(raw, GROUPS)
    assert picked.forced == {0: "T1"}
    assert [g.no for g in picked.unsure] == [2]


@pytest.mark.parametrize(
    "raw", [None, {"fits": "아니오", "picks": {}}, {"fits": "예", "picks": "1"}, {"picks": {}}]
)
def test_decide_rejects(raw) -> None:
    assert cell_pick.decide(raw, GROUPS) is None


def test_user_text_and_schema_use_the_same_names() -> None:
    groups = [*GROUPS, Group(3, "혼인종류", [("00", "총계")], 120)]
    text = cell_pick.user_text("대전 결혼 건수", {"topic": "혼인 건수"}, "혼인 표", groups)
    assert "[항목] 1. 혼인  2. 이혼" in text
    assert "[혼인종류 (3)] 1. 총계  (칸 120개 중 질문과 글자가 겹치는 것만)" in text
    shape = prompt.schema({"항목": 2, "혼인종류": 2})
    assert shape["properties"]["picks"]["properties"]["항목"]["enum"] == ["1", "2", "정할 수 없음"]


def test_choose_records_and_survives_llm_errors(monkeypatch) -> None:
    async def broken(*args):
        raise RuntimeError("down")

    monkeypatch.setattr(cell_pick, "judge", broken)
    step: dict = {}
    assert asyncio.run(cell_pick.choose("q", {}, "t", GROUPS, step)) is None
    assert step["cell_llm"]["error"].startswith("RuntimeError")


def test_schema_puts_picks_last_and_lets_read_as_be_null() -> None:
    shape = prompt.schema({"항목": 2})
    assert list(shape["properties"]) == ["fits", "reason", "read_as", "together", "picks"]
    assert shape["required"] == ["fits", "reason", "read_as", "together", "picks"]
    assert {"type": "null"} in shape["properties"]["read_as"]["anyOf"]
    assert "null로 둔다" in prompt.SYSTEM


DAY_NIGHT = [
    Group(0, "항목", [("T00", "상주인구"), ("T30", "주간 인구"), ("T40", "주간 인구 지수")], 3)
]


def test_decide_reads_cells_used_together() -> None:
    """한 분류의 칸 여럿을 함께 써야 하는 질문 ('낮 인구가 밤 인구의 몇 배'): 칸을 질문 순서대로"""
    raw = {
        "fits": "예",
        "reason": "r",
        "read_as": [{"질문": "낮 인구", "표": "주간 인구"}],
        "together": {"분류": "항목", "칸": ["2", "1"]},
        "picks": {"항목": "정할 수 없음"},
    }
    picked = cell_pick.decide(raw, DAY_NIGHT)
    assert picked.together == (0, ["T30", "T00"])
    assert picked.unsure == [] and picked.forced == {}
    assert picked.read_as == [("낮 인구", "주간 인구")]
    assert cell_pick.result_label(raw, picked) == {"0": ["T30", "T00"]}


@pytest.mark.parametrize(
    "together",
    [
        None,
        {"분류": "항목", "칸": ["2"]},
        {"분류": "항목", "칸": ["2", "2"]},
        {"분류": "없는 분류", "칸": ["1", "2"]},
        {"분류": "항목", "칸": ["2", "9"]},
    ],
)
def test_decide_ignores_cells_together_unless_two_listed_cells(together) -> None:
    raw = {"fits": "예", "reason": "r", "together": together, "picks": {"항목": "1"}}
    picked = cell_pick.decide(raw, DAY_NIGHT)
    assert picked.together is None and picked.forced == {0: "T00"}


AGE_GAP = [
    Group(0, "항목", [("T1", "혼인")], 1),
    Group(2, "연령차별", [("00", "계"), ("10", "남자연상(소계)"), ("20", "동갑"),
                         ("30", "여자연상(소계)")], 4),
]  # fmt: skip


@pytest.mark.parametrize(
    ("question", "together"),
    [
        ("지난해 초혼 부부 중 아내가 나이 더 많은 경우 비율은?", None),  # 대상 칸 + 합계 = 비율
        ("아내가 나이 더 많은 경우는 전체와 몇 건 차이야?", (2, ["30", "00"])),  # 비율이 아니다
    ],
)
def test_ratio_question_reads_part_and_total_together_as_the_part(
    monkeypatch, question, together
) -> None:
    """비율을 묻는데 LLM 이 '대상 칸 + 합계 칸'을 함께 골랐다: 합계는 분모라 대상 칸 하나를 고른
    것으로 읽는다. 함께 고른 칸으로 두면 견주거나 더할 말이 없어 계산하지 못하고 버린다"""
    raw = {
        "fits": "예",
        "reason": "r",
        "read_as": None,
        "together": {"분류": "연령차별", "칸": ["4", "1"]},
        "picks": {"항목": "1", "연령차별": "4"},
    }

    async def judge(*args):
        return raw, "hcx"

    monkeypatch.setattr(cell_pick, "judge", judge)
    picked = asyncio.run(cell_pick.choose(question, {}, "t", AGE_GAP, {}))
    assert picked.together == together
    if together is None:
        assert picked.forced == {0: "T1", 2: "30"} and picked.unsure == []
