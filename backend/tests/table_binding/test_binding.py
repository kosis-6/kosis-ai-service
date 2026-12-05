import asyncio

import pytest

from app.core.config import get_settings
from app.services.table_binding import binding
from app.services.table_binding import dynamic_indicator as d

Dim = d.Dim


def _table(monkeypatch, dims, region_dim=None, name="표", years=(2000, 2025), couple=False):
    monkeypatch.setattr(d, "schema", lambda t: (dims, region_dim, "시도"))
    monkeypatch.setattr(
        binding.lookup,
        "_table",
        lambda t: {"tbl_nm": name, "start_year": years[0], "end_year": years[1]},
    )
    monkeypatch.setattr(d, "couple_counted", lambda t: couple)


def _slots(**cond):
    base = {"items": [], "classes": [], "sex": None, "region": None, "year": None}
    return {"conditions": {**base, **cond}}


def _by(b: binding.Binding, cond: str) -> binding.Bound:
    return next(x for x in b.bound if x.cond == cond)


def test_female_only_table_and_count_range(monkeypatch) -> None:
    items = Dim(
        0,
        "항목",
        {"T0": "기혼여성(15세 이상)-계"} | {f"T{i}": f"출생자녀 {i}명" for i in range(1, 10)},
    )
    items.codes["T10"] = "출생자녀 10명이상"
    dead = Dim(2, "사망자녀수별", {"0": "계", "1": "0명", "2": "1명", "3": "2명", "4": "3명 이상"})
    _table(
        monkeypatch, [items, dead], name="사망자녀 수 및 출생자녀수별 기혼여성인구(15세 이상)-시도"
    )
    b = binding.bind(
        "T", "2010년에 애를 셋 이상 낳은 기혼 여성 다 합치면?", {"sex": "여", "year": 2010},
        _slots(items=["셋 이상"], sex="여"),
    )  # fmt: skip
    assert b.status == binding.BOUND
    assert _by(b, "sex").by == "table"
    item = _by(b, "item")
    assert item.codes == [f"T{i}" for i in range(3, 11)]
    assert _by(b, "사망자녀수별").codes == ["0"]


def test_exact_count_and_age_words_are_not_counts(monkeypatch) -> None:
    items = Dim(0, "항목", {"T10": "미성년 자녀가 있는 가구_계", "T20": "1자녀", "T21": "2자녀",
                            "T22": "3자녀", "T23": "4자녀", "T24": "5자녀 이상"})  # fmt: skip
    _table(monkeypatch, [items])
    b = binding.bind("T", "미성년 자녀가 딱 셋인 집", {}, _slots(items=["미성년 자녀가 딱 셋"]))
    assert _by(b, "item").codes == ["T22"]
    b = binding.bind("T", "자녀 넷 이상", {}, _slots(items=["자녀 넷 이상"]))
    assert _by(b, "item").codes == ["T23", "T24"]
    assert binding._count_ask("65살 이상") is None
    assert binding._count_ask("30세") is None


def test_age_cells_come_before_table_name_range(monkeypatch) -> None:
    names = ["일반가구_계", "가구원 모두 65세이상", "가구원 65세이상+65세미만"]
    names.append("가구원 65세이상 없음")
    items = Dim(0, "항목", {str(i): n for i, n in enumerate(names)})
    _table(monkeypatch, [items], name="고령자(65세이상) 가구(일반가구)")
    b = binding.bind("T", "식구가 전부 65살 이상인 집", {"ages": [[65, None]]}, _slots())
    assert b.status == binding.PARTIAL
    assert any(u.cond == "age" and "여럿" in u.why for u in b.unbound)
    only = Dim(0, "항목", {"0": "가구", "1": "인구"})
    _table(monkeypatch, [only], name="고령자(65세이상) 가구")
    b = binding.bind("T", "65세 이상 가구", {"ages": [[65, None]]}, _slots())
    assert _by(b, "age").by == "table"


def test_sex_not_said_follows_the_same_order_as_choose(monkeypatch) -> None:
    items = Dim(0, "항목", {"T3": "혼인"})
    region = Dim(1, "시도별", {"00": "전국", "11": "서울특별시"})
    sex = Dim(2, "성별", {"1": "남자", "2": "여자"})
    age = Dim(3, "연령(각세)별", {"000": "계", "230": "30세", "231": "31세", "232": "32세"})
    _table(monkeypatch, [items, region, sex, age], region_dim=1, couple=True)
    b = binding.bind("T", "1975년 서울 혼인 건수", {"regions": ["서울"], "year": 1975}, _slots())
    assert _by(b, "성별").by == "couple" and _by(b, "성별").codes == ["1"]
    b = binding.bind("T", "서울 30대 혼인", {"ages": [[30, 39]]}, _slots())
    assert _by(b, "성별").by == "split" and _by(b, "성별").codes == ["1", "2"]
    _table(monkeypatch, [items, region, sex, age], region_dim=1, couple=False)
    b = binding.bind("T", "서울 기혼자 수", {}, _slots())
    assert _by(b, "성별").by == "split"


