import asyncio

import pytest

from app.services import binding, dict_binding
from app.services import dynamic_indicator as d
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


def _run(monkeypatch, question, parsed, result, dims, understanding):
    monkeypatch.setattr(dict_binding.indicators, "find_in_text", lambda text: [])
    monkeypatch.setattr(binding.lookup, "_table", lambda tbl_id: {"tbl_nm": "가상 표"})
    monkeypatch.setattr(binding.di, "couple_counted", lambda tbl_id: False)
    monkeypatch.setattr(d, "schema", lambda tbl_id: (dims, None, "시도"))
    monkeypatch.setattr(binding.di, "schema", lambda tbl_id: (dims, None, "시도"))

    async def cond(q):
        return understanding

    async def no_vocabulary():
        return None

    monkeypatch.setattr(dict_binding, "_conditions", cond)
    monkeypatch.setattr(dict_binding, "_vocabulary", no_vocabulary)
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
    monkeypatch.setattr("app.services.qa.sources", lambda r: [{"tbl_id": "DT_X"}])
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
    monkeypatch.setattr("app.services.qa.sources", lambda r: [{"tbl_id": "DT_X"}])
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
    monkeypatch.setattr("app.services.qa.sources", lambda r: [{"tbl_id": "DT_X"}])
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
    monkeypatch.setattr("app.services.qa.sources", lambda r: [{"tbl_id": "DT_X"}])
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
    monkeypatch.setattr("app.services.qa.sources", lambda r: [{"tbl_id": "DT_X"}])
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
VOCAB = {"고양이", "단일고양이", "개", "아파트", "1인", "가구"}


@pytest.mark.parametrize(
    ("question", "missed"),
    [
        # 조건 뽑기가 놓친 말도 다른 표의 칸이면 조건이다: 답한 표에 그 칸이 없으면 버린 것
        ("1인가구 중 고양이 키우는 가구 수", ["고양이"]),
        ("강아지 키우는 1인 가구", ["개"]),  # 일상어는 표의 말로
        ("2020년 서울 1인 가구 수", []),  # 표의 칸 · 지표 이름 · 지역 · 연도는 조건이 아님
        ("1인 가구 비율 변화", []),  # 값의 종류 · 변화를 묻는 말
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
