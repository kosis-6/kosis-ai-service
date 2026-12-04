import pytest

from app.agent import graph
from app.services.ask import dialog as dl
from app.services.retrieval import llm_pick
from app.services.retrieval import search as se
from app.services.retrieval import slots as sl
from tests.retrieval.test_search import _naturalized, _t

ASKED = [
    {"axis": "target", "options": ["전체", "기타", "혼인 귀화자"]},
    {"axis": "sex", "options": ["전체", "남", "여"]},
    {"axis": "edition", "options": ["2006~2015", "2007~2015", "2015"]},
]
OPTIONS = [
    {
        "family_id": "F1",
        "family_name": "한국국적을 취득한 자",
        "table_name": "한국국적을 취득한 자(계)",
    },
    {"family_id": "F2", "family_name": "체류외국인", "table_name": "체류외국인 현황"},
]


def test_match_member() -> None:
    assert dl.match_member("혼인 귀화자, 여성, 2010년", ASKED) == {
        "target": "혼인 귀화자",
        "sex": "여",
        "year": 2010,
    }
    assert dl.match_member("2007~2015년판 남자", ASKED) == {"sex": "남", "edition": "2007~2015"}
    assert dl.match_member("전체", ASKED) == {"target": "전체", "sex": "전체"}
    assert dl.match_member("아무거나", ASKED) == {"anything": True}
    assert dl.match_member("시군구별 사망자 수", ASKED) is None


def test_pick_family() -> None:
    assert dl.pick_family("2번", OPTIONS) == "F2"
    assert dl.pick_family("① 이걸로", OPTIONS) == "F1"
    assert dl.pick_family("두 번째", OPTIONS) == "F2"
    assert dl.pick_family("체류외국인", OPTIONS) == "F2"
    assert dl.pick_family("2010년", OPTIONS) is None


def _state(status: str, asked: list, turns: int = 0) -> dict:
    slots = sl.empty_slots("한국국적 취득자 통계표")
    slots["topic"] = "한국국적 취득자"
    return {
        "status": status,
        "family_id": "F1",
        "slots": slots,
        "asked": asked,
        "clarify_turns": turns,
    }


def test_follow_up_clarify() -> None:
    tables = se.prepare(_naturalized())
    result = dl.follow_up(tables, _state("clarify", ASKED), "혼인 귀화자, 여, 2010년")
    assert (result["status"], result["table"]["tbl_id"]) == ("ok", "혼인 귀화자여_old")
    assert dl.follow_up(tables, _state("clarify", ASKED), "여자")["status"] == "clarify"
    result = dl.follow_up(tables, _state("clarify", ASKED, turns=1), "여자")
    assert (result["status"], result["table"]["tbl_id"]) == ("ok", "전체여_old")
    assert result["slots"]["target_default"] is True
    result = dl.follow_up(
        tables,
        _state("clarify", ASKED),
        "선택",
        {"target": "혼인 귀화자", "edition": "혼인 귀화자계_new"},
    )
    assert result["table"]["tbl_id"] == "혼인 귀화자계_new"
    assert dl.follow_up(tables, _state("clarify", ASKED), "시군구별 사망자 수") is None


def test_follow_up_ambiguous() -> None:
    tables = se.prepare(_naturalized())
    result = dl.follow_up(tables, _state("ambiguous", OPTIONS), "1번")
    assert (result["status"], result["family"]["family_id"]) == ("clarify", "F1")
    result = dl.follow_up(tables, _state("ambiguous", OPTIONS), "아무거나")
    assert result["family"]["family_id"] == "F1"


def test_handle_retries_rejected_answer_with_previous_question(monkeypatch) -> None:
    import asyncio

    prev = {**sl.empty_slots("신혼부부 나이 차이"), dl.OWNER_KEY: None}
    state = {"status": "ambiguous", "slots": prev, "asked": OPTIONS, "family_id": None,
             "clarify_turns": 0}  # fmt: skip
    asked: list[str] = []

    def fake_find(tables, slots, **kwargs):
        question = slots["question"]
        asked.append(question)
        status = "out_of_scope" if question == "초혼" else "ambiguous"
        return {"status": status, "slots": sl.empty_slots(question)}

    async def load_state(session_id):
        return state

    async def save_state(session_id, result, turns):
        return None

    async def no_dense(question):
        return None

    async def no_tables():
        return []

    monkeypatch.setattr(dl, "load_state", load_state)
    monkeypatch.setattr(dl, "save_state", save_state)

    async def extract(question, trace=None):
        return sl.empty_slots(question)

    async def review(question, result, tables, trace):
        return result

    monkeypatch.setattr(sl, "extract", extract)
    monkeypatch.setattr(se, "find", fake_find)
    monkeypatch.setattr(llm_pick, "review", review)
    monkeypatch.setattr(dl.search, "dense_scores", no_dense)
    monkeypatch.setattr(dl.search, "load_tables", no_tables)

    trace: dict = {}
    result = asyncio.run(graph.handle("초혼", "S1", trace=trace))
    assert asked == ["초혼", "신혼부부 나이 차이 초혼"]
    assert result["status"] == "ambiguous" and result["turn"] == 1 and trace["follow_up_merged"]

    asked.clear()
    result = asyncio.run(graph.handle("누적 혼인", "S1"))
    assert asked == ["누적 혼인"] and result["turn"] == 0