def test_item_in_table_name_and_missing_item(monkeypatch) -> None:
    items = Dim(0, "항목", {"1": "남편", "2": "아내"})
    _table(monkeypatch, [items], name="시도별 평균재혼연령")
    b = binding.bind("T", "재혼하는 남자 평균 나이", {"sex": "남"}, _slots(items=["재혼"]))
    assert _by(b, "item").by == "table" and _by(b, "sex").codes == ["1"]
    b = binding.bind("T", "부부 불화", {"sex": "남"}, _slots(items=["부부 사이가 안 좋아서"]))
    assert any(u.cond == "item" for u in b.unbound)


def test_year_outside_and_region_without_dimension(monkeypatch) -> None:
    items = Dim(0, "항목", {"1": "인구"})
    _table(monkeypatch, [items], years=(1970, 1980))
    b = binding.bind("T", "1990년 부산 인구", {"year": 1990, "regions": ["부산"]}, _slots())
    whys = {u.cond: u.why for u in b.unbound}
    assert "수록 기간 밖" in whys["year"] and whys["region"] == "표에 지역 구분이 없음"


def test_compare_with_current_plan(monkeypatch) -> None:
    items = Dim(0, "항목", {"1": "인구", "2": "가구"})
    _table(monkeypatch, [items])
    b = binding.bind("T", "인구", {}, _slots())
    same = d.Plan(pick={0: "1"})
    assert binding.compare(b, same, ok=True) == {"vs_current": binding.SAME}
    other = binding.compare(b, d.Plan(pick={0: "2"}), ok=True)
    assert other["vs_current"] == binding.DIFFER
    assert other["diff"] == [{"dim": "항목", "current": ["가구"], "binding": ["인구"]}]
    assert binding.compare(b, None, ok=False) == {"vs_current": binding.ONLY_BINDING}
    missing = binding.bind("T", "외국인", {}, _slots(items=["외국인"]))
    assert binding.compare(missing, None, ok=False) == {"vs_current": binding.BOTH_FAIL}
    assert binding.compare(missing, same, ok=True) == {"vs_current": binding.ONLY_CURRENT}


def test_shadow_never_breaks_the_answer(monkeypatch) -> None:
    def missing(t):
        raise d.StatsTableMissing(t)

    monkeypatch.setattr(d, "schema", missing)
    assert binding.shadow("T", "q", {}, None, None, False) is None

    def broken(t):
        raise ValueError("x")

    monkeypatch.setattr(d, "schema", broken)
    assert binding.shadow("T", "q", {}, None, None, False) == {"error": "잇기 실패"}


@pytest.mark.parametrize("on", [True, False])
def test_build_records_binding_only_when_switched_on(monkeypatch, on: bool) -> None:
    plan = d.Plan(pick={0: "1"})

    def fake_build(tbl_id, question, parsed, forced, slots):
        slots["seen"]["plan"] = plan
        return {"cells": "항목 인구"}, None

    got = {}

    def fake_shadow(tbl_id, question, parsed, slots, p, ok, forced=None):
        got.update(plan=p, ok=ok)
        return {"status": "bound", "vs_current": "같음"}

    monkeypatch.setattr(d, "build", fake_build)
    monkeypatch.setattr(binding, "shadow", fake_shadow)
    monkeypatch.setattr(get_settings(), "binding_shadow", on)
    step: dict = {}
    spec, why = asyncio.run(d._build("T", "101", "인구", {}, step))
    assert spec == {"cells": "항목 인구"} and why is None
    if on:
        assert step["binding"]["vs_current"] == "같음" and got == {"plan": plan, "ok": True}
    else:
        assert "binding" not in step and not got


