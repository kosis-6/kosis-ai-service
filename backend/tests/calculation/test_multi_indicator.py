import asyncio

import pytest

from app.services import qa
from app.services.calculation import multi_indicator
from app.services.statistics import indicators
from app.services.table_binding import dynamic_indicator as d

BASE = {"type": "value", "regions": ["서울특별시"], "year": 2020, "sex": "계"}


def _target(span, role="measure", scope="in", cands=("T1",)):
    return {
        "span": span,
        "question": f"2020년 서울 {span}",
        "role": role,
        "scope": scope,
        "conditions": {},
        "together": [],
        "candidates": [{"tbl_id": c, "tbl_nm": f"{c} 표", "checks": {}} for c in cands],
    }


def _found(targets, op="none"):
    return {
        "status": "ok",
        "recommendations": [{"tbl_id": "T1", "tbl_nm": "T1 표"}],
        "handoff": {
            "status": "ok",
            "understanding": {"conditions": {}},
            "targets": targets,
            "combine": {"op": op, "note": None, "out_of_scope": []},
        },
    }


def _value(name, value, unit="가구", region="서울특별시", year=2020):
    result = {
        "status": "ok", "indicator": name, "kind": "count", "unit": unit, "value": value,
        "region": region, "year": year, "sex": "계", "source": f"{name} 표",
        "basis": f"{name} 기준", "tbl_id": f"T_{name}", "url": None, "notes": [],
    }  # fmt: skip
    return {"status": "ok", "answer": f"{name} {value}", "result": result, "parsed": {}}


def _rank(name, regions):
    rows = [{"region": r, "value": 100 - i, "rank": i + 1} for i, r in enumerate(regions)]
    result = {
        "status": "ok", "indicator": name, "kind": "count", "unit": "명", "year": 2020,
        "sex": "계", "ranking": rows, "order": "높은 순", "level": "시도",
        "total_regions": len(rows), "source": f"{name} 표", "basis": "기준",
        "tbl_id": f"T_{name}", "url": None, "notes": [],
    }  # fmt: skip
    return {"status": "ok", "result": result}


@pytest.fixture
def world(monkeypatch):
    state: dict = {"values": {}, "asked": []}

    async def fake_target(question, parsed, found, target, trace, multi=False):
        state["asked"].append((target["span"], parsed["type"], tuple(parsed.get("regions") or [])))
        got = state["values"].get(target["span"])
        return got(parsed) if callable(got) else got

    async def no_cache(question, parsed, trace):
        return None

    monkeypatch.setattr(d, "_compute_target", fake_target)
    monkeypatch.setattr(d, "cached_answer", no_cache)
    monkeypatch.setattr(indicators, "spec", lambda name: None)
    monkeypatch.setattr(indicators, "canonical_name", lambda name: None)
    return state


def run(question, found, parsed=None):
    trace: dict = {}
    res = asyncio.run(multi_indicator.answer(question, parsed or BASE, found, trace))
    return res, trace


def test_several_indicators_side_by_side(world) -> None:
    world["values"] = {
        "1인 가구 수": _value("1인 가구 수", 100),
        "통근 인구": _value("통근 인구", 50, "명"),
    }
    res, trace = run(
        "2020년 서울 1인 가구 수와 통근 인구",
        _found([_target("1인 가구 수"), _target("통근 인구")]),
    )
    assert res["status"] == "ok" and res["result"]["split_by"] == "indicator"
    assert [p["indicator"] for p in res["result"]["split"]] == ["1인 가구 수", "통근 인구"]
    assert [t["status"] for t in trace["multi"]["targets"]] == ["ok", "ok"]


def test_partial_success_keeps_numbers_and_points_to_table(world) -> None:
    world["values"] = {"1인 가구 수": _value("1인 가구 수", 100), "통근 인구": None}
    res, _ = run("질문", _found([_target("1인 가구 수"), _target("통근 인구", cands=("T9",))]))
    assert res["status"] == "ok" and res["result"]["value"] == 100
    assert "통근 인구는 통계표에서 바로 계산하지 못했습니다 ('T9 표'" in res["answer"]


def test_nothing_computed_is_none(world) -> None:
    res, _ = run("질문", _found([_target("가"), _target("나")]))
    assert res is None


def test_out_of_scope_targets_are_not_computed(world) -> None:
    world["values"] = {"1인 가구 수": _value("1인 가구 수", 100)}
    run("질문", _found([_target("전세 가격", scope="out"), _target("1인 가구 수")]))
    assert [a[0] for a in world["asked"]] == ["1인 가구 수"]


def test_diff_subtracts_same_units(world) -> None:
    world["values"] = {"전입": _value("전입", 300, "명"), "전출": _value("전출", 120, "명")}
    res, _ = run("2020년 서울 전입과 전출 차이", _found([_target("전입"), _target("전출")], "diff"))
    assert res["result"]["value"] == 180 and res["result"]["op"] == "−"


def test_diff_with_different_units_is_side_by_side(world) -> None:
    world["values"] = {"혼인": _value("혼인", 300, "건"), "출생": _value("출생", 120, "명")}
    res, _ = run("질문", _found([_target("혼인"), _target("출생")], "diff"))
    assert res["result"]["split_by"] == "indicator"
    assert "직접 계산하지 않고 나란히" in res["answer"]


def test_ratio_later_indicator_is_numerator(world) -> None:
    world["values"] = {
        "1인 가구": _value("1인 가구", 400),
        "노인 1인 가구": _value("노인 1인 가구", 100),
    }
    found = _found([_target("1인 가구"), _target("노인 1인 가구")], "ratio")
    res, trace = run("2020년 서울 1인 가구 중 노인 1인 가구 비율", found)
    assert res["result"]["value"] == 25.0 and res["result"]["unit"] == "%"
    assert trace["multi"]["ratio_by"] == "rule"


@pytest.mark.parametrize("same_cell", [True, False])
def test_ratio_distinguishes_same_cell_from_equal_counts(world, same_cell) -> None:
    den, num = "이혼 부부", "미성년 자녀가 없는 이혼 부부"
    world["values"] = {den: _value(den, 7, "건"), num: _value(num, 7, "건")}
    source_cell = {
        "table": "DT_DIVORCE",
        "region_code": "11",
        "periods": [2020, 2020],
        "monthly": False,
        "filters": {"item_key": ["total"]},
    }
    world["values"][den]["result"]["source_cell"] = source_cell
    world["values"][num]["result"]["source_cell"] = (
        source_cell
        if same_cell
        else {**source_cell, "filters": {"item_key": ["no_minor_children"]}}
    )
    found = _found([_target(den), _target(num)], "ratio")
    res, trace = run("2020년 서울 이혼 부부 중 미성년 자녀가 없는 이혼 부부 비율", found)
    if same_cell:
        assert res is None
        assert trace["multi"]["ratio_skip"] == "분자와 분모가 같은 원자료 항목을 사용함"
    else:
        assert res["result"]["value"] == 100.0
        assert res["result"]["unit"] == "%"


