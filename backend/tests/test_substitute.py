import asyncio

import pytest

from app.services import ask_session, dynamic_indicator, figure, qa
from app.services import substitute as sb

LABELS = [
    ("11", "서울특별시"),
    ("11650", "서초구"),
    ("1165055000", "반포본동"),
    ("1165056000", "반포1동"),
    ("1165057000", "반포2동"),
    ("44", "충청남도"),
    ("4415034000", "반포면"),
    ("11680", "강남구"),
    ("1168051000", "신사동"),
    ("11440", "마포구"),
    ("1144055000", "신사동"),
]


def test_founded_region_moves_to_first_year():
    q = {"type": "value", "year": 1980}
    r = {"status": "region_not_in_year", "available_from": 2012, "region": "세종특별자치시"}
    swap = sb.plan(q, r)
    assert swap.change == {"year": 2012}
    assert swap.lead.startswith("세종특별자치시는 2012년에 생겨 1980년 자료가 없어")
    assert swap.record()["because"] == "region_not_in_year"


def test_past_year_moves_to_first_year_but_future_does_not():
    r = {"status": "out_of_range", "available_years": [1970, 2025], "indicator": "이혼 건수"}
    swap = sb.plan({"type": "value", "year": 1965}, r)
    assert swap.change == {"year": 1970}
    assert "1965년 대신 가장 가까운 1970년" in swap.lead
    assert swap.record()["because"] == "out_of_range"
    assert sb.plan({"type": "value", "year": 2030}, r) is None


def test_trend_and_already_substituted_are_left_alone():
    r = {"status": "out_of_range", "available_years": [1970, 2025]}
    assert sb.plan({"type": "trend", "year": 1965, "start_year": 1960}, r) is None
    assert sb.plan({"type": "value", "year": 1965, "substituted": True}, r) is None


def test_follow_goes_on_to_first_collected_year():
    q = {"type": "value", "year": 1990}
    first = sb.plan(q, {"status": "region_not_in_year", "available_from": 2003, "region": "계룡시"})
    again = {"status": "out_of_range", "available_years": [2008, 2025]}
    swap = sb.follow(first, {**q, **first.change}, again)
    assert swap.change == {"year": 2008}
    assert (swap.before, swap.after) == ("1990년", "2008년")
    assert swap.lead.startswith("계룡시는 2003년에 생겼고 자료는 2008년부터 있어 1990년 대신")
    # 마지막 값(2008년)은 사전 자료 범위가 정했다: 지표마다 다른 까닭
    assert swap.record()["because"] == "out_of_range"


def test_nearest_band_prefers_most_overlap_by_ratio():
    bands = [(60, 64), (65, None), (65, 69), (70, 74), (75, 79)]
    assert sb.nearest_band((65, 72), bands, rate=True)[0] == (65, 69)
    assert sb.nearest_band((33, 38), [(30, 34), (35, 39)], rate=False)[0] == (35, 39)


def test_tied_bands_are_joined_for_counts_not_rates():
    bands = [(55, 59), (60, 64), (65, 69), (70, 74)]
    assert sb.nearest_band((62, 67), bands, rate=False)[0] == (60, 69)
    assert sb.nearest_band((62, 67), bands, rate=True)[0] == (60, 64)


def test_band_swap_uses_table_ranges():
    q = {"ages": [[33, 38]]}
    r = {
        "status": "band_mismatch",
        "available_band_ranges": [[30, 34], [35, 39]],
        "indicator": "등록외국인",
    }
    swap = sb.plan(q, r)
    assert swap.change["ages"] == [[35, 39]]
    assert swap.lead == "표에 33~38세 구간이 없어 가장 가까운 35~39세 값으로 답합니다."
    assert swap.others == ["30~34세"]


def test_dong_goes_up_to_its_sigungu_only_when_unique():
    assert sb.dong_parent("반포동", LABELS) == "서울특별시 서초구"
    assert sb.dong_parent("신사동", LABELS) is None  # 강남구 · 마포구 두 곳
    assert sb.dong_parent("서초구", LABELS) is None


def test_region_swap_from_unknown_dong():
    q = {"regions": ["반포동"]}
    swap = sb.plan(q, {"status": "unknown_region", "region": "반포동"}, LABELS)
    assert swap.change["regions"] == ["서울특별시 서초구"]
    assert swap.lead == "'반포동' 같은 읍면동 단위 자료는 없어 서초구 값으로 답합니다."