def test_compare_script_picks_the_answering_table(tmp_path) -> None:
    import json

    from scripts import binding_compare as bc

    ok_step = {"tbl_id": "A", "status": "ok", "binding": {"vs_current": "같음", "bound": []}}
    picked = {
        "tbl_id": "B",
        "kind": "picked",
        "skip": "표에 성별 구분이 없음",
        "binding": {
            "vs_current": "잇기만 성공",
            "bound": [{"cond": "sex", "value": "여", "by": "table"}],
        },
    }
    failed = {
        "tbl_id": "C",
        "kind": "picked",
        "binding": {
            "vs_current": "둘 다 실패",
            "unbound": [{"cond": "item", "value": "부부 불화", "why": "맞는 칸 없음"}],
        },
    }
    rows = [
        {"id": "D-1", "first": {"status": "ok", "trace": {"dynamic": [picked, ok_step]}}},
        {"id": "D-2", "first": {"status": "tables", "trace": {"dynamic": [picked]}}},
        {"id": "D-3", "first": {"status": "tables", "trace": {"dynamic": [failed]}}},
        {"id": "D-4", "first": {"status": "ok", "trace": {"dynamic": [{"tbl_id": "X"}]}}},
    ]
    path = tmp_path / "x.raw.jsonl"
    path.write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in rows))
    by = bc.collect(path)
    assert {k: [i for i, _ in v] for k, v in by.items()} == {
        "같음": ["D-1"],
        "잇기만 성공": ["D-2"],
        "둘 다 실패": ["D-3"],
    }
    text = "\n".join(bc.report(by, "x"))
    assert "| D-2 | B | 표에 성별 구분이 없음 | sex '여' → table |" in text
    assert "| D-3 | C | item '부부 불화' | 맞는 칸 없음 |" in text


def test_no_question_word_means_not_bound(monkeypatch) -> None:
    items = Dim(0, "항목", {"1": "계"})
    order = Dim(2, "출산순위별", {"0": "총계", "1": "첫째아"})
    _table(monkeypatch, [items, order], name="출산순위별 출생")
    b = binding.bind("T", "아이 키우기 좋은 동네 추천해 줘", {}, {"topic": "동네 추천"})
    assert b.status == binding.PARTIAL
    assert [u.cond for u in b.unbound] == ["topic"]
    b = binding.bind("T", "출생 몇 명", {}, {"topic": "출생"})
    assert b.status == binding.PARTIAL


def test_husband_cell_only_for_couple_counted_tables(monkeypatch) -> None:
    items = Dim(0, "항목", {"T1": "남편", "T2": "아내"})
    _table(monkeypatch, [items], name="시도별 평균초혼연령", couple=False)
    b = binding.bind("T", "평균초혼연령", {}, _slots())
    assert _by(b, "항목").by == "split"
    _table(monkeypatch, [items], name="이혼", couple=True)
    b = binding.bind("T", "이혼 건수", {}, _slots())
    assert _by(b, "항목").by == "couple" and _by(b, "항목").codes == ["T1"]


def test_forced_cells_and_sex_from_parsed_only(monkeypatch) -> None:
    items = Dim(0, "항목", {"1": "인구", "2": "가구"})
    nation = Dim(2, "외국인 아내의 국적별", {"0": "계", "5": "베트남"})
    _table(monkeypatch, [items, nation])
    b = binding.bind("T", "베트남 여자랑 결혼", {"sex": ""}, _slots(sex="여"), forced={0: "1"})
    assert b.status == binding.BOUND
    assert _by(b, "forced").codes == ["1"] and _by(b, "word").codes == ["5"]


def test_blocked_after_choosing_cells_is_not_binding_only(monkeypatch) -> None:
    items = Dim(0, "항목", {"1": "쌍태아 (명)"})
    _table(monkeypatch, [items])
    b = binding.bind("T", "쌍둥이 몇 쌍", {}, _slots(), forced={0: "1"})
    got = binding.compare(b, d.Plan(pick={0: "1"}), ok=False)
    assert got == {"vs_current": binding.CHECK_BLOCKED}


def test_ratio_questions_are_not_compared(monkeypatch) -> None:
    items = Dim(0, "항목", {"1": "1인가구", "2": "일반가구"})
    _table(monkeypatch, [items])
    rec = binding.shadow("T", "1인 가구 비율", {}, _slots(), None, False)
    assert rec["vs_current"] == binding.NOT_COMPARED


def test_all_leaf_cells_mean_the_total(monkeypatch) -> None:
    items = Dim(0, "항목", {"1": "전철 지하철", "2": "시내버스"})
    kind = Dim(2, "통근·통학여부별", {"0": "계", "1": "통근", "2": "통학"})
    _table(monkeypatch, [items, kind])
    q = "2010년에 지하철 타고 통근하거나 통학한 사람"
    b = binding.bind("T", q, {}, _slots(items=["지하철"]))
    assert _by(b, "item").codes == ["1"]
    assert _by(b, "word").by == "total" and _by(b, "word").codes == ["0"]