def test_ratio_asked_as_rate_word_is_percent(world) -> None:
    """'-률/-율'로 물은 비율은 % ('외국인 여성과 결혼한 사람들 중의 이혼률'이 0.391배로 나왔다)"""
    den, num = "외국인 여성과 결혼한 사람들", "외국인 여성과 결혼한 사람들 중의 이혼률"
    world["values"] = {den: _value(den, 14677, "건"), num: _value(num, 5743, "건")}
    tables = {
        num: "시도/시군구/외국인 아내의 국적별 이혼",
        den: "시도/시군구/외국인 아내의 국적별 혼인",
    }
    targets = [
        {
            **_target(span),
            # 계획의 검색어는 LLM 말이라 값보다 셀 수 있다: 표 이름이 먼저다
            "search": f"시도별 외국인 아내 혼인자 중 {span} 수",
            "candidates": [{"tbl_id": f"T_{span}", "tbl_nm": tables[span], "checks": {}}],
        }
        for span in (num, den)
    ]
    found = _found(targets, "ratio")
    found["handoff"]["combine"].update(num=num, den=den)
    res, trace = run("2015년 외국인 여성과 결혼한 사람들 중의 이혼률", found)
    assert res["result"]["unit"] == "%" and res["result"]["value"] == 39.13
    # 구절이 꼬여('… 사람들 중 … 사람들 중의 이혼률 비율') 값을 읽은 표 이름으로 바꾼다
    assert trace["multi"]["ratio_names"] == ["외국인 아내의 이혼 건수", "외국인 아내의 혼인 건수"]
    # 제목은 물은 말에서 끝말만 '비율'로, 무엇을 나눴는지는 값 뒤 괄호에
    assert res["answer"].startswith(
        "2020년 서울특별시의 외국인 여성과 결혼한 사람들 중의 이혼 비율은 39.13%"
        "(외국인 아내의 이혼 건수 ÷ 외국인 아내의 혼인 건수 × 100)입니다."
    )
    assert (
        "- 계산: 외국인 아내의 이혼 건수 5,743건 ÷ 외국인 아내의 혼인 건수 14,677건"
        in (res["answer"])
    )

    # 다른 사건의 건수끼리 나눈 비율: 정의 주석
    assert (
        "※ 같은 해 외국인 아내의 이혼 건수를 같은 해 외국인 아내의 혼인 건수로 나눈 값으로, "
        "혼인한 사람 중 이혼한 비율과는 다릅니다"
    ) in res["answer"]


@pytest.mark.parametrize(
    ("num_name", "den_name", "units", "note"),
    [
        (
            "외국인 아내의 이혼 건수",
            "외국인 아내의 혼인 건수",
            ("건", "건"),
            "같은 해 외국인 아내의 이혼 건수를 같은 해 외국인 아내의 혼인 건수로 나눈 값으로, "
            "혼인한 사람 중 이혼한 비율과는 다릅니다",
        ),
        (
            "사망 건수",
            "출생 건수",
            ("건", "건"),
            "같은 해 사망 건수를 같은 해 출생 건수로 나눈 값으로, "
            "같은 대상을 따라가며 센 비율과는 다릅니다",
        ),
        ("미혼 취업자 수", "미혼 인구 수", ("명", "명"), None),  # 사건 건수가 아니면 없음
    ],
)
def test_event_ratio_note(num_name, den_name, units, note) -> None:
    num, den = {"unit": units[0]}, {"unit": units[1]}
    assert multi_indicator.event_ratio_note(num_name, den_name, num, den) == note


def test_event_ratio_note_names_the_years_when_they_differ() -> None:
    """두 연도의 값을 나눈 비율은 '같은 해'라고 적지 않고 실제 연도를 적는다 (#297 리뷰)"""
    num, den = {"unit": "건", "year": 2025}, {"unit": "건", "year": 2024}
    note = multi_indicator.event_ratio_note("이혼 건수", "혼인 건수", num, den)
    assert note == (
        "2025년 이혼 건수를 2024년 혼인 건수로 나눈 값으로, 혼인한 사람 중 이혼한 비율과는 다릅니다"
    )
    same = multi_indicator.event_ratio_note("이혼 건수", "혼인 건수", num, {**den, "year": 2025})
    assert same.startswith("같은 해 이혼 건수를 같은 해 혼인 건수로 나눈 값으로")


def _named(span, search=None, tbl_nm=None):
    cands = [{"tbl_id": f"T_{span}", "tbl_nm": tbl_nm, "checks": {}}] if tbl_nm else []
    return {**_target(span), "search": search, "candidates": cands}


@pytest.mark.parametrize(
    ("tn", "td", "names"),
    [
        # 보통은 질문 구절 그대로 (분자가 분모를 품는 '중 … 비율'은 정상)
        (_named("노인 1인 가구"), _named("1인 가구"), ("노인 1인 가구", "1인 가구", False)),
        (_named("통근 인구"), _named("1인 가구 수"), ("통근 인구", "1인 가구 수", False)),
        # 분자 구절이 '분모 + 중'을 품으면: 표 이름이 없으면 검색어로
        (
            _named("미혼 남성 중 취업자", "시도별 취업자 수"),
            _named("미혼 남성", "시도별 미혼 남성 인구"),
            ("취업자 수", "미혼 남성 인구", True),
        ),
        # 표 이름이 있으면 표 이름이 먼저
        (
            _named("미혼 남성 중 취업자", "시도별 취업자 수", "시도/성별 미혼 취업자"),
            _named("미혼 남성", "시도별 미혼 남성 인구", "시도/성별 미혼 인구"),
            ("미혼 취업자 수", "미혼 인구 수", True),
        ),
    ],
)
def test_ratio_names_keep_spans_unless_tangled(tn, td, names) -> None:
    num, den = _value(_span_of(tn), 1)["result"], _value(_span_of(td), 2)["result"]
    assert multi_indicator.ratio_names(tn, td, num, den) == names


def _span_of(target):
    return target["span"]


