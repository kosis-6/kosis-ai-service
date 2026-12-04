"""복합 질문 (composite): 판별 · 답 모양 · 계획 → 실행 → 답 (LLM · DB 없이 가짜 계획 · 가짜 get)."""

import asyncio

import pytest

from app.services import qa
from app.services.calculation import composite
from app.services.calculation.plan_exec import Table, filter_


def test_gate_reads_the_llm_verdict_and_fails_closed(monkeypatch) -> None:
    async def yes(question):
        return {"composite": True, "why": "두 시점 변화 + 상위 N%"}

    async def broken(question):
        raise RuntimeError("down")

    trace = {}
    monkeypatch.setattr(composite, "_gate", yes)
    assert asyncio.run(composite.is_composite("질문", trace)) is True
    assert trace["composite_gate"]["why"].startswith("두 시점")
    monkeypatch.setattr(composite, "_gate", broken)
    assert asyncio.run(composite.is_composite("질문", trace)) is False
    assert "error" in trace["composite_gate"]


def test_rate_limit_is_raised_instead_of_answering_another_shape(monkeypatch) -> None:
    """HCX 호출 제한이면 복합인지 · 어떻게 계산할지 모르는 채로 지금 경로의 답을 내지 않고 올린다.
    다른 실패(응답 오류 등)는 지금처럼 복합이 아니라고 보거나 None"""
    from app.services.llm.hcx_client import RATE_LIMIT_CODE, HcxError

    def limited():
        return HcxError(RATE_LIMIT_CODE, "Too many requests", 429, retry_after=3)

    async def gate_limited(question):
        raise limited()

    monkeypatch.setattr(composite, "_gate", gate_limited)
    with pytest.raises(HcxError):
        asyncio.run(composite.is_composite("질문", {}))

    found = {"handoff": {"status": "ok", "targets": [{"span": "인구", "scope": "in"}]}}

    async def plan_limited(question, spans, record):
        raise limited()

    async def plan_broken(question, spans, record):
        raise HcxError("50000", "server error", 500)

    monkeypatch.setattr(composite, "plan", plan_limited)
    with pytest.raises(HcxError):
        asyncio.run(composite.answer("인구 증가율 상위 3개 시군구", {}, found, {}))
    monkeypatch.setattr(composite, "plan", plan_broken)
    assert asyncio.run(composite.answer("인구 증가율 상위 3개 시군구", {}, found, {})) is None

    async def two_steps(question, spans, record):
        return {
            "steps": [
                {"op": "get", "indicator": 0, "regions": "all", "years": ["2025"]},
                {"op": "filter", "of": 0, "cond": {"above": "전국"}},
            ],
            "answer": {"step": 1},
        }

    class LimitedGetter(composite.Getter):
        async def __call__(self, ind, regions, years, sex=None):
            raise limited()

    monkeypatch.setattr(composite, "plan", two_steps)
    monkeypatch.setattr(composite, "Getter", LimitedGetter)
    with pytest.raises(HcxError):
        asyncio.run(composite.answer("인구가 전국보다 높은 시도는?", {}, found, {}))