def test_short_cell_inside_long_condition_is_not_linked(monkeypatch) -> None:
    items = Dim(0, "항목", {"T12": "1세대가구-부부+미혼형제자매"})
    marry = Dim(3, "혼인상태별", {"0": "합계", "1": "미혼", "2": "유배우"})
    _table(monkeypatch, [items, marry])
    b = binding.bind(
        "T", "부부랑 미혼 형제자매가 같이 사는 집", {}, _slots(items=["부부 및 미혼 형제자매"])
    )
    assert not any(x.cond == "item" and x.dim == 3 for x in b.bound)
    assert _by(b, "item").codes == ["T12"]
    assert binding._related("지하철", "전철 지하철")


def test_age_condition_missed_by_understanding_shows_as_differ(monkeypatch) -> None:
    items = Dim(0, "항목", {"T12": "1세대가구-부부+미혼형제자매"})
    age = Dim(4, "연령별", {"000": "합계", "1": "80~84세", "2": "85세이상", "3": "20~24세"})
    _table(monkeypatch, [items, age])
    q = "85세 넘은 분 중에 부부랑 미혼 형제자매가 같이 사는 집"
    b = binding.bind("T", q, {}, _slots(items=["85세 이상"]), forced={0: "T12"})
    assert b.status == binding.BOUND and _by(b, "item").by == "age_range"
    got = binding.compare(b, d.Plan(pick={0: "T12"}), ok=True)
    assert got["vs_current"] == binding.DIFFER
    assert got["diff"] == [
        {"dim": "연령별", "current": ["연령 조건 없음"], "binding": ["85세 이상"]}
    ]


def test_item_already_in_forced_cell_and_age_endpoints(monkeypatch) -> None:
    items = Dim(0, "항목", {"T10": "내국인(15세이상)-계", "T14": "내국인-이혼", "T24": "남자-이혼"})
    age = Dim(2, "연령별", {"000": "합계", "1": "60~64세", "2": "65~69세", "3": "70~74세"})
    _table(monkeypatch, [items, age])
    b = binding.bind("T", "이혼한 상태인 사람", {}, _slots(items=["이혼"]), forced={0: "T14"})
    assert b.status == binding.BOUND and _by(b, "item").by == "forced"
    b = binding.bind("T", "65살부터 72살까지", {"ages": [[65, 72]]}, _slots(items=["65세", "72세"]))
    assert not any(u.cond == "item" for u in b.unbound)


def test_count_condition_skips_age_cells(monkeypatch) -> None:
    items = Dim(
        0, "항목", {"T13": "3자녀이상", "T24": "3세", "T25": "4세", "T26": "5세", "T27": "6세"}
    )
    _table(monkeypatch, [items])
    b = binding.bind("T", "자녀 셋 이상", {}, _slots(items=["셋 이상"]))
    assert not any(x.cond == "item" and set(x.codes) & {"T24", "T25", "T26"} for x in b.bound)


def test_age_class_with_age_condition_is_that_age(monkeypatch) -> None:
    items = Dim(0, "항목", {"T00": "1인가구"})
    age = Dim(2, "연령별", {"000": "합계", "024": "20세미만", "025": "20~24세", "030": "25~29세"})
    _table(monkeypatch, [items, age])
    slots = _slots(items=["20세 미만"], classes=["연령"])
    b = binding.bind("T", "스무 살 안 됐는데 혼자 사는 사람", {}, slots)
    plan = binding.retry_plan(b, "스무 살 안 됐는데 혼자 사는 사람", {})
    assert plan is not None and plan.multi is None and plan.parsed["ages"] == [[0, 19]]


def test_class_narrowed_by_a_band_binds_the_band_cells(monkeypatch) -> None:
    """구간으로 좁힌 분류는 구간의 칸들을 더한다."""
    weight = Dim(
        3,
        "출생시 체중별",
        {"0": "계", "1": "1.5㎏미만", "2": "1.5 - 1.9㎏", "3": "2.0 - 2.4㎏", "4": "2.5 - 2.9㎏"},
    )
    _table(monkeypatch, [Dim(0, "항목", {"B": "출생"}), weight], name="출생시 체중별 출생")
    question = "2.5kg 미만 출생아 수"
    b = binding.bind("T", question, {"type": "value"}, _slots(classes=["체중"]))
    bound = _by(b, "class")
    assert bound.by == "band" and bound.codes == ["1", "2", "3"]
    plan = binding.retry_plan(b, question, {"type": "value"})
    assert plan.multi == (3, ["1", "2", "3"], "sum")


