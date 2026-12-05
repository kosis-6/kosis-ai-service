import asyncio

import pytest

from app.services.calculation.plans import plan_maker


def done(label, table="DT_1B8000H", item="T10", route="dict"):
    return {"op": "get", "indicator": 0, "label": label, "table": table, "item": item,
            "bind": {"route": route}}  # fmt: skip


def failed(label, **bind):
    return {"op": "get", "indicator": 1, "label": label,
            "bind": {"route": "search_llm", "reason": "not_in_dict", **bind}}  # fmt: skip


COMBINE = {"op": "combine", "a": 0, "b": 1, "how": "ratio"}


def test_all_bound_is_ok():
    out = plan_maker.finish({"steps": [done("출생아 수"), done("사망자 수"), COMBINE]})
    assert (out["status"], out["failed"], out["usable"]) == ("ok", [], [0, 1, 2])


def test_population_path_counts_as_bound():
    population = {"op": "get", "indicator": 0, "label": "총인구",
                  "bind": {"route": "dict_population"}}  # fmt: skip
    assert plan_maker.finish({"steps": [population]})["status"] == "ok"


def test_one_failed_indicator_is_partial():
    out = plan_maker.finish(
        {"steps": [done("출생아 수"), failed("유학생 수", cannot="period_unsupported"), COMBINE]}
    )
    assert out["status"] == "partial"
    assert out["usable"] == [0]
    assert out["failed"] == [
        {"step": 1, "indicator": "유학생 수", "reason": "period_unsupported",
         "detail": {"reason": "not_in_dict"}}
    ]  # fmt: skip


def test_steps_after_a_failed_step_are_not_usable():
    steps = [
        failed("유학생 수", cannot="no_table"),
        {"op": "rank", "of": 0, "top": 3},
        done("출생아 수") | {"regions": {"from_step": 1}},
        done("사망자 수"),
    ]
    out = plan_maker.finish({"steps": steps, "answer": {"step": 2}})
    assert out["usable"] == [3]
    assert out["status"] == "partial"


def test_answer_step_not_using_failed_step_is_ok():
    out = plan_maker.finish(
        {"steps": [done("출생아 수"), failed("유학생 수")], "answer": {"step": 0}}
    )
    assert out["status"] == "ok"
    assert [f["step"] for f in out["failed"]] == [1]


@pytest.mark.parametrize(
    ("bind", "reason"),
    [
        ({"cannot": "period_unsupported"}, "period_unsupported"),
        (
            {"cannot": "category_unsupported", "problems": ["시도 단위까지만"]},
            "category_unsupported",
        ),
        ({"cannot": "no_table"}, "no_table"),
        ({"error": "not_json"}, "plan_failed"),
        ({}, "plan_failed"),
    ],
)
def test_nothing_usable_is_cannot_with_reason(bind, reason):
    out = plan_maker.finish({"steps": [failed("유학생 수", **bind)]})
    assert (out["status"], out["reason"]) == ("cannot", reason)
    assert out["reason"] in plan_maker.REASONS


def test_make_plan_logs_scores_picks_and_final(monkeypatch: pytest.MonkeyPatch):
    def bind_plan(plan, targets, parsed):
        return {**plan, "steps": [done("출생아 수"), failed("유학생 수")]}, []

    async def bind_search(plan, targets, parsed, question):
        steps = [plan["steps"][0], done("유학생 수", "T_STUDENT", "T1", "search_llm")]
        log = [{"step": 1, "candidates": [["T_STUDENT", 0.82]], "raw": [{}], "picked": {}}]
        return {**plan, "steps": steps}, log

    monkeypatch.setattr(plan_maker.plan_binding, "bind_plan", bind_plan)
    monkeypatch.setattr(plan_maker.plan_search_binding, "bind_search", bind_search)
    trace: dict = {}
    out = asyncio.run(plan_maker.make_plan({"steps": []}, [], {}, "질문", trace))
    assert out["status"] == "ok"
    log = trace["plan_binding"]
    assert log["search_scores"] == [{"step": 1, "candidates": [["T_STUDENT", 0.82]]}]
    assert log["picked"] == [
        {"step": 0, "indicator": "출생아 수", "route": "dict", "table": "DT_1B8000H",
         "item": "T10"},
        {"step": 1, "indicator": "유학생 수", "route": "search_llm", "table": "T_STUDENT",
         "item": "T1"},
    ]  # fmt: skip
    assert log["final"] is out


