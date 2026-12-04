"""묶어 부른 지역('수도권' · '충청도')을 한 덩어리로 계산하고, 덩어리끼리 견준다."""

import pytest

from app.services import qa
from app.services.qa import computing, grounding, grouped
from app.services.statistics import indicators, lookup

METRO = ["서울", "인천", "경기"]
METRO_SET = indicators.RegionSet("수도권", tuple(METRO))
pytestmark = pytest.mark.needs_data


def run(**q):
    base = {"type": "value", "indicator": "총인구", "regions": [], "year": 2024, "sex": "계"}
    return computing._compute({**base, **q})


def each(members, **q):
    return [run(regions=[m], **q) for m in members]


def test_units_need_a_sum_for_one_group():
    q = {"group": "수도권", "aggregate": "sum"}
    assert grouped.units(q, "value", METRO) == [METRO_SET]
    assert grouped.units({"group": "수도권"}, "value", METRO) == []
    assert grouped.units(q, "rank", METRO) == []


def test_city_list_is_not_one_place():
    q = {"group": "5대 광역시", "aggregate": "sum"}
    assert grouped.units(q, "value", qa.REGION_GROUPS["5대 광역시"]) == []


def test_count_of_a_group_is_the_sum():
    out = run(regions=METRO, group="수도권", aggregate="sum")
    assert out["status"] == "ok"
    assert out["region"] == "수도권"
    assert out["value"] == sum(r["value"] for r in each(METRO))
    assert out["notes"][0].endswith("의 합계")


def test_ratio_of_a_group_is_divided_again_not_averaged():
    """고령인구 비율: 지역 비율의 평균이 아니라 고령인구 합 ÷ 총인구 합."""
    out = run(indicator="고령인구 비율", regions=METRO, group="수도권", aggregate="sum")
    old = sum(r["value"] for r in each(METRO, ages=[[65, None]]))
    people = sum(r["value"] for r in each(METRO))
    assert out["value"] == pytest.approx(old / people * 100, abs=0.01)
    assert "합쳐 한 지역처럼 계산한 값" in out["notes"][0]


def test_median_age_of_a_group_is_taken_from_the_people_of_all():
    """중위연령은 지역의 값을 평균하지 않는다: 합친 사람들의 한가운데 나이."""
    out = run(indicator="중위연령", regions=METRO, group="수도권", aggregate="sum")
    ages = [r["value"] for r in each(METRO, indicator="중위연령")]
    assert out["status"] == "ok"
    assert min(ages) <= out["value"] <= max(ages)


def test_published_count_adds_up_and_published_rate_does_not():
    births = lookup.value(indicators.spec("출생아 수"), METRO_SET, 2024)
    parts = [lookup.value(indicators.spec("출생아 수"), m, 2024)["value"] for m in METRO]
    assert births["value"] == sum(parts)
    rate = lookup.value(indicators.spec("합계출산율"), METRO_SET, 2024)
    assert rate["status"] == "not_additive"


def test_rate_that_cannot_be_merged_is_answered_place_by_place():
    out = run(indicator="합계출산율", regions=METRO, group="수도권", aggregate="sum")
    assert out["status"] == "ok"
    assert len(out.get("values") or out.get("split") or []) == len(METRO)


def test_groups_are_compared_as_wholes():
    rest = qa.REGION_GROUPS["비수도권"]
    groups = [{"label": "수도권", "members": METRO}, {"label": "비수도권", "members": rest}]
    out = run(type="compare", regions=[*METRO, *rest], groups=groups)
    assert out["status"] == "ok"
    assert {v["region"] for v in out["values"]} == {"수도권", "비수도권"}
    assert sum(v["value"] for v in out["values"]) == run(regions=["전국"])["value"]
    assert out["highest"] == "수도권"


def test_trend_of_a_group_adds_every_year():
    q = {"start_year": 2022, "end_year": 2024, "year": None}
    groups = [{"label": "수도권", "members": METRO}]
    out = run(type="trend", regions=METRO, groups=groups, **q)
    parts = [run(type="trend", regions=[m], **q) for m in METRO]
    assert out["region"] == "수도권"
    assert [x["value"] for x in out["series"]] == [
        sum(p["series"][i]["value"] for p in parts) for i in range(len(out["series"]))
    ]


@pytest.mark.parametrize(
    ("question", "labels"),
    [
        ("충청도와 전라도 인구 비교", ["충청도", "전라도"]),
        ("수도권과 비수도권의 출생아 수", ["수도권", "비수도권"]),
        ("수도권 인구", ["수도권"]),
        ("서울 인구", []),
    ],
)
def test_groups_named_in_the_question(question, labels):
    assert [w for w, _ in grounding.said_groups(question)] == labels