def test_match_member_by_target_part() -> None:
    asked = [{"axis": "target", "options": ["서울·인천·경기", "부산·울산·경남", "강원"]}]
    assert dl.match_member("부산", asked) == {"target": "부산·울산·경남"}


def _without_new_marriage() -> list[dict]:
    """혼인 귀화자에는 새 판(2015~2015)이 없는 묶음."""
    gone = ("혼인 귀화자계_new", "혼인 귀화자여_new")
    return se.prepare([r for r in _naturalized() if r["tbl_id"] not in gone])


def test_clarify_lists_only_combinations_that_have_a_table() -> None:
    result = se.resolve(_without_new_marriage(), _state("clarify", ASKED)["slots"], "F1")
    assert result["status"] == "clarify"
    combos = result["clarify_combos"]
    assert {"target": "전체", "sex": "전체", "edition": "2015~2015"} in combos
    assert {"target": "혼인 귀화자", "sex": "여", "edition": "2007~2015"} in combos
    marriage = {c["edition"] for c in combos if c["target"] == "혼인 귀화자"}
    assert marriage == {"2007~2015"}


NEW_EDITION = [*ASKED[:2], {"axis": "edition", "options": ["2007~2015", "2015~2015"]}]


def test_edition_selection_takes_the_shown_years_or_a_table_id() -> None:
    tables = se.prepare(_naturalized())
    for edition in ("2015~2015", "혼인 귀화자계_new"):
        picked = {"target": "혼인 귀화자", "sex": "전체", "edition": edition}
        result = dl.follow_up(tables, _state("clarify", NEW_EDITION), "선택", picked)
        assert (result["status"], result["table"]["tbl_id"]) == ("ok", "혼인 귀화자계_new")


def test_missing_edition_is_told_instead_of_silently_swapped() -> None:
    picked = {"target": "혼인 귀화자", "sex": "전체", "edition": "2015~2015"}
    state = _state("clarify", NEW_EDITION)
    result = dl.follow_up(_without_new_marriage(), state, "선택", picked)
    assert (result["status"], result["table"]["tbl_id"]) == ("partial_match", "혼인 귀화자계_old")
    assert result["notes"] == ["고른 대상에는 2015~2015년 판이 없어 2007~2015년 판을 골랐습니다"]


@pytest.mark.parametrize(("target", "tbl_id"), [("강원", "NEW"), ("강원도", "OLD")])
def test_picked_target_is_used_as_written_not_by_its_synonym(target: str, tbl_id: str) -> None:
    rows = [("NEW", "강원", 2020), ("OLD", "강원도", 1995)]
    tables = se.prepare(
        [
            _t(i, f"통근 인구({t})", y, y, "F1", family_name="통근 인구", target=t)
            for i, t, y in rows
        ]
    )
    asked = [{"axis": "target", "options": ["강원", "강원도"]}]
    state = _state("clarify", asked)
    for answer, picked in (("선택", {"target": target}), (target, None)):
        result = dl.follow_up(tables, state, answer, picked)
        assert result["table"]["tbl_id"] == tbl_id


def test_anything_is_not_asked_again_even_without_a_whole_target() -> None:
    rows = [("A", "보건소"), ("B", "사회복지관")]
    tables = se.prepare(
        [
            _t(i, f"이용 여부 - {t}", 2025, 2025, "F1", family_name="이용 여부", target=t)
            for i, t in rows
        ]
    )
    state = _state("clarify", [{"axis": "target", "options": [t for _, t in rows]}])
    result = dl.follow_up(tables, state, "아무거나")
    assert result["status"] != "clarify" and result["table"]["tbl_id"] == "A"


@pytest.mark.parametrize(
    ("answer", "picked", "period"),
    [
        ("선택", {"target": "혼인 귀화자", "edition": "2007~2015"}, (2007, 2015, None)),
        ("선택", {"target": "혼인 귀화자", "edition": "2015~2015"}, (2015, None, None)),
        ("혼인 귀화자, 2007~2015년판", None, (2007, 2015, None)),
        ("혼인 귀화자, 2010년부터 2013년까지", None, (2010, 2013, None)),
        ("혼인 귀화자, 2010년", None, (2010, None, None)),
        ("혼인 귀화자, 최근 5년", None, (None, None, 5)),
        ("최근 3년", None, (None, None, 3)),
        ("아무거나", None, (None, None, None)),
    ],
)
def test_chosen_years_are_kept_as_the_period_to_show(answer, picked, period) -> None:
    result = dl.follow_up(
        se.prepare(_naturalized()), _state("clarify", NEW_EDITION), answer, picked
    )
    c = result["slots"]["conditions"]
    assert (c["year"], c["year_end"], c.get("recent")) == period


def test_year_in_the_question_stays_when_an_edition_is_chosen() -> None:
    state = _state("clarify", NEW_EDITION)
    state["slots"]["conditions"]["year"] = 2010
    picked = {"target": "혼인 귀화자", "sex": "전체", "edition": "2007~2015"}
    result = dl.follow_up(se.prepare(_naturalized()), state, "선택", picked)
    assert result["slots"]["conditions"]["year"] == 2010
    assert result["slots"]["conditions"]["year_end"] is None
