import asyncio
import json

import pytest

from app.agent import graph
from app.services.ask import dialog as dl
from app.services.retrieval import llm_pick
from app.services.retrieval import search as se
from app.services.retrieval import slots as sl
from tests.retrieval.test_search import _naturalized, _t

TARGET_Q = "한국국적을 취득한 자 통계표"


@pytest.fixture
def chat(monkeypatch):
    tables = se.prepare(
        [
            *_naturalized(),
            _t("W1", "외국인 근로자 현황", 2015, 2024, "FW", survey_name="외국인조사"),
            _t("S1", "외국인 유학생 현황", 2015, 2024, "FS", survey_name="외국인조사"),
            _t("M1", "시도별 혼인", 2015, 2024, "FM", survey_name="혼인조사"),
        ]
    )
    sessions: dict[str, str] = {}
    searched: list[str] = []

    async def load_state(session_id):
        saved = sessions.get(session_id)
        return json.loads(saved) if saved else None

    async def save_state(session_id, result, turns):
        waiting = result["status"] == "clarify"
        sessions[session_id] = json.dumps(
            {
                "status": result["status"],
                "family_id": (result.get("family") or {}).get("family_id"),
                "slots": result["slots"],
                "asked": result.get("clarify_axes") if waiting else result.get("options"),
                "clarify_turns": turns,
            },
            ensure_ascii=False,
        )

    async def load_tables():
        return tables

    async def no_dense(question):
        return None

    async def extract(question, trace=None):
        searched.append(question)
        return sl.correct(question, sl.empty_slots(question))

    async def review(question, result, tables, trace):
        return result

    monkeypatch.setattr(dl, "load_state", load_state)
    monkeypatch.setattr(dl, "save_state", save_state)
    monkeypatch.setattr(dl.search, "load_tables", load_tables)
    monkeypatch.setattr(dl.search, "dense_scores", no_dense)
    monkeypatch.setattr(sl, "extract", extract)
    monkeypatch.setattr(graph.get_settings(), "llm_pick", False)
    monkeypatch.setattr(llm_pick, "review", review)

    def ask(text, selections=None, session="S"):
        return asyncio.run(graph.handle(text, session, selections))

    ask.searched = searched
    return ask


def _table(result: dict) -> str:
    return result["table"]["tbl_id"]


def test_target_answer_confirms_table_without_new_search(chat) -> None:
    first = chat(TARGET_Q)
    assert first["status"] == "clarify"
    assert "혼인 귀화자" in first["clarify_axes"][0]["options"]

    done = chat("혼인 귀화자")
    assert done["status"] in ("ok", "partial_match")
    assert done["table"]["tbl_id"].startswith("혼인 귀화자")
    assert chat.searched == [TARGET_Q]


def test_answer_can_carry_target_sex_and_year_together(chat) -> None:
    chat(TARGET_Q)
    done = chat("혼인 귀화자, 여성, 2010년")
    assert _table(done) == "혼인 귀화자여_old"


def test_anything_falls_back_to_default_member(chat) -> None:
    chat(TARGET_Q)
    done = chat("아무거나")
    assert done["status"] in ("ok", "partial_match")
    assert _table(done).startswith("전체")
    assert done["slots"]["target_default"] is True


def test_screen_button_selection_needs_no_text_match(chat) -> None:
    chat(TARGET_Q)
    done = chat("선택", {"target": "혼인 귀화자", "sex": "여"})
    assert _table(done).startswith("혼인 귀화자여")


def test_clarify_stops_after_two_turns(chat) -> None:
    assert chat(TARGET_Q)["status"] == "clarify"
    second = chat("여자")
    assert second["status"] == "clarify" and second["turn"] == 1
    third = chat("2010년")
    assert third["status"] in ("ok", "partial_match") and third["turn"] == 2
    assert _table(third) == "전체여_old"
    assert third["slots"]["target_default"] is True


def test_answer_matching_no_option_is_a_new_question_even_on_last_turn(chat) -> None:
    chat(TARGET_Q)
    assert chat("여자")["status"] == "clarify"
    chat("남자")
    assert chat.searched[1] == "남자"


def test_new_question_while_clarifying_starts_over(chat) -> None:
    chat(TARGET_Q)
    done = chat("시도별 혼인")
    assert _table(done) == "M1"
    assert chat.searched == [TARGET_Q, "시도별 혼인"]


def test_finished_session_does_not_treat_next_input_as_answer(chat) -> None:
    chat(TARGET_Q)
    chat("혼인 귀화자")
    assert _table(chat("시도별 혼인")) == "M1"
    assert chat.searched == [TARGET_Q, "시도별 혼인"]


def test_close_families_are_picked_without_asking(chat) -> None:
    first = chat("외국인 현황")
    assert first["status"] in ("ok", "partial_match")
    assert len(first["close_families"]) >= 2
    assert first["family"]["family_id"] == first["close_families"][0]["family_id"]
    assert chat.searched == ["외국인 현황"]


def test_sessions_do_not_mix(chat) -> None:
    assert chat(TARGET_Q, session="A")["status"] == "clarify"
    assert _table(chat("시도별 혼인", session="B")) == "M1"
    assert chat("혼인 귀화자", session="A")["table"]["tbl_id"].startswith("혼인 귀화자")


def test_exact_option_with_filler_word_confirms_member(monkeypatch) -> None:
    tables = se.prepare(
        [
            _t("N1", "한국인 이웃 수 - 마주치면 인사하는 사람", 2025, 2025, "FN",
               family_name="한국인 이웃 수", target="마주치면 인사하는 사람", sex="계"),
            _t("N2", "한국인 이웃 수 - 도와줄 수 있는 사람", 2025, 2025, "FN",
               family_name="한국인 이웃 수", target="도와줄 수 있는 사람", sex="계"),
        ]
    )  # fmt: skip
    slots = sl.empty_slots("한국인 이웃이 몇 명이나 있나")
    first = se.resolve(tables, slots, "FN")
    assert first["status"] == "clarify"
    state = {"status": "clarify", "family_id": "FN", "slots": first["slots"],
             "asked": first["clarify_axes"], "clarify_turns": 0}  # fmt: skip
    done = dl.follow_up(tables, state, "마주치면 인사하는 사람")
    assert done["status"] in ("ok", "partial_match") and done["table"]["tbl_id"] == "N1"