@pytest.mark.parametrize(
    ("span", "title"),
    [
        ("외국인 여성과 결혼한 사람들 중의 이혼률", "외국인 여성과 결혼한 사람들 중의 이혼 비율"),
        ("외국인 아내 이혼율", "외국인 아내 이혼 비율"),
        ("1인 가구 중 노인 비율", "1인 가구 중 노인 비율"),
        ("미혼 남성 중 취업자", "미혼 남성 중 취업자 비율"),
        # 계획은 구절을 질문에서 그대로 복사해 조사가 붙어 온다
        ("외국인 아내 이혼율은", "외국인 아내 이혼 비율"),
        ("사망률의", "사망 비율"),
        ("1인 가구 중 노인 비율은", "1인 가구 중 노인 비율"),
        # 비율이 아닌 -률 낱말은 끝말을 바꾸지 않는다
        ("법률", "법률 비율"),
    ],
)
def test_rate_title_changes_only_the_last_word(span, title) -> None:
    assert multi_indicator.rate_title(span) == title


@pytest.mark.parametrize(
    ("question", "rate"),
    [
        ("2015년 외국인 여성과 결혼한 사람들 중의 이혼률", True),
        ("외국인 아내 이혼율은 얼마야", True),
        ("1인 가구 중 노인 1인 가구 비율", True),
        ("출생아 수는 사망자 수의 몇 배야", False),
        ("출생률은 사망률의 몇 배야", False),  # 몇 배를 물으면 배
        ("통근 인구에 비해 1인 가구 수는 얼마나 되나", False),
        # 비율이 아닌 -률/-율 낱말
        ("법률상 혼인 건수 대비 이혼 건수", False),
        ("효율이 높은 시도의 인구 대비 출생아 수", False),
        ("환율 오른 해 외국인 수 대비 귀화자 수", False),
    ],
)
def test_asks_rate(question, rate) -> None:
    assert multi_indicator.asks_rate(question) is rate


def _ratio_found(num=None, den=None):
    found = _found([_target("1인 가구 수"), _target("통근 인구")], "ratio")
    found["handoff"]["combine"].update(num=num, den=den)
    return found


@pytest.fixture
def two_counts(world):
    world["values"] = {
        "1인 가구 수": _value("1인 가구 수", 800),
        "통근 인구": _value("통근 인구", 200, "명"),
    }


@pytest.mark.usefixtures("two_counts")
def test_ratio_times_is_first_over_second() -> None:
    res, trace = run("2020년 서울 1인 가구 수는 통근 인구의 몇 배야", _ratio_found())
    assert res["result"]["value"] == 4.0 and trace["multi"]["ratio_by"] == "rule"


def test_explicit_years_are_read_separately_before_dividing(world) -> None:
    first, second = "2016년 출생아 수", "2025년 출생아 수"
    seen = []

    def by_year(parsed):
        seen.append(parsed["year"])
        value = {2016: 400, 2025: 200}.get(parsed["year"])
        return _value("출생아 수", value, "명", year=parsed["year"]) if value else None

    world["values"] = {first: by_year, second: by_year}
    found = _found([_target(first), _target(second)], "ratio")
    found["handoff"]["combine"].update(num=first, den=second)
    res, _ = run(f"{first}는 {second}의 몇 배인가요?", found, {**BASE, "year": 2025})
    assert seen == [2016, 2025]
    assert (res["result"]["value"], res["result"]["unit"]) == (2, "배")
    assert res["result"]["period_label"] == "2016년 · 2025년"


@pytest.mark.usefixtures("two_counts")
def test_rule_wins_over_the_plan() -> None:
    found = _ratio_found(num="통근 인구", den="1인 가구 수")
    res, trace = run("2020년 서울 1인 가구 수는 통근 인구의 몇 배야", found)
    assert res["result"]["value"] == 4.0 and trace["multi"]["ratio_by"] == "rule"


@pytest.mark.usefixtures("two_counts")
def test_plan_decides_when_no_rule_matches() -> None:
    found = _ratio_found(num="1인 가구 수", den="통근 인구")
    res, trace = run("2020년 서울 통근 인구에 비해 1인 가구 수는 얼마나 되나", found)
    assert res["result"]["value"] == 4.0 and trace["multi"]["ratio_by"] == "plan"


@pytest.mark.usefixtures("two_counts")
def test_default_is_later_over_earlier() -> None:
    found = _ratio_found(num="외국인", den="통근 인구")
    res, trace = run("2020년 서울 통근 인구에 비해 1인 가구 수는 얼마나 되나", found)
    assert res["result"]["value"] == 0.25 and trace["multi"]["ratio_by"] == "default"


NO_YEAR = {"type": "value", "regions": ["서울특별시"], "year": None, "sex": "계"}


def _by_year(name, values, unit="명", as_of=None):
    latest = max(values)

    def got(parsed):
        year = parsed.get("year") or latest
        if year not in values:
            return None
        res = _value(name, values[year], unit, year=year)
        if as_of and not parsed.get("year"):
            res["result"]["as_of"] = as_of
        return res

    return got


def test_different_latest_years_are_aligned_to_the_common_year(world) -> None:
    world["values"] = {
        "외국인 유학생": _by_year("외국인 유학생", {2025: 30, 2024: 20}),
        "다문화 학생": _by_year("다문화 학생", {2024: 5}),
    }
    found = _found([_target("외국인 유학생"), _target("다문화 학생")])
    res, trace = run("서울 외국인 유학생과 다문화 학생 수", found, NO_YEAR)
    assert [(p["year"], p["value"]) for p in res["result"]["split"]] == [(2024, 20), (2024, 5)]
    assert "모두 있는 2024년으로 맞췄습니다" in res["answer"]
    assert trace["multi"]["aligned"] == {"year": 2024, "done": True}


def test_aligned_values_are_then_subtracted(world) -> None:
    world["values"] = {
        "전입": _by_year("전입", {2025: 300, 2024: 250}),
        "전출": _by_year("전출", {2024: 120}),
    }
    res, _ = run(
        "서울 전입과 전출 차이", _found([_target("전입"), _target("전출")], "diff"), NO_YEAR
    )
    assert res["result"]["value"] == 130 and res["result"]["op"] == "−"


def test_latest_month_value_is_aligned_to_the_last_annual_year(world, monkeypatch) -> None:
    monkeypatch.setattr(indicators, "_data_years", lambda: (1992, 2025))
    world["values"] = {
        "주민": _by_year("주민", {2026: 110, 2025: 100}, as_of="2026년 10월 말"),
        "등록 차량": _by_year("등록 차량", {2025: 40}, "대"),
    }
    res, _ = run("서울 주민과 등록 차량", _found([_target("주민"), _target("등록 차량")]), NO_YEAR)
    assert [(p["year"], p["value"]) for p in res["result"]["split"]] == [(2025, 100), (2025, 40)]
    assert all(not p.get("as_of") for p in res["result"]["split"])


