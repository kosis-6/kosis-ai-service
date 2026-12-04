"""남녀로 나눈 답: 지역별 순위 · 연령대별 인구(인구 피라미드)와 그렇게 바꾸는 이어 묻기"""

import pytest

from app.services import qa
from app.services.ask import ask_session as s
from app.services.ask import conditions as ask_conditions
from app.services.presentation import charts
from app.services.review import answer_judge

pytestmark = pytest.mark.needs_data


def test_age_bands_by_sex_add_up_to_the_population() -> None:
    q = {"type": "composition", "by": "age_sex", "indicator": "총인구", "regions": ["서울"]}
    result = qa.compute({**q, "year": 2024, "sex": "계"})
    men, women = result["split"]
    assert [men["sex"], women["sex"]] == ["남", "여"] and len(men["parts"]) == 21
    for part in (men, women):
        total = qa.compute({**q, "type": "value", "by": None, "year": 2024, "sex": part["sex"]})
        assert sum(x["count"] for x in part["parts"]) == part["total"] == total["value"]
    said = qa.summary(result)
    assert f"남자 {men['total']:,}명" in said and f"여자 {women['total']:,}명" in said
    lines = qa.render(result).splitlines()
    assert lines[0] == "서울특별시 2024년 연령대별 남녀 인구"
    assert len([x for x in lines if x.startswith("- ")]) == 21


def test_age_bands_count_people_instead_of_three_shares() -> None:
    q = {"type": "composition", "indicator": "총인구", "regions": ["서울"], "year": 2024}
    both = qa.compute({**q, "by": "age", "age_step": 5, "sex": "계"})
    men, women = qa.compute({**q, "by": "age_sex", "sex": "계"})["split"]
    assert [x["count"] for x in both["parts"]] == [
        m["count"] + w["count"] for m, w in zip(men["parts"], women["parts"], strict=True)
    ]
    most = max(both["parts"], key=lambda x: x["count"])
    assert f"가장 많은 연령대는 {most['label']}({most['count']:,}명" in qa.summary(both)
    chart = charts.build(both)
    assert (chart["type"], chart["category"], chart["unit"]) == ("bar", "연령대", "명")
    assert [r["label"] for r in chart["rows"]] == [x["label"] for x in both["parts"]]


def test_age_bands_say_which_region_and_year_they_show() -> None:
    q = {"type": "composition", "indicator": "총인구", "sex": "계", "year": 2024, "age_step": 5}
    for by in ("age", "age_sex"):
        one = qa.compute({**q, "by": by, "regions": ["서울"]})
        assert "한 해씩" not in qa.render(one)
        for more in (
            {"regions": ["서울", "부산"]},
            {"regions": ["서울"], "years_said": [2020, 2024]},
            {"regions": ["서울"], "start_year": 2020, "end_year": 2024},
        ):
            result = qa.compute({**q, "by": by, **more})
            assert "지역 하나 · 한 해씩 보입니다 (서울특별시 2024년)" in qa.render(result)
            assert "조건 누락 · 기간 오류 아님" in answer_judge.describe(result)


def test_an_age_after_age_bands_asks_that_age() -> None:
    bands = _answered(type="composition", by="age", age_step=5, regions=["서울특별시"])
    c, _ = ask_conditions.apply_changes(bands["conditions"], {"ages": [[20, 29]]})
    assert (c["type"], c["by"], c["split_sex"]) == ("value", None, False) and "age_step" not in c
    assert "20대 인구" in qa.summary(qa.compute(c))
    pyramid = _answered(type="composition", by="age_sex", regions=["서울특별시"])
    c, _ = ask_conditions.apply_changes(pyramid["conditions"], {"ages": [[20, 29]]})
    assert [p["sex"] for p in qa.compute(c)["split"]] == ["남", "여"]


def test_region_list_by_sex_is_ranked_for_each_sex() -> None:
    q = {"type": "rank", "indicator": "총인구", "level": "시도", "regions": [], "sex": "계"}
    result = qa.compute({**q, "year": 2024, "split_sex": True})
    assert [p["sex"] for p in result["split"]] == ["남", "여"]
    text = qa.render(result)
    assert "2024년 남성 총인구 시도 순위" in text and "2024년 여성 총인구 시도 순위" in text


