"""12/09: 같은 지표를 지역 · 시점만 달리 읽는 값은 한 표에 모두 있으면 그 표에서 (GCP '서울 · 대구
고령인구 비율 비교'에서 서울은 주민등록 표, 대구는 읍면동 인구 표). 한 표에 없으면 그대로 + 주의."""

from app.agent import integrated
from app.askflow.nodes import cells
from app.askflow.nodes.plan import mixed_table_errors


def _v(vid, measure, region, table, unit_kind="count"):
    return {
        "id": vid,
        "measure": measure,
        "unit_kind": unit_kind,
        "region": {"names": [region]},
        "table": table,
    }


PLAN = {
    "status": "ready",
    "values": [
        _v("seoul_old", "65세 이상 인구", "서울특별시", "B"),
        _v("seoul_all", "총인구", "서울특별시", "B"),
        _v("daegu_old", "65세 이상 인구", "대구광역시", "A"),
        _v("daegu_all", "총인구", "대구광역시", "A"),
    ],
    "steps": [
        {"id": "s1", "op": "ratio", "in": ["seoul_old", "seoul_all"], "args": {"scale": 100}},
        {"id": "s2", "op": "ratio", "in": ["daegu_old", "daegu_all"], "args": {"scale": 100}},
    ],
}


def _x(table, tentative=False):
    return {"table": table, "tentative": tentative, "changed": None}


def test_groups_join_ratio_partners():
    assert cells.compare_groups(PLAN) == [["seoul_old", "seoul_all", "daegu_old", "daegu_all"]]


def test_different_measures_not_grouped():
    plan = {
        "values": [_v("b", "출생아 수", "서울특별시", "A"), _v("d", "사망자 수", "서울특별시", "B")]
    }
    assert cells.compare_groups(plan) == []


def test_group_moves_to_table_with_all():
    ids = ["seoul_old", "seoul_all", "daegu_old", "daegu_all"]
    found = {"seoul_old": _x("B"), "seoul_all": _x("B"), "daegu_old": _x("A"), "daegu_all": _x("A")}
    seen = {"A": {i: _x("A") for i in ids}, "B": {i: _x("B") for i in ids[:2]}}
    log = cells.same_table_group(ids, found, seen, ("A", "B"))
    assert {found[i]["table"] for i in ids} == {"A"} and log[0]["table"] == "A"


def test_group_kept_with_notice_when_no_table_has_all():
    ids = ["seoul_old", "daegu_old"]
    found = {"seoul_old": _x("B"), "daegu_old": _x("A")}
    seen = {"A": {"daegu_old": _x("A")}, "B": {"seoul_old": _x("B")}}
    log = cells.same_table_group(ids, found, seen)
    assert found["seoul_old"]["table"] == "B" and found["daegu_old"]["table"] == "A"
    assert log[0]["notes"][0].startswith("주의: 같은 지표")


def test_group_not_moved_to_tentative_period():
    ids = ["a", "b"]
    found = {"a": _x("A"), "b": _x("B")}
    seen = {"C": {"a": _x("C", tentative=True), "b": _x("C")}}
    cells.same_table_group(ids, found, seen)
    assert found["a"]["table"] == "A"


def test_plan_check_asks_once_for_mixed_tables():
    errs = mixed_table_errors(PLAN)
    assert len(errs) == 2 and "서로 다른 표" in errs[0]
    same = {**PLAN, "values": [{**v, "table": "A"} for v in PLAN["values"]]}
    assert mixed_table_errors(same) == []


def test_earlier_refs_listed_for_agent():
    state = {
        "refs": {
            "S2#1": {"where": "서울 2021", "text": "16.5%"},
            "S5#1": {"where": "대구 2021", "text": "17.3%"},
        },
        "results": {"S2": {}},
    }
    lines = integrated._earlier_refs(state, "S2")
    assert lines and "S2#1 서울 2021 = 16.5%" in lines[0] and "그래프 가능" in lines[0]
    assert "그래프 불가" in integrated._earlier_refs(state, "S5")[0]


def test_group_age_check():
    said = "우리 동네 아이 비율 알려줘 강원도"
    bad = integrated.group_age_check("강원특별자치도 아이(유소년 인구, 0~14세) 비율", said)
    assert len(bad) == 2  # 0~14세 · 유소년
    assert integrated.group_age_check("강원특별자치도 아이 비율", said) == []
    assert (
        integrated.group_age_check("강원특별자치도 어린이(0~12세) 인구 비율", said) == []
    )  # 정의와 같으면 통과
    assert (
        integrated.group_age_check("서울 0~14세 인구", "서울 0~14세 인구 알려줘") == []
    )  # 사용자가 나이를 말함
    assert integrated.group_age_check("서울 10~19세 인구", "서울 10대 인구") == []
    assert integrated.group_age_check("서울 노인(65세 이상) 비율", "서울 노인 비율") == []
    assert integrated.group_age_check(
        "서울 청년(15~29세) 고용률", "서울 청년 고용률"
    )  # 청년은 19~34세
