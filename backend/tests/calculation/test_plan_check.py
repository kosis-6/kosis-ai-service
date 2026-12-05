import pytest

from app.services.calculation.plans import plan_check
from app.services.table_binding.dynamic.dynamic_schema import Dim

SCHEMA = (
    [
        Dim(0, "항목", {"T4": "이혼"}),
        Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"}),
        Dim(2, "동거기간별", {"00": "계", "50": "20년이상"}),
    ],
    1,
    "시도",
)

TARGET = {"candidates": [{"tbl_id": "T_DIVORCE", "start_year": 1990, "end_year": 2025}]}

KINDS = {"전국": "전국", "서울": "시도", "강남구": "시군구"}


@pytest.fixture(autouse=True)
def no_statistics_db(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(plan_check.dynamic_schema, "schema", lambda tbl: SCHEMA)
    monkeypatch.setattr(
        plan_check.indicators,
        "resolve_region",
        lambda name, year=None, sigungu=False: {"status": "ok", "kind": KINDS[name]},
    )


def step(**kw):
    base = {"op": "get", "table": "T_DIVORCE", "item": "T4", "filters": {"c2_id": "50"},
            "regions": ["서울"], "years": ["2023"]}  # fmt: skip
    return {**base, **kw}


def codes(s, parsed=None):
    return [p["code"] for p in plan_check.check_step(s, TARGET, parsed or {})]


def test_good_pick_passes():
    assert codes(step()) == []
    assert codes(step(regions="all", years=["latest"])) == []


@pytest.mark.parametrize(
    ("changed", "code"),
    [
        ({"table": "T_OTHER"}, "not_candidate"),
        ({"item": "T9"}, "no_item"),
        ({"filters": {"c2_id": "77"}}, "no_code"),
        ({"filters": {"c9_id": "00"}}, "no_code"),
        ({"filters": {"c1_id": "11"}}, "no_code"),
        ({"regions": ["강남구"]}, "region_level"),
        ({"years": ["1980"]}, "period"),
        ({"years": ["1985~1995"]}, "period"),
    ],
    ids=["후보밖표", "없는칸", "없는코드", "없는분류", "지역분류", "지역단위", "기간", "구간"],
)
def test_problem_is_found(changed, code):
    assert codes(step(**changed)) == [code]


def test_all_regions_use_asked_level():
    assert codes(step(regions="all"), {"level": "시군구"}) == ["region_level"]


def test_retry_only_for_llm_mistakes():
    mistake = plan_check.check_step(step(item="T9"), TARGET, {})
    unsupported = plan_check.check_step(step(years=["1980"]), TARGET, {})
    assert plan_check.retryable(mistake) and not plan_check.retryable(unsupported)
    assert not plan_check.retryable([])


@pytest.mark.parametrize(
    ("changed", "reason"),
    [
        ({"table": "T_OTHER"}, "no_table"),
        ({"item": "T9"}, "no_table"),
        ({"filters": {"c2_id": "77"}}, "category_unsupported"),
        ({"regions": ["강남구"]}, "category_unsupported"),
        ({"years": ["1980"], "item": "T9"}, "period_unsupported"),
    ],
)
def test_reason_of_problems(changed, reason):
    assert plan_check.reason_of(plan_check.check_step(step(**changed), TARGET, {})) == reason


AGE_SCHEMA = (
    [
        Dim(0, "항목", {"T00": "1인가구"}),
        Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"}),
        Dim(2, "연령별", {"000": "합계", "200": "20대", "025": "20~24세", "030": "25~29세",
                        "035": "30~34세", "080": "80~84세", "085": "85세이상"}),
    ],
    1,
    "시도",
)  # fmt: skip


def age_problems(filters, ages, monkeypatch):
    monkeypatch.setattr(plan_check.dynamic_schema, "schema", lambda tbl: AGE_SCHEMA)
    s = step(item="T00", filters=filters)
    return [p["why"] for p in plan_check.check_step(s, TARGET, {"ages": ages})]


@pytest.mark.parametrize(
    "filters",
    [{"c2_id": ["025", "030"]}, {"c2_id": "200"}],
)
def test_age_codes_covering_the_band_pass(filters, monkeypatch: pytest.MonkeyPatch):
    assert age_problems(filters, [[20, 29]], monkeypatch) == []


def test_half_of_the_band_is_asked_again(monkeypatch: pytest.MonkeyPatch):
    why = age_problems({"c2_id": "025"}, [[20, 29]], monkeypatch)
    assert why == ["20~29세는 c2_id 코드 200, 025, 030 를 모두 골라야 함"]
    assert plan_check.retryable([{"code": "no_code"}])


def test_total_code_for_asked_age_is_asked_again(monkeypatch: pytest.MonkeyPatch):
    assert age_problems({"c2_id": "000"}, [[20, 29]], monkeypatch)


def test_overlapping_age_codes_are_asked_again(monkeypatch: pytest.MonkeyPatch):
    why = age_problems({"c2_id": ["200", "025", "030"]}, [[20, 29]], monkeypatch)
    assert why and "겹침" in why[0]


def test_open_band_needs_top_code(monkeypatch: pytest.MonkeyPatch):
    assert age_problems({"c2_id": ["080", "085"]}, [[80, None]], monkeypatch) == []
    assert age_problems({"c2_id": "080"}, [[80, None]], monkeypatch)
    assert plan_check.band_codes(AGE_SCHEMA[0][2], [[80, None]]) == ["080", "085"]


def test_unknown_code_in_list(monkeypatch: pytest.MonkeyPatch):
    why = age_problems({"c2_id": ["025", "999"]}, [[20, 29]], monkeypatch)
    assert why == ["표 T_DIVORCE 의 c2_id 에 코드 999 가 없음"]
