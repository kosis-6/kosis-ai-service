"""새 흐름 응답 → 지금 화면(/ask AskResponse) 모양 (askflow/legacy.to_legacy).

모양만 바꾸는지(답 · 값을 고치지 않는지)와 상태마다 AskResponse 검증을 통과하는지 본다.
예문은 직접 지은 것 (평가 문항 아님).
"""

import pytest

from app.askflow import legacy, respond, tables
from app.schemas.ask import AskResponse
from app.services.presentation import figure

META = {
    "T1": {
        "tbl_id": "T1",
        "name": "시도별 출생아 수",
        "org": "통계청",
        "survey": "인구동향조사",
        "url": "https://kosis.kr/T1",
    }
}


@pytest.fixture(autouse=True)
def _no_db(monkeypatch):
    monkeypatch.setattr(tables, "meta", lambda t: META.get(t))
    monkeypatch.setattr(tables, "rows", lambda sql, args: [{"start_year": 2000, "end_year": 2024}])


def _answered(cells, op="value", chart=None):
    return {
        "question": "출생아 수 알려줘",
        "route": {"route": "stats", "question_full": "출생아 수 알려줘"},
        "pick": {"tbl_id": "T1"},
        "plan": {"restated": "출생아 수", "steps": [{"id": "s1", "op": op, "in": ["v1"]}]},
        "cells": {"found": {"v1": {"table": "T1"}}},
        "facts": {
            "shown": [{"from": "s1", "label": "출생아 수", "unit": "명", "cells": cells}],
            "steps": [{"id": "s1", "op": op, "in": ["v1"]}],
            "values": {"v1": {"source": "T1"}},
        },
        "answer": {
            "status": "answered",
            "text": "출생아 수는 23만 명입니다.",
            "summary": "출생아 수는 23만 명입니다.",
            "basis": ["2024년 전국 230,000명"],
            "notes": ["잠정치입니다"],
            "chart": chart,
        },
        "trace": [{"node": "answer", "status": "answered"}],
    }


def _check(res: dict) -> AskResponse:
    res["reportable"] = figure.reportable(res)
    return AskResponse(**res)


def test_answered_one_value_keeps_answer_and_is_reportable():
    state = _answered([{"value": 230000, "period": 2024, "region": "전국", "label": None}])
    res = legacy.to_legacy(respond.build(state, "sid"))
    out = _check(res)
    assert out.status == "ok"
    lead, rest = out.answer.split("\n\n", 1)
    assert lead == "출생아 수는 23만 명입니다."  # 답 문장은 고치지 않는다
    assert "- 2024년 전국 230,000명" in rest and "※ 잠정치입니다" in rest
    assert out.figure and out.figure.value == 230000 and out.figures is None
    assert out.reportable
    assert out.sources[0].tbl_id == "T1"
    # 수치 답도 기존 /ask 처럼 '이 수치의 통계표' 카드
    assert [c["tbl_id"] for c in out.tables["recommendations"]] == ["T1"]


def test_answered_trend_line_chart_and_series_figure():
    cells = [
        {"value": v, "period": p, "region": "서울특별시", "label": None}
        for p, v in ((2022, 40000), (2023, 39000), (2024, 38000))
    ]
    state = _answered(cells, chart={"type": "line", "from": "s1"})
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert out.chart and out.chart.type == "line"
    # 화면 약속: 꺾은선 행 이름은 연도 숫자 (화면이 '년'을 붙인다). 보기는 기존 규칙(charts.views)
    assert [r.label for r in out.chart.rows] == ["2022", "2023", "2024"]
    assert out.chart.views == ["line", "bar", "change", "table"]
    # 보고서 표의 연도 칸은 '2022년' 그대로 (기존 figure 와 같게)
    assert out.figure and out.figure.kind == "series"
    assert [r.label for r in out.figure.rows] == ["2022년", "2023년", "2024년"]