def test_values_of_the_same_month_are_not_realigned(world) -> None:
    month = "2026년 10월 말"
    world["values"] = {
        "주민": _by_year("주민", {2026: 110, 2025: 100}, as_of=month),
        "어르신": _by_year("어르신", {2026: 21, 2025: 20}, as_of=month),
    }
    res, trace = run("서울 주민과 어르신", _found([_target("주민"), _target("어르신")]), NO_YEAR)
    assert [(p["year"], p["value"]) for p in res["result"]["split"]] == [(2026, 110), (2026, 21)]
    assert "aligned" not in trace["multi"] and "맞췄습니다" not in res["answer"]


def test_alignment_keeps_first_values_when_recompute_fails(world) -> None:
    world["values"] = {
        "가": _by_year("가", {2025: 30}),
        "나": _by_year("나", {2020: 5}),
    }
    res, trace = run("서울 가와 나", _found([_target("가"), _target("나")]), NO_YEAR)
    assert [p["year"] for p in res["result"]["split"]] == [2025, 2020]
    assert "맞췄습니다" not in res["answer"]
    assert trace["multi"]["aligned"] == {"year": 2020, "done": False}


def test_no_alignment_when_the_question_says_a_year(world) -> None:
    world["values"] = {
        "가": _by_year("가", {2025: 30, 2020: 10}),
        "나": _by_year("나", {2020: 5}),
    }
    found = _found([_target("가"), _target("나")])
    res, trace = run("2020년 서울 가와 나", found, {**NO_YEAR, "year": 2020})
    assert "aligned" not in trace["multi"]
    same = {"가": _value("가", 1, year=2020), "나": _value("나", 2, year=2020)}
    world["values"] = same
    _, trace = run("서울 가와 나", found, NO_YEAR)
    assert "aligned" not in trace["multi"]


def test_compare_same_unit_adds_gap_line(world) -> None:
    world["values"] = {"가": _value("가", 300, "명"), "나": _value("나", 120, "명")}
    res, _ = run("질문", _found([_target("가"), _target("나")], "compare"))
    assert "가가 나보다 180명 많습니다" in res["answer"]


def test_compare_leads_with_larger_side_gap_and_times(world) -> None:
    """(12/01) compare 도 큰 쪽 · 차이 · 몇 배를 첫 줄에 (which_larger 와 같은 한 줄)"""
    world["values"] = {"가": _value("가", 300, "명"), "나": _value("나", 120, "명")}
    res, _ = run("질문", _found([_target("가"), _target("나")], "compare"))
    assert res["answer"].splitlines()[0] == "가가 나보다 많습니다 (차이 180명, 2.5배)"
    assert res["result"]["verdict"]["larger"] == "가"


def test_filter_then_lookup_uses_top_region(world) -> None:
    world["values"] = {
        "인구": lambda p: _rank("인구", ["경기도", "서울특별시"]),
        "출생아": lambda p: _value("출생아", 7, "명", region=p["regions"][0]),
    }
    found = _found([_target("인구", role="filter"), _target("출생아")], "filter_then_lookup")
    res, _ = run("인구가 가장 많은 시도의 출생아 수", found)
    assert ("인구", "rank", ()) in world["asked"]
    assert ("출생아", "value", ("경기도",)) in world["asked"]
    assert "인구가 가장 높은 지역은 경기도입니다" in res["answer"]


def test_filter_then_lookup_needs_a_word_that_picks_one_region(world) -> None:
    # 계획이 대상의 조건('…가 함께 사는 가구의')을 거르는 지표로 나눴다: 1위 지역을 골라 그
    # 지역으로 답하면 질문한 지역(부산 금정구)을 버린다. 이 계산을 하지 않는다
    world["values"] = {
        "부부와 형제자매가 사는 가구": lambda p: _rank("가구", ["경기도 고양시"]),
        "85세 이상 인구": lambda p: _value("85세 이상 인구", 7, "명", region=p["regions"][0]),
    }
    targets = [_target("부부와 형제자매가 사는 가구", role="filter"), _target("85세 이상 인구")]
    found = _found(targets, "filter_then_lookup")
    parsed = {**BASE, "regions": ["부산광역시 금정구"]}
    res, trace = run("부산 금정구 부부와 형제자매가 사는 가구의 85세 이상 인구", found, parsed)
    assert res is None and world["asked"] == []
    assert trace["multi"]["skip"] == "고르는 말이 없는 filter_then_lookup"


def test_filter_then_lookup_lowest_region_says_lowest(world) -> None:
    world["values"] = {
        "인구": lambda p: _rank("인구", ["세종특별자치시", "제주특별자치도"]),
        "출생아": lambda p: _value("출생아", 3, "명", region=p["regions"][0]),
    }
    found = _found([_target("인구", role="filter"), _target("출생아")], "filter_then_lookup")
    res, _ = run("인구가 가장 적은 시도의 출생아 수", found)
    assert "인구가 가장 낮은 지역은 세종특별자치시입니다" in res["answer"]


def test_intersect_of_regions(world) -> None:
    world["values"] = {
        "인구": lambda p: _rank("인구", ["경기도", "서울특별시", "부산광역시"]),
        "출생아": lambda p: _rank("출생아", ["서울특별시", "세종특별자치시", "경기도"]),
    }
    found = _found([_target("인구"), _target("출생아")], "intersect")
    res, _ = run(
        "인구도 많고 출생아도 많은 시도는 어디야?", found, {**BASE, "type": "rank", "top": 2}
    )
    assert "모두 상위 2곳에 드는 지역은 서울특별시입니다" in res["answer"]


def test_intersect_of_one_group_has_no_number(world) -> None:
    found = _found(
        [_target("노인 1인 가구", cands=("T1",)), _target("연금 수급자", cands=("T2",))],
        "intersect",
    )
    res, _ = run("2020년 서울 노인 1인 가구 중 연금 수급자 수", found)
    assert res["status"] == "no_joint_table" and "value" not in res["result"]
    assert "함께 만족하는 대상을 따로 집계한 통계표를 찾지 못했습니다" in res["answer"]
    assert res["tables"]["recommendations"][0]["tbl_id"] == "T1"
    # 조건마다의 값을 먼저 계산해 본다 (둘 다 못 내면 거절 그대로)
    assert [a[0] for a in world["asked"]] == ["노인 1인 가구", "연금 수급자"]