def test_retry_plan_groups(monkeypatch) -> None:
    items = Dim(0, "항목", {"T10": "가구_계", "T22": "3자녀", "T23": "4자녀", "T24": "5자녀 이상"})
    _table(monkeypatch, [items])
    b = binding.bind("T", "자녀 셋 이상 가구", {}, _slots(items=["셋 이상"]))
    plan = binding.retry_plan(b, "자녀 셋 이상 가구", {})
    assert plan.multi == (0, ["T22", "T23", "T24"], "sum") and plan.forced == {}
    nation = Dim(1, "국적별", {"0": "계", "1": "미국", "2": "중국", "9": "기타 및 미상"})
    _table(monkeypatch, [Dim(0, "항목", {"T3": "혼인"}), nation])
    b = binding.bind("T", "국적별 혼인 상위 3", {"type": "rank"}, _slots(classes=["국적"]))
    plan = binding.retry_plan(b, "국적별 혼인 상위 3", {"type": "rank"})
    assert plan.multi == (1, ["1", "2"], "rank") and plan.forced == {0: "T3"}
    b = binding.bind("T", "국적별 혼인 통계", {}, _slots(classes=["국적"]))
    assert binding.retry_plan(b, "국적별 혼인 통계", {}).multi == (1, ["1", "2", "9"], "list")
    b = binding.bind("T", "국적별 혼인 차이", {}, _slots(classes=["국적"]))
    assert binding.retry_plan(b, "국적별 혼인 차이", {}).multi == (1, ["1", "2", "9"], "compare")
    married = Dim(0, "항목", {"T05": "출생자녀 3명", "T06": "출생자녀 4명", "T07": "출생자녀 5명"})
    _table(monkeypatch, [married], name="출생자녀수별 기혼여성인구")
    b = binding.bind("T", "셋 이상 낳은 기혼 여성", {"sex": "여"}, _slots(items=["셋 이상"]))
    assert binding.retry_plan(b, "셋 이상 낳은 기혼 여성", {"sex": "여"}).parsed["sex"] is None
    b = binding.bind("T", "부부 불화", {}, _slots(items=["부부 불화"]))
    assert binding.retry_plan(b, "부부 불화", {}) is None


def test_retry_plan_marks_default_cells_quiet(monkeypatch) -> None:
    items = Dim(0, "항목", {"T1": "사망자수"})
    sex = Dim(1, "성별", {"0": "계", "1": "남자", "2": "여자"})
    _table(monkeypatch, [items, sex])
    b = binding.bind("T", "작년에 돌아가신 분", {}, _slots(), {0: "T1"})
    plan = binding.retry_plan(b, "작년에 돌아가신 분", {})
    assert plan.forced == {0: "T1", 1: "0"} and plan.quiet == {1: "total"}
    got, _ = d.choose("작년에 돌아가신 분", {}, [items, sex], None, plan.forced, quiet=plan.quiet)
    assert got.pick == {0: "T1", 1: "0"} and 1 not in got.matched


def test_compare_of_decimal_values_is_rounded() -> None:
    assert d._decimals(51.93) == 2 and d._decimals(1438) == 0 and d._decimals(47.4) == 1


def test_forced_cell_settles_age_cells(monkeypatch) -> None:
    names = ["일반가구_계", "가구원 모두 65세이상", "가구원 65세이상+65세미만"]
    names.append("가구원 65세이상 없음")
    items = Dim(0, "항목", {str(i): n for i, n in enumerate(names)})
    _table(monkeypatch, [items], name="고령자(65세이상) 가구(일반가구)")
    q = "식구가 전부 65살 이상인 집"
    b = binding.bind("T", q, {"ages": [[65, None]]}, _slots(), forced={0: "1"})
    assert b.status == binding.BOUND
    plan = binding.retry_plan(b, q, {"ages": [[65, None]]})
    assert plan.forced == {0: "1"} and plan.parsed["ages"] is None


def test_scenario_default_over_llm_pick(monkeypatch) -> None:
    items = Dim(0, "항목", {"T10": "총인구"})
    scen = Dim(1, "시나리오별", {"01": "중위 추계", "02": "고위 추계", "03": "저위 추계",
                                 "04": "출산율 현수준 추계"})  # fmt: skip
    _table(monkeypatch, [items, scen])
    b = binding.bind("T", "2072년 인구", {}, _slots(), forced={0: "T10", 1: "04"})
    plan = binding.retry_plan(b, "2072년 인구", {})
    assert plan.forced == {0: "T10", 1: "01"}
    q = "출산율 현수준 추계로 2072년 인구"
    b = binding.bind("T", q, {}, _slots(), forced={0: "T10", 1: "04"})
    assert binding.retry_plan(b, q, {}).forced == {0: "T10", 1: "04"}