def test_answered_compare_bar_rows_named_by_region():
    cells = [
        {"value": 40000, "period": 2024, "region": "서울특별시", "label": None},
        {"value": 15000, "period": 2024, "region": "부산광역시", "label": None},
    ]
    state = _answered(cells, op="top_n", chart={"type": "bar", "from": "s1"})
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert out.chart and out.chart.category == "지역"
    assert [r.label for r in out.chart.rows] == ["서울특별시", "부산광역시"]
    assert out.figure and out.figure.kind == "ranking"
    assert [r.rank for r in out.figure.rows] == [1, 2]
    assert out.chart.views == ["bar", "table"]  # 지역이 셋 미만이면 지도 없음


def test_monthly_values_are_bars_not_lines():
    cells = [
        {"value": v, "period": p, "region": "전국", "label": None}
        for p, v in ((202609, 20000), (202610, 21000))
    ]
    state = _answered(cells, chart={"type": "line", "from": "s1"})
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert out.chart and out.chart.type == "bar" and out.chart.category == "시점"
    assert [r.label for r in out.chart.rows] == ["2026년 9월", "2026년 10월"]


def test_sido_bars_get_map_view():
    cells = [
        {"value": v, "period": 2024, "region": r, "label": None}
        for r, v in (("서울특별시", 3), ("부산광역시", 2), ("대구광역시", 1))
    ]
    state = _answered(cells, op="top_n", chart={"type": "bar", "from": "s1"})
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert out.chart.views == ["bar", "map", "table"] and out.chart.map.level == "시도"


@pytest.mark.parametrize("kind", ["metric_definition", "pick_cell", "region", "route"])
def test_clarify_each_kind_passes_schema(kind):
    state = {
        "question": "유입 우위 지수 알려줘",
        "route": {"route": "stats"},
        "answer": {
            "status": "clarify",
            "text": "이렇게 계산할까요?",
            "clarify": {
                "kind": kind,
                "options": ["가", "나"] if kind == "pick_cell" else [],
                "proposal": {"definition": "전입 ÷ 전출", "unit": ""}
                if kind == "metric_definition"
                else None,
            },
        },
    }
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert out.status == "clarify" and out.clarification and out.clarification.kind == kind
    assert out.answer.startswith("이렇게 계산할까요?")
    if kind == "metric_definition":
        assert "※ 제안한 정의: 정의: 전입 ÷ 전출" in out.answer
    assert not out.reportable


def test_refused_uses_reason_code_as_status():
    state = {
        "question": "왜 출생아가 줄었어?",
        "route": {"route": "refuse_causal", "reason": "원인 판단"},
        "answer": {"status": "refused", "text": "원인은 통계로 답하지 않습니다."},
    }
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert out.status == "causal" and out.answer == "원인은 통계로 답하지 않습니다."
    assert out.chart is None and out.figure is None


def test_table_guide_becomes_cards():
    state = {
        "question": "출생 관련 표",
        "route": {"route": "stats"},
        "pick": {"tbl_id": "T1"},
        "answer": {
            "status": "table_guide",
            "text": "가장 가까운 통계표는 '시도별 출생아 수'입니다.",
            "tables": [{"tbl_id": "T1", "brief": "시도별 출생아 수"}, {"tbl_id": "없는표"}],
        },
    }
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert out.status == "tables"
    cards = out.tables["recommendations"]
    assert [c["tbl_id"] for c in cards] == ["T1"]  # 표 정보가 없는 후보는 카드로 만들지 않는다
    assert cards[0]["period"] == "2000~2024"


def test_failed_passes_schema():
    state = {"question": "무언가", "answer": {"status": "failed", "text": "값을 낼 수 없었습니다."}}
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert out.status == "failed" and out.answer == "값을 낼 수 없었습니다."