def test_intersect_without_joint_table_shows_each_value(world, monkeypatch) -> None:
    """두 조건을 함께 가진 수를 집계한 표가 없으면 거절 대신 조건마다의 값을 보이고, 함께 가진
    수는 알 수 없다고 첫 문장에 밝힌다 (밝힌 대안이라 판정에 넘기지 않는다)"""
    world["values"] = {
        "노인 1인 가구": _value("노인 1인 가구", 300),
        "연금 수급자": _value("연금 수급자", 900, "명"),
    }
    found = _found([_target("노인 1인 가구"), _target("연금 수급자")], "intersect")
    monkeypatch.setattr(multi_indicator, "_dictionary_value", lambda res: True)  # 사전 지표
    res, _ = run("2020년 서울 노인 1인 가구 중 연금 수급자 수", found)
    assert res["status"] == "ok" and res["result"]["no_joint_each"]
    first = res["answer"].split("\n")[0]
    assert "'노인 1인 가구' · '연금 수급자' 조건을 함께 가진 대상을" in first
    assert "그 수는 알 수 없습니다" in first
    assert [p["indicator"] for p in res["result"]["split"]] == ["노인 1인 가구", "연금 수급자"]


def test_intersect_uses_joint_table_for_original_question(world) -> None:
    question = "2025년 기준 서울 외국인 중 2024년에 입국한 베트남 국적자 수"
    found = _found(
        [
            _target("베트남 국적자 수", cands=("DT_1JA1610",)),
            _target("입국 시점", cands=("DT_1JA1610",)),
        ],
        "intersect",
    )
    world["values"][question] = _value("2024년 입국 베트남 외국인 수", 5706, "명", year=2025)

    parsed = {
        **BASE,
        "year": 2025,
        "indicators": ["베트남 국적자 수", "입국 시점"],
        "unsupported": True,
    }
    res, trace = run(question, found, parsed)

    assert res["status"] == "ok" and res["result"]["value"] == 5706
    assert world["asked"] == [(question, "value", ("서울특별시",))]
    assert trace["multi"]["joint_table"] == {
        "tables": ["DT_1JA1610"],
        "status": "ok",
    }


def test_target_parsed_keeps_whole_question_conditions() -> None:
    p = multi_indicator.target_parsed(
        {**BASE, "type": "compare", "indicators": ["a", "b"]}, _target("통근 인구")
    )
    assert p["term"] == "통근 인구" and p["type"] == "value" and p["indicators"] is None
    assert p["regions"] == ["서울특별시"] and p["year"] == 2020


def test_dictionary_target_uses_dictionary(monkeypatch) -> None:
    used = []

    async def fake_answer(parsed, trace, question):
        used.append(parsed["indicator"])
        return _value("출생아 수", 10, "명")

    async def fail_target(*a, **k):
        raise AssertionError("사전 지표를 넘기기 계산으로 보냄")

    monkeypatch.setattr(indicators, "spec", lambda n: {"name": n} if n == "출생아 수" else None)
    monkeypatch.setattr(indicators, "canonical_name", lambda n: n if n == "출생아 수" else None)
    monkeypatch.setattr(qa.service, "answer", fake_answer)
    monkeypatch.setattr(d, "_compute_target", fail_target)
    found = _found([_target("출생아 수")])
    found["handoff"]["targets"].append(_target("출생아 수"))
    res, _ = run("질문", found)
    assert used == ["출생아 수", "출생아 수"] and res["status"] == "ok"


def test_top_region_of_question_is_filter_then_lookup(world) -> None:
    world["values"] = {
        "1인 가구": lambda p: _rank("1인 가구", ["경기도", "서울특별시"]),
        "통근 인구": lambda p: _value("통근 인구", 7, "명", region=p["regions"][0]),
    }
    found = _found([_target("1인 가구"), _target("통근 인구")], "intersect")
    res, trace = run("2020년 1인 가구가 가장 많은 시도의 통근 인구는?", found)
    assert trace["multi"]["op"] == "filter_then_lookup"
    assert ("통근 인구", "value", ("경기도",)) in world["asked"]
    assert "1인 가구가 가장 높은 지역은 경기도입니다" in res["answer"]


@pytest.fixture
def surveys(monkeypatch):
    from app.services.statistics import catalog

    by_table: dict = {}

    def surveys(ids):
        return {t: by_table[t] for t in ids if t in by_table}

    monkeypatch.setattr(catalog, "surveys", surveys)
    monkeypatch.setattr(catalog, "_groups", lambda ids: {})
    return by_table


def test_compare_of_different_surveys_has_no_gap_line(world, surveys) -> None:
    surveys.update({"T_주민등록 인구": "주민등록인구현황", "T_인구총조사 인구": "인구총조사"})
    world["values"] = {
        "주민등록 인구": _value("주민등록 인구", 9_386_034, "명"),
        "인구총조사 인구": _value("인구총조사 인구", 9_411_000, "명"),
    }
    found = _found([_target("주민등록 인구"), _target("인구총조사 인구")], "compare")
    res, _ = run("2020년 서울 인구총조사와 주민등록 인구 비교", found)
    assert res["result"]["split_by"] == "indicator"
    assert "많습니다" not in res["answer"]
    said = "주민등록 인구는 주민등록인구현황, 인구총조사 인구는 인구총조사 통계입니다"
    assert said in res["answer"]
    assert "직접 비교하지 않습니다" in res["result"]["basis_gap"]


def test_diff_of_different_surveys_is_side_by_side(world, surveys) -> None:
    surveys.update({"T_가구": "인구총조사", "T_세대": "주민등록인구현황"})
    world["values"] = {"가구": _value("가구", 300), "세대": _value("세대", 120)}
    res, _ = run("2020년 서울 가구와 세대 차이", _found([_target("가구"), _target("세대")], "diff"))
    assert res["result"]["split_by"] == "indicator" and "value" not in res["result"]
    assert "직접 비교하지 않습니다" in res["answer"]
    assert "직접 계산하지 않고 나란히" not in res["answer"]


def test_compare_of_same_survey_keeps_gap_line(world, surveys) -> None:
    surveys.update({"T_가": "인구동향조사", "T_나": "인구동향조사"})
    world["values"] = {"가": _value("가", 300, "명"), "나": _value("나", 120, "명")}
    res, _ = run("질문", _found([_target("가"), _target("나")], "compare"))
    assert "가가 나보다 180명 많습니다" in res["answer"] and "basis_gap" not in res["result"]


def test_ratio_of_different_surveys_still_divides(world, surveys) -> None:
    surveys.update({"T_외국인": "지방자치단체외국인주민현황", "T_인구": "주민등록인구현황"})
    world["values"] = {"외국인": _value("외국인", 50, "명"), "인구": _value("인구", 1000, "명")}
    found = _found([_target("인구"), _target("외국인")], "ratio")
    res, _ = run("2020년 서울 인구 중 외국인 비율", found)
    assert res["result"]["value"] == 5.0


