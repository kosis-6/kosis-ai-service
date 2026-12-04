"""계산 계획 steps 의 스키마 · 정리 · 검증 · combine 호환 변환 (LLM 없음)."""

import pytest

from app.agent import plan_steps as ps
from app.prompts import plan as plan_prompt
from app.services.calculation import plan_exec as pe


def test_schema_adds_steps_and_answer_to_the_plan_schema() -> None:
    s = ps.schema(plan_prompt.SCHEMA)
    assert "steps" in s["properties"] and "answer" in s["properties"]
    assert s["properties"]["steps"]["maxItems"] == pe.MAX_STEPS
    assert set(s["required"]) >= {"shared", "indicators", "combine", "steps", "answer"}
    assert plan_prompt.SCHEMA["properties"].get("steps") is None  # 원본은 그대로


def test_normalize_strips_nulls_and_fills_defaults() -> None:
    raw = [
        {
            "op": "get",
            "indicator": 0,
            "regions": None,
            "years": ["latest"],
            "of": None,
            "why": "값",
        },
        {"op": "change", "of": 0, "from": "latest-5", "to": "latest", "how": None, "why": "변화"},
        {"op": "rank", "of": 1, "top": 3, "top_pct": None, "ascending": None, "why": "상위"},
    ]
    steps, problems = ps.normalize(raw, 1, {"step": 2, "with": []})
    assert problems == []
    assert steps[0] == {
        "op": "get",
        "indicator": 0,
        "regions": "all",
        "years": ["latest"],
        "why": "값",
    }
    assert steps[1]["how"] == "diff" and "of" in steps[1]
    assert steps[2] == {"op": "rank", "of": 1, "top": 3, "why": "상위"}


def test_normalize_rejects_made_up_years_and_bad_conditions() -> None:
    raw = [
        {"op": "get", "indicator": 0, "regions": "all", "years": ["작년"], "why": ""},
        {"op": "filter", "of": 0, "cond": {"above": 100}, "why": ""},
        {"op": "filter", "of": 0, "cond": {"ge": "많이"}, "why": ""},
    ]
    steps, problems = ps.normalize(raw, 1, {"step": 7, "with": [9]})
    assert steps is None
    assert any("latest" in p for p in problems)
    assert any("비교 기준 지역 이름" in p for p in problems)
    assert any("값은 숫자" in p for p in problems)
    assert any("answer.step 7" in p for p in problems) and any(
        "answer.with 9" in p for p in problems
    )


def test_normalize_keeps_sex_only_on_get() -> None:
    """같은 지표를 남 · 여로 따로 가져오는 get (남녀 격차, 11/26)"""
    raw = [
        {"op": "get", "indicator": 0, "years": ["latest"], "sex": "남", "why": "남"},
        {"op": "get", "indicator": 0, "years": ["latest"], "sex": "여", "why": "여"},
        {"op": "combine", "a": 0, "b": 1, "how": "diff", "sex": "남", "why": "격차"},
        {"op": "rank", "of": 2, "top": 1, "why": "가장 큰 지역"},
    ]
    steps, problems = ps.normalize(raw, 1, {"step": 3, "with": [2]})
    assert problems == []
    assert [s.get("sex") for s in steps] == ["남", "여", None, None]


def test_normalize_moves_a_cond_on_combine_into_a_filter_step() -> None:
    """계획기가 combine 안에 cond 를 넣으면 filter 단계로 빼고 뒤 번호를 민다 (11/26)"""
    raw = [
        {"op": "get", "indicator": 0, "years": ["latest-4", "latest"], "why": "a"},
        {"op": "change", "of": 0, "from": "latest-4", "to": "latest", "how": "diff", "why": "da"},
        {"op": "get", "indicator": 1, "years": ["latest-4", "latest"], "why": "b"},
        {"op": "change", "of": 2, "from": "latest-4", "to": "latest", "how": "diff", "why": "db"},
        {"op": "combine", "a": 3, "b": 1, "how": "sum", "cond": {"gt": 0}, "why": "더 큰"},
        {"op": "rank", "of": 4, "top": 5, "why": "상위 5"},
    ]
    answer = {"step": 5, "with": [4]}
    steps, problems = ps.normalize(raw, 2, answer)
    assert problems == []
    assert answer == {"step": 6, "with": [5]}  # 끼운 만큼 answer 번호도 밀린다
    ops = ["get", "change", "get", "change", "combine", "filter", "rank"]
    assert [s["op"] for s in steps] == ops
    assert steps[5] == {"op": "filter", "of": 4, "cond": {"gt": 0}, "why": "조건 (계획의 cond)"}
    assert steps[6]["of"] == 5  # rank 는 걸러낸 결과를 받는다
    assert "cond" not in steps[4]


