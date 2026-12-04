from app.services.retrieval import llm_pick
from app.services.retrieval import search as se
from app.services.retrieval import slots as sl
from app.services.table_binding import dynamic_indicator as di
from tests.retrieval.test_search import _t


def test_class_values_text_shows_child_values() -> None:
    c = {
        "name": "장애유형별",
        "sample_values": ["합계"],
        "values": ["합계", "지체", "시각", "청각"],
    }
    assert llm_pick.class_values_text(c) == "합계, 지체, 시각, 청각"


def test_class_values_text_cuts_long_list() -> None:
    c = {"name": "성씨별", "sample_values": ["김"], "values": [f"성{i}" for i in range(20)]}
    assert llm_pick.class_values_text(c).endswith("성11 외 8개")


def test_class_values_text_falls_back_to_sample_values() -> None:
    assert llm_pick.class_values_text({"name": "x", "sample_values": ["a", "b"]}) == "a, b"


ITEMS = ["계", "단일 수단-계", "걸어서", "자전거", "승용차", "트럭", "버스", "통학차량"]


def test_items_named_in_the_question_are_shown_even_when_far_back() -> None:
    names = [*ITEMS, "고속버스", "전철지하철", "기차", "택시"]
    text = llm_pick.shown_names(names, 8, "지하철로 출근하는 사람 몇 명이야?")
    assert text == ", ".join([*ITEMS, "전철지하철"]) + " 외 3개"
    assert llm_pick.shown_names(names, 8) == ", ".join(ITEMS) + " 외 4개"


def test_items_sharing_more_words_with_the_question_come_first(monkeypatch) -> None:
    monkeypatch.setattr(llm_pick, "CAND_SAID", 1)
    names = [*ITEMS, "대학교-재학", "대학교-졸업", "고등학교-졸업"]
    assert "대학교-졸업 외 2개" in llm_pick.shown_names(names, 8, "2025년 대학교 졸업 인구")


def test_two_letter_overlap_inside_a_word_is_not_enough() -> None:
    assert llm_pick.said_score("통근·통학차량", "통학인구") == 0
    assert llm_pick.said_score("대학교-졸업", "대학교졸업인구") == 5


def _foreign(tbl_id: str, name: str, target: str | None) -> dict:
    return _t(tbl_id, name, 2015, 2024, tbl_id, target=target)


def test_review_does_not_move_to_a_table_without_the_asked_target(monkeypatch) -> None:
    here, other = se.prepare(
        [_foreign("A", "외국인-기타 외국인", "기타 외국인"), _foreign("B", "외국인주민 현황", None)]
    )
    cells = {"B": ["합계", "유학생"]}
    dims = [di.Dim(1, "구분", dict(enumerate(cells["B"])))]
    monkeypatch.setattr(di, "schema", lambda tbl_id: (dims, None, "시도"))
    slots = {**sl.empty_slots("2024년 기타 외국인 수"), "topic": "외국인", "target": "기타 외국인"}
    assert llm_pick.drops_target(slots, here, other)
    assert not llm_pick.drops_target(slots, None, other)
    assert not llm_pick.drops_target({**slots, "target": None}, here, other)
    dims[0] = di.Dim(1, "구분", {"1": "기타 외국인"})  # 검토가 고른 표의 칸에 그 대상이 있다
    assert not llm_pick.drops_target(slots, here, other)