def test_report_from_askflow_answers_uses_saved_snapshot(monkeypatch):
    """대화 기록(replay) → 보고서 snapshot → 보고서 글.
    LLM 없이 코드 문장으로도 끝까지 만들어진다"""
    import asyncio

    from app.services.ask import conversations
    from app.services.reporting import report_writer, reports

    async def no_llm(messages):
        raise RuntimeError("LLM 없음")

    monkeypatch.setattr(report_writer, "_ask", no_llm)
    snaps = []
    for i, (region, value) in enumerate((("서울특별시", 40000), ("부산광역시", 15000)), 1):
        state = _answered([{"value": value, "period": 2024, "region": region, "label": None}])
        res = legacy.to_legacy(respond.build(state, "sid"))
        res["reportable"] = figure.reportable(res)
        turn = {"response": conversations.replay(res), "question": f"{region} 출생아 수"}
        snaps.append({"turn_id": i, "snapshot": reports.snapshot_of(turn)})
    content = asyncio.run(report_writer.write("출생아 수 비교", None, snaps))
    items = content["items"]
    assert [it["figure"]["conditions"]["region"] for it in items] == ["서울특별시", "부산광역시"]
    assert content["summary"]


def _each_region(chart, units=("명", "명", "명")):
    """지역마다 따로 계산한 값 (결과 하나에 칸 하나씩)"""
    state = _answered([])
    regions = (("서울특별시", 9), ("부산광역시", 3), ("대구광역시", 2))
    state["facts"]["shown"] = [
        {
            "from": f"p{i}",
            "label": f"{r} 인구",
            "unit": u,
            "cells": [{"value": v, "period": 2024, "region": r, "label": None}],
        }
        for i, ((r, v), u) in enumerate(zip(regions, units, strict=True), 1)
    ]
    state["answer"]["chart"] = chart
    return state


def test_chart_from_list_joins_each_region_result():
    state = _each_region({"type": "bar", "from": ["p1", "p2", "p3"]})
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert [r.label for r in out.chart.rows] == ["서울특별시", "부산광역시", "대구광역시"]
    assert out.chart.category == "지역" and "map" in out.chart.views


def test_chart_from_list_with_different_units_is_not_drawn():
    state = _each_region({"type": "bar", "from": ["p1", "p2", "p3"]}, units=("명", "명", "%"))
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert out.chart is None


def test_chart_from_single_name_still_needs_two_values():
    state = _each_region({"type": "bar", "from": "p1"})
    assert _check(legacy.to_legacy(respond.build(state, "sid"))).chart is None


def test_figure_follows_existing_figure_shape():
    """추이 대표 값은 마지막 값 · 기간은 '2022~2024년' · 값은 화면 글의 자릿수 ·
    추계 표시는 계획에서"""
    cells = [
        {"value": v, "period": p, "region": "서울특별시", "label": None, "text": t}
        for p, v, t in ((2022, 1.23456, "1.2%"), (2023, 2.0, "2.0%"), (2024, 3.987, "4.0%"))
    ]
    state = _answered(cells)
    state["plan"]["values"] = [{"id": "v1", "projection": True}]
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    fig = out.figure
    assert fig.kind == "series" and fig.value == 4.0
    assert [r.value for r in fig.rows] == [1.2, 2.0, 4.0]
    assert fig.conditions.period == "2022~2024년"
    assert fig.is_projection  # 단계 s1 의 입력 v1 이 추계


def test_chart_title_from_answer_writer():
    state = _each_region({"type": "bar", "from": ["p1", "p2", "p3"], "title": "2024년 시도 인구"})
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert out.chart.title == "2024년 시도 인구"


SIDO5 = (("서울특별시", 19.5), ("부산광역시", 23.2), ("대구광역시", 21.0), ("인천광역시", 17.8))


def _stat_state(chart, extra_shown):
    """시도별 값(A) + 통계 결과들 (평균 · 상관 · 최빈 등)"""
    state = _answered([])
    a = {
        "from": "A",
        "label": "고령인구 비율",
        "unit": "%",
        "kind": "ratio",
        "cells": [
            {"value": v, "period": 2024, "region": r, "label": None, "text": f"{v}%"}
            for r, v in SIDO5
        ],
    }
    state["facts"]["shown"] = [a, *extra_shown]
    state["answer"]["chart"] = chart
    return state