def test_region_swap_when_understanding_left_regions_empty():
    """질문 이해가 지역을 비우고 계산이 질문 글에서 생활권을 찾았어도 같은 대안 (11/30)"""
    q = {"regions": [], "sub_area": ["판교", "경기 성남시 분당구", []]}
    result = {"status": "unknown_region", "region": "판교", "alternative": "경기 성남시 분당구"}
    swap = sb.plan(q, result, LABELS)
    assert swap.change["regions"] == ["경기 성남시 분당구"]
    assert swap.lead == "'판교' 같은 읍면동 단위 자료는 없어 분당구 값으로 답합니다."
    # 다른 지역을 뽑았으면 바꾸지 않는다
    assert sb.plan({**q, "regions": ["서울"]}, result, LABELS) is None


def test_table_region_swap_needs_region_level_only():
    def resolve(name, year=None):
        return {
            "status": "ok",
            "kind": "시군구",
            "sido_name": "울산광역시",
            "display": "울산광역시 중구",
        }

    q = {"regions": ["울산 중구"]}
    swap = sb.table_region_swap(q, {"region_level": False}, resolve, "미혼모")
    assert swap.change == {"regions": ["울산광역시"]}
    assert "시도 단위까지만 집계돼 울산광역시 값으로" in swap.lead
    assert sb.table_region_swap(q, {"region_level": False, "year": False}, resolve, "") is None


def test_table_band_swap_needs_age_items_only():
    checks = {"class:연령": True, "item:18살에서 23살 사이": False, "region_level": True}
    swap = sb.table_band_swap({"ages": [[18, 23]]}, checks, [(15, 19), (20, 24)], "장애인 인구")
    assert swap.change["ages"] == [[20, 24]]
    checks["target"] = False
    assert sb.table_band_swap({"ages": [[18, 23]]}, checks, [(15, 19), (20, 24)], "") is None


@pytest.mark.parametrize("item", ["미혼", "18살에서 23살 사이 미혼"])
def test_table_alternative_keeps_non_age_conditions(item, monkeypatch):
    def bands(_tbl_id):
        pytest.fail("연령 외 조건이 남은 표의 연령 구간을 조회했습니다")

    async def run(_entry, _parsed):
        pytest.fail("연령 외 조건을 바꾼 표로 계산했습니다")

    monkeypatch.setattr(dynamic_indicator, "_age_bands", bands)
    entry = {
        "tbl_id": "T1",
        "checks": {"class:연령": True, "item:18살에서 23살 사이": False, f"item:{item}": False},
    }
    assert (
        asyncio.run(dynamic_indicator._substituted([entry], {"ages": [[18, 23]]}, run, {})) is None
    )


def test_dictionary_alternative_reports_and_inherits_the_calculated_age(monkeypatch):
    def compute(parsed):
        if parsed["ages"] == [[33, 38]]:
            return {"status": "band_mismatch", "available_band_ranges": [[30, 34], [35, 39]]}
        assert parsed["ages"] == [[35, 39]]
        return {
            "status": "ok",
            "indicator": "등록외국인 수",
            "unit": "명",
            "year": 2024,
            "region": "서울",
            "value": 100,
            "tbl_id": "T1",
        }

    monkeypatch.setattr(qa.computing, "_compute", compute)
    asked = {"type": "value", "ages": [[33, 38]], "year": 2024}
    res = asyncio.run(qa.answer(asked))
    assert asked["ages"] == [[33, 38]]
    assert res["result"]["changed_condition"]["from"] == "33~38세"
    assert figure.figure_of(res["result"], res["parsed"])["conditions"]["ages"] == "35~39세"
    assert ask_session.effective(res["parsed"], res["result"])["ages"] == [[35, 39]]


def test_rejected_dictionary_alternative_hands_off_the_original_age(monkeypatch):
    from app.services import dict_binding, table_guide

    async def compute(parsed, trace):
        return {
            "status": "ok",
            "indicator": "미혼 비율",
            "value": 38.62,
            "changed_condition": {"name": "연령", "applied": {"ages": [[35, 39]]}},
        }

    async def shadow(question, parsed, result):
        return {
            "decision": dict_binding.HAND_OFF,
            "reasons": ["질문 지표 불일치"],
            "requested_indicator": "등록외국인 수",
        }

    monkeypatch.setattr(qa.service, "_compute_fetching", compute)
    monkeypatch.setattr(dict_binding, "shadow", shadow)
    monkeypatch.setattr(qa.get_settings(), "binding_dict_gate", True)
    asked = {"type": "value", "indicator": "미혼", "grounded": True, "ages": [[33, 38]]}
    res = asyncio.run(qa.answer(asked, question="33~38세 미혼 등록외국인 수"))
    assert res["status"] == "unknown_indicator"
    assert res["parsed"]["ages"] == [[33, 38]]
    assert res["parsed"]["indicator"] == "등록외국인 수"
    assert "value" not in res["result"] and "changed_condition" not in res["result"]
    found = {"status": "ok", "answer": "요청하신 통계는 장래가구추계에서 확인할 수 있습니다."}
    fallback = table_guide.tables_answer(found, res)
    assert "모든 조건을 충족하는 수치를 확인하지 못했습니다" in fallback["answer"]
    assert fallback["tables"]["answer"] == fallback["answer"]