def test_combine_how_reads_a_plus_formula_as_sum() -> None:
    assert ps._combine_how("고령 사망자 증가 + 출생아 수 변화 = 사망 증가 − 출생 감소") == "sum"
    assert ps._combine_how("두 값의 차이") == "diff"


def test_normalize_keeps_aggregate_every_and_step_base() -> None:
    raw = [
        {"op": "get", "indicator": 0, "years": ["latest-4~latest"], "why": "5년"},
        {"op": "aggregate", "of": 0, "how": "sum", "over": None, "why": "합"},
        {"op": "filter", "of": 0, "cond": {"above": {"from_step": 1}}, "every": False, "why": "x"},
        {"op": "filter", "of": 0, "cond": {"ge": 3}, "every": True, "why": "매년"},
    ]
    steps, problems = ps.normalize(raw, 1, {"step": 3, "with": []})
    assert problems == []
    assert steps[1] == {"op": "aggregate", "of": 0, "how": "sum", "over": "regions", "why": "합"}
    assert "every" not in steps[2] and steps[3]["every"] is True
    assert steps[2]["cond"] == {"above": {"from_step": 1}}


def test_normalize_keeps_assumed_only_when_true() -> None:
    raw = [
        {"op": "get", "indicator": 0, "years": ["latest"], "why": "x"},
        {"op": "rank", "of": 0, "top": 3, "assumed": True, "why": "많은 편"},
        {"op": "rank", "of": 0, "top": 3, "assumed": False, "why": "상위 3"},
    ]
    steps, problems = ps.normalize(raw, 1, {"step": 1, "with": []})
    assert problems == []
    assert steps[1]["assumed"] is True and "assumed" not in steps[2]


def test_combine_follows_the_operation_the_question_states(monkeypatch) -> None:
    """계획기가 how 를 비워 이유 글('…대비 사망자 수 비율')로 비율이 됐어도, 질문이 '차이'라고
    했으면 차이로 계산한다. 지표 이름 속의 말('합계출산율'의 합계)은 연산이 아니다"""
    names = {"출생아 수", "사망자 수", "합계출산율", "조출생률"}

    def find_in_text(text):
        t = text.replace(" ", "")
        found = []
        for name in names:
            key = name.replace(" ", "")
            if key in t:
                found.append((t.find(key), t.find(key) + len(key), name))
        return found

    monkeypatch.setattr("app.services.statistics.indicators.find_in_text", find_in_text)
    steps = [
        {"op": "get", "indicator": 0},
        {"op": "get", "indicator": 1},
        {"op": "combine", "a": 0, "b": 1, "how": "ratio", "scale": 100},
        {"op": "rank", "of": 2, "top": 3},
    ]
    fixed = ps.ground_combine("2024년 시도별 출생아 수와 사망자 수 차이 순위", steps)
    assert fixed and steps[2]["how"] == "diff" and "scale" not in steps[2]
    assert ps.stated_how("합계출산율과 조출생률 차이") == "diff"
    assert ps.stated_how("출생아 수와 사망자 수") is None  # 연산을 말하지 않음 → 계획 그대로
    assert ps.stated_how("출생아 수 차이 비율") is None  # 둘 다 말함 → 계획 그대로


