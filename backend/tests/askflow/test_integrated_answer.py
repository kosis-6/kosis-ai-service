import asyncio
import json

import pytest

from app.agent import integrated, integrated_screen, result_evidence
from app.askflow import engine
from app.askflow.exec.fetch import CellSpec
from app.services.observability import request_log


@pytest.mark.parametrize("revised", ["서울 98,765명", ""])
def test_failed_rewrite_uses_existing_results_and_discloses_gaps(monkeypatch, revised):
    drafts = iter(["서울 98,765명", revised])
    calls = []

    async def write(user):
        calls.append(user)
        return next(drafts), "test"

    monkeypatch.setattr(integrated, "_write", write)
    monkeypatch.setenv("ASKFLOW_SHOW_DRAFT", "1")
    observations = [
        {
            "tool": "query_statistics",
            "results": [{"label": "출생아 수", "cells": [{"where": "서울", "text": "39,456명"}]}],
            "changed": ["조회 시점 2024년 → 2023년"],
            "missing": ["부산 자료 없음"],
        }
    ]

    answer, _, checks = asyncio.run(integrated._write_checked("서울 39,456명", observations))

    assert len(calls) == 2
    assert "98,765" in calls[1]
    assert "98,765" not in answer
    assert "서울 39,456명" in answer
    assert "2024년 → 2023년" in answer
    assert "부산 자료 없음" in answer
    assert checks[-1]["fallback"] is True


def test_writer_rejects_swapped_values_and_renders_factual_references(monkeypatch):
    drafts = iter(["서울 12,866명, 부산 39,456명", "- [[S1#1]]\n- [[S1#2]]"])

    async def write(user):
        return next(drafts), "test"

    monkeypatch.setattr(integrated, "_write", write)
    observations = [
        {
            "tool": "query_statistics",
            "results": [
                {
                    "label": "출생아 수",
                    "cells": [
                        {"ref": "S1#1", "where": "서울 2023", "text": "39,456명"},
                        {"ref": "S1#2", "where": "부산 2023", "text": "12,866명"},
                    ],
                }
            ],
        }
    ]
    answer, _, checks = asyncio.run(integrated._write_checked("서울·부산 출생아 수", observations))
    assert checks[0]["evidence"]
    assert "서울 2023: 39,456명" in answer
    assert "부산 2023: 12,866명" in answer
    assert "[[" not in answer


def test_calculation_flows_to_answer_report_chart_and_request_log(monkeypatch, tmp_path):
    inputs = {
        "pets": ("개·고양이 보유 가구", 2_997_522, 1),
        "total": ("전체 일반가구", 20_926_710, 2),
        "other": ("기타 동물만 키우는 가구", 131_440, 3),
    }
    card = {"tbl_id": "DT_PETS", "name": "반려동물 가구 통계", "basis": "2020", "url": None}
    state = {
        "plan": {"values": [{"id": key, "measure": name} for key, (name, _, _) in inputs.items()]},
        "cells": {
            "found": {
                key: {"table": "DT_PETS", "spec": CellSpec("DT_PETS", item, {1: [5]}, {})}
                for key, (_, _, item) in inputs.items()
            }
        },
        "facts": {
            "shown": [
                {
                    "from": key,
                    "label": name,
                    "unit": "가구",
                    "cells": [
                        {"region": "전국", "period": 2020, "value": value, "text": f"{value:,}가구"}
                    ],
                }
                for key, (name, value, _) in inputs.items()
            ],
            "values": {
                key: {
                    "source": ["실제 선택한 칸"],
                    "unit": "가구",
                    "cells": [
                        {"region": "전국", "period": 2020, "value": value, "text": f"{value:,}가구"}
                    ],
                }
                for key, (_, value, _) in inputs.items()
            },
        },
    }
    monkeypatch.setattr(engine.respond, "_sources", lambda _: [card])
    got = engine.result(state)
    session = {"refs": {}, "results": {}, "drawn": []}
    lookup = integrated._observe_lookup("S1", "2020년 전국 가구", got, session)

    async def combine_and_draw():
        percent, _ = await integrated._run_tool(
            {
                "tool": "combine",
                "op": "percent",
                "inputs": ["S1#1", "S1#2"],
                "label": "개·고양이 보유 비율",
            },
            "C2",
            session,
        )
        other, _ = await integrated._run_tool(
            {
                "tool": "combine",
                "op": "percent",
                "inputs": ["S1#3", "S1#2"],
                "label": "기타 동물만 보유 비율",
            },
            "C3",
            session,
        )
        chart, _ = await integrated._run_tool(
            {"tool": "make_chart", "sources": ["C2", "C3"], "view": "bar"}, "G4", session
        )
        return percent, other, chart

    percent, other, chart = asyncio.run(combine_and_draw())
    assert chart["problems"] == []
    assert [row["value"] for row in session["drawn"][0]["rows"]] == [14.32, 0.63]
    lookups = integrated._full_lookups([lookup, percent, other], session)
    report = integrated_screen._report_data("ok", {"lookups": lookups})
    assert report["reportable"]
    result = report["report_data"]["lookups"][1]
    assert result["id"] == "C2"
    assert result["results"][0]["cells"][0]["value"] == pytest.approx(14.323904713)
    assert result["sources"] == [card["name"]]
    assert result_evidence.statements([percent])["C2"].endswith("14.32%")
    path = tmp_path / "requests.jsonl"
    calculations = [{"id": "C2", "calculation": percent["calculation"]}]
    request_log.log_request(
        "개·고양이 비율", {"trace": {"integrated": {"calculations": calculations}}}, path=path
    )
    record = json.loads(path.read_text())
    calc = record["calculations"][0]["calculation"]
    assert calc["steps"][0]["in"] == ["S1#1", "S1#2"]
    denominator = calc["inputs"]["S1#2"]
    assert denominator["value"] == 20_926_710
    assert list(denominator["lookup"]["inputs"]) == ["total"]
    source = denominator["lookup"]["inputs"]["total"]
    assert (source["table"], source["item"], source["filters"]) == ("DT_PETS", 2, {"1": [5]})