def _one(name, value, text, unit="%", kind="ratio", region=""):
    return {
        "from": name,
        "label": name,
        "unit": unit,
        "kind": kind,
        "cells": [{"value": value, "period": 2024, "region": region, "label": None, "text": text}],
    }


def test_refs_from_answer_writer_become_chart_reference_lines():
    extra = [_one("평균", 20.375, "20.4%"), _one("최빈", 23.2, "부산광역시", unit="", kind="label")]
    chart = {"type": "bar", "from": "A", "refs": ["평균", "최빈", "없는이름"]}
    out = _check(legacy.to_legacy(respond.build(_stat_state(chart, extra), "sid")))
    # 글 결과(최빈) · 없는 이름은 긋지 않는다
    assert [(r.label, r.value) for r in out.chart.refs] == [("평균", 20.4)]


def test_ref_with_other_unit_is_not_drawn():
    extra = [_one("인구 합", 100, "100명", unit="명", kind="count")]
    chart = {"type": "bar", "from": "A", "refs": "인구 합"}
    out = _check(legacy.to_legacy(respond.build(_stat_state(chart, extra), "sid")))
    assert out.chart.refs is None


def test_text_results_stay_out_of_report_figures_and_numbers_keep_their_digits():
    extra = [
        _one("최빈 지역", 23.2, "부산광역시", unit="", kind="label"),
        _one(
            "상관",
            -0.14911051457383923,
            "짝 17개로 계산 (상관은 인과가 아님)",
            unit="",
            kind="number",
        ),
    ]
    res = legacy.to_legacy(respond.build(_stat_state(None, extra), "sid"))
    figs = {f["label"]: f for f in figure.figures(res)}
    assert "최빈 지역" not in figs  # 글 답('부산광역시')을 26.2 같은 숫자로 넣지 않는다
    # 설명 글 속 '17'을 자릿수로 읽어 0으로 만들지 않는다 (계산 엔진의 자릿수 규칙)
    assert figs["상관"]["value"] == -0.15
    # 지역이 넷이면 이름을 잇지 않고 지역 단위로
    assert figs["고령인구 비율"]["conditions"]["region"] == "시도"


def test_line_overlays_results_of_same_region_by_result_label():
    """원래 값과 3년 이동평균처럼 같은 지역 · 시점의 두 결과는 결과 라벨로 선을 가른다"""
    state = _answered([])
    raw = [(2021, 10.0), (2022, 8.0), (2023, 6.0), (2024, 7.0)]
    ma = [(2023, 8.0), (2024, 7.0)]
    state["facts"]["shown"] = [
        {
            "from": f,
            "label": lab,
            "unit": "명",
            "kind": "count",
            "cells": [{"value": v, "period": p, "region": "전국", "label": None} for p, v in vals],
        }
        for f, lab, vals in (("S", "출생아 수", raw), ("ma", "3년 이동평균", ma))
    ]
    state["answer"]["chart"] = {"type": "line", "from": ["S", "ma"]}
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert out.chart.series == ["출생아 수", "3년 이동평균"]
    assert [r.values for r in out.chart.rows] == [[10.0, None], [8.0, None], [6.0, 8.0], [7.0, 7.0]]


def test_region_bars_largest_first_unless_already_ordered():
    out = _check(
        legacy.to_legacy(respond.build(_stat_state({"type": "bar", "from": "A"}, []), "sid"))
    )
    assert [r.label for r in out.chart.rows] == [
        "부산광역시",
        "대구광역시",
        "서울특별시",
        "인천광역시",
    ]
    state = _stat_state({"type": "bar", "from": "A"}, [])
    state["facts"]["shown"][0]["cells"].sort(key=lambda c: c["value"])  # 작은 순 (bottom_n 등)
    out = _check(legacy.to_legacy(respond.build(state, "sid")))
    assert [r.label for r in out.chart.rows][0] == "인천광역시"


