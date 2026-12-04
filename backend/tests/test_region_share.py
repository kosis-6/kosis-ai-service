"""한 지역의 수가 더 큰 지역에서 차지하는 비중"""

import pytest

from app.services.qa import computing, region_share

pytestmark = pytest.mark.needs_data


def read(question, **over):
    parsed = {"type": "composition", "indicator": "총인구", "regions": [], "sex": "계", **over}
    region_share.read(question, parsed, lambda key, value, _: parsed.update({key: value}))
    return parsed


def places(parsed):
    share = parsed.get("region_share")
    return share and (share["base"]["label"], [p["label"] for p in share["parts"]])


@pytest.mark.parametrize(
    ("question", "base", "parts", "kind"),
    [
        ("서울 인구가 전국에서 차지하는 비중은?", "전국", ["서울"], "value"),
        ("수도권 인구가 전국에서 차지하는 비중은?", "전국", ["수도권"], "value"),
        ("경기도 인구는 전체의 몇 프로야?", "전국", ["경기도"], "value"),
        ("수도권 인구 중 서울 비중", "수도권", ["서울"], "value"),
        ("서울 인구 중 강남3구 비율", "서울", ["강남3구"], "value"),
        ("서울과 부산 인구가 전국에서 차지하는 비율", "전국", ["서울", "부산"], "compare"),
        ("수도권 비수도권 인구 비율", "전국", ["수도권", "비수도권"], "compare"),
        ("시도별 인구 비중", "전국", [], "rank"),
        ("서울 구별 인구 비중", "서울", [], "rank"),
    ],
)
def test_reads_the_whole_and_the_parts(question, base, parts, kind):
    parsed = read(question)
    assert places(parsed) == (base, parts)
    assert parsed["type"] == kind


@pytest.mark.parametrize(
    ("question", "over"),
    [
        ("서울 고령인구 비율은 전국 대비 높아?", {"indicator": "고령인구 비율"}),
        ("서울 강남구 여자 비율", {"grounded": False}),
        ("서울 인구는 전국 대비 몇 % 늘었어?", {}),
        ("부산 인구 중 강남3구 비율", {}),
        ("시도별 여자 비율", {"sex": "여"}),
        ("서울 장애인 인구가 전국에서 차지하는 비율", {"grounded": False}),
        ("서울 합계출산율이 전국에서 차지하는 비율", {"indicator": "합계출산율"}),
    ],
)
def test_other_ratios_are_left_alone(question, over):
    assert "region_share" not in read(question, **over)


def test_people_of_an_age_are_counted_not_their_ratio():
    """'서울 고령인구가 전국 고령인구에서 차지하는 비율': 65세 이상 사람 수끼리 나눈다"""
    parsed = read("서울 고령인구가 전국 고령인구에서 차지하는 비율", indicator="고령인구 비율")
    assert parsed["indicator"] == "총인구"
    assert parsed["ages"] == [[65, None]]


def test_count_named_in_the_question_wins_over_a_ratio():
    """'아이들 비중'을 유소년인구 비율로 읽어도 나눌 것은 출생아 수다"""
    parsed = read("전국 출생아 중 서울 아이들 비중은 얼마예요?", indicator="유소년인구 비율")
    assert parsed["indicator"] == "출생아 수"
    assert places(parsed) == ("전국", ["서울"])


def compute(question, **over):
    parsed = read(question, year=2024, **over)
    return computing._compute(parsed)


def people(region, **over):
    q = {"type": "value", "indicator": "총인구", "regions": [region], "year": 2024, "sex": "계"}
    return computing._compute({**q, **over})["value"]


def test_share_is_the_part_over_the_whole():
    out = compute("서울 인구가 전국에서 차지하는 비중은?")
    assert out["value"] == pytest.approx(people("서울") / people("전국") * 100, abs=0.01)
    assert [x["value"] for x in out["operands"]] == [people("서울"), people("전국")]
    assert out["unit"] == "%"


def test_shares_of_every_province_make_the_whole():
    out = compute("시도별 인구 비중")
    assert len(out["ranking"]) == 17
    assert sum(x["value"] for x in out["ranking"]) == pytest.approx(100, abs=0.1)


def test_shares_of_places_are_compared():
    out = compute("수도권 비수도권 인구 비율")
    assert sum(v["value"] for v in out["values"]) == pytest.approx(100, abs=0.02)
    assert out["gap_unit"] == "%p"


def test_share_over_years():
    parsed = read("서울 인구가 전국에서 차지하는 비중 추이", type="trend")
    out = computing._compute({**parsed, "start_year": 2022, "end_year": 2024})
    assert [x["year"] for x in out["series"]] == [2022, 2023, 2024]
    assert out["series"][-1]["value"] == pytest.approx(
        people("서울") / people("전국") * 100, abs=0.01
    )
    assert out["change"]["diff_unit"] == "%p"


SEOUL_IN_NATION = {
    "base": {"label": "전국", "members": ["전국"]},
    "parts": [{"label": "서울", "members": ["서울"]}],
}


def test_share_of_people_the_dictionary_does_not_count():
    question = "서울 장애인 인구가 전국에서 차지하는 비율은?"
    asked, counted, share = region_share.as_count(
        question, {"type": "value", "indicator": "장애인 인구", "regions": ["서울"]}
    )
    assert "장애인 인구" in asked
    assert "비율" not in asked  # 통계표에서는 수를 찾는다
    assert counted["indicator"] == "장애인 인구"
    assert set(counted["regions"]) == {"서울", "전국"}
    assert share["parts"][0]["members"] == ["서울"]


def test_share_from_the_values_of_a_table():
    values = [{"region": "전국", "value": 400}, {"region": "서울특별시", "value": 100}]
    table = {"status": "ok", "indicator": "장애인 수", "unit": "명", "year": 2025, "values": values}
    out = region_share.of_values(table, SEOUL_IN_NATION)
    assert (out["value"], out["unit"]) == (25.0, "%")
    assert [o["value"] for o in out["operands"]] == [100, 400]


def test_share_needs_every_value_and_a_count():
    values = [{"region": "서울특별시", "value": 100}]
    table = {"status": "ok", "indicator": "장애인 수", "unit": "명", "values": values}
    assert region_share.of_values(table, SEOUL_IN_NATION) is None
    values.append({"region": "전국", "value": 400})
    assert region_share.of_values({**table, "kind": "ratio"}, SEOUL_IN_NATION) is None