def test_ratio_whole_side_does_not_take_question_age() -> None:
    parsed = {"indicator": "1인 가구 중 70세 이상 비율", "type": "value", "ages": [[70, None]]}
    whole = {"span": "전체 1인 가구", "unsaid_age": True}
    part = {"span": "70세 이상 1인 가구", "unsaid_age": False}
    assert multi_indicator.target_parsed(parsed, whole)["ages"] is None
    assert multi_indicator.target_parsed(parsed, part)["ages"] == [[70, None]]
    assert multi_indicator.says_age("70세 이상 1인 가구")
    assert multi_indicator.says_age("노인 1인 가구")
    assert not multi_indicator.says_age("전체 1인 가구")
    assert multi_indicator.without_unsaid_age(parsed, "전체 1인 가구")["ages"] is None
    assert multi_indicator.without_unsaid_age(parsed, "70세 이상 1인 가구") is parsed


def test_sum_adds_same_unit_values_and_keeps_members(world) -> None:
    world["values"] = {"주민": _value("주민", 300, "명"), "외국인": _value("외국인", 20, "명")}
    res, _ = run("질문", _found([_target("주민"), _target("외국인")], "sum"))
    r = res["result"]
    assert r["value"] == 320 and r["indicator"] == "주민 + 외국인"
    assert [m["value"] for m in r["members"]] == [300, 20]


def test_sum_of_different_units_is_side_by_side(world) -> None:
    world["values"] = {"가": _value("가", 300, "명"), "나": _value("나", 20, "가구")}
    res, _ = run("질문", _found([_target("가"), _target("나")], "sum"))
    assert res["result"].get("split_by") == "indicator" and "더하지 않고" in res["answer"]


def test_which_larger_says_which_is_bigger_with_gap_and_ratio(world) -> None:
    world["values"] = {"가": _value("가", 300, "명"), "나": _value("나", 120, "명")}
    res, _ = run("질문", _found([_target("가"), _target("나")], "which_larger"))
    v = res["result"]["verdict"]
    assert (v["larger"], v["gap"], v["ratio"]) == ("가", 180, 2.5)
    assert res["answer"].startswith("가가 나보다 많습니다 (차이 180명, 2.5배)")


def test_target_parsed_drops_unsupported_mark_of_the_whole_question() -> None:
    # 질문 전체가 '지원하지 않는 지표'였어도 계획이 사전 지표(dict)를 적으면 그 지표로 계산한다
    parsed = {**BASE, "indicator": "남자와 여자", "unsupported": True}
    q = multi_indicator.target_parsed(parsed, {"span": "x", "dict": "총인구"})
    assert q["indicator"] == "총인구" and q["unsupported"] is None


def test_joint_candidates_prefer_tables_in_both_targets_then_whole() -> None:
    h = {
        "whole": [
            {"tbl_id": "W1", "checks": {"year": True}},
            {"tbl_id": "W2", "checks": {"year": False}},
        ]
    }
    a = _target("부분", cands=("T1", "T2"))
    b = _target("전체", cands=("T2", "T3"))
    a["candidates"][1]["picked"] = True
    got = multi_indicator.joint_candidates(h, [a, b])
    assert [c["tbl_id"] for c in got] == ["T2", "W1"]  # 둘 다에 있는 표, 그 뒤 ✘ 없는 전체 상위 표
    assert got[0]["picked"] is True and got[1]["picked"] is False
    assert multi_indicator.joint_candidates(h, [a]) == []


def test_ratio_tries_one_table_before_splitting(world) -> None:
    # 분자 · 분모가 한 표에 있으면 원래 질문으로 그 표에서 비율을 낸다 (지표 둘 따로는 돌지 않는다)
    def one_table(parsed):
        return {
            "status": "ok",
            "answer": "비율 36%",
            "result": {"status": "ok", "kind": "ratio", "unit": "%", "value": 36.0, "year": 2020},
            "parsed": {},
        }

    world["values"] = {
        "전체 가구 중 혼자 사는 집 비율": one_table,
        "부분": _value("부분", 1),
        "전체": _value("전체", 3),
    }
    found = _found(
        [_target("부분", cands=("T1", "T9")), _target("전체", cands=("T9", "T3"))], "ratio"
    )
    res, trace = run("전체 가구 중 혼자 사는 집 비율", found)
    assert res["result"]["kind"] == "ratio" and res["result"]["value"] == 36.0
    assert trace["multi"]["one_table"]["tables"] == ["T9"]
    assert "분자와 분모를 한 통계표에서 계산했습니다" in res["result"]["notes"]
    assert [a[0] for a in world["asked"]] == [
        "전체 가구 중 혼자 사는 집 비율"
    ]  # 지표 둘은 부르지 않음


def test_ratio_falls_back_to_two_targets_when_one_table_fails(world) -> None:
    world["values"] = {
        "전체 가구 중 혼자 사는 집 비율": None,
        "부분": _value("부분", 1, "명"),
        "전체": _value("전체", 4, "명"),
    }
    # 기본 방향은 뒤 지표 ÷ 앞 지표: 전체(4)를 앞에, 부분(1)을 뒤에 둔다
    found = _found(
        [_target("전체", cands=("T9", "T3")), _target("부분", cands=("T1", "T9"))], "ratio"
    )
    res, trace = run("전체 가구 중 혼자 사는 집 비율", found)
    assert trace["multi"]["one_table"]["status"] is None
    assert res["status"] == "ok" and res["result"]["value"] == 25.0  # 1 ÷ 4 × 100


def test_age_note_only_applies_to_the_age_filtered_measure() -> None:
    note = "'20대 후반'은 27~29세로 계산했습니다"
    parsed = {"type": "value", "ages": [[27, 29]], "age_note": note}
    whole = {"span": "전체 1인 가구", "unsaid_age": True}
    part = {"span": "20대 후반 1인 가구", "unsaid_age": False}
    assert multi_indicator.target_parsed(parsed, whole)["age_note"] is None
    assert multi_indicator.target_parsed(parsed, part)["age_note"] == note
    assert multi_indicator.without_unsaid_age(parsed, whole["span"])["age_note"] is None