def test_mark_adds_field_and_lead():
    swap = sb.plan(
        {"type": "value", "year": 1965}, {"status": "out_of_range", "available_years": [1970, 2025]}
    )
    result = sb.mark({"status": "ok", "value": 1}, swap)
    assert result["changed_condition"]["to"] == "1970년"
    assert result["lead"] == swap.lead
    res = sb.mark_response({"answer": "1970년 값은 1입니다.", "result": {}}, swap)
    assert res["answer"].startswith(swap.lead + "\n")
    assert res["parsed"]["year"] == 1970


# ---------------------------------------------------------------- 11/28 PR 검토


def test_table_band_swap_only_for_age_cells() -> None:
    """안 맞은 칸이 연령이 아니면('미혼') 연령 대안을 하지 않는다 (그 칸을 연령으로 바꿔 끼웠다)"""
    q = {"ages": [[25, 29]], "age_group": "25~29세"}
    ten = [(20, 29), (30, 39)]
    swap = sb.table_band_swap(q, {"class:연령": True, "item:25~29세": False}, ten, "표")
    assert swap is not None and (swap.before, swap.after) == ("25~29세", "20~29세")
    assert sb.table_band_swap(q, {"class:연령": True, "item:미혼": False}, ten, "표") is None


def test_table_band_swap_skips_when_the_asked_band_exists() -> None:
    """물은 구간이 표에 있으면 '25~29세 → 25~29세' 대안을 내지 않는다"""
    q = {"ages": [[25, 29]], "age_group": "25~29세"}
    five = [(20, 24), (25, 29), (30, 34)]
    checks = {"class:연령": True, "item:25~29세": False}
    assert sb.table_band_swap(q, checks, five, "표") is None


def _part(name: str, cc: dict | None) -> dict:
    lead = (
        "세종특별자치시는 2012년에 생겨 1980년 자료가 없어 2012년 값으로 답합니다." if cc else None
    )
    return {
        "status": "ok",
        "indicator": name,
        "value": 1,
        "unit": "명",
        "region": "세종특별자치시",
        "year": 2012,
        **({"changed_condition": cc, "lead": lead} if cc else {}),
    }


CC = {"name": "연도", "from": "1980년", "to": "2012년", "because": "region_not_in_year"}


def test_split_answer_states_the_shared_change_once() -> None:
    """지표 여럿으로 나눈 답이 값마다 같은 대안(연도)을 했으면 바꾼 사실은 한 번 (11/29 #268)"""
    from app.services import qa

    split = {
        "status": "ok",
        "split_by": "indicator",
        "split": [_part("총인구", CC), _part("세대수", dict(CC))],
    }
    text = qa.summary(split)
    assert text.count("2012년에 생겨") == 1 and text.startswith("세종특별자치시는 2012년에 생겨")
    assert "총인구" in text and "세대수" in text
    assert sb.common_change(split) == CC


def test_split_answer_with_one_changed_part_keeps_its_own_lead() -> None:
    from app.services import qa

    split = {
        "status": "ok",
        "split_by": "indicator",
        "split": [_part("총인구", CC), _part("x", None)],
    }
    assert qa.summary(split).count("2012년에 생겨") == 1
    assert sb.common_change(split) is None  # 한 값만 바꿨으면 답 전체의 대안이 아니다


def test_judge_sees_the_shared_change_of_a_split_answer() -> None:
    from app.services import answer_judge, ask_session

    split = {
        "status": "ok",
        "split_by": "indicator",
        "split": [_part("총인구", CC), _part("세대수", dict(CC))],
    }
    assert "바꾼 조건: 연도 1980년 → 2012년" in answer_judge.describe(split, {})
    res = {"result": split}
    assert ask_session._disclosed_change(res, {"reason": "기간이 다름"})


# ---- 생활권 이름과 같은 이름의 동 (11/29 PR 검토 #268) ---------------------------------------
# 지어 쓴 코드: 41 경기 · 41190 부천시 · 26 부산 · 26350 해운대구 · 47110 포항시 · 47111 남구
DONGS = [
    ("41", "경기도"),
    ("41190", "부천시"),
    ("4119010100", "중동"),
    ("26", "부산광역시"),
    ("26350", "해운대구"),
    ("2635010100", "중1동"),
    ("47", "경상북도"),
    ("47110", "포항시"),
    ("47111", "남구"),
    ("4711110100", "송도동"),
]