def _answered(chart: dict | None = None, **conditions) -> dict:
    base = {"type": "rank", "indicator": "총인구", "regions": [], "year": 2025, "sex": "계"}
    return {"conditions": {**base, **conditions}, "last": {"answer": "답", "chart": chart}}


@pytest.mark.parametrize(
    "question",
    [
        "남녀로 나눠줘",
        "남녀 묶음 막대그래프로 보여줘",
        "성별로 나눠서 누적 막대로",
        "남녀별로 비교해줘",
    ],
)
def test_split_by_sex_recomputes_the_last_answer(question) -> None:
    state = _answered({"type": "bar", "rows": []})
    changes = s.sex_view_changes(question, state)
    assert changes == {"split_sex": True}
    conditions, changed = ask_conditions.apply_changes(state["conditions"], changes)
    assert conditions["split_sex"] and conditions["type"] == "rank" and changed == {"sex"}


@pytest.mark.parametrize(
    ("question", "state"),
    [
        ("남녀로 나눠줘", _answered({"type": "group", "rows": []})),  # 이미 나눔
        ("남녀로 나눠줘", _answered(split_sex=True)),
        ("남녀로 나눠줘", _answered(indicator="성비")),  # 남녀로 나눌 수 없는 지표
        ("남녀로 나눠줘", _answered(indicator="사망자 수")),  # 사전 표에 성별 구분이 없음
        ("남자만 보여줘", _answered()),
        ("2020년 남녀로 나눠줘", _answered()),  # 다른 조건이 있으면 변경 추출이 읽는다
        ("인구 피라미드로 보여줘", _answered(indicator="출생아 수")),
        ("인구 피라미드로 보여줘", _answered({"type": "pyramid", "rows": []})),
    ],
)
def test_split_by_sex_leaves_other_requests(question, state) -> None:
    assert s.sex_view_changes(question, state) is None


@pytest.mark.parametrize(
    ("question", "level", "sido"),
    [
        ("시도별로 남녀 비교해줘", "시도", None),
        ("구별로 남녀 나눠서 누적 막대로 보여줘", "시군구", "서울특별시"),
    ],
)
def test_regions_and_sexes_together_keep_the_last_indicator(question, level, sido) -> None:
    for last in (
        _answered(type="value", regions=["서울특별시"]),
        _answered({"type": "pyramid"}, type="composition", by="age_sex", regions=["서울특별시"]),
    ):
        changes = s.sex_view_changes(question, last)
        c, _ = ask_conditions.apply_changes(last["conditions"], changes)
        assert (c["type"], c["level"], c["sido"], c["regions"]) == ("rank", level, sido, [])
        assert c["split_sex"] and c["indicator"] == "총인구"
        result = qa.compute(c)
        assert [p["sex"] for p in result["split"]] == ["남", "여"] and result["split"][0]["ranking"]


def test_regions_and_sexes_of_an_indicator_without_sexes_ask_the_whole_question() -> None:
    last = _answered(type="value", regions=["서울특별시"], indicator="사망자 수")
    question = "시도별로 남녀 비교해줘"
    assert s.sex_view_changes(question, last) is None
    assert s.sex_split_question(question, last) == "2025년 시도별 남녀 사망자 수 순위"


def test_pyramid_request_turns_the_last_population_answer_into_age_bands() -> None:
    state = _answered(type="value", regions=["서울특별시"])
    conditions, _ = ask_conditions.apply_changes(
        state["conditions"], s.sex_view_changes("인구 피라미드로 보여줘", state)
    )
    assert (conditions["type"], conditions["by"]) == ("composition", "age_sex")
    assert conditions["regions"] == ["서울특별시"]
    nation = s.sex_view_changes("인구 피라미드로 보여줘", _answered())
    assert nation["regions"] == {"op": "set", "value": ["전국"]}