def test_value_from_a_series_keeps_the_input_period_span():
    state = _answered(
        [{"value": -6.55, "period": 2024, "region": "전국", "label": None, "text": "-6.5%"}]
    )
    state["plan"]["steps"] = [{"id": "s1", "op": "cagr", "in": ["v1"]}]
    state["facts"]["values"] = {
        "v1": {"cells": [{"period": y, "value": 1.0, "region": "전국"} for y in (2015, 2020, 2024)]}
    }
    fig = _check(legacy.to_legacy(respond.build(state, "sid"))).figure
    assert fig.value == -6.5 and fig.conditions.period == "2015~2024년"


def test_condition_chips_from_plan():
    state = _answered(
        [{"value": 1.0, "period": p, "region": "서울특별시", "label": None} for p in (2015, 2024)]
    )
    state["plan"]["values"] = [
        {
            "id": "v1",
            "region": {"names": ["서울특별시"]},
            "period": {"kind": "range"},
            "breakdown": {"sex": "여자"},
        }
    ]
    res = legacy.to_legacy(respond.build(state, "sid"), state=state)
    assert res["applied"] == [
        {"name": "지역", "value": "서울특별시", "source": "user"},
        {"name": "기간", "value": "2015~2024년", "source": "user"},
        {"name": "성별", "value": "여자", "source": "user"},
    ]
    _check(res)


def test_condition_chip_period_is_default_when_plan_used_latest():
    state = _answered([{"value": 1.0, "period": 2024, "region": "부산광역시", "label": None}])
    state["plan"]["values"] = [
        {"id": "v1", "region": {"names": ["부산광역시"]}, "period": {"kind": "latest"}}
    ]
    res = legacy.to_legacy(respond.build(state, "sid"), state=state)
    assert {"name": "기간", "value": "2024년", "source": "default"} in res["applied"]


def test_progress_steps_follow_graph_nodes(monkeypatch):
    """노드가 끝날 때마다 다음 처리 단계를 알린다 (그래프는 그대로, astream 만 지켜봄)"""
    import asyncio

    from app.askflow import graph
    from app.services.observability import progress

    class FakeGraph:
        async def astream(self, init, stream_mode):
            for node in ("route", "search", "pick", "plan", "check", "cells", "compute", "answer"):
                yield "updates", {node: {}}
            yield "values", {**init, "answer": {"status": "answered"}}

    monkeypatch.setattr(graph, "build", lambda: FakeGraph())
    seen = []
    monkeypatch.setattr(progress, "now", seen.append)
    final = asyncio.run(legacy.run_with_progress("질문", None))
    assert final["answer"]["status"] == "answered"
    assert seen == ["질문 이해", "통계표 찾기", "통계 조회·계산", "통계 조회·계산", "답변 정리"]


def test_period_text_orders_years_and_months_by_time():
    assert respond._period_text([202611, 2052]) == "2026년 11월 · 2052년"
    # 연간 값 뒤에 올해 최신 달이 이어지면 하나의 기간 (2026년까지 포함, 12/06)
    assert respond._period_text([2021, 2022, 2023, 2024, 2025, 202611]) == "2021년~2026년 11월"
    assert respond._period_text([202610, 202512]) == "2025년 12월~2026년 10월"
    assert respond._period_text([2024, 2015, 2020]) == "2015~2024년"


def test_condition_chips_survive_odd_plan_fields():
    """계획 칸이 글자 · 목록으로 와도 칩 때문에 500 이 나지 않는다 (12/05 8003 실측)"""
    state = _answered([{"value": 1.0, "period": 2024, "region": "충청남도", "label": None}])
    state["plan"]["values"] = [
        {"id": "v1", "region": "충청남도", "period": "latest", "breakdown": "계"},
        {
            "id": "v2",
            "region": {"names": ["충청북도"]},
            "period": [{"kind": "latest"}, {"kind": "year"}],
        },
    ]
    res = legacy.to_legacy(respond.build(state, "sid"), state=state)
    assert ("지역", "충청북도") in [(a["name"], a["value"]) for a in res["applied"]]
    _check(res)


