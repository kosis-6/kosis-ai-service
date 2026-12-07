import asyncio

import pytest

from app.services.calculation.plans import plan_entry

BIRTHS = {"span": "출생아 수", "dict": None, "question": "출생아 수", "candidates": []}
DEATHS = {"span": "사망자 수", "dict": None, "question": "사망자 수", "candidates": []}


@pytest.fixture
def calls(monkeypatch: pytest.MonkeyPatch) -> dict:
    seen: dict = {"plan": None, "spans": None, "targets": None}

    async def plan(question, spans, parsed, record):
        seen["spans"] = spans
        return seen["plan"]

    async def make_plan(plan, targets, parsed, question, trace=None):
        seen["targets"], seen["made"] = targets, plan
        return {"status": "ok", "plan": plan, "failed": [], "usable": None}

    monkeypatch.setattr(plan_entry.plan_ops, "plan", plan)
    monkeypatch.setattr(plan_entry.plan_maker, "make_plan", make_plan)
    monkeypatch.setattr(plan_entry.plan_handoff, "to_handoff", lambda result, parsed: result)
    return seen


def run(targets, parsed=None, **kw):
    found = {"handoff": {"targets": targets}}
    return asyncio.run(plan_entry.plan_question("질문", parsed or {}, found, **kw))


def test_two_indicators_use_operation_plan_and_dictionary_names(calls):
    calls["plan"] = {"steps": [{"op": "get", "indicator": 0}, {"op": "get", "indicator": 1},
                               {"op": "combine", "a": 0, "b": 1, "how": "ratio"}]}  # fmt: skip
    trace: dict = {}
    out = run([BIRTHS, DEATHS], trace=trace)
    assert out["status"] == "ok"
    assert calls["spans"] == ["출생아 수", "사망자 수"]
    assert [t["dict"] for t in calls["targets"]] == ["출생아 수", "사망자 수"]
    assert trace["plan_entry"]["route"] == "plan"


def test_asked_regions_pin_all_regions_unless_ranked(calls):
    calls["plan"] = {"steps": [{"op": "get", "indicator": 0, "regions": "all"}]}
    run([BIRTHS], {"regions": ["부산"]})
    assert calls["made"]["steps"][0]["regions"] == ["부산"]
    calls["plan"] = {"steps": [{"op": "get", "indicator": 0, "regions": "all"},
                               {"op": "rank", "of": 0, "top": 3}]}  # fmt: skip
    run([BIRTHS], {"regions": ["부산"]})
    assert calls["made"]["steps"][0]["regions"] == "all"


def test_no_plan_with_one_region_falls_back_to_one_lookup(calls):
    trace: dict = {}
    run([{**BIRTHS, "span": None}], {"regions": ["부산"], "year": 2024, "indicator": "출생아 수"},
        trace=trace)  # fmt: skip
    assert trace["plan_entry"]["route"] == "single"
    assert calls["made"]["steps"] == [
        {"op": "get", "indicator": 0, "regions": ["부산"], "years": ["2024"]}
    ]
    assert calls["targets"][0]["span"] == "출생아 수"


def test_no_plan_with_two_regions_is_plan_failed(calls):
    out = run([BIRTHS], {"regions": ["부산", "대구"]})
    assert out == {"status": "cannot", "reason": "plan_failed", "failed": []}
    assert calls["targets"] is None


def test_no_indicator_found_is_no_table(calls):
    assert run([])["reason"] == "no_table"
    assert run([{**BIRTHS, "scope": "out"}])["reason"] == "no_table"


DIVORCE = {"span": None, "dict": None, "question": "2023년 서울 혼인 지속기간 20년 이상 이혼 건수",
           "candidates": []}  # fmt: skip


def test_condition_the_dictionary_cannot_split_goes_to_search(calls):
    calls["plan"] = {"steps": [{"op": "get", "indicator": 0}]}
    parsed = {"indicator": "이혼 건수", "unsupported_condition": "혼인 지속기간"}
    run([DIVORCE], parsed)
    assert calls["targets"][0]["dict"] is None
    assert calls["targets"][0]["span"] is None
    run([{**DIVORCE, "span": "이혼 건수", "dict": "이혼 건수"}], parsed)
    assert (calls["targets"][0]["span"], calls["targets"][0]["dict"]) == ("이혼 건수", None)


def test_condition_with_dynamic_spec_keeps_dictionary(calls):
    calls["plan"] = {"steps": [{"op": "get", "indicator": 0}]}
    parsed = {"indicator": "출생아 수", "unsupported_condition": "x", "dynamic_spec": {"name": "x"}}
    run([{**BIRTHS, "span": None}], parsed)
    assert calls["targets"][0]["dict"] == "출생아 수"


RATIO = {"op": "combine", "a": 0, "b": 1, "how": "ratio", "scale": 100}


def test_times_question_uses_plain_multiple():
    plan = {"steps": [{"op": "get"}, {"op": "get"}, dict(RATIO)]}
    fixed = plan_entry.times_scale("출생아 수는 사망자 수의 몇 배야?", plan)
    assert plan["steps"][2]["scale"] == 1
    assert fixed == ["step 2: scale 100 → 1 ('몇 배')"]


def test_share_question_keeps_percent_scale():
    plan = {"steps": [{"op": "get"}, {"op": "get"}, dict(RATIO)]}
    assert plan_entry.times_scale("출생아 수 대비 사망자 수 비율은?", plan) == []
    assert plan["steps"][2]["scale"] == 100


def test_share_question_becomes_percent():
    bare = {"op": "combine", "a": 1, "b": 0, "how": "ratio"}
    plan = {"steps": [{"op": "get"}, {"op": "get"}, bare]}
    fixed = plan_entry.share_scale("출생아 수 대비 사망자 수 비율은?", plan)
    assert (bare["scale"], bare["unit"]) == (100, "%")
    assert fixed == ["step 2: scale None → 100 ('비율')"]


def test_times_wins_over_share_and_filtered_share_is_kept():
    plan = {"steps": [{"op": "get"}, {"op": "get"}, dict(RATIO)]}
    assert plan_entry.share_scale("비율로 보면 몇 배야?", plan) == []
    kept = {"op": "combine", "a": 0, "b": 1, "how": "ratio", "scale": 1}
    plan = {"steps": [{"op": "get"}, {"op": "get"}, kept,
                      {"op": "filter", "of": 2, "cond": {"ge": 1.5}}]}  # fmt: skip
    assert plan_entry.share_scale("비율이 1.5 이상인 시도는?", plan) == []
    assert kept["scale"] == 1


def test_filtered_ratio_keeps_scale():
    plan = {"steps": [{"op": "get"}, {"op": "get"}, dict(RATIO),
                      {"op": "filter", "of": 2, "cond": {"ge": 150}}]}  # fmt: skip
    assert plan_entry.times_scale("몇 배 이상인 시도는?", plan) == []
    assert plan["steps"][2]["scale"] == 100


@pytest.mark.parametrize(
    ("span", "name"),
    [
        ("사망자 수", "사망자 수"),
        ("서울 사망자 수", "사망자 수"),
        ("부산의 출생아 수", "출생아 수"),
        ("서울 부산 출생아 수", "출생아 수"),
        ("남자 출생아 수", None),
        ("서울 외국인 가구 수", None),
    ],
)
def test_dict_name_drops_region_names(span, name):
    assert plan_entry.dict_name(span) == name
