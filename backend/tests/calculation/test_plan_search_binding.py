import asyncio

import pytest

from app.core.stats_db import StatsTableMissing
from app.services.calculation.plans import plan_search_binding as psb
from app.services.table_binding.dynamic.dynamic_schema import Dim

NATIONS = {"000": "계", **{f"{100 + i}": f"나라{i}" for i in range(40)}, "150": "베트남"}

SCHEMAS = {
    "T_STUDENT": (
        [
            Dim(0, "항목", {"T1": "유학생 수 (명)", "T2": "어학연수생 수 (명)"}),
            Dim(1, "행정구역별", {"00": "전국", "21": "부산광역시"}),
            Dim(2, "국적별", NATIONS),
        ],
        1,
        "시도",
    ),
    "T_AGE": (
        [
            Dim(0, "항목", {"T1": "인구 (명)"}),
            Dim(
                1,
                "연령별",
                {
                    "000": "합계",
                    "020": "15~19세",
                    "025": "20~24세",
                    "030": "25~29세",
                    "035": "30~34세",
                },
            ),
        ],
        None,
        "전국",
    ),  # fmt: skip
}

CANDIDATES = [
    {"tbl_id": "T_STUDENT", "tbl_nm": "외국인 유학생 현황", "start_year": 2006,
     "end_year": 2025, "score": 0.82},
    {"tbl_id": "T_MISSING", "tbl_nm": "적재 안 된 표", "score": 0.5},
]  # fmt: skip

TARGET = {"span": "외국인 유학생 수", "dict": None, "candidates": CANDIDATES}


@pytest.fixture(autouse=True)
def fake_schema(monkeypatch: pytest.MonkeyPatch) -> None:
    def schema(tbl_id):
        if tbl_id not in SCHEMAS:
            raise StatsTableMissing(f"{tbl_id} 없음", tbl_id)
        return SCHEMAS[tbl_id]

    monkeypatch.setattr(psb.dynamic_schema, "schema", schema)


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> list:
    """LLM 대신 정해 둔 답을 돌려주고, 받은 글을 모은다."""
    calls: list = []

    def answer(raw):
        async def ask(text):
            calls.append(text)
            return raw

        monkeypatch.setattr(psb, "_ask", ask)

    calls.append(answer)
    return calls


def search_step(**kw):
    return {"op": "get", "indicator": 0, "regions": ["부산"], "years": ["2024"],
            "bind": {"route": "search", "reason": "not_in_dict"}, **kw}  # fmt: skip


def run(steps, targets=(TARGET,), **parsed):
    return asyncio.run(
        psb.bind_search({"steps": steps}, list(targets), {"sex": "계", **parsed}, "부산 유학생 수")
    )


def test_unloaded_table_is_left_out():
    assert [c.tbl_id for c in psb.cards(CANDIDATES)] == ["T_STUDENT"]


def test_card_hides_region_codes_and_trims_long_classes():
    card = psb.cards(CANDIDATES)[0]
    text = psb.card_text(1, card, {"베트남"}, None)
    assert "[후보 1] T_STUDENT · 외국인 유학생 현황 · 2006~2025 · 점수 0.82" in text
    assert "분류1 지역: 시도 단위" in text
    assert "부산광역시" not in text
    nations = next(line for line in text.splitlines() if "국적별" in line)
    assert nations.split(": ", 1)[1].startswith("000 계 · 150 베트남")
    assert f"(모두 {len(NATIONS)}개)" in nations


def test_age_class_shows_only_asked_band():
    card = psb.Card("T_AGE", "연령별 인구", (2015, 2025), 0.7, "전국", None, SCHEMAS["T_AGE"][0])
    asked = psb.card_text(1, card, set(), [[20, 29]])
    assert "025 20~24세 · 030 25~29세 (모두 5개)" in asked
    assert "15~19세" not in asked
    assert "000 합계 (모두 5개)" in psb.card_text(1, card, set(), None)


def test_llm_pick_fills_table_and_cells(llm):
    llm[0]({"table": "T_STUDENT", "item": "T1", "filters": {"c2_id": "000"}, "why": "유학생 수"})
    plan, log = run([search_step()])
    s = plan["steps"][0]
    assert (s["table"], s["item"], s["filters"]) == ("T_STUDENT", "T1", {"c2_id": "000"})
    assert s["label"] == "외국인 유학생 수"
    assert s["bind"] == {"route": "search_llm", "reason": "not_in_dict"}
    assert log[0]["candidates"] == [["T_STUDENT", 0.82]]
    assert log[0]["picked"] == {"table": "T_STUDENT", "item": "T1"}
    assert "가져올 지표: 외국인 유학생 수" in llm[1]


def test_llm_cannot_keeps_reason(llm):
    llm[0]({"cannot": "period_unsupported", "why": "2024년 없음"})
    plan, log = run([search_step()])
    assert "table" not in plan["steps"][0]
    assert plan["steps"][0]["bind"]["cannot"] == "period_unsupported"
    assert log[0]["cannot"] == "period_unsupported"


def test_no_candidates_means_no_table_without_llm(llm):
    llm[0]({"table": "X", "item": "Y", "why": ""})
    plan, log = run([search_step()], targets=[{"span": "무언가", "candidates": []}])
    assert plan["steps"][0]["bind"]["cannot"] == "no_table"
    assert len(llm) == 1


@pytest.mark.parametrize(("raw", "error"), [(None, "not_json"), ({"why": "모름"}, "no_pick")])
def test_unusable_llm_answer_is_recorded(llm, raw, error):
    llm[0](raw)
    plan, log = run([search_step()])
    assert "table" not in plan["steps"][0]
    assert plan["steps"][0]["bind"]["error"] == error
    assert log[0]["error"] == error


def test_dictionary_steps_do_not_call_llm(llm):
    llm[0]({"table": "X", "item": "Y", "why": ""})
    done = {"op": "get", "indicator": 0, "table": "DT_1B8000H", "item": "T10",
            "bind": {"route": "dict"}}  # fmt: skip
    plan, log = run([done, {"op": "rank", "of": 0, "top": 3}])
    assert plan["steps"][0] == done
    assert log == [] and len(llm) == 1
