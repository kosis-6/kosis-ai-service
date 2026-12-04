"""한 분류 전체를 나눈 구성비: 합계 칸과 그 합계를 빠짐없이 나눈 칸을 값으로 가린다."""

from app.services.table_binding import dynamic_indicator as di
from app.services.table_binding import shares


def rows(*pairs):
    return [{"code": str(i), "label": label, "value": v} for i, (label, v) in enumerate(pairs)]


def test_total_and_the_parts_that_fill_it():
    table = rows(("합계", 100), ("1인", 40), ("2인", 35), ("3인 이상", 25))
    assert shares.partition(table) == ("0", ["1", "2", "3"])


def test_groups_are_opened_so_that_no_part_is_counted_twice():
    table = rows(("합계", 100), ("1세대", 60), ("부부", 45), ("기타", 15), ("2세대", 40))
    assert shares.partition(table) == ("0", ["2", "3", "4"])


def test_cells_that_do_not_add_up_are_not_shares():
    assert shares.partition(rows(("합계", 100), ("가", 40), ("나", 35))) is None


def test_too_many_parts_are_only_for_ordered_bands():
    names = [f"항목{'가나다라마바사아자차카타파하'[i]}" for i in range(14)]
    assert shares.partition(rows(("합계", 14), *((n, 1) for n in names))) is None
    bands = [(f"{i * 5}~{i * 5 + 4}세", 1) for i in range(14)]
    total, parts = shares.partition(rows(("합계", 14), *bands))
    assert (total, len(parts)) == ("0", 14)


def test_axis_is_the_one_the_question_named():
    item = di.Dim(0, "항목", {"a": "가구"})
    region = di.Dim(1, "행정구역별", {"00": "전국"})
    size = di.Dim(2, "가구원수별", {"0": "합계", "1": "1인"})
    dims = [item, region, size]
    assert shares.axis("가구원수별 가구 비율", dims, 1, "가구원수별 가구") is size
    assert shares.axis("가구 비율", dims, 1, "가구원수별 가구") is None


def test_items_can_be_the_axis_named_in_the_title():
    item = di.Dim(0, "항목", {"1": "1인", "2": "2인"})
    found = shares.axis("가구원수별 가구 비율", [item], None, "세대구성 및 가구원수별 가구")
    assert found is not None
    assert found.codes is item.codes
