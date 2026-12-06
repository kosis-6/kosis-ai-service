from datetime import date

from app.askflow.plan.validate import mentioned_years, validate

TODAY = date(2026, 12, 4)


def value(id_, kind="count", period=None, **extra):
    return {
        "id": id_,
        "measure": id_,
        "unit_kind": kind,
        "region": {"names": ["서울특별시"]},
        "period": period or {"kind": "latest"},
        **extra,
    }


def plan(values, steps, show):
    return {
        "restated": "q",
        "shape": "value",
        "status": "ready",
        "values": values,
        "steps": steps,
        "output": {"show": [{"from": s} for s in show]},
    }


def test_good_ratio_plan():
    p = plan(
        [value("old"), value("young")],
        [{"id": "s1", "op": "ratio", "in": ["old", "young"], "args": {"scale": 100}}],
        ["s1"],
    )
    assert validate(p, "서울 노령화지수", TODAY) == []


def test_sum_of_ratios_rejected():
    p = plan([value("r", "ratio")], [{"id": "s1", "op": "sum", "in": ["r"]}], ["s1"])
    assert any("더할 수 없음" in e for e in validate(p, "q", TODAY))


def test_plain_mean_of_ratio_rejected_weighted_ok():
    bad = plan([value("r", "ratio")], [{"id": "s1", "op": "mean", "in": ["r"]}], ["s1"])
    assert any("단순 평균 금지" in e for e in validate(bad, "q", TODAY))
    ok = plan(
        [value("r", "ratio"), value("w")],
        [{"id": "s1", "op": "mean", "in": ["r"], "args": {"weights": "w"}}],
        ["s1"],
    )
    assert validate(ok, "q", TODAY) == []


def test_pp_change_needs_ratio():
    p = plan([value("c")], [{"id": "s1", "op": "pp_change", "in": ["c"]}], ["s1"])
    assert any("pp_change" in e for e in validate(p, "q", TODAY))


def test_year_not_in_question_rejected():
    p = plan([value("v", period={"kind": "year", "year": 2025})], [], ["v"])
    errs = validate(p, "작년 출생아 수", TODAY)
    assert any("질문에 없는 연도 2025" in e for e in errs)


def test_year_in_question_ok_including_two_digit():
    p = plan([value("v", period={"kind": "year", "year": 1978})], [], ["v"])
    assert validate(p, "78년도에 결혼한 남자", TODAY) == []
    assert mentioned_years("2005년이랑 55년") == {2005, 1955}


def test_future_year_needs_projection():
    p = plan([value("v", period={"kind": "year", "year": 2050})], [], ["v"])
    assert any("미래 연도" in e for e in validate(p, "2050년 인구", TODAY))
    p2 = plan([value("v", period={"kind": "year", "year": 2050}, projection=True)], [], ["v"])
    assert validate(p2, "2050년 인구", TODAY) == []


def test_reference_must_be_earlier():
    p = plan(
        [value("a")],
        [{"id": "s1", "op": "sum", "in": ["s2"]}, {"id": "s2", "op": "sum", "in": ["a"]}],
        ["s2"],
    )
    assert any("앞에 없는 id" in e for e in validate(p, "q", TODAY))


def test_unknown_op_and_missing_arg():
    p = plan(
        [value("a")],
        [{"id": "s1", "op": "magic", "in": ["a"]}, {"id": "s2", "op": "top_n", "in": ["a"]}],
        ["s2"],
    )
    errs = validate(p, "q", TODAY)
    assert any("연산 목록에 없음" in e for e in errs) and any("'n' 필요" in e for e in errs)


def test_filter_conditions_and_classify():
    p = plan(
        [value("r", "ratio")],
        [
            {
                "id": "s1",
                "op": "filter",
                "in": ["r"],
                "args": {"conditions": [{"gt": 3}, {"le": 9}]},
            },
            {
                "id": "s2",
                "op": "classify",
                "in": ["r"],
                "args": {"thresholds": [7, 14, 20], "labels": ["a", "b", "c", "d"]},
            },
        ],
        ["s1", "s2"],
    )
    assert validate(p, "q", TODAY) == []
    bad = plan(
        [value("r", "ratio")],
        [
            {
                "id": "s1",
                "op": "classify",
                "in": ["r"],
                "args": {"thresholds": [14, 7], "labels": ["a", "b", "c"]},
            }
        ],
        ["s1"],
    )
    assert validate(bad, "q", TODAY)


