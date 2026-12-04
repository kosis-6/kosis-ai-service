import asyncio

import pytest

from app.services.table_binding import binding, dict_binding
from app.services.table_binding import dynamic_indicator as d
from scripts import dict_binding_compare as cmp

Dim = d.Dim


@pytest.mark.parametrize(
    ("question", "sub_year", "from_to"),
    [
        ("작년 상반기에 대구에서 결혼 몇 건 했어?", True, False),
        ("작년 1월이랑 7월 중에 돌아가신 분 언제가 더 많았어?", True, False),
        ("작년에 서울에서 경기도로 이사 간 사람 몇 명이야?", False, True),
        ("강남구 사람 몇 명 살아?", False, False),
        ("서울에서 인구 제일 많은 구", False, False),
    ],
)
def test_question_patterns(question: str, sub_year: bool, from_to: bool) -> None:
    assert bool(dict_binding.SUB_YEAR.search(question)) is sub_year
    assert bool(dict_binding.FROM_TO.search(question)) is from_to


def _run(monkeypatch, question, parsed, result, dims, understanding, vocab=None):
    monkeypatch.setattr(dict_binding.indicators, "find_in_text", lambda text: [])
    monkeypatch.setattr(dict_binding.indicators, "find_regions", lambda text: [])
    monkeypatch.setattr(binding.lookup, "_table", lambda tbl_id: {"tbl_nm": "가상 표"})
    monkeypatch.setattr(binding.di, "couple_counted", lambda tbl_id: False)
    monkeypatch.setattr(d, "schema", lambda tbl_id: (dims, None, "시도"))
    monkeypatch.setattr(binding.di, "schema", lambda tbl_id: (dims, None, "시도"))

    async def cond(q):
        return understanding

    async def vocabulary():
        return vocab

    monkeypatch.setattr(dict_binding, "_conditions", cond)
    monkeypatch.setattr(dict_binding, "vocabulary", vocabulary)
    return asyncio.run(dict_binding.shadow(question, parsed, result))


RESULT = {
    "status": "ok",
    "source": "출생 표 (DT_X)",
    "tbl_id": "DT_X",
    "basis": "각 연도 1월 1일 ~ 12월 31일",
}


@pytest.mark.needs_data
def test_unbound_condition_hands_off(monkeypatch) -> None:
    items = Dim(0, "항목", {"T10": "출생건수", "T20": "사망건수"})
    monkeypatch.setattr(
        dict_binding.indicators,
        "spec",
        lambda n: {"sources": [{"table": "DT_X", "item_id": "T10"}]},
    )
    monkeypatch.setattr("app.services.presentation.wording.sources", lambda r: [{"tbl_id": "DT_X"}])
    u = {"topic": "출생아 수", "conditions": {"items": ["세쌍둥이 이상"], "classes": []}}
    rec = _run(
        monkeypatch,
        "작년에 세쌍둥이 이상으로 태어난 아기 몇 명이야?",
        {"indicator": "출생아 수"},
        RESULT,
        [items],
        u,
    )
    assert rec["decision"] == dict_binding.HAND_OFF and rec["forced"] == {"0": "T10"}


@pytest.mark.needs_data
def test_plain_question_keeps_the_answer(monkeypatch) -> None:
    items = Dim(0, "항목", {"T10": "출생건수", "T20": "사망건수"})
    monkeypatch.setattr(
        dict_binding.indicators,
        "spec",
        lambda n: {"sources": [{"table": "DT_X", "item_id": "T10"}]},
    )
    monkeypatch.setattr("app.services.presentation.wording.sources", lambda r: [{"tbl_id": "DT_X"}])
    u = {
        "topic": "출생아 수",
        "conditions": {"items": [], "classes": ["성별"]},
    }
    rec = _run(
        monkeypatch, "작년에 태어난 아기 몇 명이야?", {"indicator": "출생아 수"}, RESULT, [items], u
    )
    assert rec["decision"] == dict_binding.KEEP and rec["reasons"] == []