def test_two_indicators_on_the_same_cell_are_not_both_answers() -> None:
    """서로 다른 지표가 같은 칸으로 계산되면 뒤의 것은 조건을 놓친 계산이라 답으로 내지 않는다"""
    cell = {"table": "DT_1PH2011", "region_code": "00", "filters": {"item_key": ["T00"]}}
    same = {"status": "ok", "result": {"status": "ok", "value": 1, "source_cell": cell}}
    other = {
        "status": "ok",
        "result": {"status": "ok", "value": 2, "source_cell": {**cell, "x": 1}},
    }
    ok = [({"span": "강아지 키우는 집"}, same), ({"span": "고양이 키우는 집"}, same)]
    kept, failed = multi_indicator._distinct_cells(ok, [])
    assert [t["span"] for t, _ in kept] == ["강아지 키우는 집"]
    assert failed[0]["span"] == "고양이 키우는 집" and "같은 칸" in failed[0]["failure_message"]
    kept, failed = multi_indicator._distinct_cells([ok[0], ({"span": "b"}, other)], [])
    assert len(kept) == 2 and failed == []


def test_split_table_answer_keeps_each_measure_for_follow_ups() -> None:
    """질문 이해가 값 질문으로 읽지 못했어도(other) 지표마다 값을 답했으면 이어 묻기가 다시
    계산할 수 있게 값 질문과 지표마다의 조건을 남긴다"""
    parsed = {"type": "other", "indicator": ""}
    spec = {"name": "개 보유 가구"}
    ok = [
        (
            {"span": span},
            {
                "status": "ok",
                "parsed": {"type": "value", "dynamic_spec": spec, "indicator": span},
                "result": {
                    "status": "ok",
                    "value": v,
                    "indicator": span,
                    "unit": "가구",
                    "year": 2020,
                    "region": "전국",
                },
            },
        )
        for span, v in (("강아지 키우는 집", 1), ("고양이 키우는 집", 2))
    ]
    res = multi_indicator._side_by_side(parsed, ok, [], {})
    assert res["parsed"]["type"] == "value"
    assert list(res["parsed"]["measure_conditions"]) == ["강아지 키우는 집", "고양이 키우는 집"]


def test_a_measure_that_could_not_be_computed_is_recorded_on_the_answer() -> None:
    """계산하지 못해 답 끝에 밝힌 지표는 결과에도 남긴다: 판정이 그 지표를 짚으면 밝힌 것으로
    본다"""
    ok = [_measure("출생아 수", 47445, None)]
    failed = [{"span": "고령자 가구 비율", "candidates": [], "failure_message": None}]
    res = multi_indicator._side_by_side(dict(BASE), ok, failed, {})
    assert res["result"]["missed"] == ["고령자 가구 비율"]
    assert "고령자 가구 비율은 통계표에서 바로 계산하지 못했습니다" in res["answer"]
    assert "missed" not in ok[0][1]["result"]  # 지표 답 자체는 바꾸지 않는다
    whole = multi_indicator._side_by_side(dict(BASE), ok, [], {})
    assert "missed" not in whole["result"]


def test_ratio_of_two_yearly_counts_says_it_is_not_a_cohort_ratio() -> None:
    def res(value, tbl):
        return {
            "status": "ok",
            "result": {
                "status": "ok",
                "value": value,
                "unit": "건",
                "year": 2025,
                "region": "전국",
                "source": "국가데이터처",
                "basis": "KOSIS 공표 값",
                "tbl_id": tbl,
                "url": "u",
            },
        }

    q = "외국인 아내와 결혼한 사람 중 이혼한 사람의 비율"
    ok = [({"span": "결혼한 사람"}, res(15610, "M")), ({"span": "이혼한 사람"}, res(4461, "D"))]
    combine = {"op": "ratio", "num": "이혼한 사람", "den": "결혼한 사람"}
    out = multi_indicator._two("ratio", q, {}, ok, {}, combine)
    assert out and "28.58%" in out["answer"]
    # 건 ÷ 건 안내는 지연님 event_ratio_note 하나로, 이름을 바꾸지 않아도 늘 (한 번만)
    assert out["answer"].count("같은 대상을 따라가며 센 비율과는 다릅니다") == 1


def _measure(span: str, value: int, spec: dict | None) -> tuple[dict, dict]:
    result = {"status": "ok", "value": value, "indicator": span, "unit": "명", "year": 2020}
    result["region"] = "서울특별시"
    parsed = {**BASE, "indicator": span, "dynamic_spec": spec}
    return {"span": span}, {"status": "ok", "parsed": parsed, "result": result}


def test_targets_with_the_same_search_sentence_are_told_apart_by_their_words() -> None:
    """계획이 두 지표를 같은 검색 문장으로 바꿔 쓰면 그 문장으로는 지표를 가르지 못한다: 질문에서
    그 지표를 말한 부분으로 계산한다. 문장이 다르면 계획의 문장 그대로"""
    question = "2020년 서울 강아지 키우는 집과 고양이 키우는 집 알려줘"
    same = "서울 반려동물 양육 가구 현황"
    targets = [
        {"span": "강아지 키우는 집", "question": same},
        {"span": "고양이 키우는 집", "question": same},
    ]
    told = multi_indicator._told_apart(question, targets)
    assert "강아지" in told[0]["question"] and "고양이" not in told[0]["question"]
    assert "고양이" in told[1]["question"] and "강아지" not in told[1]["question"]
    own = [{**targets[0], "question": "강아지 가구"}, {**targets[1], "question": "고양이 가구"}]
    assert multi_indicator._told_apart(question, own) == own


def test_dictionary_and_table_measures_keep_each_condition() -> None:
    """사전 지표와 표에서 계산한 지표를 나란히 놓으면 둘 다 지표마다의 조건을 남긴다: 표 지표는
    이름만으로 다시 찾지 못한다. 사전 지표만이면 남기지 않는다 (qa.compute 가 이름으로 계산)"""
    spec = {"name": "1인 가구 수"}
    ok = [_measure("출생아 수", 1, None), _measure("1인 가구 수", 2, spec)]
    res = multi_indicator._side_by_side(dict(BASE), ok, [], {})
    measures = res["parsed"]["measure_conditions"]
    assert list(measures) == ["출생아 수", "1인 가구 수"]
    assert measures["1인 가구 수"]["dynamic_spec"] == spec
    assert measures["출생아 수"]["indicator"] == "출생아 수"
    plain = [_measure("출생아 수", 1, None), _measure("사망자 수", 2, None)]
    res = multi_indicator._side_by_side(dict(BASE), plain, [], {})
    assert "measure_conditions" not in res["parsed"]


