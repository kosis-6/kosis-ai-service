"""두 칸을 나눈 사전 지표(den_item_id)의 답에 분자 · 분모를 보여 준다 (11/25, 1인 가구 비율)"""

import pytest

from app.services.statistics import indicators, lookup


@pytest.mark.needs_data
def test_divided_lookup_value_carries_operands() -> None:
    res = lookup.value(indicators.spec("1인 가구 비율"), "전국", 2020)
    assert res["status"] == "ok" and res["unit"] == "%" and res["kind"] == "ratio"
    a, b = res["operands"]
    assert (a["label"], a["unit"]) == ("1인 가구", "가구") and (b["label"], b["unit"]) == (
        "일반가구",
        "가구",
    )
    assert (
        isinstance(a["value"], int) and isinstance(b["value"], int) and 0 < a["value"] < b["value"]
    )
    assert res["value"] == round(a["value"] / b["value"] * 100, 2)


@pytest.mark.needs_data
def test_plain_lookup_value_has_no_operands() -> None:
    res = lookup.value(indicators.spec("1인 가구 수"), "전국", 2020)
    assert res["status"] == "ok" and "operands" not in res


# 출처에 num_label · den_label 이 없으면 항목 코드('T2 ÷ T1')가 답에 그대로 보였다 (12/1)
CELLS = {
    ("DT_1MR2060", 0): {"T1": "내국인(18세이상)_계", "T2": "내국인_미혼"},
    ("DT_1PM0001", 0): {"T1": "내국인(15세이상)-계", "T2": "내국인-미혼"},
    ("DT_1B81A12", 0): {"T1": "총계"},
    ("DT_1B81A12", 1): {"0": "계", "3": "3아", "4": "4아이상"},
    ("DT_1B8000H", 0): {"T40": "혼인건수 (건)", "T50": "이혼건수 (건)"},
    ("DT_1B81A16", 0): {"T1": "총계", "T3": "혼인외의 자"},
    ("DT_1IN1503", 0): {"T00": "총인구(명)"},
    ("DT_1IN1503", 2): {"000": "계", "104": "65세이상"},
}


@pytest.fixture
def cells(monkeypatch: pytest.MonkeyPatch) -> None:
    def codes(tbl_id, dim_no):
        return {c: (i, n) for i, (c, n) in enumerate(CELLS[(tbl_id, dim_no)].items())}

    monkeypatch.setattr(lookup, "_codes", codes)


def labels(src: dict) -> list[tuple[str, str]]:
    return [(o["label"], o["unit"]) for o in lookup._operands(src, None, None)]


def test_operands_use_item_names_not_codes(cells) -> None:
    src = {"table": "DT_1MR2060", "item_id": "T2", "den_item_id": "T1"}
    assert labels(src) == [("내국인 미혼", "명"), ("내국인(18세이상)", "명")]


def test_operand_unit_comes_from_the_item_name(cells) -> None:
    src = {"table": "DT_1B8000H", "item_id": "T50", "den_item_id": "T40"}
    assert labels(src) == [("이혼건수", "건"), ("혼인건수", "건")]


def test_a_total_only_item_reads_as_whole(cells) -> None:
    src = {"table": "DT_1B81A16", "item_id": "T3", "den_item_id": "T1"}
    assert labels(src) == [("혼인외의 자", "명"), ("전체", "명")]


def test_same_item_split_by_a_filter_names_that_filter(cells) -> None:
    src = {
        "table": "DT_1IN1503",
        "item_id": "T00",
        "den_item_id": "T00",
        "filters": {"c2_id": "104"},
        "den_filters": {"c2_id": "000"},
    }
    assert labels(src) == [("총인구(65세이상)", "명"), ("총인구", "명")]


def test_hyphen_joined_item_names_read_as_words(cells) -> None:
    src = {"table": "DT_1PM0001", "item_id": "T2", "den_item_id": "T1"}
    assert labels(src) == [("내국인 미혼", "명"), ("내국인(15세이상)", "명")]


def test_a_total_item_narrowed_by_filters_shows_only_the_cells(cells) -> None:
    src = {
        "table": "DT_1B81A12",
        "item_id": "T1",
        "den_item_id": "T1",
        "filters": {"c1_id": ["3", "4"]},
        "den_filters": {"c1_id": "0"},
    }
    assert labels(src) == [("3아, 4아이상", "명"), ("전체", "명")]


def test_the_indicator_formula_names_the_operands(cells) -> None:
    """지표의 계산식이 있으면 그 이름을 쓰고, 단위는 표의 항목 이름에서 가져온다"""
    src = {"table": "DT_1B8000H", "item_id": "T50", "den_item_id": "T40"}
    got = lookup._operands(src, 88130, 240326, "같은 해 이혼 건수 ÷ 혼인 건수 × 100")
    assert [(o["label"], o["value"], o["unit"]) for o in got] == [
        ("같은 해 이혼 건수", 88130, "건"),
        ("혼인 건수", 240326, "건"),
    ]
    assert lookup._formula_names("A ÷ B ÷ C") == (None, None)
    assert lookup._formula_names("미혼 인구 ÷ 18세 이상 내국인 인구 × 1,000") == (
        "미혼 인구",
        "18세 이상 내국인 인구",
    )


def test_written_labels_and_unit_win_without_reading_the_table(monkeypatch) -> None:
    def no_read(*args):
        pytest.fail("이름이 적혀 있으면 표를 읽지 않는다")

    monkeypatch.setattr(lookup, "_codes", no_read)
    src = {
        "table": "DT_1JC1502",
        "item_id": "T1",
        "den_item_id": "T0",
        "num_label": "1인 가구",
        "den_label": "일반가구",
        "operand_unit": "가구",
    }
    assert labels(src) == [("1인 가구", "가구"), ("일반가구", "가구")]


def test_unloaded_table_falls_back_to_codes(monkeypatch) -> None:
    def missing(tbl_id, dim_no):
        raise lookup.StatsTableMissing("없음", tbl_id)

    monkeypatch.setattr(lookup, "_codes", missing)
    src = {"table": "DT_X", "item_id": "T2", "den_item_id": "T1"}
    assert labels(src) == [("T2", "명"), ("T1", "명")]