@pytest.mark.parametrize(
    ("step", "named"),
    [
        ({"op": "combine", "a": 0, "b": 1, "how": "ratio", "scale": 100},
         {"numerator": 0, "denominator": 1}),
        ({"op": "combine", "a": 2, "b": 0, "how": "diff"}, {"base": 0}),
        ({"op": "combine", "a": 0, "b": 1, "how": "which_larger"}, {"base": 1}),
        ({"op": "change", "of": 0, "from": "latest-5", "to": "latest", "how": "rate"},
         {"base": "latest-5"}),
        ({"op": "filter", "of": 0, "cond": {"above": "전국"}}, {"base": "전국"}),
        ({"op": "filter", "of": 0, "cond": {"below": {"from_step": 1}}},
         {"base": {"from_step": 1}}),
    ],
    ids=["비율", "차이", "큰쪽", "변화", "전국보다", "앞단계값보다"],
)  # fmt: skip
def test_roles_are_named(step, named):
    out = plan_maker.name_roles({"steps": [step]})["steps"][0]
    assert out == {**step, **named}


@pytest.mark.parametrize(
    "step",
    [
        {"op": "combine", "a": 0, "b": 1, "how": "sum"},
        {"op": "filter", "of": 0, "cond": {"ge": 10}},
        {"op": "rank", "of": 0, "top": 3},
    ],
)
def test_steps_without_base_are_unchanged(step):
    assert plan_maker.name_roles({"steps": [step]})["steps"][0] == step


def test_name_roles_does_not_change_input():
    plan = {"steps": [{"op": "combine", "a": 0, "b": 1, "how": "ratio"}], "answer": {"step": 0}}
    named = plan_maker.name_roles(plan)
    assert "numerator" not in plan["steps"][0]
    assert named["answer"] == {"step": 0}


def searched(route):
    return {"steps": [{"op": "get", "indicator": 0, "bind": {"route": route}}]}


def test_fill_candidates_searches_only_search_steps(monkeypatch: pytest.MonkeyPatch):
    asked = []

    async def search(question):
        asked.append(question)
        return [{"tbl_id": "T_STUDENT", "score": 0.8}]

    monkeypatch.setattr(plan_maker, "search_candidates", search)
    target = {"span": "유학생 수", "dict": None, "question": "2024년 부산 유학생 수"}
    out = asyncio.run(plan_maker.fill_candidates(searched("search"), [target], "질문"))
    assert out[0]["candidates"] == [{"tbl_id": "T_STUDENT", "score": 0.8}]
    assert asked == ["2024년 부산 유학생 수"]
    assert "candidates" not in target

    asyncio.run(plan_maker.fill_candidates(searched("dict"), [target], "질문"))
    has = {**target, "candidates": [{"tbl_id": "T_OLD"}]}
    kept = asyncio.run(plan_maker.fill_candidates(searched("search"), [has], "질문"))
    assert kept[0]["candidates"] == [{"tbl_id": "T_OLD"}]
    assert asked == ["2024년 부산 유학생 수"]


def test_search_candidates_merges_targets_in_scope(monkeypatch: pytest.MonkeyPatch):
    sessions = []

    async def find_tables(question, session_id, selections, user_id):
        sessions.append(session_id)
        return {"handoff": {"targets": [
            {"scope": "in", "candidates": [{"tbl_id": "A"}, {"tbl_id": "B"}]},
            {"scope": "out", "candidates": [{"tbl_id": "X"}]},
            {"candidates": [{"tbl_id": "B"}, {"tbl_id": "C"}]},
        ]}}  # fmt: skip

    monkeypatch.setattr(plan_maker.table_guide, "find_tables", find_tables)
    got = asyncio.run(plan_maker.search_candidates("질문"))
    assert [c["tbl_id"] for c in got] == ["A", "B", "C"]
    asyncio.run(plan_maker.search_candidates("질문"))
    assert len(set(sessions)) == 2
