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
    monkeypatch.setattr(psb.dynamic_schema, "_unit", unit)
    monkeypatch.setattr(
        psb.plan_check.indicators,
        "resolve_region",
        lambda name, year=None, sigungu=False: {"status": "ok", "kind": KINDS[name]},
    )


KINDS = {"전국": "전국", "부산": "시도", "해운대구": "시군구"}

UNITS = {("T_STUDENT", "T1", "{2: ['000']}"): ("명", True)}


def unit(tbl_id, item, cells=None):
    return UNITS.get((tbl_id, item, str(cells)), (None, False))


@pytest.fixture
def llm(monkeypatch: pytest.MonkeyPatch) -> list:
    """LLM 대신 정해 둔 답을 차례로 돌려주고 (마지막 답은 되풀이), 받은 글을 모은다."""
    calls: list = []

    def answer(*raws):
        queue = list(raws)

        async def ask(text):
            calls.append(text)
            return queue.pop(0) if len(queue) > 1 else queue[0]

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
    assert s["unit"] == "명"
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


def test_wrong_cell_is_asked_again_with_problem(llm):
    llm[0](
        {"table": "T_STUDENT", "item": "T9", "why": "잘못 적음"},
        {"table": "T_STUDENT", "item": "T1", "filters": {"c2_id": "000"}, "why": "고침"},
    )
    plan, log = run([search_step()])
    assert (plan["steps"][0]["table"], plan["steps"][0]["item"]) == ("T_STUDENT", "T1")
    assert len(llm) == 3
    assert "앞서 낸 답의 틀린 점 (고쳐서 다시 낸다): 표 T_STUDENT 에 칸 T9 가 없음" in llm[2]
    assert [len(c) for c in log[0]["checks"]] == [1, 0]


def test_wrong_twice_gives_up(llm):
    llm[0]({"table": "T_OTHER", "item": "T1", "why": "후보 밖"})
    plan, log = run([search_step()])
    assert "table" not in plan["steps"][0]
    assert plan["steps"][0]["bind"]["cannot"] == "no_table"
    assert plan["steps"][0]["bind"]["problems"] == ["표 T_OTHER 는 후보 목록에 없음"]
    assert len(llm) == 3


DISTRICT = (
    [Dim(0, "항목", {"T1": "유학생 수 (명)"}), Dim(1, "행정구역별", {"21090": "해운대구"})],
    1,
    "시군구",
)

BOTH = [*CANDIDATES[:1], {"tbl_id": "T_DISTRICT", "tbl_nm": "시군구 유학생",
                          "start_year": 2010, "end_year": 2025, "score": 0.6}]  # fmt: skip


@pytest.fixture
def with_district(monkeypatch: pytest.MonkeyPatch) -> dict:
    monkeypatch.setitem(SCHEMAS, "T_DISTRICT", DISTRICT)
    return {**TARGET, "candidates": BOTH}


def test_candidates_without_asked_region_level_are_not_shown(llm, with_district):
    llm[0]({"table": "T_DISTRICT", "item": "T1", "why": "시군구 표"})
    plan, log = run([search_step(regions=["해운대구"])], targets=[with_district])
    assert (plan["steps"][0]["table"], plan["steps"][0]["item"]) == ("T_DISTRICT", "T1")
    assert "T_STUDENT" not in llm[1] and "T_DISTRICT" in llm[1]
    assert log[0]["dropped"] == [["T_STUDENT", "시도 단위까지만 있음 (시군구 물음)"]]
    assert len(llm) == 2


def test_dropped_table_picked_by_llm_is_asked_again(llm, with_district):
    llm[0](
        {"table": "T_STUDENT", "item": "T1", "why": "유학생 수"},
        {"table": "T_DISTRICT", "item": "T1", "why": "시군구 표"},
    )
    plan, log = run([search_step(regions=["해운대구"])], targets=[with_district])
    assert plan["steps"][0]["table"] == "T_DISTRICT"
    assert "표 T_STUDENT 는 후보 목록에 없음" in llm[2]


def test_no_candidate_with_asked_years_skips_llm(llm):
    llm[0]({"table": "T_STUDENT", "item": "T1", "why": "유학생 수"})
    plan, log = run([search_step(years=["2000"])])
    assert "table" not in plan["steps"][0]
    assert plan["steps"][0]["bind"]["cannot"] == "period_unsupported"
    assert log[0]["dropped"] == [["T_STUDENT", "2006~2025년만 있음 (2000 물음)"]]
    assert len(llm) == 1


def test_no_candidate_with_asked_region_level_skips_llm(llm):
    llm[0]({"table": "T_STUDENT", "item": "T1", "why": "유학생 수"})
    plan, log = run([search_step(regions=["해운대구"])])
    assert plan["steps"][0]["bind"]["cannot"] == "category_unsupported"
    assert len(llm) == 1


def test_bare_dim_names_become_filter_keys():
    fixed = psb.filter_keys({"c2": "50", "C3": "1", "c4_id": "0", "x": "9"})
    assert fixed == {"c2_id": "50", "c3_id": "1", "c4_id": "0", "x": "9"}


def test_cell_unit_unknown_is_none():
    assert psb.cell_unit({"table": "T_STUDENT", "item": "T2", "filters": {}}) is None


def test_label_falls_back_to_item_name(llm):
    llm[0]({"table": "T_STUDENT", "item": "T1", "filters": {"c2_id": "000"}, "why": "유학생 수"})
    plan, log = run([search_step()], targets=[{**TARGET, "span": None}])
    assert plan["steps"][0]["label"] == "유학생 수"


def test_item_name_unknown_table_is_none():
    assert psb.item_name({"table": "T_MISSING", "item": "T1"}) is None


def test_several_items_are_kept_as_a_list(llm):
    llm[0]({"table": "T_STUDENT", "item": ["T1", "T2", "T1"], "filters": {"c2_id": "000"},
            "why": "유학생과 어학연수생"})  # fmt: skip
    plan, log = run([search_step()], targets=[{**TARGET, "span": None}])
    s = plan["steps"][0]
    assert s["item"] == ["T1", "T2"]
    assert s["label"] == "유학생 수 · 어학연수생 수"
    assert s["unit"] == "명"


def test_one_item_in_a_list_becomes_one_code():
    assert psb.item_codes(["T1"]) == "T1"
    assert psb.item_codes("T1") == "T1"