def test_measure_conditions_left_in_parsed_do_not_win() -> None:
    """넘겨받은 parsed 의 지표 조건(앞 턴 상태)은 새로 계산한 조건을 덮지 않는다. 새로 남길
    것이 없으면 앞 턴 조건도 지운다"""
    spec = {"name": "1인 가구 수"}
    ok = [_measure("출생아 수", 1, None), _measure("1인 가구 수", 2, spec)]
    old = {"1인 가구 수": {**BASE, "indicator": "1인 가구 수", "dynamic_spec": None, "year": 2015}}
    res = multi_indicator._side_by_side({**BASE, "measure_conditions": old}, ok, [], {})
    measures = res["parsed"]["measure_conditions"]
    fresh = measures["1인 가구 수"]
    assert fresh["dynamic_spec"] == spec and fresh["year"] == 2020
    plain = [_measure("출생아 수", 1, None), _measure("사망자 수", 2, None)]
    res = multi_indicator._side_by_side({**BASE, "measure_conditions": old}, plain, [], {})
    assert "measure_conditions" not in res["parsed"]


def test_single_indicator_target_uses_the_understood_dictionary_indicator(monkeypatch) -> None:
    """지표가 하나인 질문의 꾸러미에는 지표 구절이 없어 질문 전체가 이름이 된다. 그 지표는 질문
    이해가 읽은 사전 지표다"""
    monkeypatch.setattr(
        multi_indicator.indicators, "spec", lambda n: {"name": n} if n == "고령인구 비율" else None
    )
    monkeypatch.setattr(multi_indicator.indicators, "canonical_name", lambda n: None)
    target = {"question": "고령인구 비율이 전국보다 높은 시도는?"}
    p = multi_indicator.target_parsed({**BASE, "indicator": "고령인구 비율"}, target, "rank")
    assert p["indicator"] == "고령인구 비율"
    named = {**target, "span": "강아지 키우는 집"}
    assert multi_indicator.target_parsed(BASE, named, "rank")["indicator"] == "강아지 키우는 집"
    # 질문 이해가 근거 없다고 본 사전 지표는 대체 이름으로 쓰지 않는다 (사전 값으로 계산하게 됨)
    for flag in ({"grounded": False}, {"unsupported": True}):
        p = multi_indicator.target_parsed({**BASE, "indicator": "고령인구 비율", **flag}, target)
        assert p["indicator"] != "고령인구 비율"


def test_each_value_needs_dictionary_indicators(world) -> None:
    """표에서 바로 계산한 값(사전 지표 아님)은 판정 없이 내보내지 않는다: 거절 그대로"""
    world["values"] = {
        "농업 종사자": _value("농업 종사자", 10),
        "외국인 혼인": _value("외국인 혼인", 5),
    }
    found = _found([_target("농업 종사자"), _target("외국인 혼인")], "intersect")
    res, _ = run("농사짓는 남자가 외국 여자랑 결혼한 건수", found)
    assert res["status"] == "no_joint_table"


def test_ratio_accepts_two_cells_compared_in_one_table(world) -> None:
    """'낮 인구가 밤 인구의 몇 배': 한 표의 두 칸을 견준 답(차이 · 몇 배)이면 그 답을 쓴다"""

    def one_table(parsed):
        return {
            "status": "ok",
            "answer": "주간 인구가 상주인구보다 289,347명 많습니다 (3.48배).",
            "result": {
                "status": "ok",
                "value": 289347,
                "year": 2010,
                "parts_op": {"op": "compare", "higher": "주간 인구", "times": 3.48},
            },
            "parsed": {},
        }

    q = "2010년 서울 중구 낮 인구가 밤 인구의 몇 배였어?"
    world["values"] = {
        q: one_table,
        "낮 인구": _value("낮 인구", 1),
        "밤 인구": _value("밤 인구", 3),
    }
    found = _found(
        [_target("낮 인구", cands=("T1", "T9")), _target("밤 인구", cands=("T9", "T3"))], "ratio"
    )
    res, trace = run(q, found)
    assert res["result"]["parts_op"]["times"] == 3.48
    assert [a[0] for a in world["asked"]] == [q]


def test_joint_candidates_ignore_item_checks() -> None:
    """질문 전체 상위 표의 항목 조건(item:) ✘는 칸을 계산할 때 확인하므로 후보에서 빼지 않는다"""
    h = {
        "whole": [
            {"tbl_id": "W1", "checks": {"year": True, "item:농업": False}},
            {"tbl_id": "W2", "checks": {"year": False}},
        ]
    }
    targets = [_target("농업 종사 남자", cands=("A",)), _target("외국인과 혼인", cands=("B",))]
    assert [c["tbl_id"] for c in multi_indicator.joint_candidates(h, targets)] == ["W1"]


def test_joint_candidates_need_every_target() -> None:
    """지표가 셋이면 세 지표의 후보에 모두 있는 표만 '함께 있는 표'다: 후보가 같은 앞 두 지표의
    표가 질문 전체 상위 표를 밀어내지 않는다"""
    h = {"whole": [{"tbl_id": "W1", "checks": {"year": True}}]}
    targets = [
        _target("농업 종사 남자", cands=("A", "B", "C")),
        _target("어업 종사 남자", cands=("A", "B", "C")),
        _target("외국인과 혼인", cands=("D",)),
    ]
    assert [c["tbl_id"] for c in multi_indicator.joint_candidates(h, targets)] == ["W1"]
    two = targets[:2]
    assert [c["tbl_id"] for c in multi_indicator.joint_candidates(h, two)] == ["A", "B", "C"]


def test_either_or_question_is_told_apart_and_own_tables_come_first() -> None:
    """'A가 많아 B가 많아?'도 지표마다 나눈다. 같은 검색 문장으로 찾아 후보가 같으면 제목에 그 지표
    이름(동의어 포함)이 있는 표를 앞에 둔다: 아니면 두 지표가 같은 1위 표의 같은 칸으로 계산된다"""
    question = "국제결혼 중에 외국인 신부가 많아 외국인 신랑이 많아?"
    same = "시도별 배우자 국적별 혼인 건수"
    cands = [
        {"tbl_id": "W", "tbl_nm": "시도/시군구/외국인 아내의 국적별 혼인"},
        {"tbl_id": "F", "tbl_nm": "성별/현재국적별/혼인상태별 외국인(15세 이상)-시도"},
        {"tbl_id": "H", "tbl_nm": "시도/시군구/외국인 남편의 국적별 혼인"},
    ]
    targets = [
        {"span": "외국인 신부", "question": same, "candidates": cands},
        {"span": "외국인 신랑", "question": same, "candidates": cands},
    ]
    bride, groom = multi_indicator._told_apart(question, targets)
    assert bride["question"] == "국제결혼 중에 외국인 신부가 많아"
    assert groom["question"] == "외국인 신랑이 많아?"
    assert [c["tbl_id"] for c in bride["candidates"]] == ["W", "F", "H"]
    assert [c["tbl_id"] for c in groom["candidates"]] == ["H", "W", "F"]