_PETS = [
    {
        "tool": "query_statistics",
        "calculation": {
            "inputs": {
                "pet_total": {"label": "반려동물 보유 가구"},
                "other_only": {"label": "기타 동물만"},
            },
            "steps": [{"id": "s1", "op": "subtract", "in": ["pet_total", "other_only"]}],
        },
        "results": [
            {
                "from": "pet_total",
                "label": "반려동물 보유 가구",
                "cells": [{"ref": "S1#1", "where": "전국 2020", "text": "3,128,962가구"}],
            },
            {
                "from": "other_only",
                "label": "기타 동물만 키우는 가구",
                "cells": [{"ref": "S1#2", "where": "전국 2020", "text": "131,440가구"}],
            },
            {
                "from": "s1",
                "label": "개 또는 고양이를 키우는 가구",
                "cells": [{"ref": "S1#3", "where": "전국 2020", "text": "2,997,522가구"}],
            },
        ],
        "changed": [
            "pet_total: 가장 최근 자료가 2020년임",
            "other_only: 가장 최근 자료가 2020년임",
        ],
    }
]


def test_inline_reference_gets_value_only_and_line_reference_gets_full_statement():
    facts = result_evidence.statements(_PETS)
    short = result_evidence.values(_PETS)
    draft = "2020년 전국에서 개나 고양이를 키우는 가구는 [[S1#3]]입니다.\n- [[S1#1]]"
    assert result_evidence.validate_draft(draft, facts) == []
    got = result_evidence.render_draft(draft, facts, short)
    assert got.splitlines()[0] == "2020년 전국에서 개나 고양이를 키우는 가구는 2,997,522가구입니다."
    assert got.splitlines()[1] == "- 반려동물 보유 가구 · 전국 2020: 3,128,962가구"


def test_meanings_mark_calculation_result_and_ingredients_without_values():
    meant = result_evidence.meanings(_PETS)
    assert meant["S1#3"] == "개 또는 고양이를 키우는 가구 · 전국 2020 (계산 결과)"
    assert meant["S1#1"].endswith("(계산 재료)")
    assert not any("3,128,962" in m for m in meant.values())


def test_written_statistics_still_rejected_but_label_question_and_age_numbers_allowed():
    facts = result_evidence.statements(_PETS)
    assert result_evidence.validate_draft("전국은 [[S1#3]], 전체는 3,128,962가구입니다.", facts)
    allowed = "서울 1인 가구 비율\n65세 이상 · 최근 5년"
    ok = "1인 가구와 65세 이상, 최근 5년을 보면 [[S1#3]]입니다."
    assert result_evidence.validate_draft(ok, facts, allowed) == []
    assert result_evidence.validate_draft("숫자만 씀", facts)


def test_question_number_is_allowed_only_with_the_same_unit():
    facts = result_evidence.statements(_PETS)
    allowed = "2024년 서울 1인 가구 비율은?\n하위 3곳"
    assert result_evidence.validate_draft("서울 1인 가구는 [[S1#3]]입니다.", facts, allowed) == []
    assert result_evidence.validate_draft("하위 3곳은 [[S1#3]]입니다.", facts, allowed) == []
    invented = [
        "[[S1#3]]로, 1년 전보다 1%p 늘었습니다.",
        "[[S1#3]]이고 1인 가구는 2,024만 명입니다.",
        "[[S1#3]], 3 %입니다.",
    ]
    for draft in invented:
        assert result_evidence.validate_draft(draft, facts, allowed), draft


def test_fallback_hides_internal_value_ids_and_merges_repeated_notes():
    got = integrated._fallback(_PETS)
    assert "pet_total" not in got and "other_only" not in got
    assert got.count("가장 최근 자료가 2020년임") == 1
