import pytest

from app.services.retrieval import table_check
from app.services.table_binding import binding
from app.services.table_binding import dynamic_indicator as di
from app.services.table_binding.binding import Binding, Bound, Unbound
from app.services.table_binding.dynamic_indicator import Dim

DIMS = [
    Dim(0, "항목", {"T1": "출생아수(명)", "T2": "출생성비(명)"}),
    Dim(1, "다태아별", {"0": "계", "1": "단태아", "2": "쌍태아", "3": "삼태아 이상"}),
    Dim(2, "행정구역별", {"00": "전국"}),
]

# ------------------------------------------------------------------ 검사


@pytest.mark.parametrize(
    ("question", "unit", "ok"),
    [
        ("출생아 중 쌍둥이 비율은?", "명", False),
        ("쌍둥이 출생아는 몇 명?", "%", False),
        ("인구 천 명당 출생아 수는?", "명", False),
        ("쌍둥이 출생아는 몇 명?", "명", True),
        ("쌍둥이 비중은?", "%", True),
        ("출생아 추이", "%", True),  # 수를 묻는 말이 없으면 비율 단위도 맞다고 본다
        ("쌍둥이 비율은?", None, True),  # 단위를 모르면 참
    ],
)
def test_kind_ok(question: str, unit: str | None, ok: bool) -> None:
    assert table_check.kind_ok(question, unit) is ok


@pytest.fixture
def bound(monkeypatch: pytest.MonkeyPatch) -> dict:
    box: dict = {"b": None}
    monkeypatch.setattr(di, "schema", lambda tbl_id: (DIMS, 2, ""))
    monkeypatch.setattr(binding, "bind", lambda *a, **k: box["b"])
    return box


def test_bound_cells_that_differ_from_the_answer(bound: dict) -> None:
    """앞 답은 '쌍태아', 질문은 전체(계) → 칸 잇기만으로 다른 답"""
    bound["b"] = Binding("X", bound=[Bound("다태아별", "계", "total", 1, ["0"], ["계"])])
    c = table_check.check("X", "출생아 수", {}, used={(1, "2")})
    assert c.cells_ok and c.differs and c.cells
    c = table_check.check("X", "출생아 수", {}, used={(1, "0")})
    assert c.cells_ok and not c.differs and not c.cells


def test_value_cell_without_known_used_cells_counts_as_different(bound: dict) -> None:
    bound["b"] = Binding("X", bound=[Bound("word", "쌍태아", "value", 1, ["2"], ["쌍태아"])])
    assert table_check.check("X", "쌍둥이", {}).differs


def test_unbound_everyday_word_still_has_cells(bound: dict) -> None:
    """'세쌍둥이'는 글자로 안 닿지만 표에 고를 칸이 있다 → recell 여지 (cells_exist)"""
    bound["b"] = Binding("X", unbound=[Unbound("item", "세쌍둥이", "맞는 칸 없음")])
    c = table_check.check("X", "세쌍둥이 출생아", {})
    assert not c.cells_ok and c.cells_exist and c.cells and c.topic_ok


def test_missing_axis_has_no_cells(bound: dict) -> None:
    bound["b"] = Binding("X", unbound=[Unbound("sex", "여", "표에 성별 구분이 없음")])
    c = table_check.check("X", "여자 출생아", {})
    assert not c.cells_exist and not c.cells


def test_topic_left_unbound_does_not_fit(bound: dict) -> None:
    bound["b"] = Binding("X", unbound=[Unbound("topic", "혼인", "질문의 말과 맞는 칸이 없음")])
    c = table_check.check("X", "혼인 건수", {})
    assert not c.topic_ok and not c.fits
    assert c.as_trace()["fits"] is False