def test_special_projection_table_without_baseline(monkeypatch) -> None:
    items = Dim(0, "항목", {"T10": "총인구"})
    scen = Dim(1, "시나리오별", {"01": "높은 출산율 추계(출산율-고위)",
                                 "03": "출산율 현수준 추계",
                                 "10": "빠른 고령화 추계(출산율-저위)"})  # fmt: skip
    _table(monkeypatch, [items, scen])
    b = binding.bind("T", "2072년 인구", {}, _slots(), forced={0: "T10", 1: "03"})
    assert b.status == binding.PARTIAL and any("중위" in u.why for u in b.unbound)
    q = "빠른 고령화 추계로 2072년 인구"
    b = binding.bind("T", q, {}, _slots(), forced={0: "T10", 1: "10"})
    assert b.status == binding.BOUND


def test_no_retry_for_ratio_questions(monkeypatch) -> None:
    items = Dim(0, "항목", {"0": "일반가구_계", "1": "가구원 모두 65세이상"})
    _table(monkeypatch, [items])
    q = "전체 가구 중에 식구가 전부 65살 이상인 집은 몇 퍼센트야?"
    b = binding.bind("T", q, {"ages": [[65, None]]}, _slots(), forced={0: "1"})
    assert b.status == binding.BOUND and binding.retry_plan(b, q, {"ages": [[65, None]]}) is None


def test_binding_retry_with_only_default_cells_is_not_rejected() -> None:
    items = Dim(0, "항목", {"T1": "계"})
    sex = Dim(1, "성별", {"0": "계", "1": "남자", "2": "여자"})
    forced, quiet = {1: "0"}, {1: "total"}
    got, why = d.choose("가구 몇 가구", {}, [items, sex], None, forced, quiet=quiet)
    assert got is not None and got.pick == {0: "T1", 1: "0"} and not got.matched
    got, why = d.choose("가구 몇 가구", {}, [items, sex], None, forced)
    assert got is not None or why


def test_ask_of_only_when_every_left_condition_is_a_choice(monkeypatch) -> None:
    items = Dim(0, "항목", {"1": "인구"})
    kind = Dim(2, "종류별", {"1": "가", "2": "나", "3": "다"})
    _table(monkeypatch, [items, kind])
    b = binding.bind("T", "인구", {}, _slots(items=["인구"]))
    blank = next(u for u in b.unbound if u.cond == "종류별")
    assert blank.options and not blank.said
    assert binding.ask_of(b) is None
    ask = binding.ask_of(b, unsaid=True)
    assert ask is not None and ask.dim_no == 2 and ask.dim_name == "종류별"
    assert [c for c, _ in ask.options] == ["1", "2", "3"] and ask.forced == {0: "1"}

    many = Dim(2, "종류별", {str(i): f"칸{i}" for i in range(d.MAX_ASK_OPTIONS + 1)})
    _table(monkeypatch, [items, many])
    b = binding.bind("T", "인구", {}, _slots(items=["인구"]))
    assert binding.ask_of(b, unsaid=True) is None
    assert "칸이 많아 되묻지 않음" in b.unbound[0].why


def test_ask_of_said_choice_and_never_with_a_missing_cell() -> None:
    kind = Dim(2, "종류별", {"1": "통근", "2": "통학"})
    said = binding._askable("종류별", "통근, 통학", "칸이 여럿 (되묻기)", kind, ["1", "2"], True)
    b = binding.Binding(
        "T", bound=[binding.Bound("item", "인구", "value", 0, ["T1"], ["인구"])], unbound=[said]
    )
    ask = binding.ask_of(b)
    assert ask is not None and ask.dim_no == 2 and ask.forced == {0: "T1"}
    b.unbound.append(binding.Unbound("item", "농업", "맞는 칸 없음"))
    assert binding.ask_of(b) is None and binding.ask_of(b, unsaid=True) is None


GENERATION_NAMES = {
    "00": "계", "10": "1세대가구_계", "11": "1세대가구_부부", "12": "1세대가구_부부+미혼형제자매",
    "13": "1세대가구_부부+기타 친인척", "14": "1세대가구_가구주+미혼형제자매",
    "15": "1세대가구_가구주+기타 친인척", "19": "1세대가구_기타", "20": "2세대가구_계",
    "21": "2세대가구_부부+미혼자녀", "24": "2세대가구_부부+양친", "25": "2세대가구_부부+한부모",
    "26": "2세대가구_부부+미혼자녀+부부미혼형제자매", "31": "3세대가구_부부+미혼자녀+양친",
}  # fmt: skip