def test_same_name_places_lists_every_sigungu_with_that_dong() -> None:
    assert sb.same_name_places("중동", DONGS) == [
        ("41190", "경기도 부천시"),
        ("26350", "부산광역시 해운대구"),
    ]
    assert sb.same_name_places("송도", DONGS) == [
        ("47111", "경상북도 포항시 남구")
    ]  # 일반구는 시까지


@pytest.fixture
def places(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.services import indicators

    codes = {"경기 부천시": "41190", "부산": "26", "해운대구": "26350", "경기": "41"}
    kinds = {"26": "시도", "41": "시도"}
    monkeypatch.setattr(qa.computing, "_dong_labels", lambda: DONGS)

    def resolve(name, *a, **k):
        code = codes.get(name)
        if code is None:
            return {"status": "unknown_region"}
        return {
            "status": "ok",
            "region_code": code,
            "kind": kinds.get(code, "시군구"),
            "display": name,
        }

    monkeypatch.setattr(indicators, "resolve_region", resolve)
    monkeypatch.setattr(
        indicators, "find_regions", lambda q: [n for n in ("부산", "해운대구", "경기") if n in q]
    )


@pytest.mark.parametrize(
    ("question", "placed"),
    [
        ("중동 인구", ["중동", "경기 부천시", ["부산광역시 해운대구"]]),  # 이름만: 다른 곳도 밝힌다
        ("부천 중동 인구", ["중동", "경기 부천시", []]),
        ("경기 중동 인구", ["중동", "경기 부천시", []]),
        ("해운대 중동 인구", ["중동", "부산광역시 해운대구", []]),  # 다른 곳의 동
        ("부산 중동 인구", ["중동", "부산광역시 해운대구", []]),  # 시도 안 같은 이름 동이 하나
    ],
)
@pytest.mark.usefixtures("places")
def test_sub_area_is_placed_by_the_region_said(question, placed) -> None:
    """'부산 해운대구 중동'을 부천시로 안내했다"""
    assert qa._placed_sub_area(question, "중동", "경기 부천시") == placed


def test_swap_lead_says_it_assumed_the_sub_area() -> None:
    q = {"regions": ["중동"], "sub_area": ["중동", "경기 부천시", ["부산광역시 해운대구"]]}
    result = {"status": "unknown_region", "region": "중동", "alternative": "경기 부천시"}
    swap = sb.region_swap(q, result, [])
    assert swap.lead == (
        "'중동'을 부천시 중동으로 보고 부천시 값으로 답합니다. 부산광역시 해운대구에도 '중동'이 "
        "있으니, 다른 곳이면 지역을 함께 말씀해 주세요."
    )
    plain = sb.region_swap({**q, "sub_area": ["중동", "경기 부천시", []]}, result, [])
    assert plain.lead == "'중동' 같은 읍면동 단위 자료는 없어 부천시 값으로 답합니다."


def test_table_alternative_stops_when_the_first_swapped_cell_is_suppressed(monkeypatch):
    """(실험 12/01) 구간을 바꿔 본 첫 표의 칸이 비공개(X)면 낮은 순위 표의 값으로 대안을 내지 않고
    비공개 안내로 끝낸다"""
    ran: list[str] = []
    trace: dict = {"dynamic": []}

    async def run(entry, _parsed):
        ran.append(entry["tbl_id"])
        if entry["tbl_id"] == "T1":
            trace["dynamic"].append({"tbl_id": "T1", "flag": "X", "cells": "항목 가"})
            return None
        return {"status": "ok", "result": {"status": "ok", "value": 1}}

    monkeypatch.setattr(dynamic_indicator, "_age_bands", lambda _t: [(15, 19), (20, 24)])
    monkeypatch.setattr(
        dynamic_indicator,
        "suppressed_answer",
        lambda parsed, tbl_id, cells: {
            "status": "missing_data",
            "suppressed": tbl_id,
            "cells": cells,
        },
    )
    checks = {"class:연령": True, "item:18살에서 23살 사이": False, "region_level": True}
    entries = [
        {"tbl_id": "T1", "tbl_nm": "첫 표", "kind": "a", "checks": dict(checks)},
        {"tbl_id": "T2", "tbl_nm": "옛 표", "kind": "a", "checks": dict(checks)},
    ]
    out = asyncio.run(dynamic_indicator._substituted(entries, {"ages": [[18, 23]]}, run, trace))
    assert out == {"status": "missing_data", "suppressed": "T1", "cells": "항목 가"}
    assert ran == ["T1"] and trace["handoff"]["suppressed"] == "T1"
