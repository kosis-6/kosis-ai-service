import pytest

from app.services.language import agegroup


def test_not_even_one_child_is_zero_not_one() -> None:
    """(12/01) '한 명도 안 낳은' · '하나도 없는'은 1명이 아니라 0명이다"""
    from app.services.language import agegroup

    assert agegroup.child_counts("자녀를 한 명도 안 둔 가구") == {(0, 0)}
    assert agegroup.child_counts("아이가 하나도 없는 부부") == {(0, 0)}
    assert agegroup.child_counts("자녀 한 명인 가구") == {(1, 1)}
    assert agegroup.child_counts("직원이 한 명도 없는 사업체") == set()  # 자녀 말이 없으면 아님


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("작년에 첫째 말고 둘째부터 태어난 아기 다 합치면", {(2, None)}),
        ("둘째 이상 출생아 수", {(2, None)}),
        ("셋째아 이상 비중", {(3, None)}),
        ("첫째 아이 출생아 수", {(1, 1)}),
        ("첫째 빼고 몇 명", {(2, None)}),
        ("둘째까지", {(1, 2)}),
        ("출생아 수", set()),
    ],
)
def test_birth_orders_in_question(text, expected) -> None:
    assert agegroup.birth_orders(text) == expected


@pytest.mark.parametrize(
    ("label", "expected"),
    [("2아", {(2, 2)}), ("8아이상", {(8, None)}), ("넷째아 이상", {(4, None)}),
     ("셋째아", {(3, 3)}), ("총계", set()), ("미상", set())],
)  # fmt: skip
def test_birth_orders_in_cell(label, expected) -> None:
    assert agegroup.birth_orders(label, cell=True) == expected