def test_more_than_becomes_a_positive_difference() -> None:
    """'A가 B보다 많은 지역'은 A − B > 0. 계획기가 비율(%)을 만들고 '1 초과'로 걸렀어도 맞춘다.
    B 는 '보다' 바로 앞의 지표다"""
    steps = [
        {"op": "get", "indicator": 0},
        {"op": "get", "indicator": 1},
        {"op": "combine", "a": 0, "b": 1, "how": "ratio", "scale": 100},
        {"op": "filter", "of": 2, "cond": {"gt": 1}},
    ]
    spans = ["출생아 수", "사망자 수"]
    assert ps.ground_comparison("출생아 수가 사망자 수보다 많은 시도는?", steps, spans)
    assert steps[2] == {"op": "combine", "a": 0, "b": 1, "how": "diff"}
    assert steps[3]["cond"] == {"gt": 0}
    steps[2].update(a=1, b=0)
    ps.ground_comparison("사망자 수가 출생아 수보다 적은 시도", steps, ["사망자 수", "출생아 수"])
    assert (steps[2]["a"], steps[2]["b"], steps[3]["cond"]) == (0, 1, {"lt": 0})


def test_comparison_preserves_calculated_operands_and_prefers_the_full_measure_name() -> None:
    steps = [
        {"op": "get", "indicator": 0},
        {"op": "get", "indicator": 1},
        {"op": "change", "of": 0, "how": "rate"},
        {"op": "change", "of": 1, "how": "rate"},
        {"op": "combine", "a": 3, "b": 2, "how": "ratio"},
        {"op": "filter", "of": 4, "cond": {"gt": 1}},
    ]
    assert ps.ground_comparison(
        "전체 출생아 수 증가율이 다문화 출생아 수 증가율보다 높은 시도",
        steps,
        ["출생아 수", "다문화 출생아 수"],
    )
    assert steps[4] == {"op": "combine", "a": 2, "b": 3, "how": "diff"}
    assert steps[5]["cond"] == {"gt": 0}


@pytest.mark.parametrize(
    ("question", "cond"),
    [
        ("출생아 수가 사망자 수의 2배보다 많은 시도는?", {"gt": 2.0}),
        ("출생아 수가 사망자 수의 2,000배보다 많은 시도는?", {"gt": 2000.0}),
        ("출생아 수가 사망자 수의 두 배보다 많은 시도는?", {"gt": 2.0}),
        ("출생아 수가 사망자 수의 절반보다 적은 시도는?", {"lt": 0.5}),
        ("출생아 수가 사망자 수의 세 곱절보다 많은 시도는?", {"gt": 3.0}),
        ("출생아 수가 사망자 수의 곱절보다 많은 시도는?", {"gt": 2.0}),
        ("출생아 수가 사망자 수의 여섯배보다 많은 시도는?", {"gt": 6.0}),
        ("출생아 수가 사망자 수의 스무 배보다 많은 시도는?", {"gt": 20.0}),
        ("출생아 수가 사망자 수의 스물다섯 배보다 많은 시도는?", {"gt": 25.0}),
        ("출생아 수가 사망자 수의 열 배보다 많은 시도는?", {"gt": 10.0}),
    ],
)
def test_a_multiple_before_more_than_is_applied_to_the_baseline(question, cond) -> None:
    steps = [
        {"op": "get", "indicator": 0},
        {"op": "get", "indicator": 1},
        {"op": "combine", "a": 0, "b": 1, "how": "diff"},
        {"op": "filter", "of": 2, "cond": {"ge": 1}},
    ]
    spans = ["출생아 수", "사망자 수"]
    assert ps.ground_comparison(question, steps, spans)
    ((key, factor),) = cond.items()
    assert steps[2] == {"op": "combine", "a": 0, "b": 1, "how": "diff", "rhs_factor": factor}
    assert steps[3]["cond"] == {key: 0}


def test_an_unread_multiple_keeps_the_planner_condition() -> None:
    """배수를 말했는데 코드가 그 수를 읽지 못하면 ('몇 배보다') 배수가 없다고 보고 '차이 > 0'
    으로 덮지 않는다: 계획기가 읽은 비율 조건이 남는다"""
    steps = [
        {"op": "get", "indicator": 0},
        {"op": "get", "indicator": 1},
        {"op": "combine", "a": 0, "b": 1, "how": "ratio"},
        {"op": "filter", "of": 2, "cond": {"gt": 20}},
    ]
    spans = ["출생아 수", "사망자 수"]
    assert (
        ps.ground_comparison("출생아 수가 사망자 수의 몇 배보다 많은 시도는?", steps, spans) == []
    )
    assert steps[2]["how"] == "ratio" and steps[3]["cond"] == {"gt": 20}


