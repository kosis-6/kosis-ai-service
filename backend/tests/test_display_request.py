"""숫자 표시 요청(소수 N자리 · 만 명 단위)을 답 첫머리에 반영"""

import pytest

from app.services import display


@pytest.mark.parametrize(
    ("question", "want"),
    [
        ("소수점 두자리까지 계산해줘", {"decimals": 2}),
        ("소수 셋째 자리까지", {"decimals": 3}),
        ("소수점 아래 1자리로", {"decimals": 1}),
        ("만 명 단위로 보여 줘", {"scale": "만"}),
        ("서울 인구", {}),
    ],
)
def test_requested(question, want) -> None:
    assert display.requested(question) == want


def _res(result: dict) -> dict:
    return {"status": "ok", "answer": "원래 답", "result": {"status": "ok", **result}}


def test_computed_ratio_is_recomputed_from_operands() -> None:
    res = _res(
        {
            "indicator": "고령인구 비율",
            "region": "전국",
            "year": 2024,
            "unit": "%",
            "value": 20.03,
            "kind": "ratio",
            "operands": [{"value": 1, "unit": "명"}, {"value": 3, "unit": "명"}],
        }
    )
    assert display.apply(res, "소수점 네 자리까지")
    assert res["answer"].startswith(
        "요청하신 표시로 (소수 4자리): 2024년 전국 고령인구 비율 33.3333%."
    )
    assert res["answer"].endswith("원래 답")


def test_published_value_is_not_made_more_precise() -> None:
    res = _res(
        {"indicator": "고령인구 비율", "region": "전국", "year": 2028, "unit": "%", "value": 23.6}
    )
    assert display.apply(res, "소수점 두자리까지")
    first = res["answer"].split("\n")[0]
    assert "공표 값이 23.6%(소수 1자리)까지라" in first
    assert "23.60" not in res["answer"]


def test_scale_for_counts_and_untouched_without_request() -> None:
    res = _res(
        {"indicator": "총인구", "region": "서울", "year": 2024, "unit": "명", "value": 9_331_828}
    )
    assert display.apply(res, "만 명 단위로")
    assert "약 933.2만 명" in res["answer"].split("\n")[0]
    other = _res({"indicator": "총인구", "unit": "명", "value": 1})
    assert not display.apply(other, "서울 인구")
    assert other["answer"] == "원래 답"


def test_region_compare_values_are_each_shown() -> None:
    res = _res(
        {
            "indicator": "1인 가구 수",
            "year": 2025,
            "unit": "가구",
            "values": [
                {"region": "경상남도", "value": 515_676},
                {"region": "경상북도", "value": 466_174},
            ],
        }
    )
    assert display.apply(res, "만 가구 단위로 보여줘")
    first = res["answer"].split("\n")[0]
    assert "2025년 경상남도 1인 가구 수 약 51.6만 가구" in first
    assert "2025년 경상북도 1인 가구 수 약 46.6만 가구" in first