def test_one_sex_after_a_split_drops_the_split() -> None:
    conditions, _ = ask_conditions.apply_changes(
        _answered(split_sex=True)["conditions"], {"sex": "여"}
    )
    assert conditions["sex"] == "여" and not conditions.get("split_sex")
    pyramid = _answered(type="composition", by="age_sex", regions=["서울특별시"])["conditions"]
    conditions, _ = ask_conditions.apply_changes(pyramid, {"sex": "남"})
    assert (conditions["by"], conditions["sex"], conditions["age_step"]) == ("age", "남", 5)
    conditions, _ = ask_conditions.apply_changes(conditions, {"type": "composition"})
    assert "age_step" not in conditions  # '구성비로 보여줘'는 세 연령층의 비중


@pytest.mark.parametrize(
    ("conditions", "asked"),
    [
        ({"indicator": "사망자 수"}, "2025년 시도별 남녀 사망자 수 순위"),
        (
            {"indicator": "사망자 수", "type": "value", "regions": ["서울특별시"]},
            "2025년 서울특별시 남녀 사망자 수",
        ),
        ({"indicator": "총인구"}, None),  # 사전으로 나눌 수 있으면 조건만 바꾼다
        ({"indicator": "성비"}, None),
    ],
)
def test_split_without_sexes_in_the_dictionary_asks_the_whole_question(conditions, asked) -> None:
    """앞 조건 없이 '남녀로 나눠줘'만 새 질문으로 넘기면 엉뚱한 통계를 찾는다"""
    assert s.sex_split_question("남녀로 나눠줘", _answered(**conditions)) == asked


DEATHS = {
    "name": "사망자 수",
    "kind": "count",
    "unit": "명",
    "method": "lookup",
    "dynamic": True,
    "fixed": {},
    "formula": "KOSIS 공표 값 (성별 계)",
    "sources": [
        {
            "level": "시도",
            "table": "DT_1B80A11",
            "item_id": "T2",
            "by_sex": {
                "계": {"filters": {"c2_id": "0"}},
                "남": {"filters": {"c2_id": "1"}},
                "여": {"filters": {"c2_id": "2"}},
            },
            "age_dim": "c3",
            "age_min": 0,
            "age_total": "1000",
        }
    ],
}


def test_table_cells_with_sexes_are_split_too() -> None:
    """사전 표에는 성별이 없고 찾은 통계표에 있는 지표"""
    state = _answered(indicator="사망자 수", dynamic_spec=DEATHS, level="시도")
    assert s.sex_view_changes("남녀로 나눠줘", state) == {"split_sex": True}
    whole = qa.compute(state["conditions"])
    result = qa.compute({**state["conditions"], "split_sex": True})
    men, women = ({r["region"]: r["value"] for r in p["ranking"]} for p in result["split"])
    for row in whole["ranking"]:
        assert men[row["region"]] + women[row["region"]] == row["value"]
    assert "성별 남 · 여" in qa.render(result) and "성별 계" not in qa.render(result)


def test_age_composition_is_split_by_sex_into_a_pyramid() -> None:
    state = _answered(type="composition", by="age", regions=["서울특별시"])
    changes = s.sex_view_changes("남녀로 나눠줘", state)
    conditions, _ = ask_conditions.apply_changes(state["conditions"], changes)
    assert (conditions["by"], conditions["regions"]) == ("age_sex", ["서울특별시"])


@pytest.mark.parametrize(
    ("question", "changes", "new"),
    [
        ("2025년 시도별 남녀 인구 비교해줘", {"type": "compare", "sex": "남"}, True),
        ("시도별 인구는?", {"type": "compare"}, True),
        ("남녀 인구 추이는?", {"type": "trend"}, True),
        ("시도별 인구는?", {"type": "rank", "level": "시도"}, False),
        ("남녀 합쳐서 인구는?", {"type": "value"}, False),
        ("서울은?", {"regions": {"op": "set", "value": ["서울"]}}, False),
    ],
)
def test_split_words_lost_by_the_change_are_read_as_a_new_question(question, changes, new) -> None:
    assert s.asks_new_view(question, changes) is new