@pytest.mark.parametrize(
    ("question", "code"),
    [
        ("부산 금정구에서 부부와 결혼 안 한 형제자매가 함께 사는 가구의 85세 이상 인구", "12"),
        ("태백시에 부부와 기타 친척이 함께 사는 1세대 가구 몇 가구야?", "13"),
    ],
)
def test_words_that_each_hit_many_cells_bind_the_cell_having_them_all(
    monkeypatch, question, code
) -> None:
    gen = Dim(3, "세대구성별", dict(GENERATION_NAMES))
    _table(monkeypatch, [Dim(0, "항목", {"T1": "인구"}), gen])
    b = binding.bind("T", question, {}, _slots())
    got = next(x for x in b.bound if x.dim == 3)
    assert got.codes == [code] and got.note in ("질문 낱말이 모두 든 칸", "세대구성")


def test_words_with_many_cells_fall_back_when_no_single_cell_is_told(monkeypatch) -> None:
    gen = Dim(3, "세대구성별", dict(GENERATION_NAMES))
    _table(monkeypatch, [Dim(0, "항목", {"T1": "인구"}), gen])
    b = binding.bind("T", "부부가 사는 가구의 인구", {}, _slots())
    assert _by(b, "세대구성별").by == "total"
    multi = Dim(2, "다문화가구별", {"0": "계", "1": "다문화가구_계", "2": "다문화가구_결혼이민자",
                                  "3": "다문화가구_귀화자", "4": "다문화가구_기타"})  # fmt: skip
    _table(monkeypatch, [Dim(0, "항목", {"T1": "가구"}), multi])
    b = binding.bind("T", "다문화 가구 몇 개야", {}, _slots())
    assert next(x for x in b.bound if x.dim == 2).codes == ["1"]


def test_sum_word_dimension_is_left_to_the_category_sum(monkeypatch) -> None:
    pets = Dim(2, "반려동물별", {"0": "계", "1": "단일-개", "2": "단일-고양이",
                                 "3": "복합-개+고양이", "4": "복합-고양이+기타"})  # fmt: skip
    _table(monkeypatch, [Dim(0, "항목", {"T1": "가구"}), pets])
    b = binding.bind("T", "고양이 키우는 가구 수", {}, _slots())
    assert next(x for x in b.bound if x.dim == 2).codes != ["2"]


def test_joint_cells_needs_a_word_that_hits_many_cells() -> None:
    gen = Dim(3, "세대구성별", dict(GENERATION_NAMES))
    assert binding._joint_cells("부부와 양친이 사는 가구", gen) == ["24"]
    assert binding._joint_cells("양친이 사는 가구", gen) == []
    assert binding._joint_cells("인구", gen) == []
    assert binding._says("친척", "친인척") and not binding._says("결혼", "미혼형제자매")
    assert not binding._says("친척", "친가인척")


COMPOSITION = {
    "T100": "일반가구",
    "T200": "1세대가구_계",
    "T210": "1세대가구_부부",
    "T220": "1세대가구_부부+미혼형제자매",
    "T230": "1세대가구_부부+기타친인척",
    "T300": "2세대가구_계",
    "T310": "2세대가구_부부+미혼자녀",
    "T340": "2세대가구_부부+양친",
}


@pytest.mark.parametrize(
    ("question", "items", "code"),
    [
        (
            "태백시에 부부와 기타 친척이 함께 사는 1세대 가구 몇 가구야?",
            ["부부", "기타 친척", "1세대"],
            "T230",
        ),
        ("부부와 결혼 안 한 형제자매가 함께 사는 가구 몇 가구야?", [], "T220"),
        ("울산 남구에서 부부만 사는 가구 몇 가구야?", ["부부"], "T210"),
        ("부부와 자녀가 사는 가구 몇 가구야?", ["부부", "자녀"], "T310"),
    ],
)
def test_household_composition_words_bind_one_exact_cell(monkeypatch, question, items, code):
    _table(monkeypatch, [Dim(0, "항목", COMPOSITION)], name="세대구성별 가구")
    b = binding.bind("T", question, {"type": "value"}, _slots(items=items))
    assert b.status == binding.BOUND
    assert _by(b, "item").codes == [code] and _by(b, "item").note == "세대구성"
    assert not b.unbound


def test_household_composition_picks_households_or_members_by_the_counting_word(monkeypatch):
    cells = {
        "T2031": "1세대가구_부부+미혼형제자매",
        "T2032": "1세대가구원_부부+미혼형제자매",
        "T2021": "1세대가구_부부",
    }
    _table(monkeypatch, [Dim(0, "항목", cells)], name="세대구성별 가구 및 가구원")
    ask = "부부와 미혼 형제자매가 사는 {} 몇 {}?"
    b = binding.bind("T", ask.format("가구", "가구야"), {"type": "value"}, _slots())
    assert _by(b, "item").codes == ["T2031"]
    b = binding.bind("T", ask.format("가구원", "명이야"), {"type": "value"}, _slots())
    assert _by(b, "item").codes == ["T2032"]
    assert binding._composition_key("부부 사이가 안 좋아서 이혼한 건수") is None