def test_table_cards_always_offered():
    """표 안내는 항상 (세진 12/05): 수치 답은 쓴 표 + 관련 후보, 답하지 못해도 고른 표 · 후보"""
    META["T2"] = {**META["T1"], "tbl_id": "T2", "name": "다른 표"}
    try:
        state = _answered([{"value": 1.0, "period": 2024, "region": "서울특별시", "label": None}])
        state["answer"]["tables"] = [{"tbl_id": "T1"}, {"tbl_id": "T2"}]
        t = legacy.to_legacy(respond.build(state, "sid"))["tables"]
        assert [c["tbl_id"] for c in t["recommendations"]] == ["T1"]
        assert [c["tbl_id"] for c in t["related"]] == ["T2"]  # 답에 쓴 표는 다시 넣지 않음
        failed = {
            "question": "귀화자 수",
            "pick": {"tbl_id": "T1"},
            "answer": {
                "status": "failed",
                "text": "값을 낼 수 없었습니다.",
                "tables": [{"tbl_id": "T1"}, {"tbl_id": "T2"}],
            },
        }
        res = legacy.to_legacy(respond.build(failed, "sid"))
        assert res["status"] == "failed"
        assert [c["tbl_id"] for c in res["tables"]["recommendations"]] == ["T1", "T2"]
        _check(res)
    finally:
        META.pop("T2")


def test_flow_lines_show_each_node_briefly():
    state = _answered([{"value": 1.0, "period": 2024, "region": "서울특별시", "label": None}])
    state["plan"]["values"] = [
        {"id": "v1", "table": "T1", "breakdown": {"sex": "계", "other": ["사유: 계"]}}
    ]
    state["cells"]["found"]["v1"] = {"table": "T1", "spec": "CellSpec(table='T1', axes={1: [9]})"}
    state["cells"]["missing"] = []
    lines = {stage: (result, detail) for stage, result, detail in legacy._flow_lines(state)}
    assert lines["표 고르기"][0] == "T1"
    assert "사유: 계" in lines["계획"][1] and "s1=value(v1)" in lines["계획"][1]
    assert lines["칸 고르기"][0] == "찾음 1 · 못 찾음 0" and "axes" in lines["칸 고르기"][1]


def test_shown_value_reads_unit_first_texts():
    """'100명당 0.49' · '천명당 4.9'처럼 단위가 값 앞에 와도 화면 글의 자릿수로"""
    assert respond._shown_value({"value": 0.4912, "text": "100명당 0.49"}) == 0.49
    assert respond._shown_value({"value": 4.912, "text": "천명당 4.9"}) == 4.9
    assert respond._shown_value({"value": 41605.0, "text": "41,605명"}) == 41605


def test_reflect_runs_after_first_answer(monkeypatch):
    """첫 답은 점검을 기다리지 않고, 점검 · 다시 계산은 뒤에서 (세진 12/06)"""
    import asyncio

    from app.askflow import reflect

    first = _answered([{"value": 9.0, "period": 2024, "region": "서울특별시", "label": None}])
    second = _answered([{"value": 10.0, "period": 2024, "region": "서울특별시", "label": None}])
    second["answer"]["text"] = "고친 답 10입니다."
    gate = asyncio.Event()

    async def check(state):
        await gate.wait()  # 점검이 끝나지 않은 동안에도 첫 답은 이미 나가야 한다
        return {"retry": "replan", "user_note": "앗, 연도를 잘못 봤어요.", "problems": ["연도"]}

    async def rerun(reflection):
        assert reflection["text"]
        return second

    monkeypatch.setattr(reflect, "check", check)
    monkeypatch.setattr(reflect, "hint_text", lambda r: "힌트")

    async def main():
        rid = legacy.start_reflect(first, rerun, "sid")
        assert legacy.reflect_result(rid)["status"] == "checking"
        gate.set()
        for _ in range(50):
            await asyncio.sleep(0)
            if legacy.reflect_result(rid)["status"] == "revised":
                break
        return legacy.reflect_result(rid)

    got = asyncio.run(main())
    assert got["status"] == "revised" and got["note"] == "앗, 연도를 잘못 봤어요."
    assert got["answer"]["answer"].startswith("고친 답 10입니다.")