def test_simple_plan_goes_back_to_the_usual_path() -> None:
    one_sum = [
        {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
        {"op": "get", "indicator": 1, "regions": "all", "years": ["latest"]},
        {"op": "combine", "a": 0, "b": 1, "how": "sum"},
    ]
    # 서로 다른 두 지표 합치기는 지금 경로가 못 한다 ('주민에 등록외국인까지 더하면')
    assert composite.simple_plan(one_sum) is False
    same = [
        {"op": "get", "indicator": 0, "regions": "all", "years": ["latest-1"]},
        {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
        {"op": "combine", "a": 0, "b": 1, "how": "sum"},
    ]
    assert composite.simple_plan(same) is True  # 같은 지표 합 (3년치 · 부울경 합)
    ranked = [
        {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
        {"op": "rank", "of": 0, "top": 3},
    ]
    assert composite.simple_plan(ranked) is True
    above = [ranked[0], {"op": "filter", "of": 0, "cond": {"above": "전국"}}]
    assert composite.simple_plan(above) is False  # '전국보다 높은 시도'
    two = one_sum + [{"op": "rank", "of": 2, "top": 3}]
    assert composite.simple_plan(two) is False
    back = [
        {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
        {"op": "rank", "of": 0, "top": 3},
        {"op": "get", "indicator": 1, "regions": {"from_step": 1}, "years": ["latest"]},
    ]
    assert composite.simple_plan(back) is False


def test_plan_retries_years_not_in_question(monkeypatch) -> None:
    prompts = []

    async def plan(text):
        prompts.append(text)
        years = ["2019", "2024"] if len(prompts) == 1 else ["latest-4", "latest"]
        return {
            "steps": [{"op": "get", "indicator": 0, "years": years}],
            "answer": {"step": 0, "with": []},
        }

    monkeypatch.setattr(composite, "_plan", plan)
    out = asyncio.run(composite.plan("최근 5년간 얼마나 변했어?", ["출생아 수"], {}))
    assert out["steps"][0]["years"] == ["latest-4", "latest"]
    assert "질문에 없는 연도: 2019, 2024" in prompts[1]


@pytest.mark.parametrize(
    ("spans", "qualifier", "threshold"),
    [
        (["출생아 수", "사망자 수"], "100명 더 많은", 100),
        (["청년 비율", "노인 비율"], "10%p 더 높은", 10),
    ],
)
def test_plan_preserves_the_operation_and_threshold_of_a_quantified_comparison(
    monkeypatch, spans, qualifier, threshold
) -> None:
    async def plan(_):
        return {
            "steps": [
                {"op": "get", "indicator": 0, "years": ["latest"]},
                {"op": "get", "indicator": 1, "years": ["latest"]},
                {"op": "combine", "a": 0, "b": 1, "how": "diff"},
                {"op": "filter", "of": 2, "cond": {"ge": threshold}},
            ],
            "answer": {"step": 3, "with": []},
        }

    monkeypatch.setattr(composite, "_plan", plan)
    question = f"{spans[0]}가 {spans[1]}보다 {qualifier} 시도는?"
    steps = asyncio.run(composite.plan(question, spans, {}))["steps"]
    assert steps[2]["how"] == "diff"
    assert steps[3]["cond"] == {"ge": threshold}
    gaps = Table({"서울": {"2025": threshold / 2}, "부산": {"2025": threshold}})
    assert filter_(gaps, steps[3]["cond"]).regions() == ["부산"]


@pytest.mark.parametrize(("rank_value", "lookup_value"), [(None, 0), (0, None), (None, None)])
def test_getter_keeps_zero_and_omits_a_missing_national_value(
    monkeypatch, rank_value, lookup_value
) -> None:
    getter = composite.Getter("질문", {}, {}, [{"span": "지표"}], {})
    getter.need_nation = True
    calls = []

    async def rank(ind, year, sex=None, level=None):
        return {
            "year": year,
            "national": rank_value,
            "ranking": [{"region": "서울", "value": 1}, {"region": "부산", "value": 0}],
        }

    async def nation(ind, year, sex):
        calls.append((ind, year, sex))
        return lookup_value

    monkeypatch.setattr(getter, "_rank", rank)
    monkeypatch.setattr(getter, "_nation", nation)
    table = asyncio.run(getter(0, "all", ["2025"], "여"))
    assert calls == ([(0, 2025, "여")] if rank_value is None else [])
    if rank_value is None and lookup_value is None:
        assert "전국" not in table.rows
    else:
        assert table.single("전국") == 0
        assert filter_(table, {"above": "전국"}).regions() == ["서울"]


@pytest.mark.parametrize(
    ("result", "used"),
    [
        ({"status": "ok", "value": 7, "year": 2025}, 7),
        # 2025년 전국 값이 없어 2024년 값으로 바꾼 대안 답변: 2025년 시도와 견줄 값이 아니다
        ({"status": "ok", "value": 7, "year": 2024}, None),
        ({"status": "ok", "value": 7, "year": 2025, "changed_condition": {"name": "연도"}}, None),
    ],
)
def test_national_value_of_another_year_is_not_the_baseline(monkeypatch, result, used) -> None:
    from app.services.calculation import multi_indicator

    getter = composite.Getter("질문", {}, {}, [{"span": "지표"}], {})

    async def one(asked, p, found, target, kind):
        return {"status": "ok", "result": result}, {}

    monkeypatch.setattr(multi_indicator, "_one", one)
    assert asyncio.run(getter._nation(0, 2025)) == used


def test_comparison_with_a_named_region_cannot_list_the_national_total() -> None:
    values = Table({"전국": {"2025": 500}, "서울": {"2025": 100}, "경기": {"2025": 200}})
    filtered = filter_(values, {"above": "서울"})
    assert filtered.regions() == ["경기"]


def test_filter_uses_percentage_points_for_a_difference_between_rates() -> None:
    from app.services.calculation import plan_exec

    a = Table({"서울": {"2025": 40}}, unit="%")
    b = Table({"서울": {"2025": 25}}, unit="%")
    filtered = filter_(plan_exec.combine(a, b, "diff"), {"ge": 10})
    assert filtered.single("서울") == 15
    assert composite._cond_text(filtered.meta["cond"], filtered.unit) == "10%p 이상"


def test_a_zero_baseline_is_valid_in_a_multiple_condition() -> None:
    from app.agent import plan_steps
    from app.services.calculation import plan_exec

    data = [
        Table({"가시": {"2025": 4}, "나시": {"2025": 0}, "다시": {"2025": 5}}, unit="명"),
        Table({"가시": {"2025": 0}, "나시": {"2025": 0}, "다시": {"2025": None}}, unit="명"),
    ]
    steps = [
        {"op": "get", "indicator": 0, "years": ["2025"]},
        {"op": "get", "indicator": 1, "years": ["2025"]},
        {"op": "combine", "a": 0, "b": 1, "how": "ratio"},
        {"op": "filter", "of": 2, "cond": {"gt": 2}},
    ]
    spans = ["출생아 수", "사망자 수"]
    plan_steps.ground_comparison("출생아 수가 사망자 수의 2배보다 많은 시군구", steps, spans)

    async def get(indicator, *args):
        return data[indicator]

    filtered, _ = asyncio.run(plan_exec.run({"indicators": spans, "steps": steps}, get))
    assert filtered.regions() == ["가시"]


def test_a_decimal_multiplier_preserves_the_exact_boundary() -> None:
    from app.services.calculation import plan_exec

    data = Table({"서울": {"2025": 110}}, unit="명")
    baseline = Table({"서울": {"2025": 100}}, unit="명")
    comparison = plan_exec.combine(data, baseline, "diff", rhs_factor=1.1)
    assert comparison.single("서울") == 0
    assert not plan_exec.filter_(comparison, {"lt": 0}).regions()


def test_result_shapes_render_with_the_existing_summary() -> None:
    class G:
        sources = [{"source": "A", "basis": "B", "tbl_id": "DT_1", "url": "u"}]

    ranked = Table(
        {"서울": {"2024": 2.0}, "부산": {"2024": 1.5}},
        unit="%p",
        label="상승폭",
        order=["서울", "부산"],
    )
    ranked.meta["total_regions"] = 17
    r = composite._result(ranked, G(), "시도")
    assert r["ranking"][0] == {"rank": 1, "region": "서울", "value": 2.0} and r["level"] == "시도"
    assert "서울" in qa.summary(r) and "출처: A" in qa.render(r)
    one = Table({"서울": {"2019→2024": 3.0}}, unit="명", label="차이")
    r1 = composite._result(one, G(), "시도")
    assert r1["value"] == 3.0 and r1["as_of"] == "2019년→2024년" and "서울" in qa.summary(r1)


def test_answer_runs_plan_and_falls_back_to_none_on_failure(monkeypatch) -> None:
    targets = [{"span": "A 비중", "scope": "in"}, {"span": "B 비중", "scope": "in"}]
    found = {"handoff": {"status": "ok", "targets": targets}}
    data = {
        0: {
            "서울": {"2019": 1.0, "2024": 4.0},
            "부산": {"2019": 2.0, "2024": 3.0},
            "전국": {"2019": 1.5, "2024": 3.0},
        },
        1: {"서울": {"2019": 5.0, "2024": 6.0}, "부산": {"2019": 5.0, "2024": 5.5}},
    }

    async def fake_plan(question, spans, record):
        return {
            "steps": [
                {
                    "op": "get",
                    "indicator": 0,
                    "regions": "all",
                    "years": ["2019", "2024"],
                    "why": "A",
                },
                {
                    "op": "change",
                    "of": 0,
                    "from": "2019",
                    "to": "2024",
                    "how": "diff",
                    "why": "상승폭",
                },
                {"op": "rank", "of": 1, "top": 1, "why": "상위 1"},
                {
                    "op": "get",
                    "indicator": 1,
                    "regions": {"from_step": 2},
                    "years": ["2019", "2024"],
                    "why": "B",
                },
                {
                    "op": "change",
                    "of": 3,
                    "from": "2019",
                    "to": "2024",
                    "how": "diff",
                    "why": "변화폭",
                },
            ],
            "answer": {"step": 4, "with": [2]},
        }

    class FakeGetter(composite.Getter):
        async def __call__(self, ind, regions, years, sex=None):
            self.calls += 1
            self.sources.append(
                {"source": f"출처{ind}", "basis": "b", "tbl_id": f"DT_{ind}", "url": "u"}
            )
            rows = {r: {y: v.get(y) for y in years} for r, v in data[ind].items()}
            if isinstance(regions, list):
                rows = {r: v for r, v in rows.items() if r in regions}
            return Table(rows, unit="%", label=f"지표{ind}")

    monkeypatch.setattr(composite, "plan", fake_plan)
    monkeypatch.setattr(composite, "Getter", FakeGetter)
    monkeypatch.setattr(composite, "_is_sido", lambda name: True)  # 지역 마스터(DB) 없이
    trace = {}
    out = asyncio.run(composite.answer("상위 1개 시도의 B 비중", {"level": "시도"}, found, trace))
    assert (
        out["status"] == "ok"
        and out["result"]["value"] == 1.0
        and out["result"]["region"] == "서울"
    )
    # 앞 단계 결과는 계획의 설명(why)이 아니라 실행한 계산으로 적는다
    assert "지표0 변화 높은 순 상위 1곳: 서울" in out["answer"]
    assert out["parsed"]["composite"] is True
    assert [s["tbl_id"] for s in out["sources"]] == ["DT_0", "DT_1"]
    assert trace["composite"]["gets"] == 2
    assert asyncio.run(composite.answer("하위 1개 시도의 B 비중", {}, found, {})) is None

    async def no_plan(question, spans, record):
        record["problems"] = [["연도 아님"]]
        return None

    monkeypatch.setattr(composite, "plan", no_plan)
    assert asyncio.run(composite.answer("질문", {}, found, {})) is None
    assert (
        asyncio.run(
            composite.answer("질문", {}, {"handoff": {"status": "out_of_scope", "targets": []}}, {})
        )
        is None
    )


def test_getter_fetches_one_sex_when_the_step_says_so(monkeypatch) -> None:
    """get step 의 sex(남 · 여): 같은 지표를 성별로 따로 가져온다 (남녀 격차, 11/26).
    질문 전체의 '남녀'로 켜진 split_sex 는 끄고, target 조건에도 성별을 둔다"""
    from app.services.calculation import multi_indicator

    seen: list[tuple] = []

    async def one(asked, p, found, target, kind=None):
        seen.append((p.get("sex"), p.get("split_sex"), target["conditions"].get("sex")))
        v = 33.0 if p.get("sex") == "남" else 31.0
        res = {
            "status": "ok",
            "result": {
                "status": "ok",
                "year": 2025,
                "unit": "세",
                "ranking": [{"region": "서울", "value": v}],
                "tbl_id": "DT_X",
            },
        }
        return res, {"dynamic": []}

    monkeypatch.setattr(multi_indicator, "_one", one)
    targets = [{"span": "평균 초혼연령", "question": "평균 초혼연령", "conditions": {}}]
    parsed = {"sex": "계", "split_sex": True}
    getter = composite.Getter("남녀 초혼연령 격차", parsed, {}, targets, {})
    male = asyncio.run(getter(0, "all", ["latest"], "남"))
    female = asyncio.run(getter(0, "all", ["latest"], "여"))
    assert seen == [("남", False, "남"), ("여", False, "여")]
    assert male.label == "평균 초혼연령 (남)" and male.single("서울") == 33.0
    assert female.single("서울") == 31.0


def test_result_gives_tied_regions_the_same_rank_and_says_so() -> None:
    from app.services.review import answer_judge

    class G:
        sources = []

    rows = {"전북": {"2025": 2.71}, "전남": {"2025": 2.71}}
    t = Table(rows, unit="세", label="격차", order=["전북", "전남"])
    t.meta["total_regions"] = 17
    r = composite._result(t, G(), "시도")
    assert [(x["rank"], x["region"]) for x in r["ranking"]] == [(1, "전북"), (1, "전남")]
    assert "공동 1위" in qa.summary(r) and "2곳은" not in qa.summary(r)
    assert "공동 1위" in answer_judge.describe(r, {"type": "rank", "top": 1})


def test_filter_result_is_a_condition_list_not_a_ranking() -> None:
    """조건 걸러내기(filter) 결과: 순위 문장이 아니라 조건을 만족하는 지역 목록, 0곳이면 없다고"""
    from app.services.review import answer_judge

    class G:
        sources = []

    t = Table(
        {"천안시": {"2016→2025": 34.9}, "김해시": {"2016→2025": 141.5}}, unit="%", label="상쇄 비율"
    )
    t.meta.update(cond={"ge": 30}, total_regions=230, period="2016→2025")
    r = composite._result(t, G(), "시군구")
    assert r["filtered"] == {"cond": "30%" + " 이상", "count": 2, "total": 230}
    text = qa.summary(r)
    assert "30% 이상인 시군구는 전체 230곳 중 2곳입니다" in text and "가장 높은" not in text
    assert "김해시(141.5%)" in text and "- 김해시: 141.5%" in qa.render(r)
    judge = answer_judge.describe(r, {"type": "rank"})
    assert "조건 걸러내기" in judge and "순위가 아님" in judge
    empty = Table({}, unit="건", label="황혼이혼 변화")
    empty.meta.update(cond={"gt": 0}, total_regions=16, period="2021→2025")
    r0 = composite._result(empty, G(), "시도")
    assert r0["as_of"] == "2021년→2025년" and r0["ranking"] == []
    assert "0건 초과인 시도는 없습니다 (전체 16곳 중)" in qa.summary(r0)
    assert "latest" not in qa.summary(r0)


def test_answer_without_a_year_says_it_used_the_latest_data(monkeypatch) -> None:
    """연도를 말하지 않은 질문은 단순 답처럼 가장 최근 자료로 답했다고 밝히고, 판정도 그 시점을
    본다"""
    from app.services.review import answer_judge

    found = {"handoff": {"status": "ok", "targets": [{"span": "고령인구 비율", "scope": "in"}]}}

    async def fake_plan(question, spans, record):
        return {
            "steps": [
                {"op": "get", "indicator": 0, "regions": "all", "years": ["2025"]},
                {"op": "filter", "of": 0, "cond": {"above": "전국"}},
            ],
            "answer": {"step": 1},
        }

    class FakeGetter(composite.Getter):
        async def __call__(self, ind, regions, years, sex=None):
            self.calls += 1
            rows = {"전남": {"2025": 28.46}, "서울": {"2025": 19.4}, "전국": {"2025": 21.21}}
            return Table(rows, unit="%", label="고령인구 비율")

    monkeypatch.setattr(composite, "plan", fake_plan)
    monkeypatch.setattr(composite, "Getter", FakeGetter)
    monkeypatch.setattr(composite, "_is_sido", lambda name: True)  # 지역 마스터(DB) 없이
    note = "가장 최근 자료인 2025년 기준으로 답했습니다"
    q = "고령인구 비율이 전국보다 높은 시도는?"
    out = asyncio.run(composite.answer(q, {"level": "시도"}, found, {}))
    assert note in out["result"]["notes"] and note in out["answer"]
    judged = answer_judge.user_text(q, {}, out["result"])
    assert f"실제로 쓴 자료 시점: {note}" in judged

    said = "2025년 고령인구 비율이 전국보다 높은 시도는?"
    out = asyncio.run(composite.answer(said, {"level": "시도", "year": 2025}, found, {}))
    assert note not in out["result"]["notes"]


def test_filter_question_is_recognized_without_the_gate() -> None:
    """값의 조건을 만족하는 지역을 묻는 말은 판별 LLM 없이 복합으로 본다"""
    for q in (
        "2024년 출생아 수가 사망자 수보다 많은 시도는?",
        "고령인구 비율이 전국보다 높은 시도는?",
        "2024년 합계출산율이 0.8 이상인 시도",
        "인구가 100만 명 넘는 시군구",
        "서울보다 인구가 많은 시도",
    ):
        assert composite.FILTER_SCOPE.search(q), q
    for q in (
        "20세 이상 인구가 가장 많은 시도",  # 연령 조건 · 순위
        "2명 이상 자녀를 둔 가구가 많은 시도",
        "출생아 수가 많은 시도 3곳",
        "서울 인구는 부산보다 많아?",  # 두 지역 비교
    ):
        assert not composite.FILTER_SCOPE.search(q), q


def test_a_filter_step_is_never_a_simple_plan() -> None:
    """지금 경로에는 조건 거르기가 없어 get → filter 도 복합으로 계산한다"""
    steps = [
        {"op": "get", "indicator": 0, "regions": "all"},
        {"op": "filter", "of": 0, "cond": {"above": "전국"}},
    ]
    assert not composite.simple_plan(steps)
    assert composite.simple_plan([steps[0], {"op": "rank", "of": 0, "top": 3}])


def test_filter_condition_reads_like_the_answer_values() -> None:
    assert composite._cond_text({"ge": 0.8}, "가임여성 1명당 명") == "0.8 이상"
    assert qa.cond_before("0.8 이상") == "0.8 이상인"
    assert qa.cond_before(composite._cond_text({"above": "전국"}, "%")) == "전국보다 높은"


def test_region_without_a_value_is_left_out_of_the_ranking() -> None:
    """두 지표의 차이에서 한쪽 값이 없는 지역은 순위를 매길 수 없다: 1위로 세지 않고 따로 둔다"""

    class G:
        sources = []

    rows = {"대구": {"2024": None}, "세종": {"2024": 1249.0}, "울산": {"2024": -1061.0}}
    r = composite._result(Table(rows, unit="명", label="출생아 수 − 사망자 수"), G(), "시도")
    assert [(x["rank"], x["region"]) for x in r["ranking"]] == [(1, "세종"), (2, "울산")]
    assert r["unranked"] == ["대구"] and r["total_regions"] == 2
    assert "대구" not in qa.render(r) and "자료 없음" not in qa.render(r)


def test_filter_result_is_not_drawn_or_summarized_as_a_ranking() -> None:
    """17곳 모두 조건을 만족해도 차트 · 요약 카드 · 보고서 그림이 순위('마지막 17위', '2~3위')로
    읽지 않는다"""
    from app.services.presentation import answer_summary, charts, figure

    class G:
        sources = []

    rows = {f"지역{i:02d}": {"2025": float(100 - i)} for i in range(17)}
    t = Table(rows, unit="%", label="고령인구 비율")
    t.meta.update(cond={"gt": 0}, total_regions=17, period="2025")
    r = composite._result(t, G(), "시도")
    r["status"] = "ok"
    chart = charts.build(r)
    assert chart and "위" not in (chart.get("note") or "")
    _, points = answer_summary._leaf(r)
    assert not any("위는" in p for p in points)
    assert figure._shape(r)[0] == "compare"


def test_change_plan_gets_the_measure_before_the_change(monkeypatch) -> None:
    """'인구 증가율 상위'를 get → change(rate) → rank 로 세우면 get 은 '인구'를 가져온다.
    '인구 증가율'로 가져오면 그 말로 다른 칸('자연증가율')을 찾아 두 시점 값을 못 낸다"""
    q = "2016년 대비 2025년 인구 증가율 상위 1개 시도"
    target = {"span": "인구 증가율", "question": q, "scope": "in"}
    found = {"handoff": {"status": "ok", "targets": [target]}}
    seen = []

    async def fake_plan(question, spans, record):
        steps = [
            {"op": "get", "indicator": 0, "regions": "all", "years": ["2016", "2025"]},
            {"op": "change", "of": 0, "from": "2016", "to": "2025", "how": "rate"},
            {"op": "rank", "of": 1, "top": 1, "why": "상위 1"},
        ]
        return {"steps": steps, "answer": {"step": 2, "with": []}}

    class FakeGetter(composite.Getter):
        async def __call__(self, ind, regions, years, sex=None):
            seen.append(self.targets[ind])
            self.calls += 1
            rows = {"서울": {"2016": 100.0, "2025": 110.0}, "부산": {"2016": 100.0, "2025": 90.0}}
            return Table(rows, unit="명", label=self._name(ind))

    monkeypatch.setattr(composite, "plan", fake_plan)
    monkeypatch.setattr(composite, "Getter", FakeGetter)
    monkeypatch.setattr(composite, "_is_sido", lambda name: True)  # 지역 마스터(DB) 없이
    trace = {}
    out = asyncio.run(composite.answer(q, {"level": "시도"}, found, trace))
    assert (seen[0]["span"], seen[0]["dict"]) == ("인구", "총인구")
    assert "증가율" not in seen[0]["question"]
    assert out["status"] == "ok" and "서울" in out["answer"]
    assert trace["composite"]["fixed"] == ["get 측정 '인구 증가율' → '인구'"]


def test_filter_above_nation_names_the_base_value() -> None:
    """'전국보다 높은 시도': 기준인 전국 값을 문장에 밝히고 '높은인'이 되지 않는다"""
    from app.services.calculation import plan_exec

    class G:
        sources = []

    t = Table({"전남": {"2025": 28.5}, "서울": {"2025": 20.4}, "전국": {"2025": 22.2}}, unit="%")
    t.label = "고령인구 비율"
    out = plan_exec.filter_(t, {"above": "전국"})
    r = composite._result(out, G(), "시도")
    text = qa.summary(r)
    assert "고령인구 비율이 전국(22.20%)보다 높은 시도는 전체 2곳 중 1곳입니다" in text
    assert "전남(28.5%)" in text and "높은인" not in text and "이(가)" not in text


def test_getter_fetches_nation_and_asked_regions_without_the_question_change(monkeypatch) -> None:
    """get 은 그 해 값만: 질문 전체의 변화량 순위(rank_by · change_from) · 지역 평균
    (region_mean)을 물려받지 않는다.
    걸러내기 기준 전국 값은 따로, 질문이 정한 지역(춘천시)은 지역 값으로 가져온다"""
    from app.services.calculation import multi_indicator

    seen: list[tuple] = []

    async def one(asked, p, found, target, kind=None):
        seen.append((kind, p.get("regions"), p.get("rank_by") or p.get("region_mean")))
        if kind == "rank":
            ranking = [{"region": "서울", "value": 20.0}, {"region": "전남", "value": 28.0}]
            result = {"status": "ok", "year": 2025, "unit": "%", "ranking": ranking}
        else:
            region = p["regions"][0]
            value = 22.0 if region == "전국" else 5637
            result = {"status": "ok", "year": 2025, "unit": "%", "region": region, "value": value}
        return {"status": "ok", "result": result}, {"dynamic": []}

    monkeypatch.setattr(multi_indicator, "_one", one)
    targets = [{"span": "고령인구 비율", "question": "고령인구 비율", "conditions": {}}]
    parsed = {"rank_by": "increase", "change_from": 2021, "region_mean": True}
    getter = composite.Getter("질문", parsed, {}, targets, {})
    getter.need_nation = True
    t = asyncio.run(getter(0, "all", ["latest"]))
    assert t.single("전국") == 22.0 and t.single("전남") == 28.0
    assert seen == [("rank", [], False), ("value", ["전국"], False)]
    seen.clear()
    getter.pinned = ["춘천시"]
    t = asyncio.run(getter(0, ["춘천시"], ["latest"]))
    assert t.regions() == ["춘천시"] and seen == [("value", ["춘천시"], False)]


def test_single_target_without_span_uses_the_dictionary_indicator(monkeypatch) -> None:
    """지표 하나짜리 꾸러미(질문 전체가 지표 글)는 질문 이해의 사전 지표 이름으로 가져온다"""
    seen = {}

    async def fake_plan(question, spans, record):
        seen["spans"] = spans
        return None

    monkeypatch.setattr(composite, "plan", fake_plan)
    q = "최근 5년 인구 증가폭이 가장 큰 시도 상위 3곳"
    found = {"handoff": {"status": "ok", "targets": [{"question": q}]}}
    asyncio.run(composite.answer(q, {"indicator": "총인구"}, found, {}))
    assert seen["spans"] == ["총인구"]
    asyncio.run(composite.answer(q, {"indicator": "없는 지표"}, found, {}))
    assert seen["spans"] == [q]


def test_vague_threshold_is_disclosed_and_kept_on_the_plan_path() -> None:
    """'많은 편'처럼 기준 숫자가 없는 말: 3곳으로 정한 계획은 지금 경로로 돌려보내지 않고,
    정한 기준(몇 곳 중 몇 곳)을 답에 밝힌다"""
    steps = [
        {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"]},
        {"op": "rank", "of": 0, "top": 3, "ascending": True, "assumed": True},
    ]
    assert composite.simple_plan(steps) is False  # 정한 기준을 밝혀야 해서 계획 경로로
    ranked = Table({"가": {"2025": 1.0}, "나": {"2025": 2.0}}, None, "건", "x")
    ranked.meta["total_regions"] = 7
    notes = composite._assumed(steps, [Table({}, None, None, None), ranked])
    assert notes == ["질문에 정해진 기준이 없어 7곳 중 값이 적은 2곳으로 보았습니다"]
    # 질문에 개수가 있으면(assumed 없음) 밝히지 않는다
    assert composite._assumed([steps[0], {**steps[1], "assumed": None}], [ranked, ranked]) == []


def test_times_note_says_the_aligned_or_mixed_years() -> None:
    aligned = Table({"서울": {"2020": 9.0}}, None, "%", "x")
    aligned.meta["aligned"] = {"year": 2020, "latest": {"등록외국인 수": 2025, "1인 가구 수": 2020}}
    mixed = Table({"서울": {"2025": 1.0}}, None, "명", "y")
    mixed.meta["mixed"] = {"등록외국인 수": 2025, "1인 가구 수": 2020}
    assert composite._times([aligned]) == [
        "두 자료가 함께 있는 가장 최근 해인 2020년 값으로 맞춰 계산했습니다 "
        "(가장 최근 자료: 등록외국인 수 2025년, 1인 가구 수 2020년)"
    ]
    assert composite._times([mixed]) == [
        "두 자료에 함께 있는 해가 없어 "
        "등록외국인 수는 2025년, 1인 가구 수는 2020년 값으로 계산했습니다"
    ]


def test_parent_note_and_leads_skip_the_parent_step() -> None:
    from app.services.calculation.plan_exec import Table

    t = Table({"경기도": {}, "서울": {}}, order=["경기도", "서울"])
    t.meta["parent"] = {"경기도": ["수원시", "화성시"], "서울": ["강남구"]}
    assert composite._parents([t]) == ["속한 시도: 경기도(수원시 · 화성시), 서울(강남구)"]
    assert composite._lead([t], [{"op": "parent", "why": "속한 시도"}], [0]) == []


def test_answer_from_parent_regions_is_a_value_list_not_a_ranking() -> None:
    from app.services.review import answer_judge

    steps = [
        {"op": "get", "indicator": 0, "regions": "all", "years": ["latest"], "why": "사망자 수"},
        {"op": "rank", "of": 0, "top": 5, "why": "사망자 수 상위 5개 시군구"},
        {"op": "parent", "of": 1, "why": "속한 시도"},
        {"op": "get", "indicator": 1, "regions": {"from_step": 2}, "years": ["latest"]},
    ]
    assert composite._listed(steps, 3) == {"by": "사망자 수 상위 5개 시군구가 속한 시도"}
    assert composite._listed(steps[:2], 1) is None  # 순위 답은 그대로
    r = {
        "status": "ok",
        "indicator": "합계출산율",
        "unit": "명",
        "year": 2025,
        "level": "시도",
        "ranking": [{"rank": 1, "region": "충청북도", "value": 0.96}],
        "listed": {"by": "사망자 수 상위 5개 시군구가 속한 시도", "count": 1},
    }
    assert "순위가 아님" in answer_judge._shape(r, None)[0]
    assert qa._rank_text(r).startswith(
        "2025년 사망자 수 상위 5개 시군구가 속한 시도의 합계출산율은"
    )


def test_filter_phrase_is_left_to_the_gate_when_meaning_check_agreed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """(12/01) 뜻 대조가 사전 지표와 같은 통계라고 한 질문은 '…보다 많은 시도'라는 글자만으로
    복합으로 보내지 않는다: 판별(LLM)이 단순이라 하면 사전 답이 그대로다"""
    from app.services.ask import ask_session

    asked: list[str] = []

    async def gate(question, trace):
        asked.append(question)
        return False

    monkeypatch.setattr(composite, "is_composite", gate)
    q = "전입이 전출보다 많은 시도는?"
    res = {"status": "ok", "parsed": {}, "trace": {"dict_meaning": {"same": True, "why": ""}}}
    assert asyncio.run(ask_session._composite(q, res, None)) is None
    assert asked == [q]


def test_getter_keeps_regions_the_ranking_left_out_for_no_data(monkeypatch) -> None:
    """전체 지역을 가져올 때 값이 없어 순위에서 빠진 지역을 표에 남긴다 (meta no_data):
    합계 단계가 빼고 모은 지역으로 밝힌다 (#302 리뷰)"""
    from app.services.calculation import multi_indicator

    async def one(asked, p, found, target, kind=None):
        ranking = [{"region": "서울", "value": 20.0}, {"region": "부산", "value": 28.0}]
        result = {"status": "ok", "year": 2025, "unit": "명", "ranking": ranking}
        return {"status": "ok", "result": {**result, "missing_regions": ["대구"]}}, {"dynamic": []}

    monkeypatch.setattr(multi_indicator, "_one", one)
    targets = [{"span": "출생아 수", "question": "출생아 수", "conditions": {}}]
    getter = composite.Getter("질문", {}, {}, targets, {})
    t = asyncio.run(getter(0, "all", ["latest"]))
    assert t.regions() == ["서울", "부산"] and t.meta["no_data"] == ["대구"]


@pytest.mark.needs_data
@pytest.mark.parametrize(
    ("question", "indicator", "cond"),
    [
        ("고령인구 비율이 20%를 넘는 시도는 어디인가요?", "고령인구 비율", {"gt": 20}),
        ("합계출산율이 0.8 이상인 시도", "합계출산율", {"ge": 0.8}),
        ("인구가 5만 명이 안 되는 시군구는?", "총인구", {"lt": 50000}),
        ("고령인구 비율이 전국보다 높은 시도는?", "고령인구 비율", None),  # 기준이 값이 아니다
        ("매년 출생아 수가 1만 명 넘는 시도", "출생아 수", None),  # 다른 조건이 있다
        ("총인구가 20% 넘는 시도", "총인구", None),  # 단위가 다르다
        ("20세 이상 인구가 가장 많은 시도", "총인구", None),
    ],
)
def test_single_threshold_needs_no_llm_plan(real_rephrase, question, indicator, cond) -> None:
    parsed = {"type": "rank", "indicator": indicator, "regions": [], "level": "시도"}
    plan = composite.fixed_plan(question, parsed)
    assert (plan["steps"][1]["cond"] if plan else None) == cond