def test_compare_script_puts_records_in_four_cells() -> None:
    recs = {
        "A": ("q", {"decision": "넘김", "reasons": ["r"], "tbl_id": "T"}),
        "B": ("q", {"decision": "그대로", "reasons": [], "tbl_id": "T"}),
        "C": ("q", {"error": "x"}),
    }
    rows = {"A": {"정답": "X", "틀린 이유": "표"}, "B": {"정답": "O"}, "C": {"정답": "O"}}
    by = cmp.classify(recs, rows)
    assert [k for k, _, _, _ in by["넘김 · 지금 오답"]] == ["A"]
    assert [k for k, _, _, _ in by["그대로 · 지금 정답"]] == ["B"]
    assert "| 넘김 · 지금 오답 | 1 | A |" in cmp.report(by, "x")


def _spec(filters):
    return lambda n: {
        "name": "등록외국인 수",
        "aliases": ["등록외국인"],
        "sources": [{"table": "DT_X", "item_id": "H", "filters": filters}],
    }


def test_filter_cells_are_decided_by_the_dictionary(monkeypatch) -> None:
    items = Dim(0, "항목", {"H": "등록외국인"})
    nation = Dim(3, "국적별", {"B001": "계", "B002": "베트남", "B003": "중국"})
    monkeypatch.setattr(dict_binding.indicators, "spec", _spec({"c3_id": "B001"}))
    monkeypatch.setattr("app.services.presentation.wording.sources", lambda r: [{"tbl_id": "DT_X"}])
    u = {"topic": "등록외국인 수", "conditions": {"items": [], "classes": ["국적"]}}
    rec = _run(
        monkeypatch,
        "김해 등록외국인 어느 나라가 제일 많아?",
        {"indicator": "등록외국인 수"},
        RESULT,
        [items, nation],
        u,
    )
    assert rec["decision"] == dict_binding.HAND_OFF
    assert any("사전이 정한 칸과 다름" in r for r in rec["reasons"])
    u = {"topic": "등록외국인 수", "conditions": {"items": [], "classes": []}}
    rec = _run(
        monkeypatch,
        "김해 등록외국인 몇 명이야?",
        {"indicator": "등록외국인 수"},
        RESULT,
        [items, nation],
        u,
    )
    assert rec["decision"] == dict_binding.KEEP and rec["forced"] == {"0": "H", "3": "B001"}


def test_period_and_grounded_topic_do_not_hand_off(monkeypatch) -> None:
    items = Dim(0, "항목", {"H": "등록외국인"})
    monkeypatch.setattr(dict_binding.indicators, "spec", _spec({}))
    monkeypatch.setattr("app.services.presentation.wording.sources", lambda r: [{"tbl_id": "DT_X"}])
    u = {"topic": "외국인 등록자", "conditions": {"items": [], "classes": [], "year": 2030}}
    parsed = {"indicator": "등록외국인 수", "grounded": True, "year": 2030}
    rec = _run(monkeypatch, "등록외국인 몇 명이야?", parsed, RESULT, [items], u)
    assert rec["decision"] == dict_binding.KEEP, rec["reasons"]


@pytest.mark.parametrize(
    ("topic", "condition", "expected"),
    [
        ("미혼 비율", None, dict_binding.KEEP),
        ("미혼 비율", "베트남", dict_binding.HAND_OFF),
        ("등록외국인 수", "미혼", dict_binding.HAND_OFF),
    ],
)
def test_age_substitution_checks_remaining_conditions(monkeypatch, topic, condition, expected):
    items = Dim(0, "항목", {"T2": "내국인_미혼"})
    age = Dim(2, "연령별", {"0": "계", "30": "30~34세", "35": "35~39세", "40": "40~44세"})
    monkeypatch.setattr(
        dict_binding.indicators,
        "spec",
        lambda n: {"name": n, "aliases": ["미혼"], "sources": [{"table": "DT_X", "item_id": "T2"}]},
    )
    monkeypatch.setattr(
        dict_binding.indicators,
        "canonical_name",
        {"미혼": "미혼 비율", "미혼 비율": "미혼 비율", "등록외국인 수": "등록외국인 수"}.get,
    )
    monkeypatch.setattr("app.services.presentation.wording.sources", lambda r: [{"tbl_id": "DT_X"}])
    filters = ["33세 이상 38세 이하"] + ([condition] if condition else [])
    rec = _run(
        monkeypatch,
        f"33세에서 38세 사이 {condition or ''} {topic} 알려줘",
        {"indicator": "미혼", "ages": [[33, 38]], "grounded": True},
        {
            **RESULT,
            "changed_condition": {"name": "연령", "applied": {"ages": [[35, 39]]}},
        },
        [items, age],
        {"topic": topic, "conditions": {"items": filters, "classes": ["연령"]}},
    )
    assert rec["decision"] == expected, rec["reasons"]
    assert {b["value"] for b in rec["bound"] if b["cond"] == "age"} == {"35~39세"}
    if topic == "등록외국인 수":
        assert rec["requested_indicator"] == topic