def test_mother_and_father_cells_are_the_sex_split(monkeypatch):
    """'미혼모 · 미혼부' 두 칸만 있는 분류는 성별 칸이다: 엄마(여)를 물으면 미혼모 칸.

    '미혼모의 자녀'나 세대구성의 '부+미혼자녀'는 성별 칸이 아니다.
    """
    parents = Dim(0, "항목", {"T10": "미혼모", "T20": "미혼부"})
    assert parents.sex_codes() == {"여": "T10", "남": "T20"}
    assert Dim(0, "항목", {"T10": "미혼모의 자녀", "T20": "미혼부의 자녀"}).sex_codes() == {}
    families = {"22": "2세대가구_부+미혼자녀", "23": "2세대가구_모+미혼자녀"}
    assert Dim(3, "세대구성별", families).sex_codes() == {}
    _table(monkeypatch, [parents], name="연령별 미혼모, 미혼부 - 시도")
    b = binding.bind("T", "세종시 미혼 엄마 몇 명이야?", {"sex": "여"}, _slots(sex="여"))
    assert _by(b, "sex").codes == ["T10"]
    b = binding.bind("T", "미혼모 몇 명이야?", {}, _slots())
    assert [x.codes for x in b.bound if x.dim == 0] == [["T10"]]


FARM_ITEMS = Dim(0, "항목", {"T01": "농림어업종사자", "T02": "외국인 아내"})
FARM_TITLE = "농림어업종사자와 외국인 아내와의 혼인"


def _farm_binding() -> binding.Binding:
    b = binding.Binding("T")
    b.bound.append(
        binding.Bound("word", "농림어업종사자 · 외국인 아내", "value", 0, ["T01", "T02"],
                      ["농림어업종사자", "외국인 아내"])
    )  # fmt: skip
    return b


@pytest.mark.parametrize(
    ("question", "inside", "forced", "multi"),
    [
        ("농사짓거나 어업 하는 남자가 외국 여자랑 결혼한 거 몇 건이야?", True, "T02", None),
        ("농사짓거나 어업 하는 남자가 외국 여자랑 결혼한 거 몇 건이야?", False, None, "sum"),
        ("농림어업종사자와 외국인 아내 혼인 합치면?", True, None, "sum"),
    ],
)
def test_retry_plan_narrows_to_the_part_of_the_counted_subject(
    monkeypatch, question: str, inside: bool, forced, multi
) -> None:
    region = Dim(1, "시도별", {"00": "전국", "11": "서울특별시"})
    _table(monkeypatch, [FARM_ITEMS, region], region_dim=1, name=FARM_TITLE)
    monkeypatch.setattr(d, "part_within_whole", lambda *a: None if inside else "분자가 큼")
    plan = binding.retry_plan(_farm_binding(), question, {})
    assert plan is not None
    assert plan.forced.get(0) == forced
    assert (plan.multi[2] if plan.multi else None) == multi


def test_every_asked_age_band_is_bound(monkeypatch) -> None:
    """'10대 20대 30대'처럼 연령 구간을 여럿 물으면 첫 구간만이 아니라 구간마다 맞춘다."""
    items = Dim(0, "항목", {"T1": "총인구"})
    region = Dim(1, "행정구역별", {"00": "전국", "11": "서울특별시"})
    age = Dim(2, "연령별", {"000": "계", **{f"{i:03d}": f"{i}세" for i in range(1, 60)}})
    _table(monkeypatch, [items, region, age], region_dim=1)
    q, ages = "양천구 10대 20대 30대 인구 비교해줘", [[10, 19], [20, 29], [30, 39]]
    b = binding.bind("T", q, {"ages": ages}, _slots(items=["10대", "20대", "30대"]))
    assert not [u for u in b.unbound if u.cond in ("age", "item")]
    assert [x.value for x in b.bound if x.cond == "age"] == ["10~19세", "20~29세", "30~39세"]
    aged = binding.Binding("T", bound=[x for x in b.bound if x.cond == "age"])
    assert aged.status == binding.BOUND and binding.retry_plan(aged, q, {"ages": ages}) is None
    bands = Dim(2, "연령별", {"1": "20~29세", "2": "30~39세", "3": "40~49세"})
    _table(monkeypatch, [items, bands])
    b = binding.bind(
        "T", "20대와 30대", {"ages": [[20, 29], [30, 39]]}, _slots(items=["20대", "30대"])
    )
    assert [x.codes for x in b.bound if x.cond == "age"] == [["1"], ["2"]]
    assert not b.unbound
