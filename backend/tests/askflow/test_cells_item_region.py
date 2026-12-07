"""칸 고르기 계약 검사: 지역 이름이 든 항목을 지역으로 착각 (cells.item_region_clash, 12/07)"""

from app.askflow.exec.catalog import Axis, Code
from app.askflow.nodes import cells


def _c(key, name):
    return Code(key, name, name, 1)


ITEMS = Axis(0, "항목", False, (_c(1, "전국-계"), _c(2, "전남-계"), _c(3, "서울-시부")))
REGION = Axis(1, "행정구역별(시도)", True, (_c(10, "전라남도"), _c(11, "서울특별시")))
SEX = Axis(2, "성별", False, (_c(20, "계"),))
BY_NAME = {"행정구역별(시도)": REGION, "성별": SEX}


def test_same_region_in_item_and_region_axis_is_flagged():
    why = cells.item_region_clash(ITEMS, 2, BY_NAME, {1: [10], 2: [20]})
    assert why and "'전국-계'" in why and cells.ITEM_OK in why
    assert cells.item_region_clash(ITEMS, 3, BY_NAME, {1: [11]})  # 서울특별시 + '서울-시부'


def test_whole_item_or_other_region_or_no_region_axis_is_fine():
    assert cells.item_region_clash(ITEMS, 1, BY_NAME, {1: [10]}) is None  # '전국-계'
    assert cells.item_region_clash(ITEMS, 2, BY_NAME, {1: [11]}) is None  # 서울 + '전남-계'
    assert cells.item_region_clash(ITEMS, 2, {"성별": SEX}, {2: [20]}) is None  # 지역 축 없음
    plain = Axis(0, "항목", False, (_c(5, "인구수"),))
    assert cells.item_region_clash(plain, 5, BY_NAME, {1: [10]}) is None  # 지역 이름 없는 항목


def test_short_names():
    assert {"전남", "전라남"} & cells._short("전라남도")  # noqa: SLF001
    assert "서울" in cells._short("서울특별시")  # noqa: SLF001
    assert "강원" in cells._short("강원특별자치도")  # noqa: SLF001