PET_DIMS = [Dim(0, "항목", {"T0": "일반가구", "T1": "1인"}), Dim(1, "시도", {"00": "전국"})]
VOCAB = {"고양이", "단일고양이", "개", "아파트", "1인", "가구", "차이", "한국", "전부", "수도권"}


@pytest.mark.parametrize(
    ("question", "missed"),
    [
        # 조건 뽑기가 놓친 말도 다른 표의 칸이면 조건이다: 답한 표에 그 칸이 없으면 버린 것
        ("1인가구 중 고양이 키우는 가구 수", ["고양이"]),
        ("강아지 키우는 1인 가구", ["개"]),  # 일상어는 표의 말로
        ("2020년 서울 1인 가구 수", []),  # 표의 칸 · 지표 이름 · 지역 · 연도는 조건이 아님
        ("1인 가구 비율 변화", []),  # 값의 종류 · 변화를 묻는 말
        # (12/01) 관계 · 전국 · 더하기 · 권역의 말은 다른 표에 칸이 있어도 조건이 아님
        ("서울이랑 부산 1인 가구 차이", []),
        ("한국 인구 중 1인 가구", []),
        ("수도권 1인 가구 전부 몇 가구", []),
    ],
)
def test_question_word_from_another_table_is_an_unreflected_condition(
    monkeypatch, question, missed
) -> None:
    monkeypatch.setattr(dict_binding.indicators, "find_in_text", lambda text: [])
    monkeypatch.setattr(
        dict_binding.indicators, "find_regions", lambda t: [r for r in ("서울",) if r in t]
    )
    monkeypatch.setattr(d, "schema", lambda tbl_id: (PET_DIMS, 1, "시도"))
    words = ["1인가구수", "1인가구"]
    assert dict_binding.unreflected_words(question, "DT_1JC1502", words, VOCAB) == missed


AGES = Dim(
    2,
    "연령별",
    {"000": "계", "005": "0 - 4세", "010": "5 - 9세", "015": "10 - 14세", "020": "15 - 19세"},
)
POP_ITEMS = Dim(0, "항목", {"T2": "총인구수"})
AGE_SHARES = {
    **RESULT,
    "by": "age",
    "parts": [{"label": "유소년인구(0~14세)", "share": 10.0}, {"label": "그 밖", "share": 90.0}],
}


def _pop_spec(monkeypatch, source=None):
    monkeypatch.setattr(
        dict_binding.indicators,
        "spec",
        lambda n: {"name": "총인구", "sources": [source or {"table": "DT_X"}]},
    )
    monkeypatch.setattr("app.services.presentation.wording.sources", lambda r: [{"tbl_id": "DT_X"}])