def test_limits_and_digits():
    many = [value(f"v{i}") for i in range(13)]
    assert any("values는 12개까지" in e for e in validate(plan(many, [], ["v0"]), "q", TODAY))
    p = plan([value("v")], [], ["v"])
    p["output"]["user_digits"] = 9
    assert any("user_digits" in e for e in validate(p, "q", TODAY))


def test_clarify_plan_needs_ask():
    assert validate(
        {"shape": "value", "status": "clarify", "clarify": {"kind": "region"}}, "q", TODAY
    )
    ok = {
        "shape": "value",
        "status": "clarify",
        "clarify": {"kind": "metric_definition", "ask": "이렇게 계산할까요?"},
    }
    assert validate(ok, "q", TODAY) == []


def test_change_args_year_checked():
    p = plan(
        [value("r", "ratio", period={"kind": "last_n_years", "n": 5})],
        [
            {
                "id": "s1",
                "op": "pp_change",
                "in": ["r"],
                "args": {"from": {"kind": "year", "year": 2020}},
            }
        ],
        ["s1"],
    )
    assert any("steps[0].args.from" in e and "2020" in e for e in validate(p, "최근 5년", TODAY))


def test_list_args_must_be_lists():
    p = plan(
        [value("a", "ratio"), value("b", "ratio")],
        [
            {
                "id": "s1",
                "op": "compare_pairs_direction",
                "in": ["a", "b"],
                "args": {"pair_on": "년생"},
            }
        ],
        ["s1"],
    )
    assert any("pair_on는 목록" in e for e in validate(p, "q", TODAY))


def test_table_must_be_picked_or_candidate():
    p = plan([value("a", table="T_PICK"), value("b", table="T_NEXT")], [], ["a", "b"])
    assert validate(p, "q", TODAY, tables={"T_PICK", "T_NEXT"}) == []
    p = plan([value("a", table="T_MADE_UP")], [], ["a"])
    errors = validate(p, "q", TODAY, tables={"T_PICK"})
    assert any("T_MADE_UP" in e for e in errors)
    assert validate(p, "q", TODAY) == []  # 표 목록을 안 주면 보지 않음


def test_top_n_on_rank_numbers_rejected():
    p = plan(
        [value("v")],
        [
            {"id": "s1", "op": "rank", "in": ["v"]},
            {"id": "s2", "op": "top_n", "in": ["s1"], "args": {"n": 3}},
        ],
        ["s2"],
    )
    assert any("순위 번호" in e for e in validate(p, "q", TODAY))


def test_two_point_change_with_same_period_is_rejected():
    """이전 · 나중 값을 둘 다 latest 로 적으면 증감이 늘 0 (12/06 세진 결정 · 8003 실측)"""
    from datetime import date

    from app.askflow.plan.validate import validate

    v = {"measure": "아동 인구", "unit_kind": "count", "region": {"names": ["춘천시"]}}
    plan = {
        "restated": "x", "shape": "value", "status": "ready", "clarify": None, "assumptions": [],
        "values": [{**v, "id": "prev", "period": {"kind": "latest"}},
                   {**v, "id": "cur", "period": {"kind": "latest"}}],
        "steps": [{"id": "s1", "op": "change", "in": ["prev", "cur"], "args": {}}],
        "output": {"show": [{"from": "s1", "label": "x"}]},
    }  # fmt: skip
    errs = validate(plan, "춘천 어린이 인구 변화량은?", date(2026, 12, 6))
    assert any("시점이 같은 꼴" in e for e in errs)
    plan["values"][0]["period"] = {"kind": "years_ago", "n": 5}
    assert not any("시점이 같은 꼴" in e for e in validate(plan, "q", date(2026, 12, 6)))


def test_reduce_without_over_on_multi_period_value_is_rejected():
    """연도별 값을 over 없이 sum 하면 연도까지 합쳐진다 (12/07 8003: 6개 연도 → 317,873명 하나)"""
    from app.askflow.plan.validate import _reduce_period_errors

    v = [{"id": "kids", "period": [{"kind": "last_n_years", "n": 5}, {"kind": "latest"}]}]
    step = {"id": "s1", "op": "sum", "in": ["kids"], "args": {}}
    assert _reduce_period_errors(step, 0, v)
    assert not _reduce_period_errors({**step, "args": {"over": "period"}}, 0, v)
    one = [{"id": "kids", "period": {"kind": "latest"}}]
    assert not _reduce_period_errors(step, 0, one)