def test_changing_the_operation_moves_the_neutral_threshold(monkeypatch) -> None:
    """'사망자 수 대비 출생아 수가 많은 시도': 차이 > 0 을 비율로 바꾸면 기준점도 1 (같음)로.
    0을 두면 비율은 늘 0보다 커 모든 지역이 남는다. 질문이 말한 기준값(1.2)은 그대로"""
    monkeypatch.setattr("app.services.statistics.indicators.find_in_text", lambda text: [])

    def plan(value):
        return [
            {"op": "get", "indicator": 0},
            {"op": "get", "indicator": 1},
            {"op": "combine", "a": 1, "b": 0, "how": "diff"},
            {"op": "filter", "of": 2, "cond": {"gt": value}},
        ]

    steps = plan(0)
    assert ps.ground_combine("사망자 수 대비 출생아 수가 많은 시도는?", steps)
    assert steps[2]["how"] == "ratio" and steps[3]["cond"] == {"gt": 1}
    steps = plan(1.2)
    ps.ground_combine("사망자 수 대비 출생아 수가 1.2 넘는 시도는?", steps)
    assert steps[2]["how"] == "ratio" and steps[3]["cond"] == {"gt": 1.2}


def test_change_gets_the_measure_without_the_change_word() -> None:
    """change 가 변화를 구하는 지표는 변화 전 측정을 가져온다 ('인구 증가율' → '인구').
    한 낱말 안의 말 ('자연증가율')과 change 가 계산하지 않는 말은 그대로 둔다"""
    steps = [
        {"op": "get", "indicator": 0, "years": ["2016", "2025"]},
        {"op": "change", "of": 0, "from": "2016", "to": "2025", "how": "rate"},
        {"op": "rank", "of": 1, "top": 3},
    ]
    q = "2016년 대비 2025년 인구 증가율 상위 3개 시군구"
    assert ps.change_bases(q, steps, ["인구 증가율"]) == {0: "인구"}
    assert ps.change_bases("2016년 대비 2025년 인구증가율 상위 3곳", steps, ["인구증가율"]) == {
        0: "인구"
    }
    assert ps.change_bases("자연증가율 상승 상위 3곳", steps, ["자연증가율"]) == {}
    assert ps.change_bases(q, steps, ["인구"]) == {}
    steps[1]["how"] = "diff"
    assert ps.change_bases(q, steps, ["인구 증가율"]) == {}  # 차이는 '증가율'을 구하지 않는다
    assert ps.change_bases("출생아 수 증가 상위 3곳", steps, ["출생아 수 증가"]) == {0: "출생아 수"}
    no_change = [steps[0], {"op": "rank", "of": 0, "top": 3}]
    assert ps.change_bases(q, no_change, ["인구 증가율"]) == {}


def test_change_follows_the_rate_or_amount_the_question_states() -> None:
    """'인구 증가율'을 물었는데 계획이 차이(diff)를 세우면 명 단위 순위가 된다: 율이면 rate,
    폭 · 양이면 diff 로 맞춘다. 지표 이름 속의 율('자연증가율')은 변화를 말한 것이 아니다"""

    def steps(how):
        return [
            {"op": "get", "indicator": 0, "years": ["2016", "2025"]},
            {"op": "change", "of": 0, "from": "2016", "to": "2025", "how": how},
            {"op": "rank", "of": 1, "top": 3},
        ]

    q = "2016년 대비 2025년 인구 증가율 상위 3개 시군구"
    for spans in (["인구"], ["인구 증가율"]):
        plan = steps("diff")
        assert ps.ground_change(q, plan, spans) == ["change.how diff → rate (질문이 말한 변화)"]
        assert plan[1]["how"] == "rate"
    plan = steps("rate")
    assert ps.ground_change("합계출산율 증가폭 상위 3개 시도", plan, ["합계출산율"])
    assert plan[1]["how"] == "diff"
    plan = steps("diff")
    assert ps.ground_change("자연증가율이 가장 많이 오른 시도", plan, ["자연증가율"]) == []
    assert plan[1]["how"] == "diff"