def test_age_breakdown_asked_by_a_composition_split_by_age_keeps_the_answer(monkeypatch) -> None:
    # 11/29 로컬 점검: '2020년 서울 연령대별 인구 구성비'를 사전이 연령 구성으로 냈는데
    # '연령대'를 사전이 쓰지 않은 칸으로 보고 넘겨 15세이상 표로 답을 못 했다
    _pop_spec(monkeypatch)
    u = {"topic": "인구 구성비", "conditions": {"items": [], "classes": ["연령대"]}}
    q = "2020년 서울 연령대별 인구 구성비"
    parsed = {"indicator": "총인구", "term": "인구 구성비"}
    rec = _run(monkeypatch, q, parsed, AGE_SHARES, [POP_ITEMS, AGES], u)
    assert rec["decision"] == dict_binding.KEEP and rec["reasons"] == []
    # 나눠 보이지 않은 답(값 하나)이면 같은 조건을 여전히 넘긴다
    one = {**RESULT, "value": 100}
    rec = _run(monkeypatch, q, parsed, one, [POP_ITEMS, AGES], u)
    assert rec["decision"] == dict_binding.HAND_OFF
    assert any("지표 사전이 쓰지 않는 칸" in r for r in rec["reasons"])


def test_age_breakdown_split_by_sex_keeps_the_answer(monkeypatch) -> None:
    """인구 피라미드는 남 · 여 결과로 나뉘어 있어 맨 위에는 나눈 방식이 없다"""
    _pop_spec(monkeypatch)
    u = {"topic": "인구 피라미드", "conditions": {"items": [], "classes": ["연령"]}}
    pyramid = {**RESULT, "split": [{**AGE_SHARES, "sex": sex} for sex in ("남", "여")]}
    parsed = {"indicator": "총인구", "term": "인구 피라미드"}
    q = "2025년 전국 인구 피라미드 보여줘"
    rec = _run(monkeypatch, q, parsed, pyramid, [POP_ITEMS, AGES], u)
    assert rec["decision"] == dict_binding.KEEP and rec["reasons"] == []


def test_words_for_the_age_breakdown_itself_are_not_missing_conditions(monkeypatch) -> None:
    """다른 통계표에 '구성비' 칸이 있어도 연령 구성으로 낸 답은 그 말을 담았다"""
    _pop_spec(monkeypatch)
    u = {"topic": "인구", "conditions": {"items": [], "classes": ["연령대"]}}
    parsed = {"indicator": "총인구", "term": "인구"}
    vocab = {"구성비", "연령대", "기혼"}
    for question, kept in (("연령대별 인구 구성비", True), ("기혼 연령대별 인구 구성비", False)):
        rec = _run(monkeypatch, question, parsed, AGE_SHARES, [POP_ITEMS, AGES], u, vocab)
        assert (rec["decision"] == dict_binding.KEEP) is kept


def test_composition_parts_dim_covers_only_that_breakdown(monkeypatch) -> None:
    order = Dim(3, "출산순위별", {"00": "계", "01": "첫째", "02": "둘째"})
    _pop_spec(monkeypatch, {"table": "DT_X", "parts_dim": "c3", "parts_total": "00"})
    parts = {**RESULT, "parts": [{"label": "첫째", "share": 60.0}, {"label": "둘째", "share": 40}]}
    parsed = {"indicator": "총인구"}
    u = {"topic": "출생 구성", "conditions": {"items": [], "classes": ["출산순위"]}}
    rec = _run(monkeypatch, "출산순위별 구성", parsed, parts, [POP_ITEMS, AGES, order], u)
    assert rec["decision"] == dict_binding.KEEP
    u = {"topic": "출생 구성", "conditions": {"items": [], "classes": ["연령대"]}}
    rec = _run(monkeypatch, "연령대별 구성", parsed, parts, [POP_ITEMS, AGES, order], u)
    assert rec["decision"] == dict_binding.HAND_OFF


def test_plural_word_is_part_of_the_indicator() -> None:
    # '아이들'의 '들'을 떼면 노령화지수 별칭('노인 대 아이')의 말이다: 사전 답을 넘기지 않는다
    words = dict_binding._indicator_words({"name": "노령화지수", "aliases": ["노인 대 아이"]}, {})
    assert dict_binding._in_indicator("아이들", words)
    assert not dict_binding._in_indicator("학생들", words)


def test_word_naming_one_shown_part_of_a_composition_is_not_an_unused_cell(monkeypatch) -> None:
    """구성 답이 나눠 보인 항목(첫째 · 둘째 …) 가운데 하나를 짚은 말은 사전 답이 담은 것이다.
    보이지 않은 칸을 짚었으면 여전히 넘긴다"""
    from types import SimpleNamespace as NS

    order = Dim(2, "출산순위별", {"00": "계", "01": "1아", "02": "2아", "09": "미상"})
    dims = [Dim(0, "항목", {"T1": "출생아수"}), order]
    monkeypatch.setattr(d, "schema", lambda tbl_id: (dims, None, "시도"))
    # 표의 칸 이름 그대로 보이는 구성: 답에 실린 항목만이다. 빼기로 한 '미상'(exclude_labels) ·
    # 값이 없어 빠진 항목은 답에 없으니 보인 것이 아니다 (합계 칸도 아니다)
    plain = {"parts": [{"label": "1아"}, {"label": "2아"}]}
    shown = dict_binding._split_dims("DT_X", plain, {"parts_dim": "c2", "parts_total": "00"})
    assert shown == {2: {"01", "02"}}
    # 칸을 묶어 이름 붙인 구성: 답에 실린 묶음의 칸만이다
    result = {"parts": [{"label": "첫째"}, {"label": "둘째"}]}
    grouped = {"parts_dim": "c2", "parts_total": "00", "parts": {"첫째": ["01"], "둘째": ["02"]}}
    assert dict_binding._split_dims("DT_X", result, grouped) == {2: {"01", "02"}}
    only_first = {"parts": [{"label": "첫째"}]}
    assert dict_binding._split_dims("DT_X", only_first, grouped) == {2: {"01"}}

    def bound(code):
        b = NS(bound=[NS(dim=2, by="word", codes=[code], value=order.codes[code], cond="word")])
        split = dict_binding._split_dims("DT_X", result, grouped)
        return dict_binding._ignored(b, "DT_X", {}, [], split)

    assert bound("01") == []
    assert any("지표 사전이 쓰지 않는 칸" in r for r in bound("09"))


def _resident_dims(monkeypatch) -> list:
    kinds = {"T": "합계", "A": "기타 외국인", "B": "유학생", "C": "혼인 귀화자"}
    dims = [
        Dim(0, "항목", {"H": "외국인주민 수"}),
        Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"}),
        Dim(2, "외국인주민별", kinds),
    ]
    monkeypatch.setattr(d, "schema", lambda tbl_id: (dims, 1, "시도"))
    monkeypatch.setattr(binding.lookup, "_table", lambda tbl_id: {"tbl_nm": "외국인주민 현황"})
    return dims


@pytest.mark.parametrize(
    ("question", "cells"),
    [
        ("2024년 기타 외국인 수", ["기타 외국인"]),
        ("혼인으로 귀화한 사람 수", ["혼인 귀화자"]),  # 칸 이름을 다 말하지 않아도 본다
        ("2024년 서울 외국인주민 수", []),
        ("2024년 외국인주민 몇 명이야?", []),
    ],
)
def test_question_naming_another_cell_of_the_dictionary_axis(monkeypatch, question, cells) -> None:
    _resident_dims(monkeypatch)
    spec = {"name": "외국인주민 수", "aliases": ["외국인주민"]}
    assert dict_binding.other_cells(question, "DT_X", {0: "H", 2: "T"}, spec) == cells


def test_cell_the_dictionary_used_is_not_another_cell(monkeypatch) -> None:
    _resident_dims(monkeypatch)
    spec = {"name": "유학생 수", "aliases": []}
    assert dict_binding.other_cells("2024년 유학생 수", "DT_X", {0: "H", 2: "B"}, spec) == []


def test_answer_from_another_cell_is_handed_off(monkeypatch) -> None:
    dims = _resident_dims(monkeypatch)
    source = {"table": "DT_X", "item_id": "H", "filters": {"c2_id": "T"}}
    spec = {"name": "외국인주민 수", "aliases": ["외국인주민"], "sources": [source]}
    monkeypatch.setattr(dict_binding.indicators, "spec", lambda n: spec)
    monkeypatch.setattr("app.services.presentation.wording.sources", lambda r: [{"tbl_id": "DT_X"}])
    parsed = {"indicator": "외국인주민 수"}

    def judged(question: str) -> dict:
        u = {"topic": "외국인주민 수", "conditions": {"items": [], "classes": []}}
        return _run(monkeypatch, question, parsed, RESULT, dims, u)

    rec = judged("2024년 기타 외국인 수")
    assert rec["decision"] == dict_binding.HAND_OFF and rec["other_cell"] is True
    assert "other_cell" not in judged("2024년 외국인주민 수")


@pytest.mark.parametrize(
    ("question", "missed"),
    [("한국에 사는 중국인 수", ["중국"]), ("중국인은 몇 명?", ["중국"]), ("장애인 수", [])],
)
def test_people_of_a_nation_are_a_nationality_cell(monkeypatch, question, missed) -> None:
    _plain_words(monkeypatch)
    words = ["외국인주민수"]
    assert dict_binding.unreflected_words(question, "DT_X", words, {"중국", "일본"}) == missed


def test_josa_after_an_indicator_name_is_not_a_word(monkeypatch) -> None:
    """'출생아 수도 같이'의 '수도'를 다른 통계표의 칸 '수도'로 보지 않는다"""
    _plain_words(monkeypatch)
    text = "출생아 수도 같이 보여줘"
    monkeypatch.setattr(
        dict_binding.indicators,
        "find_in_text",
        lambda t: [(0, 4, "출생아 수")] if t == text else [],
    )
    assert dict_binding.unreflected_words(text, "DT_X", ["출생아수"], {"수도", "쌍태아"}) == []


def test_condition_in_the_read_name_is_not_part_of_the_indicator(monkeypatch) -> None:
    _plain_words(monkeypatch)
    sp = {"name": "출생아 수", "aliases": []}
    words = dict_binding._indicator_words(sp, {"term": "쌍태아 이상 출생아 수"})
    question = "쌍태아 이상 출생아 수는?"
    assert dict_binding.unreflected_words(question, "DT_X", words, {"쌍태아"}) == ["쌍태아"]


def _plain_words(monkeypatch) -> None:
    monkeypatch.setattr(dict_binding.indicators, "find_in_text", lambda text: [])
    monkeypatch.setattr(dict_binding.indicators, "find_regions", lambda text: [])
    monkeypatch.setattr(
        d, "schema", lambda tbl_id: ([Dim(0, "항목", {"T1": "합계"})], None, "시도")
    )


def test_cells_the_dictionary_adds_up_need_no_total_cell(monkeypatch) -> None:
    """'외국인과의 혼인 건수'는 합계 칸이 없는 표에서 정해 둔 두 칸을 더한 값이다"""
    items = Dim(0, "항목", {"T02": "외국인 아내", "T04": "외국인 남편"})
    for item_id, kept in ((["T02", "T04"], True), (None, False)):
        _pop_spec(monkeypatch, {"table": "DT_X", "item_id": item_id})
        u = {"topic": "국제결혼 건수", "conditions": {"items": [], "classes": []}}
        rec = _run(monkeypatch, "국제결혼 건수", {"indicator": "총인구"}, RESULT, [items], u)
        assert (rec["decision"] == dict_binding.KEEP) is kept


@pytest.mark.parametrize(
    ("question", "result", "kept"),
    [
        ("인구가 가장 많은 연령대는?", {"value": 100}, False),
        ("인구가 가장 많은 연령대는?", {"ranking": [{"name": "30대"}]}, True),
        ("인구 알려줘", {"value": 100}, True),
    ],
)
def test_one_value_does_not_say_which_part_is_the_largest(
    monkeypatch, question, result, kept
) -> None:
    _pop_spec(monkeypatch)
    u = {"topic": "인구", "conditions": {"items": [], "classes": []}}
    rec = _run(monkeypatch, question, {"indicator": "총인구"}, {**RESULT, **result}, [POP_ITEMS], u)
    assert (rec["decision"] == dict_binding.KEEP) is kept
