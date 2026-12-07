import asyncio
import copy
from datetime import date, timedelta

import pytest
from fastapi.testclient import TestClient

from app import main
from app.core import stats_db
from app.services import qa
from app.services.ask import ask_session as s
from app.services.ask import chart_views, periods
from app.services.ask import conditions as ask_conditions
from app.services.ask.turns import turn_summary
from app.services.calculation.plans import plan_entry, plan_ops, plan_search_binding
from app.services.retrieval import table_guide
from app.services.statistics import indicators, lookup
from app.services.table_binding import dynamic_indicator
from app.services.table_binding.dynamic import dynamic_schema
from tests.conftest import memory_turn_writer

BASE = {
    "type": "trend",
    "indicator": "출생아 수",
    "regions": ["부산"],
    "year": 2024,
    "start_year": 2020,
    "end_year": 2024,
    "sex": "계",
    "level": "시도",
    "top": None,
    "ascending": False,
}
USER = {"indicator": "user", "regions": "user", "period": "user", "sex": "default"}


@pytest.fixture(autouse=True)
def follow_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """이어 묻기 설정을 기본값으로 고정한다.

    개발용 .env의 설정과 상관없이 기존 경로와 HCX로 시작하게 한다. 켜야 하는 테스트는 restate_on이나
    sure_on으로 그 안에서 다시 켠다.
    """
    settings = s.get_settings()
    monkeypatch.setattr(settings, "follow_restate", False)
    monkeypatch.setattr(settings, "follow_sure_rules", False)
    monkeypatch.setattr(settings, "follow_llm", "hcx")


@pytest.fixture(autouse=True)
def names(monkeypatch: pytest.MonkeyPatch) -> None:
    def no_db():
        pytest.fail("대화 단위 테스트에서 실제 통계 DB를 호출했습니다")

    def resolve_region(name, year=None, sigungu=False):
        if name == "수원":
            return {"status": "ok", "display": "경기도 수원시"}
        if name == "고성":
            return {
                "status": "ambiguous_region",
                "candidates": ["강원특별자치도 고성군", "경상남도 고성군"],
            }
        if name in ("부산", "서울"):
            return {"status": "ok", "display": name, "kind": "시도"}
        return {"status": "unknown_region", "region": name}

    monkeypatch.setattr(stats_db, "_engine", no_db)
    monkeypatch.setattr(indicators, "_data_years", lambda: (2008, 2025))
    monkeypatch.setattr(indicators, "resolve_region", resolve_region)
    monkeypatch.setattr(lookup, "_table", lambda table: {})
    known = {"출생아 수", "사망자 수", "합계출산율", "고령인구 비율"}
    monkeypatch.setattr(indicators, "canonical_name", lambda n: n if n in known else None)
    aliases = {**dict.fromkeys(known), "65세 이상 비율": "고령인구 비율"}
    monkeypatch.setattr(
        indicators,
        "find_in_text",
        lambda t: [
            (t.find(n), t.find(n) + len(n), real or n) for n, real in aliases.items() if n in t
        ],
    )
    monkeypatch.setattr(indicators, "specs", lambda: {n: {"name": n} for n in known})
    monkeypatch.setattr(
        indicators, "find_regions", lambda t: [r for r in ("서울", "부산") if r in t]
    )


def test_add_region_keeps_trend_for_each_region() -> None:
    c, changed = ask_conditions.apply_changes(BASE, {"regions": {"op": "add", "value": "서울"}})
    assert c["regions"] == ["부산", "서울"] and c["type"] == "trend" and changed == {"regions"}
    assert (c["start_year"], c["end_year"]) == (2020, 2024)
    assert BASE["regions"] == ["부산"]
    again, _ = ask_conditions.apply_changes(c, {"regions": {"op": "add", "value": ["서울특별시"]}})
    assert again["regions"] == ["부산", "서울"]


def test_set_and_remove_region() -> None:
    c, _ = ask_conditions.apply_changes(BASE, {"regions": {"op": "set", "value": ["대구"]}})
    assert c["regions"] == ["대구"] and c["type"] == "trend"
    two, _ = ask_conditions.apply_changes(BASE, {"regions": {"op": "add", "value": ["서울"]}})
    back, _ = ask_conditions.apply_changes(
        two, {"regions": {"op": "remove", "value": ["부산광역시"]}}
    )
    assert back["regions"] == ["서울"] and back["type"] == "trend"


def test_single_year_turns_trend_into_value_and_span_back() -> None:
    one, changed = ask_conditions.apply_changes(BASE, {"year": 2022})
    assert (one["type"], one["year"], one["start_year"], one["end_year"]) == (
        "value",
        2022,
        None,
        None,
    )
    assert changed == {"period"}
    span, _ = ask_conditions.apply_changes(one, {"start_year": 2015})
    assert (span["type"], span["start_year"], span["end_year"]) == ("trend", 2015, 2022)


def test_rank_keeps_type_for_order_and_year_but_not_for_region() -> None:
    rank = {**BASE, "type": "rank", "regions": [], "start_year": None, "end_year": None, "top": 5}
    c, changed = ask_conditions.apply_changes(rank, {"ascending": True, "top": 3})
    assert (c["type"], c["ascending"], c["top"]) == ("rank", True, 3) and changed == {"view"}
    assert ask_conditions.apply_changes(rank, {"year": 2020})[0]["type"] == "rank"
    there, _ = ask_conditions.apply_changes(rank, {"regions": {"op": "set", "value": ["세종"]}})
    assert there["type"] == "value"


def test_explicit_type_and_indicator_change() -> None:
    c, changed = ask_conditions.apply_changes(
        {**BASE, "ages": [[20, 29]]}, {"indicator": "사망자 수", "type": "rank"}
    )
    assert c["indicator"] == "사망자 수" and c["type"] == "rank" and "ages" not in c
    assert c["regions"] == ["부산"] and changed == {"indicator", "view"}


def test_bad_values_are_ignored() -> None:
    bad = {
        "sex": "모름",
        "year": "작년",
        "top": -1,
        "type": "pie",
        "regions": {"op": "add", "value": []},
    }
    c, changed = ask_conditions.apply_changes(BASE, bad)
    assert c == BASE and changed == set()


def test_sources_of_question() -> None:
    parsed = {**BASE, "sex": "계"}
    assert ask_conditions.sources_of("최근 5년 부산 출생아 수", parsed)["period"] == "user"
    assert ask_conditions.sources_of("부산 출생아 수", parsed)["period"] == "default"
    assert (
        ask_conditions.sources_of("전국 합계출산율", {**parsed, "regions": []})["regions"]
        == "default"
    )
    assert ask_conditions.sources_of("부산 여자 인구", {**parsed, "sex": "여"})["sex"] == "user"


def test_inherited_notice_follows_the_final_query() -> None:
    prev = {**BASE, "type": "value", "year": 2024, "start_year": None, "end_year": None}
    src = {"indicator": "user", "regions": "inherited", "period": "inherited", "sex": "default"}
    same = ask_conditions.inherited_notice(prev, src, prev)
    assert same == "앞 질문의 조건을 이어받았습니다: 지역 부산, 기간 2024년"
    queried = {**prev, "year": 2025}
    assert (
        ask_conditions.inherited_notice(queried, src, prev)
        == "앞 질문의 조건을 이어받았습니다: 지역 부산"
    )
    moved = {**queried, "regions": ["대구"]}
    assert ask_conditions.inherited_notice(moved, src, prev) is None


def test_new_question_inherits_region_and_same_kind_period() -> None:
    new = {**BASE, "indicator": "사망자 수", "regions": [], "start_year": 2021, "end_year": 2025}
    plain = {"indicator": "user", "regions": "default", "period": "default", "sex": "default"}
    p, src = s.inherit(new, plain, BASE, USER)
    assert p["regions"] == ["부산"] and (p["start_year"], p["end_year"]) == (2020, 2024)
    assert src["regions"] == "inherited" and src["period"] == "inherited"
    assert (
        ask_conditions.inherited_notice(p, src)
        == "앞 질문의 조건을 이어받았습니다: 지역 부산, 기간 2020~2024년"
    )

    value = {**new, "type": "value", "year": 2025, "start_year": None, "end_year": None}
    p, src = s.inherit(value, plain, BASE, USER)
    assert p["regions"] == ["부산"] and p["year"] == 2025 and src["period"] == "default"


def test_latest_word_keeps_a_new_question_a_latest_value() -> None:
    """추이 뒤에 요즘 값을 물으면 추이가 아니라 최근 값으로 답한다.

    '그럼 요즘 이혼 건수는 몇 건이야?'에는 연도 숫자가 없어 앞 추이의 기간과 보는 방식을 이어받기
    쉽다.
    """
    plain = {"indicator": "user", "regions": "default", "period": "default", "sex": "default"}
    value = {
        **BASE,
        "indicator": "이혼 건수",
        "type": "value",
        "regions": [],
        "year": None,
        "start_year": None,
        "end_year": None,
    }
    p, src = s.inherit(value, plain, BASE, USER, "요즘 이혼 건수는?")
    assert p["type"] == "value" and (p["year"], p["start_year"], p["end_year"]) == (None,) * 3
    assert src["period"] == "default" and p["regions"] == ["부산"]
    p, src = s.inherit({**value, "asked": {"latest": True}}, plain, BASE, USER, "이혼 건수는?")
    assert p["type"] == "trend" and src["period"] == "inherited"


def test_no_inherit_for_said_conditions_rank_or_default_period() -> None:
    said = {**BASE, "regions": ["서울"]}
    src = {"indicator": "user", "regions": "user", "period": "user", "sex": "default"}
    assert s.inherit(said, src, BASE, USER)[0]["regions"] == ["서울"]
    rank = {**BASE, "type": "rank", "regions": []}
    plain = {"indicator": "user", "regions": "default", "period": "default", "sex": "default"}
    assert s.inherit(rank, plain, BASE, USER)[0]["regions"] == []
    prev_default = {**USER, "period": "default"}
    assert s.inherit({**BASE, "regions": []}, plain, BASE, prev_default)[1]["period"] == "default"


def test_conditions_keep_the_period_actually_answered() -> None:
    parsed = {
        **BASE,
        "start_year": 2019,
        "end_year": 2023,
        "asked": {"recent": 5},
        "corrections": [],
    }
    series = [{"year": y, "value": 1} for y in range(2021, 2026)]
    c = ask_conditions.effective(parsed, {"status": "ok", "series": series})
    assert (c["start_year"], c["end_year"], c["year"]) == (2021, 2025, 2025)
    assert "asked" not in c and "corrections" not in c
    assert (
        ask_conditions.effective({**BASE, "type": "value"}, {"status": "ok", "year": 2023})["year"]
        == 2023
    )
    failed = ask_conditions.effective(parsed, {"status": "out_of_range"})
    assert failed["start_year"] == 2019 and failed["asked"] == {"recent": 5}


def test_period_only_followup_keeps_an_implicit_national_value() -> None:
    previous = {**BASE, "type": "value", "regions": [], "ages": [[35, 39]], "year": 2025}
    updated, changed = ask_conditions.apply_changes(previous, {"year": 2024})
    assert changed == {"period"}
    assert (updated["type"], updated["regions"], updated["ages"], updated["year"]) == (
        "value", [], [[35, 39]], 2024,
    )  # fmt: skip


def test_applied_shows_both_years_of_regional_change() -> None:
    parsed = {**BASE, "type": "rank", "year": 2024, "regions": [], "sido": "경기도"}
    result = {"status": "ok", "year": 2024, "change_from": 2023, "ranking": []}
    applied = ask_conditions.applied(ask_conditions.effective(parsed, result), USER)
    assert next(row["value"] for row in applied if row["name"] == "기간") == "2023년 → 2024년"


def test_applied_shows_conditions_with_source() -> None:
    rows = ask_conditions.applied(BASE, {**USER, "period": "inherited"})
    assert rows == [
        {"name": "지표", "value": "출생아 수", "source": "user"},
        {"name": "지역", "value": "부산", "source": "user"},
        {"name": "기간", "value": "2020~2024년", "source": "inherited"},
        {"name": "성별", "value": "계", "source": "default"},
    ]
    assert ask_conditions.applied({"type": "other"}, {}) == []


def test_pick_region_reply() -> None:
    options = ["광주광역시", "경기도 광주시"]
    assert s.pick_region("광주광역시요", options) == "광주광역시"
    assert s.pick_region("경기도 광주시", options) == "경기도 광주시"
    assert s.pick_region("2번", options) == "경기도 광주시"
    assert s.pick_region("광주", options) is None
    assert s.pick_region("서울 인구 알려줘", options) is None
    c = ask_conditions.replace_region({**BASE, "regions": ["서울", "광주"]}, "광주", ["광주광역시"])
    assert c["regions"] == ["서울", "광주광역시"]


@pytest.mark.parametrize(
    ("question", "view"),
    [
        ("막대그래프로 보여줘", "bar"),
        ("표로", "table"),
        ("꺾은선으로 바꿔줘", "line"),
        ("그래프로 보여줘", "chart"),
        ("차트로 그려줘", "chart"),
        ("시각화해줘", "chart"),
        ("막대그래프는?", "bar"),
        ("테이블로 보여줘", "table"),
        ("선으로 보여줘", "line"),
        ("원그래프로 보여줘", "pie"),
        ("산점도로 보여줘", "scatter"),
        ("산포도로 바꿔줘", "scatter"),
        ("표 말고 그래프로", "chart"),
        ("그래프 말고 표로 보여줘", "table"),
        ("이거 막대그래프로 바꿔서 보여줄 수 있어?", "bar"),
        ("부산 출생아 수 막대그래프로", None),
        ("2020년 막대그래프로 보여줘", None),
        ("막대한 영향이 있나요", None),
        ("서울도 막대로 보여줘", None),
        ("추이를 막대그래프로 보여줘", None),
        ("통계표 보여줘", None),
        ("막대그래프로 다시 보여줘", "bar"),
        ("막대그래프로 좀 볼 수 있을까요?", "bar"),
        ("그래프 형태로 바꿔 주세요", "chart"),
        ("이번엔 표로", "table"),
        ("막대그래프가 보고 싶어", "bar"),
        ("그래프로 그려줄래?", "chart"),
        ("그림으로 보여줘", "chart"),
        ("남자만 막대그래프로 보여줘", None),
        ("여자는 그래프로", None),
        ("65세 이상만 막대로", None),
        ("내국인만 막대그래프로", None),
        ("상위 5개만 막대로", None),
        ("많은 순으로 막대그래프", None),
        ("10개만 막대그래프로 보여줘", None),
        ("비율로 막대그래프 보여줘", None),
        ("증가율로 그래프", None),
        ("평균으로 막대그래프", None),
        ("합계만 표로", None),
    ],
)
def test_chart_request(question, view) -> None:
    assert chart_views.chart_request(question) == view


def test_chart_shape_is_read_with_a_condition_change() -> None:
    assert chart_views.chart_shape("남자만 막대그래프로 보여줘") == "bar"
    assert chart_views.chart_shape("65세 이상만 표로") == "table"
    assert chart_views.chart_shape("남자만 보여줘") is None


def test_crowded_line_chart_is_not_said_to_be_bars() -> None:
    """지역이 6개를 넘는 추이를 막대로 바꿨다고 답하지 않는다.

    화면은 이런 추이를 막대 없이 지역별 꺾은선으로 그린다.
    """
    seven = {"type": "line", "rows": [], "series": [f"지역{i}" for i in range(7)]}
    chart, said = chart_views.redraw(seven, "bar", "ok")
    assert chart["view"] == "line"
    assert said == (
        "7개 지역을 막대로 그리면 겹쳐 읽기 어렵습니다. 지역별 꺾은선 그래프로 보여 드립니다."
    )
    six = {**seven, "series": seven["series"][:6]}
    assert chart_views.redraw(six, "bar", "ok") == (
        {**six, "view": "bar"},
        "막대그래프로 바꿨습니다.",
    )


@pytest.mark.parametrize(
    ("kind", "view", "shown", "text"),
    [
        ("line", "bar", "bar", "막대그래프로 바꿨습니다."),
        ("line", "table", "table", "표로 바꿨습니다."),
        ("line", "chart", "line", "꺾은선 그래프로 보여 드립니다."),
        ("bar", "bar", "bar", "막대그래프로 바꿨습니다."),
        ("bar", "line", "bar", "꺾은선은 연도별 추이에만 씁니다. 막대그래프로 보여 드립니다."),
        ("parts", "bar", "bar", "구성비 막대그래프로 바꿨습니다."),
        ("parts", "chart", "bar", "구성비 막대그래프로 보여 드립니다."),
        ("parts", "pie", "pie", "원그래프로 바꿨습니다."),
        ("line", "change", "change", "증감 막대그래프로 바꿨습니다."),
        (
            "bar",
            "scatter",
            "bar",
            "산점도는 여러 지역(4곳 이상)의 두 지표를 함께 본 결과에만 씁니다."
            " 막대그래프로 보여 드립니다.",
        ),
        (
            "line",
            "scatter",
            "line",
            "산점도는 여러 지역(4곳 이상)의 두 지표를 함께 본 결과에만 씁니다."
            " 꺾은선 그래프로 보여 드립니다.",
        ),
        (
            "bar",
            "pie",
            "bar",
            "원그래프는 전체를 나눈 구성비에만 씁니다. 막대그래프로 보여 드립니다.",
        ),
        (
            "bar",
            "map",
            "bar",
            "지도는 시도나 시군구마다 값이 있는 결과(3곳 이상)에만 씁니다."
            " 막대그래프로 보여 드립니다.",
        ),
        ("bar", "change", "bar", "증감 막대는 연도별 추이에만 씁니다. 막대그래프로 보여 드립니다."),
        ("group", "bar", "bar", "묶음 막대그래프로 바꿨습니다."),
        ("group", "stack", "stack", "누적 막대그래프로 바꿨습니다."),
        ("pyramid", "chart", "pyramid", "인구 피라미드로 보여 드립니다."),
        ("pyramid", "bar", "bar", "묶음 막대그래프로 바꿨습니다."),
        ("parts", "stack", "bar", "구성비 막대그래프로 바꿨습니다."),
        (
            "bar",
            "stack",
            "bar",
            "누적 막대는 지역별 · 연령대별로 남녀를 나눈 사람 수에만 씁니다."
            " 막대그래프로 보여 드립니다.",
        ),
    ],
)
def test_redraw_shows_a_drawable_view(kind, view, shown, text) -> None:
    chart, said = chart_views.redraw({"type": kind, "rows": [], "view": "table"}, view, "ok")
    assert chart["view"] == shown and said == text


def test_chart_view_and_summary() -> None:
    chart, said = chart_views.redraw(None, "bar", "ok")
    assert chart is None and said.startswith("직전 답은 값이 하나라 그래프로 그릴 수 없습니다.")
    _, said = chart_views.redraw(None, "table", "ok", "indicator")
    assert "단위나 모양" in said and "한 표로" in said
    assert chart_views.redraw(None, "chart", "tables") == (
        None,
        "직전 답에는 그래프로 그릴 수치가 없습니다.",
    )
    assert s.summary_request("요약해줘") and s.summary_request("한 줄로 정리해 줘")
    for said in (
        "요약",
        "정리해줘",
        "짧게 요약 좀",
        "한줄로 요약해줘",
        "요약 부탁해",
        "요약해 주세요.",
    ):
        assert s.summary_request(said), said
    assert not s.summary_request("서울 인구 요약 통계 알려줘")
    for said in ("요약 통계 보여줘", "정리해고 통계 알려줘", "요약해서 표로 보여줘"):
        assert not s.summary_request(said), said
    assert s.lead("핵심 문장입니다.\n\n- 2020년: 1\n출처: ...") == "핵심 문장입니다."


def test_numeric_display_followup_reuses_the_answer(talk: "Talk", monkeypatch) -> None:
    talk.parsed = {**BASE, "type": "value", "year": 2024, "start_year": None, "end_year": None}
    build = talk._result

    def result(parsed, question=""):
        res = build(parsed, question)
        res["result"].update(
            indicator=parsed["indicator"], unit="명", year=2024, region="부산", value=23_412
        )
        return res

    monkeypatch.setattr(talk, "_result", result)
    talk.say("2024년 부산 출생아 수")
    shown = talk.say("만 명 단위로 다시 보여줘")
    assert shown["answer"].startswith(
        "요청하신 표시로 (만 단위): 2024년 부산 출생아 수 약 2.3만 명."
    )
    assert shown["request_type"] == s.DETAIL
    assert len(talk.asked) == 1 and not talk.answered


def test_stage_request_survives_a_year_only_followup(talk: "Talk") -> None:
    talk.parsed = {
        **BASE, "type": "value", "indicator": "고령인구 비율", "year": 2024,
        "start_year": None, "end_year": None, "asked": {"stage": True},
    }  # fmt: skip
    talk.say("2024년 부산 고령화 단계")
    followup = talk.say("2023년은?")
    assert followup["parsed"]["year"] == 2023
    assert followup["parsed"]["asked"]["stage"] is True
    changed, _ = ask_conditions.apply_changes(followup["parsed"], {"indicator": "출생아 수"})
    assert not (changed.get("asked") or {}).get("stage")


def test_parse_delta_falls_back_to_new() -> None:
    assert s.parse_delta("모르겠습니다")["request_type"] == "new"
    assert s.parse_delta('{"request_type": "change", "changes": {}}')["request_type"] == "new"
    ok = s.parse_delta('```json\n{"request_type": "change", "changes": {"sex": "남"}}\n```')
    assert ok["request_type"] == "change" and ok["changes"] == {"sex": "남"}
    unclear = s.parse_delta('{"request_type": "change", "changes": {}, "unclear": "무엇을?"}')
    assert unclear["unclear"] == "무엇을?"
    assert s.parse_delta('{"request_type": "chart", "chart": "pie"}')["chart"] == "pie"
    assert s.parse_delta('{"request_type": "chart", "chart": "donut"}')["chart"] is None
    standalone = s.parse_delta('{"request_type":"standalone","changes":{"year":2025}}')
    assert standalone == {
        "request_type": s.STANDALONE,
        "changes": {},
        "chart": None,
        "unclear": None,
    }


def test_parse_delta_rejects_invalid_age_ranges() -> None:
    invalid = s.parse_delta('{"request_type":"change","changes":{"ages":[[65]],"sex":"여"}}')
    assert invalid["changes"] == {"sex": "여"}
    valid = s.parse_delta('{"request_type":"change","changes":{"ages":[[65,null]]}}')
    assert valid["changes"] == {"ages": [[65, None]]}


class Talk:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store: dict = {}
        self.turns: list = []
        self.asked: list = []
        self.extracted: list = []
        self.answered: list = []
        self.delta: dict = {"request_type": "new", "changes": {}, "chart": None, "unclear": None}
        self.parsed: dict = dict(BASE)
        self.fail_when: object = lambda parsed: False
        self.searched: list = []
        self.found: dict = {"status": "ok", "answer": "인구총조사에서 확인할 수 있습니다."}
        self.at = s.now()
        self.sid: str | None = None
        monkeypatch.setattr(qa.service, "ask", self._ask)
        monkeypatch.setattr(qa.service, "answer", self._answer)
        monkeypatch.setattr(s, "extract", self._extract)
        monkeypatch.setattr(s, "load", self._load)
        monkeypatch.setattr(s, "save", self._save)
        monkeypatch.setattr(s, "turn_writer", memory_turn_writer(self.store))
        monkeypatch.setattr(s, "log_turn", self._log)
        monkeypatch.setattr(s, "now", lambda: self.at)
        monkeypatch.setattr(table_guide, "find_tables", self._find)
        monkeypatch.setattr(table_guide, "cards_for", self._cards)
        self.dynamic: dict | None = None
        monkeypatch.setattr(dynamic_indicator, "answer", self._dynamic)
        self.cached: dict | None = None
        monkeypatch.setattr(dynamic_indicator, "cached_answer", self._cached)

    def _result(self, parsed: dict, question: str = "") -> dict:
        regions = parsed.get("regions") or []
        if parsed.get("indicator") == "반려동물 수":
            result = {"status": "unknown_indicator"}
        elif "과거" in question:
            result = {"status": "missing_year"}
        elif "광주" in regions:
            result = {"status": "ambiguous_region", "region": "광주"}
            result["candidates"] = ["광주광역시", "경기도 광주시"]
        elif self.fail_when(parsed):
            result = {"status": "out_of_range"}
        elif parsed.get("type") == "trend":
            years = range(parsed["start_year"], parsed["end_year"] + 1)
            first, last = years[0], years[-1]
            parts = [
                {
                    "status": "ok",
                    "series": [{"year": y, "value": y - 2000} for y in years],
                    "indicator": parsed["indicator"],
                    "region": region,
                    "unit": "명",
                    "change": {
                        "from_year": first,
                        "to_year": last,
                        "diff": last - first,
                        "diff_unit": "명",
                    },
                }
                for region in regions or [None]
            ]
            result = parts[0] if len(parts) == 1 else {"status": "ok", "split": parts}
        else:
            result = {"status": "ok", "value": 1}
        text = f"{parsed.get('type')} {regions} {ask_conditions.period_text(parsed)}"
        return {
            "status": result["status"],
            "answer": f"{text}\n\n- 수치 목록",
            "parsed": parsed,
            "result": result,
            "sources": [{"name": "출처", "basis": "기준", "tbl_id": "T", "url": None}],
            "trace": {},
        }

    async def _find(self, question, session_id, selections, user_id):
        self.searched.append((question, session_id, selections))
        return {**self.found, "recommendations": [{"tbl_id": "DT_X"}], "clarify": None}

    async def _cached(self, question, parsed, trace):
        return copy.deepcopy(self.cached)

    async def _dynamic(self, question, parsed, found, trace):
        return copy.deepcopy(self.dynamic)

    async def _cards(self, question, sources):
        return [{"tbl_id": src["tbl_id"], "basis": src["basis"]} for src in sources]

    async def _ask(self, question, adjust=None):
        self.asked.append(question)
        parsed = dict(self.parsed)
        if adjust:
            parsed = adjust(parsed)
        return self._result(parsed, question)

    async def _answer(self, parsed, trace=None, question=""):
        self.answered.append(parsed)
        return self._result(parsed)

    async def _extract(self, state, question, trace):
        self.extracted.append(question)
        return {"request_type": "new", "changes": {}, "chart": None, "unclear": None, **self.delta}

    async def _load(self, session_id, at):
        row = self.store.get(session_id)
        if row is None:
            return None, False
        return (None, True) if at - row[1] > s.SESSION_FOR else (row[0], False)

    async def _save(self, session_id, state, conn=None):
        self.store[session_id] = (state, self.at)

    async def _log(self, session_id, user_id, turn_no, question, res, before, after, conn=None):
        self.turns.append((turn_no, res.get("request_type"), question))

    user_id: int | None = 7

    def say(
        self,
        question: str,
        selections: dict | None = None,
        chart_view: str | None = None,
        **delta,
    ) -> dict:
        self.delta = delta
        res = asyncio.run(
            s.handle(
                self.sid,
                question,
                user_id=self.user_id,
                selections=selections,
                chart_view=chart_view,
            )
        )
        self.sid = res["session_id"]
        return res


@pytest.fixture
def talk(monkeypatch: pytest.MonkeyPatch) -> Talk:
    return Talk(monkeypatch)


@pytest.mark.parametrize("selected", ["PETS", None])
def test_bound_plan_uses_selected_cell_through_ask(talk: Talk, monkeypatch, selected) -> None:
    monkeypatch.setattr(s.get_settings(), "plan_binding", "on")
    monkeypatch.setattr(s.get_settings(), "answer_llm", "off")
    question = "2024년 부산 반려동물 수"
    talk.parsed = {
        **BASE,
        "type": "value",
        "indicator": "반려동물 수",
        "start_year": None,
        "end_year": None,
    }
    talk.found["handoff"] = {
        "status": "ok",
        "targets": [{"span": "반려동물 수", "candidates": [{"tbl_id": "DT_PET"}]}],
    }
    dims = [
        dynamic_schema.Dim(0, "항목", {"TOTAL": "가구-계", "PETS": "반려동물보유가구-계"}),
        dynamic_schema.Dim(1, "지역", {"26": "부산", "11": "서울"}),
        dynamic_schema.Dim(2, "가구원수", {"A": "계", "B": "1인"}),
    ]
    monkeypatch.setattr(dynamic_schema, "schema", lambda table: (dims, 1, "시도"))
    monkeypatch.setattr(dynamic_schema, "_unit", lambda *args: ("가구", True))

    async def plan(text):
        assert question in text
        return {
            "steps": [{"op": "get", "indicator": 0, "years": ["latest"]}],
            "answer": {"step": 0},
        }

    async def pick(text):
        assert "DT_PET" in text
        if selected is None:
            return {"cannot": "category_unsupported"}
        return {"table": "DT_PET", "item": selected, "filters": {"c2_id": "A"}}

    calls = []

    def value(spec, region, year, sex, ages):
        source = spec["sources"][0]
        calls.append((source["table"], source["item_id"], source["filters"], region, year))
        return {
            "status": "ok",
            "region": region,
            "year": year,
            "unit": "가구",
            "value": 123,
            "source": "국가데이터처, 반려동물 가구",
            "basis": "인구총조사",
            "tbl_id": "DT_PET",
        }

    async def legacy(*args):
        pytest.fail("B 계획을 사용한 질문에서 기존 칸을 다시 골랐습니다")

    monkeypatch.setattr(plan_entry, "dict_name", lambda span: None)
    monkeypatch.setattr(plan_ops, "_ask", plan)
    monkeypatch.setattr(plan_search_binding, "_ask", pick)
    monkeypatch.setattr(lookup, "value", value)
    monkeypatch.setattr(dynamic_indicator, "compute_from_handoff", legacy)
    monkeypatch.setattr(dynamic_indicator, "cached_answer", legacy)
    res = talk.say(question)
    if selected:
        assert res["status"] == "ok"
        assert "123가구" in res["answer"]
        assert res["sources"][0]["tbl_id"] == "DT_PET"
        assert calls == [("DT_PET", "PETS", {"c2_id": "A"}, "부산", 2024)]
        assert len(talk.searched) == 1

        async def rewrite(current, system):
            assert current == "2023년 서울은?"
            return '{"relation":"followup","question":"2023년 서울 반려동물 수"}'

        question = "2023년 서울 반려동물 수"
        monkeypatch.setattr(s.get_settings(), "follow_restate", True)
        monkeypatch.setattr(s, "_follow_chat", rewrite)
        talk.parsed = {**talk.parsed, "regions": ["서울"], "year": 2023}
        followup = talk.say("2023년 서울은?")
        assert followup["request_type"] == "change"
        assert followup["result"]["year"] == 2023
        assert followup["result"]["region"] == "서울"
        assert calls[-1] == ("DT_PET", "PETS", {"c2_id": "A"}, "서울", 2023)
        assert len(talk.searched) == 2
    else:
        assert res["status"] == "missing_data"
        assert "분류" in res["answer"]
        assert calls == []
        assert len(talk.searched) == 1


def test_conversation_deleted_while_answering_is_not_saved_again(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """답을 만드는 사이 지운 대화의 상태, 기록, 목록을 다시 만들지 않는다."""
    talk.say("부산 출생아 최근 5년 보여 줘")
    touched: list[str] = []

    async def touch(session_id, user_id, question, conn=None):
        touched.append(question)

    monkeypatch.setattr(s.conversations, "touch", touch)
    turn = s._turn

    async def deleted_while_answering(*args, **kwargs):
        out = await turn(*args, **kwargs)
        talk.store.clear()
        return out

    monkeypatch.setattr(s, "_turn", deleted_while_answering)
    res = talk.say("서울은?")
    assert res["status"] == "ok"
    assert talk.store == {} and touched == []
    assert [q for *_, q in talk.turns] == ["부산 출생아 최근 5년 보여 줘"]


def test_first_question_starts_a_session(talk: Talk) -> None:
    res = talk.say("부산 출생아 최근 5년 보여 줘")
    assert (
        res["status"] == "ok"
        and res["request_type"] == "new"
        and res["session_id"].startswith("A_")
    )
    assert res["chart"]["type"] == "line" and res["notice"] is None
    assert [a["value"] for a in res["applied"]] == ["출생아 수", "부산", "2020~2024년", "계"]
    assert talk.extracted == []
    assert talk.turns == [(1, "new", "부산 출생아 최근 5년 보여 줘")]


def test_change_recomputes_without_reparsing(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("2022년만", request_type="change", changes={"year": 2022})
    assert res["request_type"] == "change" and res["parsed"]["type"] == "value"
    assert res["parsed"]["year"] == 2022 and res["parsed"]["regions"] == ["부산"]
    assert len(talk.asked) == 1 and len(talk.answered) == 1
    period = next(a for a in res["applied"] if a["name"] == "기간")
    assert period == {"name": "기간", "value": "2022년", "source": "user"}
    res = talk.say(
        "서울도 같이", request_type="change", changes={"regions": {"op": "add", "value": "서울"}}
    )
    assert res["parsed"]["regions"] == ["부산", "서울"] and res["parsed"]["type"] == "compare"
    assert "2022년 기준으로 비교" not in (res["notice"] or "")


def test_adding_region_to_trend_keeps_the_period(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    change = {"regions": {"op": "add", "value": "서울"}}
    res = talk.say("서울도 같이", request_type="change", changes=change)
    assert res["parsed"]["type"] == "trend" and res["parsed"]["regions"] == ["부산", "서울"]
    assert (res["parsed"]["start_year"], res["parsed"]["end_year"]) == (2020, 2024)
    assert res["notice"] is None


def test_chart_and_summary_reuse_last_answer(talk: Talk) -> None:
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("이 결과를 막대그래프로 변경해줘.")
    assert res["request_type"] == "chart" and res["chart"]["view"] == "bar"
    assert res["chart"]["rows"] == first["chart"]["rows"] and res["sources"] == first["sources"]
    assert talk.extracted == [] and talk.answered == []
    res = talk.say("요약해줘")
    headline = "부산의 출생아 수는 2020~2024년에 4명 증가했습니다(20명 → 24명)."
    assert res["request_type"] == "summary" and res["summary"] == first["summary"]
    assert res["answer"].split("\n")[0] == headline == first["summary"]["headline"]
    assert "\n\n" not in res["answer"]
    assert talk.say("한 줄로 요약해줘")["answer"] == headline
    assert talk.extracted == [] and talk.answered == []
    res = talk.say("2022년만", request_type="change", changes={"year": 2022})
    assert res["parsed"]["regions"] == ["부산"]
    assert [t[1] for t in talk.turns] == ["new", "chart", "summary", "summary", "change"]


def test_summary_of_an_answer_without_numbers_repeats_its_lead(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    talk.fail_when = lambda parsed: True
    res = talk.say("2022년만", request_type="change", changes={"year": 2022})
    assert res["status"] == "out_of_range" and res["summary"] is None
    res = talk.say("요약해줘")
    assert res["request_type"] == "summary" and res["summary"] is None
    assert res["answer"] == "value ['부산'] 2022년"


def test_chart_of_a_single_value_says_why_instead_of_asking_back(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "start_year": None, "end_year": None}
    talk.say("2024년 부산 출생아 수")
    res = talk.say("막대그래프로 보여줘")
    assert res["request_type"] == "chart" and res["status"] == "ok" and res["chart"] is None
    assert res["answer"].startswith("직전 답은 값이 하나라 그래프로 그릴 수 없습니다.")
    assert talk.extracted == []
    assert talk.say("2022년만", request_type="change", changes={"year": 2022})["status"] == "ok"


@pytest.mark.parametrize(
    ("said", "changes"),
    [
        ("65세 이상만", {"ages": [[65, None]]}),
        ("65세 이상만 막대그래프로 보여줘", {"ages": [[65, None]]}),
        ("노인은?", {"ages": [[65, None]]}),
        ("그럼 30대는 어때?", {"ages": [[30, 39]]}),
        ("20대 여자만", {"ages": [[20, 29]], "sex": "여"}),
        ("서울 65세 이상만", None),
        ("2023년 65세 이상만", None),
        ("65세 이상 비율은?", None),
        ("남자만", None),
    ],
)
def test_age_only_follow_up(said: str, changes: dict | None) -> None:
    """연령만 바꾼 말은 앞 조건을 이어받고 연령만 바꾼다.

    변경 추출 형식에 연령이 없어 HCX가 '65세 이상만'을 지표나 새 질문으로 읽기 쉽다.
    """
    assert s.age_only_changes(said, {"indicator": "총인구", "type": "trend"}) == changes


@pytest.mark.parametrize(
    ("said", "before", "changes"),
    [
        ("50대도 같이 보여줘", [[20, 29]], {"ages": [[20, 29], [50, 59]]}),
        ("30대도 함께 알려줘", [[60, 69]], {"ages": [[60, 69], [30, 39]]}),
        ("50대는?", [[20, 29]], {"ages": [[50, 59]]}),
        ("50대도 같이 보여줘", None, {"ages": [[50, 59]]}),
        ("70세 이상만 보면?", None, {"ages": [[70, None]]}),
    ],
)
def test_age_only_follow_up_adds_or_narrows(said: str, before, changes: dict) -> None:
    conditions = {"indicator": "총인구", "type": "value", "ages": before}
    assert s.age_only_changes(said, conditions) == changes


@pytest.mark.parametrize(
    ("said", "changes", "expected"),
    [
        ("남녀 따로 알려줘", {"sex": "여"}, {"split_sex": True}),
        ("남자 여자 각각 보여줘", {}, {"split_sex": True}),
        ("성별로 구분해 줘", {"sex": "남", "year": 2021}, {"year": 2021, "split_sex": True}),
        ("여자만", {"sex": "여"}, None),
        ("남녀 합계로", {"sex": "계"}, None),
        ("남녀 출생아 수는?", {"indicator": "출생아 수"}, None),
    ],
)
def test_sex_split_follow_up(said: str, changes: dict, expected: dict | None) -> None:
    """'남녀 따로'를 한 성별이 아니라 남녀 나눠 보기로 읽는다."""
    assert s.sex_split_changes(said, changes) == expected


def test_sex_split_follow_up_answers_both_sexes(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("남녀 따로 알려줘", request_type="change", changes={"sex": "여"})
    assert res["request_type"] == "change"
    asked = talk.answered[-1]
    assert asked["split_sex"] is True and asked["sex"] == "계" and asked["regions"] == ["부산"]
    talk.say("여자만", request_type="change", changes={"sex": "여"})
    assert talk.answered[-1]["sex"] == "여" and "split_sex" not in talk.answered[-1]


def test_adding_a_province_keeps_its_district(monkeypatch: pytest.MonkeyPatch) -> None:
    """'서울 전체도 같이'는 앞 시군구에 시도를 더한다.

    글자로는 '서울'이 '서울 마포구' 안에 있으므로 지역 코드로 견준다.
    """
    codes = {"서울": "11", "서울특별시": "11", "서울 마포구": "11440", "마포구": "11440"}
    monkeypatch.setattr(
        indicators,
        "resolve_region",
        lambda name, *a, **k: (
            {"status": "ok", "region_code": codes[name]}
            if name in codes
            else {"status": "unknown_region"}
        ),
    )
    before = {"indicator": "총인구", "regions": ["서울 마포구"], "year": 2023, "type": "value"}
    add = lambda *names: {"regions": {"op": "add", "value": list(names)}}  # noqa: E731
    assert ask_conditions.apply_changes(before, add("서울"))[0]["regions"] == [
        "서울 마포구",
        "서울",
    ]
    assert ask_conditions.apply_changes(before, add("마포구"))[0]["regions"] == ["서울 마포구"]
    seoul = {**before, "regions": ["서울"]}
    assert ask_conditions.apply_changes(seoul, add("서울특별시"))[0]["regions"] == ["서울"]
    added = s.compare_region_changes("서울 평균이랑 견줘 봐", before, {"type": "compare"})
    assert added == {"type": "compare", **add("서울")}
    assert s.compare_region_changes("서울 평균이랑 견줘 봐", seoul, {"type": "compare"}) is None
    assert s.compare_region_changes("비교해 줘", before, {"type": "compare"}) is None


def test_up_to_the_data_after_out_of_range_is_one_year() -> None:
    """범위 밖 연도 뒤의 '자료 있는 데까지'는 끝 연도 한 해로 본다."""
    state = {"last": {"status": "out_of_range"}, "conditions": {"year": 2070}}
    assert s.out_of_range_period({"end_year": 2025}, state) == {"year": 2025}
    answered = {**state, "last": {"status": "ok"}}
    assert s.out_of_range_period({"end_year": 2025}, answered) == {"end_year": 2025}
    span = {**state, "conditions": {"start_year": 2050, "end_year": 2070}}
    assert s.out_of_range_period({"end_year": 2025}, span) == {"end_year": 2025}


@pytest.mark.parametrize(
    ("said", "conditions", "changes"),
    [
        ("그럼 제일 최신 값만 보여줘", {"type": "value"}, {"latest": True}),
        ("현재 기준으로 알려줘", {"type": "value"}, {"latest": True}),
        ("최근 자료로 바꿔 줘", {"type": "value"}, {"latest": True}),
        ("최근 값만 알려줘", {"type": "trend"}, {"latest": True, "type": "value"}),
        ("최근 10년 보여줘", {"type": "value"}, None),
        ("요즘 추이는?", {"type": "value"}, None),
        ("지금 대구는?", {"type": "value"}, None),
    ],
)
def test_latest_data_follow_up(said: str, conditions: dict, changes: dict | None) -> None:
    """예측이나 범위 밖 답 뒤의 '그럼 최신 값만'은 최신 값으로 답한다.

    변경 추출이 연도를 비우거나 새 질문으로 읽어도 지역과 지표를 잃지 않는다.
    """
    assert s.latest_changes(said, {"indicator": "혼인 건수", **conditions}) == changes


def test_latest_after_a_prediction_drops_the_prediction() -> None:
    before = {
        "indicator": "혼인 건수",
        "regions": ["서울"],
        "type": "trend",
        "prediction": True,
        "start_year": 2026,
        "end_year": 2035,
    }
    after, changed = ask_conditions.apply_changes(before, {"latest": True})
    assert "prediction" not in after and after["type"] == "value" and changed == {"period"}
    assert after["year"] is None and after["start_year"] is None and after["end_year"] is None
    assert after["regions"] == ["서울"] and after["indicator"] == "혼인 건수"
    out_of_range = {"indicator": "혼인 건수", "regions": ["서울"], "type": "value", "year": 2031}
    assert ask_conditions.apply_changes(out_of_range, {"latest": True})[0]["year"] is None


def test_latest_after_a_prediction_keeps_place_without_llm(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("그럼 제일 최신 값만 보여줘")
    assert res["request_type"] == "change" and talk.extracted == []
    asked = talk.answered[-1]
    assert asked["regions"] == ["부산"] and asked["type"] == "value" and asked["year"] is None


@pytest.mark.parametrize(
    ("said", "changes", "expected"),
    [
        ("어르신 인구도 알려 줘", {"indicator": "고령인구"}, {"ages": [[65, None]]}),
        ("그 구 노인은 몇 명이야?", {"indicator": "고령인구 비율"}, {"ages": [[65, None]]}),
        ("유소년 인구는?", {"indicator": "유소년 인구", "year": 2022}, {"ages": [[0, 14]]}),
        ("노인 비율은?", {"indicator": "고령인구 비율"}, None),
        ("어르신은 몇 퍼센트야?", {"indicator": "고령인구 비율"}, None),
        ("사망자는?", {"indicator": "사망자 수"}, None),
        ("70세 이상 혼인 건수는?", {"indicator": "70세 이상 혼인 건수"}, None),
        ("30대 사망자는?", {"indicator": "30대 사망자 수"}, None),
    ],
)
def test_age_word_indicator_becomes_population_with_ages(
    said: str, changes: dict, expected: dict | None
) -> None:
    out = s.age_indicator_changes(said, changes)
    if expected is None:
        assert out is None
    else:
        assert out == {**changes, "indicator": "총인구", **expected}


def test_comparing_with_a_place_after_a_nationwide_answer_keeps_nationwide() -> None:
    """전국 답 뒤에 다른 지역과 견주면 전국을 함께 남긴다.

    지역을 말하지 않은 앞 질문은 지역 칸이 비어 있어, '서울 평균이랑 견줘 봐'에 서울만 더하면 전국이
    빠진다.
    """
    added = s.compare_region_changes("서울 평균이랑 견줘 봐", {"regions": []}, {"type": "compare"})
    assert added == {"type": "compare", "regions": {"op": "add", "value": ["전국", "서울"]}}


def test_new_indicator_after_a_why_question_is_a_value() -> None:
    """원인을 물은 뒤 새 지표를 말하면 그 값을 답한다."""
    before = {"indicator": "", "type": "causal", "regions": []}
    after, _ = ask_conditions.apply_changes(before, {"indicator": "출생아 수"})
    assert after["type"] == "value" and after["indicator"] == "출생아 수"
    trend = ask_conditions.apply_changes(before, {"indicator": "출생아 수", "type": "trend"})[0]
    assert trend["type"] == "trend"


def test_age_change_after_a_split_by_sex_keeps_both_sexes() -> None:
    """남녀로 나눈 답 뒤에 연령만 바꾸면 남녀 나눠 보기를 남긴다."""
    before = {
        "indicator": "총인구",
        "term": "총인구",
        "sex": "계",
        "split_sex": True,
        "regions": ["광주 서구"],
        "type": "value",
        "indicators": ["남녀", "총인구"],
        "measure_conditions": {
            "남녀": {"indicator": "남자인구수", "term": "남녀", "dynamic_spec": {"table": "T"}},
            "총인구": {"indicator": "총인구", "term": "총인구"},
        },
    }
    after, changed = ask_conditions.apply_changes(before, {"ages": [[65, None]]})
    assert after["split_sex"] is True and after["ages"] == [[65, None]] and changed == {"ages"}
    assert list(after["measure_conditions"]) == ["총인구"] and after["indicators"] == ["총인구"]
    assert s.measure_questions(after) == []
    kept = ask_conditions.apply_changes({**before, "split_sex": None}, {"ages": [[65, None]]})[0]
    assert list(kept["measure_conditions"]) == ["남녀", "총인구"]


def test_there_after_a_ranking_is_the_first_region() -> None:
    """순위 뒤의 '거기'는 앞 답의 1위 지역 한 곳으로 읽는다."""
    ranked = {"ranking": [{"region": "세종특별자치시", "rank": 1}, {"region": "서울", "rank": 2}]}
    assert s.ranked_regions(ranked) == ["세종특별자치시"]
    state = {
        "conditions": {"indicator": "합계출산율", "type": "rank", "level": "시도", "top": 1},
        "last": {"ranked": ["세종특별자치시"]},
    }
    one = {"regions": {"op": "set", "value": ["세종특별자치시"]}, "type": "value"}
    for said in ("거기 혼인 건수는?", "그 지역은 사망자가 몇 명이야?", "1위 지역 출생아 수는?"):
        changes = {"indicator": "출생아 수", "type": "rank", "top": 1}
        assert s.pointed_region_changes(said, state, changes) == {"indicator": "출생아 수", **one}
    assert s.pointed_region_changes("부산 출생아 수는?", state, {}) is None
    assert s.pointed_region_changes("출생아 수는?", state, {}) is None
    assert s.pointed_region_changes("거기는?", {**state, "last": {}}, {}) is None
    value = {**state, "conditions": {**state["conditions"], "type": "value"}}
    assert s.pointed_region_changes("거기는?", value, {}) is None


def test_there_after_a_ranking_keeps_rank_numbers_ties_and_trend() -> None:
    """순위 뒤의 '거기'가 말한 순위, 공동 순위, 추이를 지킨다.

    '12위 지역'의 끝자리를 1위로 읽지 않고, 공동 1위를 모두 남기고, 추이를 물으면 추이로 답한다.
    """
    state = {
        "conditions": {"indicator": "조혼인율", "type": "rank", "level": "시도"},
        "last": {"ranked": ["대전", "울산"]},
    }
    for said in ("12위 지역 이혼 건수는?", "21위 시도 혼인 건수는?"):
        assert s.pointed_region_changes(said, state, {"indicator": "이혼 건수"}) is None
    rows = [
        {"region": "대전", "rank": 1},
        {"region": "울산", "rank": 1},
        {"region": "광주", "rank": 3},
    ]
    assert s.ranked_regions({"ranking": rows}) == ["대전", "울산"]
    for changes in ({"indicator": "이혼 건수"}, {"indicator": "이혼 건수", "type": "value"}):
        both = s.pointed_region_changes("1위 지역들 이혼 건수는?", state, changes)
        assert both == {
            "indicator": "이혼 건수",
            "regions": {"op": "set", "value": ["대전", "울산"]},
            "type": "compare",
        }
    trend = {"indicator": "이혼 건수", "type": "trend", "start_year": 2014, "end_year": 2023}
    kept = s.pointed_region_changes("그 지역 이혼 건수 흐름은?", state, trend)
    assert kept == {**trend, "regions": {"op": "set", "value": ["대전", "울산"]}}


def test_age_change_is_applied_like_inheritance() -> None:
    before = {"indicator": "총인구", "term": "총인구", "type": "trend", "age_group": "고령"}
    after, changed = ask_conditions.apply_changes(before, {"ages": [[65, None]]})
    assert after["ages"] == [[65, None]] and "age_group" not in after
    assert after["term"] == "총인구" and after["type"] == "trend" and changed == {"ages"}


def test_age_only_follow_up_keeps_conditions_without_llm(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("65세 이상만 막대그래프로 보여줘")
    assert res["request_type"] == "change" and talk.extracted == []
    asked = talk.answered[-1]
    assert asked["ages"] == [[65, None]] and asked["regions"] == ["부산"]
    assert asked["type"] == "trend" and res["chart"]["view"] == "bar"


def test_whole_talk_summary_request() -> None:
    for said in (
        "지금까지 분석한 내용을 요약해줘",
        "앞에서 본 거 정리해줘",
        "대화 내용 요약해 줘",
        "전체 내용 요약해줘",
        "다 정리해줘",
        "처음부터 요약해줘",
        "전부 요약해 줘",
        "모두 정리해줘",
        "물어본 것들 정리해줘",
        "이제까지 나온 결과 요약",
    ):
        assert s.whole_talk_summary_request(said), said
    for said in (
        "요약해줘",
        "다시 요약해줘",
        "한 줄로 요약해줘",
        "전체적으로 요약해줘",
        "서울 전체 인구 요약 통계 알려줘",
        "지금까지 서울 인구 정리해줘",
    ):
        assert not s.whole_talk_summary_request(said), said


def test_whole_talk_summary_lists_every_answer(talk: Talk) -> None:
    """대화 전체를 요약해 달라고 하면 모든 답을 요약한다."""
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    second = talk.say("서울은?")
    talk.say("막대그래프로 보여줘")
    res = talk.say("지금까지 분석한 내용을 요약해줘")
    assert res["request_type"] == "summary" and talk.extracted == []
    lines = res["answer"].split("\n")
    assert lines[0] == "지금까지 본 내용 2가지입니다."
    assert lines[1:] == [f"- {first['summary']['headline']}", f"- {second['summary']['headline']}"]


@pytest.mark.parametrize(
    ("said", "kind", "expected"),
    [
        ("최근 5년간 추이를 보여줘", "value", True),
        ("그럼 지난 10년 변화는?", "trend", True),
        ("최근 3년은 어때?", "compare", True),
        ("최근 5년간 추이를 보여줘", "rank", False),
        ("최근 5년 서울은?", "value", False),
    ],
)
def test_recent_trend_reply(said: str, kind: str, expected: bool) -> None:
    assert s.recent_trend_reply(said, {"type": kind}) is expected


def test_recent_trend_follow_up_does_not_depend_on_llm(talk: Talk) -> None:
    """'최근 5년간 추이를 보여줘'의 답은 LLM 분류에 달라지지 않는다."""
    talk.parsed = {**BASE, "type": "value", "year": 2024, "start_year": None, "end_year": None}
    talk.say("2024년 부산 출생아 수")
    talk.fail_when = lambda p: bool((p.get("asked") or {}).get("recent"))
    res = talk.say("최근 5년간 추이를 보여줘")
    assert res["request_type"] == "change" and talk.extracted == []
    asked = talk.answered[-1]
    assert asked["asked"]["recent"] == 5 and asked["type"] == "trend"
    assert asked["regions"] == ["부산"]


def test_chart_with_a_sex_change_recomputes_and_keeps_the_shape(talk: Talk) -> None:
    """'남자만 막대그래프로'는 성별을 다시 계산하고 말한 모양으로 그린다."""
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("남자만 막대그래프로 보여줘", request_type="change", changes={"sex": "남"})
    assert talk.extracted == ["남자만 보여줘"]
    assert res["request_type"] == "change" and talk.answered[-1]["sex"] == "남"
    assert res["chart"]["view"] == "bar"
    res = talk.say("여자만 바 차트로", request_type="change", changes={"sex": "여"}, chart="bar")
    assert talk.answered[-1]["sex"] == "여" and res["chart"]["view"] == "bar"


def test_new_question_with_a_chart_shape_keeps_the_shape(talk: Talk) -> None:
    """차트 모양과 함께 새 질문을 하면 말한 모양으로 그린다."""
    first = talk.say("부산 출생아 최근 5년 막대그래프로 보여 줘")
    assert first["request_type"] == "new" and first["chart"]["view"] == "bar"

    talk.parsed = {**BASE, "regions": ["대구"]}
    res = talk.say("대구 출생아 수 최근 5년 막대그래프로", request_type="new")
    assert res["result"]["region"] == "대구"
    assert res["request_type"] == "new" and res["chart"]["view"] == "bar"

    talk.parsed = dict(BASE)
    plain = talk.say("부산 출생아 최근 5년 보여 줘", request_type="new")
    assert plain["result"]["region"] == "부산"
    assert plain["chart"].get("view") is None


@pytest.mark.parametrize(
    ("said", "condition"),
    [
        ("남자만 막대그래프로 보여줘", "남자만 보여줘"),
        ("10개만 막대로 보여줘", "10개만 보여줘"),
        ("여자만 표로 바꿔줘", "여자만 바꿔줘"),
        ("부산도 같이 꺾은선으로", "부산도 같이"),
        ("2023년만 그래프 형태로 보여줘", "2023년만 보여줘"),
        ("여성 인구 표 말고 그래프로", "여성 인구"),
    ],
)
def test_condition_part_drops_only_the_chart_words(said: str, condition: str) -> None:
    assert chart_views.condition_part(said) == condition


def test_parse_delta_moves_a_chart_shape_out_of_the_changes() -> None:
    """변경 조건에 든 그림 모양을 차트 칸으로 옮긴다.

    맞지 않는 type이 남으면 보는 방식을 다시 맞추는 단계를 건너뛴다.
    """
    raw = '{"request_type": "change", "changes": {"sex": "여", "type": "table"}}'
    assert s.parse_delta(raw) == {
        "request_type": "change",
        "changes": {"sex": "여"},
        "chart": "table",
        "unclear": None,
    }
    only_shape = s.parse_delta('{"request_type": "change", "changes": {"chart": "bar"}}')
    assert only_shape["request_type"] == "chart" and only_shape["chart"] == "bar"
    kept = s.parse_delta('{"request_type": "change", "changes": {"type": "trend"}}')
    assert kept["changes"] == {"type": "trend"} and kept["chart"] is None


def test_parse_delta_drops_a_type_that_is_not_a_word() -> None:
    """HCX가 type에 글자 대신 객체를 넣으면 버린다."""
    raw = (
        '{"request_type": "change", "changes": {"type": {"from": "trend", "to": "rank"}, "top": 3}}'
    )
    assert s.parse_delta(raw) == {
        "request_type": "change",
        "changes": {"top": 3},
        "chart": None,
        "unclear": None,
    }
    listed = s.parse_delta('{"request_type": "change", "changes": {"type": ["rank"]}}')
    assert listed["request_type"] == "new" and listed["changes"] == {}


def test_chart_without_a_shape_uses_the_last_chart(talk: Talk) -> None:
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("그래프로 보여줘")
    assert res["request_type"] == "chart" and res["chart"]["view"] == "line"
    assert res["chart"]["rows"] == first["chart"]["rows"] and talk.extracted == []
    res = talk.say("그림 좀 바꿔봐", request_type="chart", chart=None)
    assert talk.extracted == ["그림 좀 바꿔봐"]
    assert res["request_type"] == "chart" and res["chart"]["rows"] == first["chart"]["rows"]
    assert res["answer"] == "꺾은선 그래프로 보여 드립니다."


def test_new_question_inherits_and_tells(talk: Talk) -> None:
    talk.say("부산 출생아 2020~2024년 보여 줘")
    talk.parsed = {
        **BASE,
        "indicator": "사망자 수",
        "regions": [],
        "start_year": 2021,
        "end_year": 2025,
    }
    res = talk.say("사망자 수 추이는?", request_type="new")
    assert res["request_type"] == "new" and res["parsed"]["regions"] == ["부산"]
    assert (res["parsed"]["start_year"], res["parsed"]["end_year"]) == (2020, 2024)
    assert res["notice"] == "앞 질문의 조건을 이어받았습니다: 지역 부산, 기간 2020~2024년"
    assert {a["name"]: a["source"] for a in res["applied"]}["지역"] == "inherited"


def test_inherited_period_is_dropped_when_it_has_no_data(talk: Talk) -> None:
    talk.say("부산 출생아 2020~2024년 보여 줘")
    talk.parsed = {
        **BASE,
        "indicator": "사망자 수",
        "regions": [],
        "start_year": 2021,
        "end_year": 2025,
    }
    talk.fail_when = lambda parsed: parsed.get("start_year") == 2020
    res = talk.say("사망자 수 추이는?", request_type="new")
    assert res["status"] == "ok" and res["parsed"]["start_year"] == 2021
    assert res["parsed"]["regions"] == ["부산"]
    assert "기본 기간으로 답했습니다" in res["notice"] and "지역 부산" in res["notice"]


def test_year_reply_is_merged_into_asked_question(talk: Talk) -> None:
    first = talk.say("과거와 최근 인구수 비교해줘")
    assert first["status"] == "missing_year"
    res = talk.say("2000년")
    assert res["request_type"] == "reply" and res["question"] == "2000년과 최근 인구수 비교해줘"
    assert res["status"] == "ok" and talk.extracted == []
    talk.say("과거와 최근 인구수 비교해줘")
    res = talk.say("2024년 서울 고령인구 비율 알려줘", request_type="new")
    assert res["request_type"] == "new" and res["question"] == "2024년 서울 고령인구 비율 알려줘"


def test_region_reply_replaces_only_the_asked_region(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "compare", "regions": ["서울", "광주"]}
    first = talk.say("2024년 서울 광주 출생아 수 비교")
    assert first["status"] == "ambiguous_region"
    res = talk.say("광주광역시요")
    assert res["request_type"] == "reply" and res["parsed"]["regions"] == ["서울", "광주광역시"]
    assert talk.extracted == [] and len(talk.asked) == 1


def test_unclear_keeps_conditions(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("그거 말고", request_type="change", unclear="무엇을 바꿀지 알 수 없습니다.")
    assert res["status"] == "unclear" and "무엇을 바꿀지" in res["answer"]
    res = talk.say("2022년만", request_type="change", changes={"year": 2022})
    assert res["parsed"]["regions"] == ["부산"] and res["parsed"]["year"] == 2022


def test_expired_session_starts_over_and_tells(talk: Talk) -> None:
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    talk.at += s.SESSION_FOR + timedelta(minutes=1)
    res = talk.say("2022년만", request_type="change", changes={"year": 2022})
    assert res["request_type"] == "new" and "초기화됐습니다" in res["notice"]
    assert talk.extracted == []
    assert res["session_id"] != first["session_id"]


@pytest.mark.parametrize("other", [8, None])
@pytest.mark.parametrize("deleted", [False, True])
def test_expired_or_deleted_session_does_not_mix_accounts(talk: Talk, other, deleted):
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    original = talk.store[first["session_id"]]
    if deleted:
        talk.store.pop(first["session_id"])
    else:
        talk.at += s.SESSION_FOR + timedelta(seconds=1)
    talk.user_id = other
    res = talk.say("새 질문")
    assert res["session_id"] != first["session_id"]
    assert talk.store[res["session_id"]][0]["user_id"] == other
    if not deleted:
        assert talk.store[first["session_id"]] == original


@pytest.mark.parametrize("other", [7, 8, None])
def test_session_without_owner_metadata_starts_a_new_conversation(talk: Talk, other):
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    sid = first["session_id"]
    old_state, at = talk.store[sid]
    old_state.pop("user_id")
    talk.user_id = other
    res = talk.say("요약해줘")
    assert res["session_id"] != sid and res["summary"] is None
    assert res["answer"] != first["answer"]
    assert talk.store[sid] == (old_state, at) and "user_id" not in old_state
    assert talk.store[res["session_id"]][0]["user_id"] == other
    assert "새 대화로 시작했습니다" in res["notice"]


@pytest.mark.parametrize("other", [8, None])
def test_someone_else_cannot_continue_a_users_session(talk: Talk, other: int | None) -> None:
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    talk.user_id = other
    res = talk.say("2022년만", request_type="change", changes={"year": 2022})
    assert res["session_id"] != first["session_id"]
    assert res["request_type"] == "new" and talk.extracted == []
    assert "새 대화로 시작했습니다" in res["notice"]
    assert talk.store[first["session_id"]][0]["user_id"] == 7
    talk.user_id, talk.sid = 7, first["session_id"]
    again = talk.say("2022년만", request_type="change", changes={"year": 2022})
    assert again["session_id"] == first["session_id"] and again["request_type"] == "change"


def test_guest_session_continues_after_login(talk: Talk) -> None:
    talk.user_id = None
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    assert talk.store[first["session_id"]][0]["user_id"] is None
    talk.user_id = 7
    res = talk.say("2022년만", request_type="change", changes={"year": 2022})
    assert res["session_id"] == first["session_id"] and res["request_type"] == "change"
    assert res["notice"] is None or "새 대화" not in res["notice"]
    assert talk.store[first["session_id"]][0]["user_id"] == 7
    talk.user_id = None
    assert (
        talk.say("남자만", request_type="change", changes={"sex": "남"})["session_id"]
        != first["session_id"]
    )


def test_non_statistics_answer_is_not_continued(talk: Talk) -> None:
    talk.parsed = {"type": "other"}
    res = talk.say("안녕")
    assert res["applied"] == []
    talk.parsed = dict(BASE)
    assert talk.say("부산 출생아 최근 5년")["request_type"] == "new" and talk.extracted == []


def test_storage_failure_still_answers(talk: Talk, monkeypatch: pytest.MonkeyPatch) -> None:
    from sqlalchemy.exc import OperationalError

    async def broken(*args, **kwargs):
        raise OperationalError("select", {}, Exception("DB 없음"))

    monkeypatch.setattr(s, "load", broken)
    monkeypatch.setattr(s, "save", broken)
    res = talk.say("부산 출생아 최근 5년 보여 줘")
    assert res["status"] == "ok" and res["session_id"]


def test_api_returns_session_fields(talk: Talk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(qa.request_log, "log_request", lambda *a, **k: None)
    monkeypatch.setattr(qa.request_log, "log_missing", lambda *a, **k: None)
    client = TestClient(main.app)
    first = client.post("/ask", json={"question": "부산 출생아 최근 5년 보여 줘"}).json()
    assert first["request_type"] == "new" and first["applied"][1]["value"] == "부산"
    body = {"question": "표로 보여줘", "session_id": first["session_id"]}
    second = client.post("/ask", json=body).json()
    assert second["request_type"] == "chart" and second["chart"]["view"] == "table"
    assert second["session_id"] == first["session_id"]


def test_numeric_answer_carries_its_table_card(talk: Talk) -> None:
    res = talk.say("부산 출생아 최근 5년 보여 줘")
    assert res["status"] == "ok" and res["chart"]["type"] == "line"
    assert res["tables"] == {"status": "ok", "recommendations": [{"tbl_id": "T", "basis": "기준"}]}
    assert talk.searched == []


def test_unsupported_indicator_falls_back_to_table_search(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    res = talk.say("반려동물 키우는 집 몇 곳이야?")
    assert res["status"] == "tables" and res["chart"] is None and res["applied"] == []
    assert res["tables"]["recommendations"] == [{"tbl_id": "DT_X"}]
    assert "수치를 바로 계산하지 못해" in res["answer"]
    question, search_session, _ = talk.searched[0]
    assert question == "반려동물 키우는 집 몇 곳이야?" and search_session.startswith("S_")
    talk.parsed = dict(BASE)
    assert talk.say("부산 출생아 최근 5년")["request_type"] == "new" and talk.extracted == []


def test_unsupported_indicator_computed_from_found_table(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    spec = {"name": "1인 가구 수", "dynamic": True}
    talk.dynamic = {
        "status": "ok",
        "answer": "2020년 서울특별시의 1인 가구 수는 1,390,701가구입니다.",
        "parsed": {**BASE, "type": "value", "indicator": "1인 가구 수", "dynamic_spec": spec},
        "result": {"status": "ok", "value": 1390701, "method": "dynamic"},
        "sources": [{"name": "1인가구", "basis": "기준", "tbl_id": "DT_1PL1502", "url": None}],
        "trace": {},
    }
    res = talk.say("2020년 서울 1인 가구 수")
    assert res["status"] == "ok" and res["result"]["method"] == "dynamic"
    assert res["request_type"] == "new" and res["search_session"].startswith("S_")
    assert res["tables"] == {
        "status": "ok",
        "recommendations": [{"tbl_id": "DT_1PL1502", "basis": "기준"}],
    }
    saved = talk.store[res["session_id"]][0]["conditions"]
    assert saved["indicator"] == "1인 가구 수" and saved["dynamic_spec"] == spec


@pytest.mark.parametrize(("said", "view"), [("표로 줘", "table"), ("차트로 내놔", "chart")])
def test_chart_request_after_a_table_path_answer(talk: Talk, said: str, view: str) -> None:
    """표 검색 경로 답(질문 이해 유형 other) 뒤의 그림만 바꾸는 말은 직전 답으로 처리한다."""
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    talk.dynamic = {
        "status": "ok",
        "answer": "2020년 전국의 개 키우는 가구는 2,423,417가구입니다.",
        "parsed": {"type": "other", "indicator": ""},
        "result": {"status": "ok", "value": 2423417, "method": "dynamic"},
        "sources": [{"name": "반려동물", "basis": "기준", "tbl_id": "DT_1PH2011", "url": None}],
        "trace": {},
    }
    first = talk.say("강아지나 고양이 키우는 집이 얼마나 돼?")
    assert talk.store[first["session_id"]][0]["conditions"]["type"] == "other"
    asked = len(talk.asked)
    res = talk.say(said)
    assert res["request_type"] == s.CHART and len(talk.asked) == asked and talk.extracted == []
    expected_chart, expected_text = chart_views.redraw(first.get("chart"), view, "ok")
    assert res["status"] == "ok" and res["answer"] == expected_text
    assert res["chart"] == expected_chart


def _two_measures(talk: Talk, units: tuple[str, str]) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    parts = [
        {"status": "ok", "indicator": "개 보유 가구", "value": 2423417, "unit": units[0]},
        {"status": "ok", "indicator": "고양이 보유 가구", "value": 717221, "unit": units[1]},
    ]
    talk.dynamic = {
        "status": "ok",
        "answer": "개 보유 가구는 2,423,417가구, 고양이 보유 가구는 717,221가구입니다.",
        "parsed": {"type": "other", "indicator": ""},
        "result": {"status": "ok", "split": parts, "split_by": "indicator"},
        "sources": [{"name": "반려동물", "basis": "기준", "tbl_id": "DT_1PH2011", "url": None}],
        "trace": {},
    }
    talk.say("강아지나 고양이 키우는 집이 얼마나 돼?")


def test_chart_or_table_after_an_indicator_split_shows_the_values(talk: Talk) -> None:
    """지표마다 나눈 답도 단위가 같으면 차트와 표로 바꿔 보여 준다."""
    _two_measures(talk, ("가구", "가구"))
    res = talk.say("차트로 내놔")
    assert res["request_type"] == s.CHART and res["chart"]["type"] == "bar"
    assert [r["label"] for r in res["chart"]["rows"]] == ["개 보유 가구", "고양이 보유 가구"]
    res = talk.say("표로 줘", request_type="chart", chart="table")
    assert res["chart"]["view"] == "table" and res["answer"] == "표로 바꿨습니다."


def test_chart_request_after_indicators_of_other_units_says_why(talk: Talk) -> None:
    """단위가 다른 지표는 한 그래프로 그리지 않고 그 이유를 말한다 ('값이 하나라'가 아니다)."""
    _two_measures(talk, ("가구", "%"))
    res = talk.say("차트로 내놔")
    assert res["request_type"] == s.CHART and res["chart"] is None
    assert "단위나 모양" in res["answer"] and "값이 하나라" not in res["answer"]


def test_cached_plan_answers_without_table_search(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    talk.cached = {
        "status": "ok",
        "answer": "답",
        "parsed": {**BASE, "type": "value", "indicator": "1인 가구 수"},
        "result": {"status": "ok", "value": 1, "method": "dynamic"},
        "sources": [{"name": "1인가구", "basis": "기준", "tbl_id": "DT_1PL1502", "url": None}],
        "trace": {},
    }
    res = talk.say("2020년 서울 1인 가구 수")
    assert res["status"] == "ok" and res["result"]["method"] == "dynamic"
    assert talk.searched == []
    assert res["tables"]["recommendations"] == [{"tbl_id": "DT_1PL1502", "basis": "기준"}]


def test_ungrounded_dictionary_answer_replaced_by_dynamic(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "출생아 수", "grounded": False}
    talk.dynamic = {
        "status": "ok",
        "answer": "1인 가구 중 여성 비율은 53.64%입니다.",
        "parsed": {**BASE, "type": "value", "indicator": "1인 가구 중 여성 비율"},
        "result": {"status": "ok", "value": 53.64, "method": "dynamic"},
        "sources": [{"name": "1인가구", "basis": "기준", "tbl_id": "DT_1PL1502", "url": None}],
        "trace": {},
    }
    res = talk.say("서울 1인 가구 중 여성 비율")
    assert res["result"]["method"] == "dynamic" and res["request_type"] == "new"
    assert len(talk.searched) == 1


def test_ungrounded_dictionary_out_of_range_not_returned(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "출생아 수", "grounded": False}
    talk.fail_when = lambda parsed: True
    res = talk.say("2020년 서울 1인 가구 수")
    assert res["status"] == "tables" and res["trace"]["replaced"]["by"] == "tables"


def _refused_by_dictionary(talk: Talk, status: str, year: int) -> None:
    talk.parsed = {**BASE, "type": "value", "year": year, "grounded": False}
    talk.found = {"status": "out_of_scope", "answer": "맞는 통계표를 찾지 못했습니다."}
    original = talk._result

    def refused(parsed, question=""):
        out = original(parsed, question)
        out["status"] = out["result"]["status"] = status
        return out

    talk._result = refused


@pytest.mark.parametrize(
    ("status", "year"),
    [
        ("region_not_in_year", 1980),
        ("out_of_range", s.date.today().year + 1),
    ],
)
def test_ungrounded_sure_refusal_kept_when_no_table_is_found(talk: Talk, status, year) -> None:
    """근거 없는 지표라도 지표와 상관없이 참인 사전 거절은 다른 표를 못 찾으면 그대로 둔다."""
    _refused_by_dictionary(talk, status, year)
    res = talk.say("그 해 거기 몇 명 살았어?")
    assert res["status"] == status and "replaced" not in res["trace"]
    assert res["trace"]["dynamic_kept"]["kept"] == status


def test_ungrounded_past_range_refusal_is_still_replaced(talk: Talk) -> None:
    """근거 없는 지표의 과거 범위 거절은 다른 표의 답으로 바꾼다.

    과거 자료 범위는 지표마다 다르다.
    """
    _refused_by_dictionary(talk, "out_of_range", 1975)
    res = talk.say("1975년 거기 몇 명 살았어?")
    assert res["status"] == "out_of_scope" and res["trace"]["replaced"]["by"] == "tables"


SEJONG_2012 = {"name": "연도", "from": "1980년", "to": "2012년", "because": "region_not_in_year"}
SEOUL_2030 = {"status": "ok", "region": "서울특별시", "year": 2030, "value": 9096161}


def _alternative_by_dictionary(talk: Talk, status: str, extra: dict) -> None:
    talk.parsed = {**BASE, "type": "value", "year": 2030, "grounded": False}
    original = talk._result

    def alternative(parsed, question=""):
        out = original(parsed, question)
        out["status"] = out["result"]["status"] = status
        out["result"].update(extra)
        return out

    talk._result = alternative


@pytest.mark.parametrize(
    ("status", "extra", "kept"),
    [
        ("ok", {"changed_condition": SEJONG_2012}, "changed_condition"),
        ("out_of_range", {"suggestion": SEOUL_2030}, "suggestion"),
    ],
)
@pytest.mark.parametrize("found", ["ok", "out_of_scope"])
def test_ungrounded_alternative_kept_when_no_table_computes(
    talk: Talk, status, extra, kept, found
) -> None:
    """근거 없는 질문이라도 다른 표가 값을 못 내면 사전의 대안 답변 · 장래추계 대체를 둔다."""
    _alternative_by_dictionary(talk, status, extra)
    talk.found = {"status": found, "answer": "표 안내"}
    res = talk.say("그 해 거기 사람 몇 명이야?")
    assert res["status"] == status and "replaced" not in res["trace"]
    assert res["trace"]["dynamic_kept"]["kept"] == kept


@pytest.mark.parametrize(
    "because",
    [
        "out_of_range",
        "band_mismatch",
        "unknown_region",
    ],
)
def test_ungrounded_indicator_specific_alternative_still_replaced(talk: Talk, because) -> None:
    """지표마다 다른 까닭으로 바꾼 대안 답변은 지표가 틀렸을 수 있어 다른 표가 못 내도 바꾼다."""
    changed = {"name": "연도", "from": "1970년", "to": "2008년", "because": because}
    _alternative_by_dictionary(talk, "ok", {"changed_condition": changed})
    res = talk.say("그 해 거기 사람 몇 명이었어?")
    assert res["status"] == "tables" and res["trace"]["replaced"]["by"] == "tables"


@pytest.mark.parametrize(
    ("status", "extra"),
    [("ok", {"changed_condition": SEJONG_2012}), ("out_of_range", {"suggestion": SEOUL_2030})],
)
def test_ungrounded_alternative_replaced_when_table_computes(talk: Talk, status, extra) -> None:
    """다른 표가 값을 내면 사전의 대안 답변을 그 값으로 바꾼다."""
    _alternative_by_dictionary(talk, status, extra)
    talk.dynamic = {
        "status": "ok",
        "answer": "대구광역시 값으로 답합니다.",
        "parsed": {**BASE, "type": "value"},
        "result": {"status": "ok", "value": 2296541, "method": "dynamic"},
        "sources": [{"name": "인구지표", "basis": "기준", "tbl_id": "DT_1BPB002", "url": None}],
        "trace": {},
    }
    res = talk.say("그 해 거기 사람 몇 명이야?")
    assert res["result"]["method"] == "dynamic" and res["result"]["value"] == 2296541


def test_ungrounded_dictionary_answer_not_returned_when_dynamic_fails(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "출생아 수", "grounded": False}
    res = talk.say("서울 1인 가구 중 여성 비율")
    assert res["status"] == "tables" and res["tables"]["recommendations"] == [{"tbl_id": "DT_X"}]
    assert res["trace"]["replaced"]["indicator"] == "출생아 수"
    talk.parsed = {**BASE, "type": "value", "indicator": "출생아 수", "grounded": True}
    searched = len(talk.searched)
    talk.say("부산 출생아 수")
    assert len(talk.searched) == searched


@pytest.mark.parametrize("status", ["out_of_scope", "partial_match"])
def test_also_asked_failure_keeps_dictionary_answer(talk: Talk, status: str) -> None:
    talk.parsed = {
        **BASE,
        "type": "value",
        "indicator": "출생아 수",
        "grounded": False,
        "also_asked": "1인 가구 수",
    }
    talk.found = {"status": status, "answer": "표 안내"}
    res = talk.say("2020년 서울 출생아 수랑 1인 가구 수 알려줘")
    assert res["status"] == "ok" and res["result"] == {"status": "ok", "value": 1}
    assert [q for q, *_ in talk.searched] == ["2020년 서울 1인 가구 수 알려줘"]
    if status == "out_of_scope":
        assert "'1인 가구 수'는 맞는 통계표를 찾지 못해" in res["answer"]
    else:
        assert "'DT_X' 표에서 확인할 수 있습니다" in res["answer"]


def test_table_cell_clarification_then_pick(talk: Talk, monkeypatch: pytest.MonkeyPatch) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    talk.dynamic = dynamic_indicator.ask_answer(
        "서울 1인 가구 수",
        dict(BASE),
        "DT_X",
        "1인가구",
        dynamic_indicator.Ask(3, "거주기간별", [("1", "1년 미만"), ("2", "1~5년")]),
    )
    first = talk.say("서울 1인 가구 수")
    assert first["status"] == "clarify_question"
    assert first["clarification"]["options"] == ["1년 미만", "1~5년"]
    picked = []

    async def fake_choice(question, context, code, trace):
        picked.append((question, context["tbl_id"], code))
        return {
            "status": "ok",
            "answer": "답",
            "parsed": {**BASE, "type": "value", "indicator": "1인 가구 수"},
            "result": {"status": "ok", "value": 1, "method": "dynamic"},
            "sources": [],
            "trace": {},
        }

    monkeypatch.setattr(dynamic_indicator, "answer_choice", fake_choice)
    asked = len(talk.asked)
    selections = {"clarification_kind": "table_cell", "clarification_value": "1~5년"}
    res = talk.say("1~5년", selections=selections)
    assert res["status"] == "ok" and res["request_type"] == "reply"
    assert picked == [("서울 1인 가구 수", "DT_X", "2")]
    assert len(talk.asked) == asked


@pytest.mark.parametrize("refused", ["out_of_scope", "not_statistics"])
def test_out_of_scope_is_refused_not_table_guide(talk: Talk, refused: str) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    talk.found = {"status": refused, "answer": "제공 범위에서 찾지 못했습니다."}
    res = talk.say("서울 반려동물 몇 마리야")
    assert res["status"] == refused and res["chart"] is None
    assert "수치를 바로 계산하지 못해" not in res["answer"]
    talk.parsed = dict(BASE)
    assert talk.say("부산 출생아 최근 5년")["request_type"] == "new" and talk.extracted == []


def test_table_choice_reply_goes_to_table_search(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    talk.found = {"status": "clarify", "answer": "대상을 골라 주세요."}
    talk.say("국적 취득한 외국인 통계")
    session = talk.searched[0][1]
    talk.found = {"status": "ok", "answer": "찾았습니다."}
    res = talk.say("혼인 귀화자, 여", selections={"target": "혼인 귀화자", "sex": "여"})
    assert res["status"] == "tables" and res["request_type"] == "reply"
    assert talk.searched[-1] == ("혼인 귀화자, 여", session, {"target": "혼인 귀화자", "sex": "여"})
    assert len(talk.asked) == 1


def test_chart_change_does_not_search_again(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("표로 보여줘")
    assert res["request_type"] == "chart" and "tables" not in res and talk.searched == []


def test_new_question_without_indicator_inherits_it() -> None:
    prev = {**BASE, "type": "compare", "indicator": "고령인구 비율", "regions": ["서울", "부산"]}
    prev_sources = {**USER}
    parsed = {
        "type": "trend",
        "indicator": None,
        "term": "추이",
        "regions": [],
        "start_year": 2015,
        "end_year": 2024,
        "year": 2024,
    }
    question = "2015년부터 추이로 보여줘"
    p, src = s.inherit(
        parsed, ask_conditions.sources_of(question, parsed), prev, prev_sources, question
    )
    assert p["indicator"] == "고령인구 비율" and src["indicator"] == "inherited"
    assert p["regions"] == ["서울", "부산"] and p["start_year"] == 2015
    pets = {**parsed, "term": "반려동물", "indicator": "반려동물 가구"}
    q2 = "반려동물 키우는 집 추이"
    p2, src2 = s.inherit(pets, ask_conditions.sources_of(q2, pets), prev, prev_sources, q2)
    assert p2["indicator"] == "반려동물 가구" and src2["indicator"] == "user"
    guessed = {**parsed, "indicator": "총인구", "term": None}
    p3, _ = s.inherit(
        guessed, ask_conditions.sources_of(question, guessed), prev, prev_sources, question
    )
    assert p3["indicator"] == "고령인구 비율"


@pytest.mark.parametrize(
    ("question", "year"),
    [
        ("그 전년도는?", 2019),
        ("전년도는?", 2019),
        ("그 다음 해는?", 2021),
        ("이듬해는?", 2021),
        ("작년은?", 2025),
        ("올해는?", 2026),
        ("재작년은?", 2024),
        ("3년 전은?", 2023),
        ("전년 대비 얼마나 늘었어?", None),
        ("2018년은?", None),
        ("작년부터 보여줘", None),
        ("부산은?", None),
        ("작년 인구가 2000명 이하인 곳은?", 2025),
        ("작년 인구가 2000 명 이하인 곳은?", 2025),
    ],
)
def test_follow_year(question, year) -> None:
    from datetime import date

    value = {**BASE, "type": "value", "year": 2020, "start_year": None, "end_year": None}
    assert periods.follow_year(question, value, today=date(2026, 11, 12)) == year


def test_relative_year_overrides_hcx(talk: Talk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        periods, "follow_year", lambda q, c, today=None: 2025 if "작년" in q else None
    )
    talk.say("2020년 부산 출생아 수")
    res = talk.say("작년은?", request_type="change", changes={"year": 2021})
    assert res["parsed"]["year"] == 2025 and res["request_type"] == "change"


def test_relative_year_keeps_hcx_new_question(talk: Talk, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        periods, "follow_year", lambda q, c, today=None: 2025 if "작년" in q else None
    )
    talk.say("2020년 부산 출생아 수")
    res = talk.say("작년 대구에서 새로 생긴 아기네 집 몇 곳이야?", request_type="new")
    assert res["request_type"] == "new"


def test_followup_uses_one_structured_read_and_keeps_previous_year(talk: Talk, monkeypatch) -> None:
    talk.parsed = {**BASE, "type": "value", "year": 2020, "start_year": None, "end_year": None}
    talk.say("2020년 부산 출생아 수")

    async def no_rewrite(*args, **kwargs):
        pytest.fail("이어 묻기를 문장으로 다시 썼습니다")

    monkeypatch.setattr(s.rephrase, "read", no_rewrite)
    monkeypatch.setattr(s.rephrase, "plain", lambda question: False)
    monkeypatch.setattr(s.rephrase, "only_conditions", lambda question: False)
    question = "그 해 여자 쪽 숫자도 궁금해"
    res = talk.say(question, request_type="change", changes={"sex": "여", "year": 2025})
    assert talk.extracted == [question]
    assert talk.asked == ["2020년 부산 출생아 수"]
    assert (res["parsed"]["year"], res["parsed"]["sex"]) == (2020, "여")
    assert res["request_type"] == s.CHANGE


def test_standalone_followup_goes_to_understanding_without_previous_conditions(talk: Talk) -> None:
    talk.say("2020년부터 2024년까지 부산 출생아 수")
    talk.parsed = {
        **BASE,
        "type": "value",
        "indicator": "사망자 수",
        "regions": ["전국"],
        "year": 2025,
    }
    question = "별개로 사망자 수가 궁금해"
    res = talk.say(question, request_type=s.STANDALONE)
    assert talk.extracted == [question]
    assert talk.asked[-1] == question
    assert (res["parsed"]["regions"], res["parsed"]["year"]) == (["전국"], 2025)
    assert res["request_type"] == s.NEW


def test_bare_ratio_uses_structured_change_instead_of_inventing_a_fraction(talk: Talk, monkeypatch):
    talk.parsed = {
        **BASE,
        "type": "value",
        "indicator": "총인구",
        "year": 2025,
        "ages": [[65, None]],
    }
    talk.say("2025년 부산 65세 이상 인구")
    assert "연령: 65세 이상" in s.state_text(talk.parsed, USER)
    question = "비율로 알려줘"
    monkeypatch.setattr(s.rephrase, "_leftover", lambda text: (["비율로", "알려줘"], False))
    result = talk.say(question, request_type="change", changes={"indicator": "고령인구 비율"})
    assert talk.extracted == [question]
    assert len(talk.asked) == 1
    assert result["parsed"]["indicator"] == "고령인구 비율"
    assert result["request_type"] == s.CHANGE


def test_inherited_region_falls_back_to_original_scope(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "regions": ["수성구"]}
    talk.say("2024년 수성구 출생아 수")
    talk.parsed = {**BASE, "type": "value", "regions": [], "year": 2050}
    talk.fail_when = lambda p: p.get("regions") == ["수성구"]
    res = talk.say("2050년 출생아 수")
    assert res["status"] == "ok" and res["parsed"]["regions"] == []
    assert "지역(수성구)" in res["notice"] and "전국" in res["notice"]
    assert len(talk.answered) == 1


def test_explicit_region_is_not_dropped(talk: Talk) -> None:
    talk.say("부산 출생아 2020~2024년")
    talk.parsed = {**BASE, "type": "value", "regions": ["수성구"], "year": 2050}
    talk.fail_when = lambda p: True
    res = talk.say("2050년 수성구 출생아 수")
    assert res["status"] == "out_of_range" and talk.answered == []


def test_table_pending_does_not_swallow_new_numeric_question(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    talk.found = {"status": "clarify", "answer": "대상을 골라 주세요."}
    talk.say("외국인 통계")
    talk.parsed = {**BASE, "type": "value", "indicator": "합계출산율", "regions": ["서울"]}
    res = talk.say("서울 합계출산율은?")
    assert res["status"] == "ok" and res["request_type"] == "new"
    assert len(talk.searched) == 1


def test_choice_reply_requires_actual_option() -> None:
    options = ["혼인 귀화자", "여"]
    assert s.is_choice_reply("혼인 귀화자요", options)
    assert s.is_choice_reply("혼인 귀화자, 여", options)
    assert not s.is_choice_reply("서울 합계출산율은?", options)
    assert not s.is_choice_reply("새 질문", options)


CLARIFY_OPTIONS = ["전체", "기타", "혼인 귀화자", "전체", "남", "여", "2015~2024", "2007~2015"]


@pytest.mark.parametrize(
    "reply",
    [
        "혼인 귀화자, 전체, 2015~2024년판",
        "2007~2015년판",
        "혼인 귀화자, 여, 2010년",
        "혼인 귀화자 여자로 해줘",
        "전체, 여자, 2016년부터 2020년까지",
        "혼인 귀화자, 최근 5년",
        "최근 3년",
        "아무거나",
        "상관없어요",
    ],
)
def test_choice_reply_reads_years_sex_words_and_anything(reply: str) -> None:
    assert s.is_choice_reply(reply, CLARIFY_OPTIONS)
    assert not s.is_choice_reply(reply, [])


@pytest.mark.parametrize(
    "question",
    ["2010년 서울 인구", "전체 인구 알려줘", "여자 혼인 건수", "혼인 귀화자가 뭐야?", "부산은?"],
)
def test_question_with_other_words_is_not_a_choice_reply(question: str) -> None:
    assert not s.is_choice_reply(question, CLARIFY_OPTIONS)


def test_choice_reply_reads_one_place_of_a_joined_option() -> None:
    options = ["서울·인천·경기", "강원"]
    assert s.is_choice_reply("서울·인천·경기", options)
    assert s.is_choice_reply("인천", options)


@pytest.mark.parametrize(
    ("chosen", "kind", "expected"),
    [
        ({"year": 2007, "year_end": 2015}, "value", ("trend", 2007, 2015, None)),
        ({"recent": 5}, "value", ("trend", None, None, 5)),
        ({"year": 2015, "year_end": None}, "value", ("value", None, None, None)),
        ({"year": 2007, "year_end": 2015}, "rank", ("rank", None, None, None)),
    ],
)
def test_period_chosen_in_the_card_is_the_period_of_the_answer(chosen, kind, expected) -> None:
    found = {"parsed": {"conditions": chosen}, "recommendations": [{"tbl_nm": "고른 표"}]}
    parsed = s._with_chosen_period({"type": kind, "indicator": "귀화자"}, found)
    recent = (parsed.get("asked") or {}).get("recent")
    assert (parsed["type"], parsed.get("start_year"), parsed.get("end_year"), recent) == expected


def test_conditions_chosen_in_the_card_are_not_shown_as_defaults() -> None:
    pending = {"original_question": "국적 취득한 외국인 통계", "parsed": {"type": "value"}}
    chosen = {"year": 2007, "year_end": 2015, "sex": "전체"}
    sources = s._chosen_sources(pending, {"parsed": {"conditions": chosen}})
    assert sources == {"indicator": "user", "regions": "default", "period": "user", "sex": "user"}
    anything = s._chosen_sources(pending, {"parsed": {"conditions": {"year": None, "sex": None}}})
    assert (anything["period"], anything["sex"]) == ("default", "default")


def test_second_table_clarification_keeps_the_original_question(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    waiting = {
        "status": "clarify",
        "answer": "대상을 골라 주세요.",
        "clarify": {"axes": [{"axis": "target", "options": ["전체", "혼인 귀화자"]}]},
    }

    async def find(question, session_id, selections, user_id):
        talk.searched.append((question, session_id, selections))
        return {**waiting, "recommendations": []}

    monkeypatch.setattr(table_guide, "find_tables", find)
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    talk.say("국적 취득한 외국인 통계")
    res = talk.say("아무거나")
    assert res["request_type"] == s.REPLY and res["question"] == "국적 취득한 외국인 통계"
    state = talk.store[talk.sid][0]
    assert state["pending"]["original_question"] == "국적 취득한 외국인 통계"
    assert state["pending"]["parsed"]["indicator"] == "반려동물 수"


def test_both_inherited_conditions_can_be_dropped_without_mutating_input() -> None:
    sources = {**USER, "period": "inherited", "regions": "inherited"}
    original = {**BASE, "regions": [], "start_year": 2021}
    tries = list(s.without_inherited(BASE, original, sources))
    assert [t[2] for t in tries] == [("period",), ("regions",), ("period", "regions")]
    assert tries[-1][0]["regions"] == [] and tries[-1][0]["start_year"] == 2021
    assert BASE["regions"] == ["부산"] and sources["regions"] == "inherited"


def test_table_pending_keeps_options_for_text_reply(talk: Talk, monkeypatch) -> None:
    async def find(question, session_id, selections, user_id):
        talk.searched.append((question, session_id, selections))
        return {
            "status": "clarify",
            "answer": "대상을 골라 주세요.",
            "clarify": {"axes": [{"options": ["혼인 귀화자", "여"]}]},
        }

    monkeypatch.setattr(table_guide, "find_tables", find)
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    talk.say("외국인 통계")
    assert talk.store[talk.sid][0]["pending"]["options"] == ["혼인 귀화자", "여"]
    res = talk.say("혼인 귀화자요")
    assert res["request_type"] == "reply" and len(talk.asked) == 1


def test_question_interpretation_records_usage(monkeypatch) -> None:
    from types import SimpleNamespace

    sent = {}

    async def chat(self, *args, **kwargs):
        sent.update(kwargs)
        return SimpleNamespace(content="{}", usage={"completionTokens": 123})

    monkeypatch.setattr(qa.HcxClient, "chat", chat)
    trace = {}
    assert asyncio.run(qa._chat("질문", "시스템", trace=trace)) == "{}"
    assert trace["understand_usage"] == {"completionTokens": 123}
    assert trace["understand_max_completion_tokens"] == qa.UNDERSTAND_MAX_TOKENS == 1024
    assert sent["maxCompletionTokens"] == 1024 and sent["thinking"] == {"effort": "none"}


@pytest.mark.parametrize("region", ["서울", "전국"])
def test_complete_question_skips_change_extraction(talk: Talk, region: str) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    question = f"2024년 {region} 합계출산율을 막대그래프로 보여줘"
    res = talk.say(question)
    assert res["request_type"] == "new"
    assert talk.asked[-1] == question
    assert talk.extracted == []


@pytest.mark.parametrize("question", ["서울시 구별 출생아 수", "경기도 시군별 출생아 수"])
def test_region_list_question_skips_change_extraction(talk: Talk, question: str) -> None:
    talk.say("전국 시군구별 출생아 수")
    res = talk.say(question)
    assert res["request_type"] == "new"
    assert talk.asked[-1] == question
    assert talk.extracted == []


@pytest.mark.parametrize("previous_type", ["value", "compare", "rank"])
@pytest.mark.parametrize(
    ("question", "year", "latest", "expected"),
    [
        ("서울 구별 출생아 수 보여줘", None, True, 2020),
        ("서울 구별 최신 출생아 수 보여줘", None, True, None),
        ("2024년 서울 구별 출생아 수 보여줘", 2024, False, 2024),
    ],
)
def test_region_list_keeps_previous_single_year_when_unspecified(
    talk: Talk,
    previous_type: str,
    question: str,
    year: int | None,
    latest: bool,
    expected: int | None,
) -> None:
    talk.parsed = {
        **BASE,
        "type": previous_type,
        "year": 2020,
        "start_year": None,
        "end_year": None,
    }
    talk.say("2020년 부산 출생아 수")
    talk.parsed = {
        **BASE,
        "type": "rank",
        "year": year,
        "start_year": None,
        "end_year": None,
        "regions": [],
        "level": "시군구",
        "sido": "서울",
        "asked": {"latest": latest},
    }
    res = talk.say(question)
    assert res["request_type"] == s.NEW and talk.extracted == []
    assert res["parsed"]["year"] == expected and res["parsed"]["sido"] == "서울"
    assert res["parsed"]["asked"]["latest"] is (expected is None)


@pytest.mark.parametrize(
    "question,expected",
    [
        ("서울시 구별 출생아 수", True),
        ("2024년 서울 25개 구 중 출생아 수 많은 곳", True),
        ("시도별로는?", False),
        ("서울 구별 출생아 수도 같이 보여줘", False),
        ("서울 합계출산율은?", False),
    ],
)
def test_region_list_question(question: str, expected: bool) -> None:
    assert s.region_list_question(question) is expected


@pytest.mark.parametrize(
    "question,expected",
    [
        ("경기도 시군별 출생아 수", False),
        ("전라남도 출생아 수", False),
        ("서울도 보여줘", True),
        ("경기도도 보여줘", True),
        ("부산 출생아 수도 같이", True),
    ],
)
def test_says_context_ignores_province_do(question: str, expected: bool) -> None:
    assert s.says_context(question) is expected


@pytest.mark.parametrize(
    "question",
    [
        "2024년 서울 합계출산율도 같이 보여줘",
        "2024년 서울 합계출산율 대신 사망자 수 보여줘",
        "서울 합계출산율은?",
        "2024년 합계출산율은?",
        "2024년 서울은?",
    ],
)
def test_context_dependent_question_still_extracts_changes(talk: Talk, question: str) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    talk.say(question)
    assert talk.extracted == [question]


def test_local_region_is_asked_before_ai_and_not_inherited(talk: Talk):
    talk.say("2024년 부산 출생아 수")
    calls = list(talk.asked)
    res = talk.say("2024년 우리 동네 출생아 수")
    assert res["status"] == "clarify_question"
    assert res["clarification"]["kind"] == "local_region"
    assert talk.asked == calls and talk.extracted == []
    talk.parsed = {**BASE, "regions": ["서울"]}
    res = talk.say("서울이요")
    assert res["request_type"] == "reply"
    assert talk.asked[-1] == "2024년 서울 출생아 수"
    assert "우리 동네" not in res["question"]
    assert talk.store[talk.sid][0]["pending"] is None


@pytest.mark.parametrize("reply,indicator", [("포함해줘", "이동자 수"), ("2번", "전출자 수")])
def test_movement_scope_answers_with_matching_indicator_not_net_migration(
    talk: Talk, reply, indicator
):
    talk.parsed = {**BASE, "indicator": "순이동", "regions": ["부산"]}
    res = talk.say("2024년 부산에서 이사한 건수는?")
    assert res["clarification"]["kind"] == "move_scope"
    assert talk.asked == talk.extracted == []
    res = talk.say(reply)
    assert res["status"] == "ok" and res["parsed"]["indicator"] == indicator
    assert talk.asked == ["2024년 부산에서 이사한 건수는?"] and talk.searched == []


def test_movement_falls_back_to_tables_when_not_computable(talk: Talk):
    talk.parsed = {**BASE, "regions": ["부산"]}
    talk.fail_when = lambda parsed: parsed.get("indicator") == "전출자 수"
    talk.say("2024년 부산에서 이사한 건수는?")
    res = talk.say("2번")
    assert res["status"] == "tables" and "나간 전출 이동자수" in talk.searched[-1][0]
    assert "통계표" in res["notice"]


def test_movement_scope_button_and_local_then_scope(talk: Talk):
    res = talk.say("2024년 우리 동네에서 이사한 건수")
    assert res["clarification"]["kind"] == "local_region"
    res = talk.say("부산")
    assert res["clarification"]["kind"] == "move_scope"
    res = talk.say(
        "선택",
        selections={
            "clarification_kind": "move_scope",
            "clarification_value": "지역 안에서의 이사도 포함",
        },
    )
    assert res["status"] == "ok" and res["parsed"]["indicator"] == "이동자 수"
    assert talk.asked[-1] == "2024년 부산에서 이사한 건수"


def test_uncertain_clarification_reply_keeps_question_but_new_question_cancels(talk: Talk):
    talk.say("우리 동네 출생아 수")
    assert talk.say("모르겠어")["status"] == "clarify_question"
    assert talk.asked == []
    talk.parsed = {**BASE, "regions": ["서울"]}
    res = talk.say("2024년 서울 합계출산율 알려줘")
    assert res["status"] == "ok" and talk.asked == ["2024년 서울 합계출산율 알려줘"]
    assert talk.store[talk.sid][0]["pending"] is None


def test_clarification_is_asked_at_most_twice_then_defaults(talk: Talk):
    talk.say("부산에서 이사한 건수")
    assert talk.say("응")["status"] == "clarify_question"
    res = talk.say("모르겠어")
    assert res["status"] == "ok" and res["parsed"]["indicator"] == "전출자 수"
    assert "알아듣지 못해" in res["notice"]
    assert talk.store[talk.sid][0]["pending"] is None
    talk.say("우리 동네 출생아 수")
    assert talk.say("모르겠어")["status"] == "clarify_question"
    res = talk.say("글쎄")
    assert res["status"] == "unknown_region" and "다시 질문" in res["answer"]
    assert talk.asked == ["부산에서 이사한 건수"] and talk.store[talk.sid][0]["pending"] is None


def test_stated_scope_answers_without_asking_not_net_migration(talk: Talk):
    talk.parsed = {**BASE, "indicator": "순이동", "regions": ["수원"]}
    res = talk.say("수원에서 이사 나간 사람 몇 명이야?")
    assert res["status"] == "ok" and res["parsed"]["indicator"] == "전출자 수"
    res = talk.say("전국에서 이사한 사람 수")
    assert res["status"] == "ok" and res["parsed"]["indicator"] == "이동자 수"
    assert talk.searched == []


def test_region_reply_without_suffix_and_ambiguous_name(talk: Talk):
    talk.say("2024년 우리 동네 출생아 수")
    talk.parsed = {**BASE, "regions": ["경기도 수원시"]}
    res = talk.say("수원")
    assert res["request_type"] == "reply" and talk.asked[-1] == "2024년 경기도 수원시 출생아 수"
    talk.say("2024년 우리 동네 출생아 수")
    res = talk.say("고성")
    assert res["status"] == "clarify_question"
    assert {"강원특별자치도 고성군", "경상남도 고성군"} <= set(res["clarification"]["options"])


def test_local_region_reply_with_comma_and_sigungu_first(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """'영도구, 부산이요'를 지역 답으로 읽는다."""
    monkeypatch.setattr(
        indicators, "find_regions", lambda t: [r for r in ("영도구", "부산") if r in t]
    )
    monkeypatch.setattr(
        indicators,
        "resolve_region",
        lambda name, year=None, sigungu=False: (
            {"status": "ok", "display": "부산광역시 영도구"}
            if name == "부산 영도구"
            else {"status": "unknown_region", "region": name}
        ),
    )
    assert talk.say("요새 우리 동네 사람 줄어드는 중이야?")["status"] == "clarify_question"
    talk.parsed = {**BASE, "regions": ["부산 영도구"]}
    res = talk.say("영도구, 부산이요")
    assert res["request_type"] == "reply" and res["status"] == "ok"
    assert talk.asked[-1] == "요새 부산 영도구 사람 줄어드는 중이야?"


def test_follow_up_unit_word_with_one_province_is_a_ranking_inside_it() -> None:
    """'서울 구별로'는 그 시도 안의 시군구 순위로 읽는다.

    변경 추출이 단위를 '구'로 적고 지역을 시도 한 곳으로 바꿔도 그 시도의 값 하나로 답하지 않는다.
    """
    rank = {**BASE, "type": "rank", "regions": [], "level": "시군구"}
    rank.update(start_year=None, end_year=None)
    seoul = {"regions": {"op": "set", "value": ["서울"]}, "level": "구"}
    got = s.unit_scope_changes(seoul, rank)
    assert got == {"level": "시군구", "type": "rank", "sido": "서울", "within": None}
    c, changed = ask_conditions.apply_changes(rank, got)
    assert (c["type"], c["level"], c["sido"], c["regions"]) == ("rank", "시군구", "서울", [])
    value = {**BASE, "type": "value"}
    got = s.unit_scope_changes({**seoul, "level": "구별"}, value)
    assert got["regions"] == {"op": "remove", "value": ["부산"]}
    c, _ = ask_conditions.apply_changes(value, got)
    assert (c["type"], c["level"], c["sido"], c["regions"]) == ("rank", "시군구", "서울", [])
    assert s.unit_scope_changes({"level": "구"}, rank) == {"level": "시군구"}
    added = {"regions": {"op": "add", "value": ["서울"]}, "level": "군"}
    assert s.unit_scope_changes(added, rank) == {**added, "level": "시군구"}
    got = s.unit_scope_changes({"level": "구"}, rank, "서울 구별로 보여줘")
    assert (got["level"], got["sido"], got["type"]) == ("시군구", "서울", "rank")
    for kind in ("trend", "value", "compare"):
        got = s.unit_scope_changes({**seoul, "type": kind}, value)
        assert got == {**seoul, "level": "시군구", "type": kind}
        c, _ = ask_conditions.apply_changes(value, got)
        assert (c["type"], c["regions"], c.get("sido")) == (kind, ["서울"], None)
    assert s.unit_scope_changes({"level": "구", "type": "trend"}, rank, "서울 구별 추이") == {
        "level": "시군구",
        "type": "trend",
    }
    got = s.unit_scope_changes({**seoul, "type": "rank"}, value)
    assert (got["sido"], got["type"]) == ("서울", "rank")
    unknown = {"level": "읍면동"}
    assert s.unit_scope_changes(unknown, rank) is unknown
    assert s.unit_scope_changes({"level": "시도"}, rank) == {"level": "시도"}


def test_follow_up_rules_for_region_order_scope_and_period() -> None:
    """지역, 순서, 범위, 기간을 바꾼 후속 질문이 앞 조건을 이어받는다."""
    value = {**BASE, "type": "value", "start_year": None, "end_year": None}
    rank = {**BASE, "type": "rank", "regions": [], "start_year": None, "end_year": None}
    assert s.region_only_changes("그럼 부산은 어때?", value) == {
        "regions": {"op": "set", "value": ["부산"]}
    }
    assert s.region_only_changes("그러면 서울도?", value)["regions"]["op"] == "add"
    assert s.rank_scope_changes("서울 안에서는?", rank) == {"sido": "서울", "level": "시군구"}
    assert s.rank_scope_changes("그럼 부산 내에서 순위는?", rank)["sido"] == "부산"
    assert s.rank_scope_changes("서울 안에서는?", value) is None
    assert s.rank_scope_changes("그 안에서는?", rank) is None
    assert s.order_changes("낮은 순으로", rank) == {"ascending": True}
    assert s.order_changes("그럼 많은 순서로 보여줘", rank) == {"ascending": False}
    assert s.order_changes("낮은 순으로", value) is None
    for said, n in (
        ("10년으로 늘려줘", 10),
        ("기간을 3년으로", 3),
        ("그럼 5년으로 줄여줘", 5),
        ("7년치로", 7),
    ):
        assert s.period_length_reply(said) and periods.recent_years(said) == n, said
    for said in (
        "2015년으로",
        "10년 전은?",
        "3년으로 나눠서 보여줘",
        "24년으로 바꿔줘",
        "그럼 20년으로 보여줘",
        "그럼 7년으로",
    ):
        assert not s.period_length_reply(said), said
        assert periods.recent_years(said) is None, said
    for said, word in (("혼인도 알려줘", "혼인"), ("그럼 이혼은?", "이혼"), ("사망자도", "사망자")):
        assert s.said_other_subject(said) == word, said
    for said in (
        "부산은?",
        "작년은?",
        "남자는?",
        "노인은?",
        "추이는?",
        "비율은?",
        "거기는?",
        "요약해줘",
        "서울 혼인 건수는?",
        "전국은?",
        "월별은?",
        "여아는?",
        "상위는?",
        "몇명이야?",
        "그럼 얼마야?",
        "어때?",
        "몇건이야?",
    ):
        assert s.said_other_subject(said) is None, said
    assert not s.names_indicator("부산은?", {"indicator": "출생아 수"})


def test_follow_up_naming_another_word_does_not_inherit_the_indicator(talk: Talk) -> None:
    """다른 지표를 말한 후속 질문은 앞 지표를 이어받지 않는다.

    출생아 수 뒤의 '사망자도 알려줘'에 HCX가 지표를 비우는 경우다.
    """
    talk.say("부산 출생아 최근 5년 보여 줘")
    talk.parsed = {**BASE, "indicator": None, "term": None}
    res = talk.say("혼인도 알려줘")
    assert res["parsed"].get("indicator") is None and res["parsed"]["term"] == "혼인"
    talk.parsed = dict(BASE)
    talk.say("부산 출생아 최근 5년 보여 줘")
    talk.parsed = {**BASE, "indicator": None, "term": None}
    res = talk.say("2020년부터 보여줘")
    assert res["parsed"]["indicator"] == "출생아 수"


def test_rank_follow_ups_change_scope_and_order_without_llm(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "rank", "regions": [], "start_year": None, "end_year": None}
    talk.say("2024년 시도별 출생아 수 순위")
    res = talk.say("서울 안에서는?")
    assert res["request_type"] == "change" and talk.extracted == []
    assert (talk.answered[-1]["sido"], talk.answered[-1]["level"]) == ("서울", "시군구")
    talk.say("낮은 순으로")
    assert talk.extracted == [] and talk.answered[-1]["ascending"] is True
    assert talk.answered[-1]["sido"] == "서울" and talk.answered[-1].get("top") is None


def test_rank_follow_up_reads_the_order_from_the_question(talk: Talk) -> None:
    """'하위 3곳' 뒤 '상위 5곳은?': 변경 추출이 순서를 빼도 질문 말대로 높은 순이다."""
    talk.parsed = {**BASE, "type": "rank", "regions": [], "start_year": None, "end_year": None}
    talk.say("2024년 시도별 혼인 건수 순위")
    talk.say("하위 3곳은?", request_type="change", changes={"top": 3, "ascending": True})
    assert talk.answered[-1]["ascending"] is True
    talk.say("상위 5곳은?", request_type="change", changes={"top": 5})
    assert talk.answered[-1]["ascending"] is False and talk.answered[-1]["top"] == 5
    talk.say("2023년은?", request_type="change", changes={"year": 2023})
    assert talk.answered[-1]["ascending"] is False


def test_period_length_follow_up_keeps_conditions_without_llm(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    talk.fail_when = lambda p: bool((p.get("asked") or {}).get("recent"))
    res = talk.say("10년으로 늘려줘")
    assert res["request_type"] == "change" and talk.extracted == []
    asked = talk.answered[-1]
    assert asked["asked"]["recent"] == 10 and asked["regions"] == ["부산"]
    assert asked["indicator"] == "출생아 수" and asked["type"] == "trend"


def test_short_year_follow_up_is_not_read_as_period_length(talk: Talk) -> None:
    """'24년으로 바꿔줘'는 24년치 추이가 아니라 2024년으로 읽는다."""
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("24년으로 바꿔줘", request_type="change", changes={"year": 2024})
    assert res["request_type"] == "change" and talk.extracted
    asked = talk.answered[-1]
    assert not (asked.get("asked") or {}).get("recent")
    assert 2024 in (asked.get("year"), asked.get("end_year"))


def test_scope_pending_does_not_swallow_unsupported_new_question(talk: Talk):
    talk.say("부산에서 이사한 건수")
    talk.parsed = {**BASE, "indicator": "반려동물 수"}
    res = talk.say("강아지 통계 알려줘")
    assert res["status"] == "tables"
    assert talk.asked == ["강아지 통계 알려줘"]
    assert "집계 범위" not in talk.searched[-1][0]


def test_region_clarification_keeps_compatible_previous_period(talk: Talk):
    talk.say("부산 출생아 수 2020년부터 2024년까지")
    talk.say("우리 동네 출생아 수 추이는?")
    talk.parsed = {**BASE, "regions": ["서울"], "start_year": 2022, "end_year": 2025}
    res = talk.say("서울")
    assert res["parsed"]["regions"] == ["서울"]
    assert (res["parsed"]["start_year"], res["parsed"]["end_year"]) == (2020, 2024)
    assert "기간" in res["notice"]


def test_invalid_region_chart_has_notice_and_keeps_numeric_answer(talk: Talk, monkeypatch):
    async def answer(question, adjust=None):
        return {
            "status": "ok",
            "answer": "서울·부산의 계산 결과입니다.",
            "parsed": dict(BASE),
            "sources": [],
            "trace": {},
            "result": {
                "status": "ok",
                "split_by": "region",
                "split": [
                    {
                        "status": "ok",
                        "indicator": "인구",
                        "unit": "명",
                        "region": "서울",
                        "series": [{"year": 2023, "value": 1}, {"year": 2024, "value": 2}],
                    },
                    {
                        "status": "ok",
                        "indicator": "인구",
                        "unit": "%",
                        "region": "부산",
                        "series": [{"year": 2023, "value": 1}, {"year": 2024, "value": 2}],
                    },
                ],
            },
        }

    monkeypatch.setattr(qa.service, "ask", answer)
    res = talk.say("지역별 인구 추이")
    assert res["chart"] is None
    assert res["answer"] == "서울·부산의 계산 결과입니다."
    assert "기준이 달라" in res["notice"]
    assert len(res["result"]["split"]) == 2


def test_signed_out_detail_keeps_the_view_chosen_on_screen(talk: Talk) -> None:
    """로그인하지 않아도 화면에서 고른 보기로 직전 차트를 그린다.

    보기를 저장할 곳이 없어 화면이 질문과 함께 보낸 보기를 쓴다.
    """
    talk.user_id = None
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    assert first["chart"]["type"] == "line"
    res = talk.say("더 자세히 설명해줘", chart_view="bar")
    assert res["request_type"] == "detail" and res["chart"] == {**first["chart"], "view": "bar"}
    again = talk.say("더 자세히 설명해줘")
    assert again["chart"]["view"] == "bar"
    assert talk.say("더 자세히 설명해줘", chart_view="pie")["chart"]["view"] == "bar"


def test_detail_request_repeats_the_whole_answer_not_the_summary(talk: Talk) -> None:
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    for said in ("더 자세히 설명해줘", "요약하지 말고 더 자세히 알려줘"):
        res = talk.say(said)
        assert res["request_type"] == "detail" and res["answer"] == first["answer"]
        assert res["chart"] == first["chart"] and res["sources"] == first["sources"]
    assert talk.extracted == [] and talk.answered == []
    assert not s.detail_request("서울 출생아 수 자세히 알려줘")
    res = talk.say("2022년만", request_type="change", changes={"year": 2022})
    assert res["parsed"]["regions"] == ["부산"]


def test_summary_with_a_change_answers_the_changed_conditions(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("2022년만 요약해줘", request_type="summary", changes={"year": 2022})
    assert res["request_type"] == "change" and res["parsed"]["year"] == 2022
    assert len(talk.answered) == 1


def test_summary_with_nothing_to_summarize_is_not_read_as_a_question(talk: Talk) -> None:
    res = talk.say("요약해줘")
    assert res["status"] == "unclear" and res["request_type"] == "unclear"
    assert res["answer"].startswith("요약할 답이 아직 없습니다.") and res["summary"] is None
    assert talk.asked == [] and talk.extracted == []
    res = talk.say("부산 출생아 최근 5년 보여 줘")
    assert res["status"] == "ok" and res["request_type"] == "new"


def test_summary_after_tables_only_answer_repeats_its_lead(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}
    first = talk.say("반려동물 키우는 집 몇 곳이야?")
    assert first["status"] == "tables"
    asked = len(talk.asked)
    res = talk.say("요약해줘")
    assert res["request_type"] == "summary" and res["summary"] is None
    assert res["answer"] == first["answer"].split("\n\n")[0]
    assert len(talk.asked) == asked and len(talk.searched) == 1


def test_bare_indicator_question_keeps_the_view_and_period() -> None:
    prev = {**BASE, "regions": ["부산", "서울"]}
    new = {"type": "value", "indicator": "사망자 수", "regions": [], "year": 2025, "sex": "계"}
    plain = {"indicator": "user", "regions": "default", "period": "default", "sex": "default"}
    p, src = s.inherit(new, plain, prev, USER, "사망자 수는?")
    assert p["type"] == "trend" and p["regions"] == ["부산", "서울"]
    assert (p["start_year"], p["end_year"]) == (2020, 2024) and p["indicator"] == "사망자 수"
    assert src["regions"] == "inherited" and src["period"] == "inherited"
    p, src = s.inherit(new, plain, prev, USER, "사망자 수가 가장 많은 곳은?")
    assert p["type"] == "compare" and p["year"] == 2025 and src["period"] == "default"


def test_value_question_with_several_inherited_regions_compares_them() -> None:
    prev = {**BASE, "regions": ["부산", "서울"]}
    new = {"type": "value", "indicator": "사망자 수", "regions": [], "year": 2022, "sex": "계"}
    said = {"indicator": "user", "regions": "default", "period": "user", "sex": "default"}
    p, src = s.inherit(new, said, prev, USER, "2022년 사망자 수는?")
    assert p["type"] == "compare" and p["regions"] == ["부산", "서울"] and p["year"] == 2022
    one = s.inherit(new, said, BASE, USER, "2022년 사망자 수는?")[0]
    assert one["type"] == "value" and one["regions"] == ["부산"]


def test_greeting_is_answered_without_hcx_and_keeps_conditions(talk: Talk) -> None:
    res = talk.say("안녕하세요")
    assert res["status"] == "chat" and res["request_type"] == "chat" and res["sources"] == []
    talk.say("부산 출생아 최근 5년 보여 줘")
    for said in ("고마워", "감사합니다!", "네", "ㅇㅋ"):
        res = talk.say(said)
        assert res["request_type"] == "chat" and "이어서 질문해 주세요" in res["answer"], said
        assert [a["value"] for a in res["applied"]][:2] == ["출생아 수", "부산"]
    assert len(talk.asked) == 1 and talk.extracted == [] and talk.searched == []
    res = talk.say("2022년만", request_type="change", changes={"year": 2022})
    assert res["parsed"]["regions"] == ["부산"]
    assert s.chat_reply("고마워 그런데 서울은?") is None and s.chat_reply("네이버 통계") is None


def test_source_question_repeats_the_source_lines(talk: Talk, monkeypatch) -> None:
    answer = "핵심 문장.\n\n- 2020년: 1\n※ 계산식: A ÷ B\n출처: 통계청 (기준)\n통계표: https://kosis.kr/x"
    result = talk._result
    monkeypatch.setattr(talk, "_result", lambda *a: {**result(*a), "answer": answer})
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    for said in ("이 통계 출처가 뭐야?", "언제 기준이야?", "어떻게 계산한 거야?"):
        res = talk.say(said)
        assert res["request_type"] == "source" and res["sources"] == first["sources"], said
        assert res["answer"].split("\n")[1:] == [
            "※ 계산식: A ÷ B",
            "출처: 통계청 (기준)",
            "통계표: https://kosis.kr/x",
        ]
    assert talk.extracted == [] and talk.answered == [] and talk.searched == []
    assert not s.source_request("출생아 수 출처 통계표 찾아줘")


def test_why_question_says_no_cause_and_repeats_the_summary(talk: Talk) -> None:
    first = talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("왜 늘어난 거야?")
    assert res["request_type"] == "summary" and talk.extracted == []
    assert res["answer"].split("\n")[:2] == [s.NO_CAUSE, first["summary"]["headline"]]
    assert not s.why_request("왜 서울 출생아 수가 줄었어?")


def test_sex_that_the_data_does_not_split_is_told() -> None:
    result = {"status": "ok", "sex": "계", "value": 1}
    assert ask_conditions.sex_not_split({"sex": "남"}, result)
    assert ask_conditions.effective({"sex": "남", "type": "value"}, result)["sex"] == "계"
    assert not ask_conditions.sex_not_split({"sex": "남"}, {**result, "sex": "남"})
    assert not ask_conditions.sex_not_split({"sex": "계"}, result)
    assert not ask_conditions.sex_not_split({"sex": "남"}, {"status": "out_of_range"})
    split = {
        "status": "ok",
        "split": [{"status": "ok", "sex": "계"}, {"status": "ok", "sex": "남"}],
    }
    assert not ask_conditions.sex_not_split({"sex": "남"}, split)


def test_composition_view_request_changes_the_view_without_hcx(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("구성비로 보여줘")
    assert res["request_type"] == "change" and res["parsed"]["type"] == "composition"
    assert talk.extracted == [] and res["parsed"]["regions"] == ["부산"]
    assert not s.composition_request("2022년 구성비로 보여줘")
    assert not s.composition_request("출생아 수 구성비 알려줘")


NOT_ABOUT_LAST = [
    "다문화 관련 어떤 통계가 있어?",
    "이민자는 어떤 자료가 있어?",
    "어느 통계표를 보면 돼?",
    "외국인은 무슨 조사로 알 수 있어?",
    "왜관읍은?",
    "칠곡군 왜관읍도 같이",
    "고령화 영향 큰 곳은?",
    "정책 효과 있는 지역은?",
    "구별로 자세히 보여줘",
    "연령별로 자세하게",
    "남녀로 나눠서 구체적으로",
    "서울은 왜 줄었어?",
    "2022년은 출처가 뭐야?",
    "부산만 자세히",
]


@pytest.mark.parametrize("said", NOT_ABOUT_LAST)
def test_rules_leave_other_meanings_to_hcx(talk: Talk, said: str) -> None:
    assert not (s.detail_request(said) or s.source_request(said) or s.why_request(said)), said
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say(said)
    assert res["request_type"] not in ("detail", "source", "summary"), said
    if said == "구별로 자세히 보여줘":
        assert res["request_type"] == "change" and res["parsed"]["sido"] == "부산"
        assert res["parsed"]["level"] == "시군구" and len(talk.answered) == 1
    elif res["status"] == "tables":
        assert [q for q, *_ in talk.searched] == [said]
    else:
        assert talk.extracted == [said]


@pytest.mark.parametrize(
    ("said", "rule"),
    [
        ("더 자세히 설명해줘", "detail"),
        ("요약하지 말고 더 자세히 알려줘", "detail"),
        ("이 통계 출처가 뭐야?", "source"),
        ("어디서 나온 숫자야?", "source"),
        ("언제 기준이야?", "source"),
        ("무슨 자료야?", "source"),
        ("이 답은 어느 통계표에서 나온 거야?", "source"),
        ("왜 줄어든 거야?", "why"),
        ("왜?", "why"),
        ("이유가 뭐야?", "why"),
    ],
)
def test_rules_still_catch_remarks_about_the_last_answer(said: str, rule: str) -> None:
    hit = {"detail": s.detail_request, "source": s.source_request, "why": s.why_request}
    assert [name for name, test in hit.items() if test(said)] == [rule], said


@pytest.mark.parametrize(
    "said",
    [
        "다문화 관련 어떤 통계가 있어?",
        "이민자는 어떤 자료가 있어?",
        "어느 통계표를 보면 돼?",
        "외국인은 무슨 조사로 알 수 있어?",
    ],
)
def test_table_seeking_question_goes_to_table_search(talk: Talk, said: str) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say(said)
    assert res["status"] == "tables" and res["request_type"] == "new" and res["applied"] == []
    assert res["tables"]["recommendations"] == [{"tbl_id": "DT_X"}]
    assert [q for q, *_ in talk.searched] == [said] and len(talk.asked) == 1
    assert not s.table_question("이 답은 어느 통계표에서 나온 거야?")
    assert not s.table_question("출생아 수 통계표 찾아줘")


def test_gu_ranking_stays_in_the_province_being_viewed() -> None:
    rank = {**BASE, "type": "rank", "regions": [], "level": "시군구", "sido": "서울"}
    plain = {"indicator": "user", "regions": "default", "period": "default", "sex": "default"}
    p, src = s.inherit(rank, plain, BASE, USER, "구별로 보여줘")
    assert p["sido"] == "부산" and src["regions"] == "inherited"
    said = s.inherit(rank, plain, BASE, USER, "서울 구별로 보여줘")[0]
    assert said["sido"] == "서울"
    two = {**BASE, "regions": ["부산", "서울"]}
    assert s.inherit(rank, plain, two, USER, "구별로 보여줘")[0]["sido"] is None


def test_by_district_request_ranks_inside_the_province_being_viewed(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("구별로 자세히 보여줘")
    assert res["request_type"] == "change" and talk.extracted == [] and len(talk.asked) == 1
    p = res["parsed"]
    assert (p["type"], p["level"], p["sido"], p["regions"]) == ("rank", "시군구", "부산", [])
    assert p["indicator"] == "출생아 수"
    res = talk.say("시도별로 보여줘")
    assert (res["parsed"]["level"], res["parsed"]["sido"]) == ("시도", None)
    assert s.region_split_changes("구별로 보여줘", {**BASE, "regions": ["부산", "서울"]}) is None
    assert s.region_split_changes("서울 구별로 보여줘", BASE) is None
    assert s.region_split_changes("구별 출생아 수", BASE) is None


@pytest.mark.parametrize(
    "said",
    [
        "남녀로 나눠서 구별로 자세히 보여줘",
        "연령별로 구별로 보여줘",
        "구별로 낮은 순으로 보여줘",
        "구별로 상위 3개만 보여줘",
        "구별로 비교해서 보여줘",
        "인구별로 자세히 보여줘",
        "2022년 구별로 보여줘",
    ],
)
def test_region_split_keeps_additional_conditions_for_hcx(talk: Talk, said: str) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    assert s.region_split_changes(said, BASE) is None
    res = talk.say(said)
    assert res["request_type"] not in ("detail", "source", "summary")
    assert talk.extracted == [said]


def test_past_year_out_of_range_tries_other_tables(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "이혼 건수"}
    talk.fail_when = lambda parsed: True

    def old(result):
        result["result"].update(available_years=[1990, 2025], asked_year=1980)
        return result

    original = talk._result
    talk._result = lambda parsed, question="": old(original(parsed, question))
    talk.dynamic = {
        "status": "ok",
        "answer": "1980년 서울특별시의 이혼 수는 7,935건입니다.",
        "parsed": {**BASE, "type": "value", "indicator": "이혼"},
        "result": {"status": "ok", "value": 7935, "method": "dynamic"},
        "sources": [{"name": "옛 인구동태", "basis": "기준", "tbl_id": "DT_OLD", "url": None}],
        "trace": {},
    }
    res = talk.say("1980년 서울 이혼 건수")
    assert res["status"] == "ok" and res["result"]["method"] == "dynamic"
    talk.dynamic = None
    res = talk.say("1975년 부산 혼인 건수")
    assert res["status"] == "out_of_range"


def test_year_followup_outside_table_range_searches_with_inherited_conditions(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "1인 가구 수", "regions": ["서울"]}
    talk.say("2020년 서울 1인 가구 수는?")
    talk.fail_when = lambda parsed: parsed.get("year") == 2040
    talk.dynamic = {
        "status": "ok",
        "answer": "2040년 서울의 1인 가구는 1,842,002가구입니다.",
        "parsed": {**talk.parsed, "year": 2040},
        "result": {
            "status": "ok",
            "indicator": "1인 가구 수",
            "unit": "가구",
            "year": 2040,
            "value": 1842002,
            "is_projection": True,
        },
        "sources": [],
        "trace": {},
    }
    res = talk.say("2040년은?")
    assert talk.searched[0][0] == "2040년 서울 1인 가구 수"
    assert res["request_type"] == "change" and res["result"]["value"] == 1842002
    assert res["figure"]["is_projection"] is True


@pytest.mark.parametrize("dictionary_case", ["out_of_range", "ungrounded", "tables_first"])
def test_rewritten_followup_uses_the_same_table_search_as_a_new_question(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch, dictionary_case: str
) -> None:
    resolved = "2023년 부산 출생아 수"
    talk.parsed = {**BASE, "type": "value", "start_year": None, "end_year": None}
    talk.say("2024년 부산 출생아 수")
    talk.parsed["year"] = 2023
    original = talk._result
    computed_with = []

    async def rewrite(question, system):
        return '{"relation":"followup","question":"2023년 부산 출생아 수"}'

    def dictionary_answer(parsed, question=""):
        res = original(parsed, question)
        if dictionary_case == "out_of_range":
            res["status"] = res["result"]["status"] = "out_of_range"
        elif dictionary_case == "ungrounded":
            res["parsed"]["grounded"] = False
        else:
            res["result"]["changed_condition"] = {
                "name": "연도",
                "from": "2023년",
                "to": "2024년",
                "tables_first": True,
            }
        return res

    async def compute(question, parsed, found, trace):
        computed_with.append((question, parsed["year"], parsed["regions"], parsed["indicator"]))
        return {
            "status": "ok",
            "answer": "2023년 부산 출생아 수는 42명입니다.",
            "parsed": {**talk.parsed},
            "result": {"status": "ok", "value": 42, "year": 2023},
            "sources": [{"name": "대체 표", "basis": "기준", "tbl_id": "DT_ALT"}],
        }

    talk._result = dictionary_answer
    monkeypatch.setattr(s, "_follow_chat", rewrite)
    monkeypatch.setattr(dynamic_indicator, "compute_from_handoff", compute)

    followup = talk.say("2023년은?")
    talk.sid = None
    standalone = talk.say(resolved)

    assert followup["request_type"] == "change" and standalone["request_type"] == "new"
    assert "read_as" not in followup
    assert (
        followup["result"]
        == standalone["result"]
        == {
            "status": "ok",
            "value": 42,
            "year": 2023,
        }
    )
    assert followup["sources"] == standalone["sources"]
    assert followup["sources"][0]["tbl_id"] == "DT_ALT"
    assert [query for query, _, _ in talk.searched] == [resolved, resolved]
    assert computed_with == [(resolved, 2023, ["부산"], "출생아 수")] * 2


@pytest.mark.parametrize(
    ("reply", "selections", "value"),
    [
        ("2번", None, 2023),
        (
            "2024년 기준",
            {"clarification_kind": "alternative", "clarification_value": "2024년 기준"},
            2024,
        ),
    ],
)
def test_alternative_offer_then_pick_returns_the_precomputed_answer(
    talk: Talk, reply: str, selections: dict | None, value: int
) -> None:
    from app.services.review import alternative

    talk.parsed = {**BASE, "type": "value", "indicator": "반려동물 수"}

    def ready(year):
        return {
            "status": "ok",
            "answer": f"{year}년 답",
            "parsed": {**BASE, "type": "value", "indicator": "1인 가구 수", "year": year},
            "result": {"status": "ok", "value": year, "method": "dynamic"},
            "sources": [],
            "trace": {},
        }

    chosen = [
        {
            "label": "2024년 기준",
            "value": "2024년 답",
            "entry": {"tbl_nm": "T"},
            "res": ready(2024),
        },
        {"label": "다른 표", "value": "2023년 답", "entry": {"tbl_nm": "U"}, "res": ready(2023)},
    ]
    talk.dynamic = alternative.answer("2026년 서울 1인 가구 수", dict(BASE), chosen)
    first = talk.say("2026년 서울 1인 가구 수")
    assert first["status"] == "clarify_question"
    assert first["clarification"]["options"] == ["2024년 기준", "다른 표"]
    asked = len(talk.asked)
    res = talk.say(reply, selections=selections)
    assert res["status"] == "ok" and res["request_type"] == "reply"
    assert res["result"]["value"] == value and res["answer"].startswith(f"{value}년 답")
    assert len(talk.asked) == asked


def _computed(value: int) -> dict:
    return {
        "status": "ok",
        "answer": f"다른 표의 값 {value}",
        "parsed": {**BASE, "type": "value", "indicator": "인구 수"},
        "result": {"status": "ok", "value": value, "method": "dynamic"},
        "sources": [{"name": "출처", "basis": "기준", "tbl_id": "DT_Y", "url": None}],
        "trace": {},
    }


def test_no_data_in_dictionary_searches_other_tables(talk: Talk) -> None:
    talk.fail_when = lambda parsed: True
    talk.dynamic = _computed(42)
    res = talk.say("부산 출생아 2030년")
    assert res["status"] == "ok" and res["result"]["value"] == 42
    assert res["request_type"] == "new" and talk.searched[-1][0] == "부산 출생아 2030년"


def test_dictionary_notice_is_kept_when_other_tables_do_not_compute(talk: Talk) -> None:
    talk.fail_when = lambda parsed: True
    talk.dynamic = None
    res = talk.say("부산 출생아 2030년")
    assert res["status"] == "out_of_range"
    assert res["tables"]["recommendations"] == [{"tbl_id": "DT_X"}]


def _handoff(review: str | None, year: bool) -> dict:
    cand = {"tbl_id": "DT_X", "checks": {"year": year}, "review": review and {"match": review}}
    return {"targets": [{"candidates": [cand]}]}


def test_out_of_range_becomes_table_guide_when_picked_table_has_the_year(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "혼인 건수"}
    talk.fail_when = lambda parsed: True
    original = talk._result

    def old(parsed, question=""):
        result = original(parsed, question)
        result["result"].update(available_years=[1990, 2025], asked_year=1977)
        return result

    talk._result = old
    talk.dynamic = None
    talk.found = {**talk.found, "handoff": _handoff("exact", True)}
    res = talk.say("1977년 대구 혼인 건수")
    assert res["status"] == "tables"
    assert res["answer"].startswith("기본 통계의 혼인 건수 자료는 1990~2025년만 있지만, 1977년")
    assert "다시 질문해 주세요" not in res["answer"]
    assert res["tables"]["recommendations"] == [{"tbl_id": "DT_X"}]
    assert res["trace"]["replaced"]["reason"] == "out_of_range"
    for handoff in (_handoff("exact", False), _handoff(None, True)):
        talk.found = {**talk.found, "handoff": handoff}
        assert talk.say("1977년 대구 혼인 건수")["status"] == "out_of_range"


def test_region_not_in_year_is_not_turned_into_table_guide() -> None:
    res = {"status": "region_not_in_year", "result": {}}
    found = {"status": "ok", "handoff": _handoff("exact", True)}
    assert s._year_found_elsewhere(res, found) is None
    assert s._year_found_elsewhere({**res, "status": "out_of_range"}, found)


def test_year_in_a_table_of_another_survey_is_not_offered(monkeypatch) -> None:
    """집계 대상이 다른 조사의 표를 그해 자료로 안내하지 않는다.

    외국인주민 수와 인구총조사의 외국인은 대상이 다르다.
    """
    res = {"status": "out_of_range", "result": {}}
    found = {"status": "ok", "handoff": _handoff("exact", True)}
    monkeypatch.setattr(dynamic_indicator, "other_population", lambda q, tbl_id: "다른 조사")
    assert s._year_found_elsewhere(res, found, "2025년 외국인주민 수") is None
    monkeypatch.setattr(dynamic_indicator, "other_population", lambda q, tbl_id: None)
    assert s._year_found_elsewhere(res, found, "2025년 외국인주민 수")


def test_projection_suggestion_and_follow_ups_are_not_searched(talk: Talk, monkeypatch) -> None:
    talk.fail_when = lambda parsed: True
    talk.dynamic = _computed(42)
    res = {
        "status": "out_of_range",
        "request_type": "new",
        "result": {"suggestion": {"status": "ok"}},
    }
    assert not s.searchable_after(res)
    assert s.searchable_after({**res, "result": {}})
    assert not s.searchable_after({**res, "result": {}, "request_type": "change"})
    for status in ("missing_region", "unknown_region", "data_loading", "error", "ambiguous_region"):
        assert not s.searchable_after({**res, "result": {}, "status": status}), status


def test_dynamic_picking_dictionary_table_keeps_dictionary_answer(monkeypatch) -> None:
    from app.services.ask import ask_session as s

    monkeypatch.setattr(indicators, "spec", lambda n: {"sources": [{"table": "DT_1B8000H"}]})

    parsed = {"indicator": "출생아 수"}
    computed = {"sources": [{"tbl_id": "DT_1B8000H"}]}
    assert s._same_dictionary_table(parsed, computed, None) == "DT_1B8000H"
    asked = {"clarification": {"context": {"tbl_id": "DT_1B8000H"}}}
    assert s._same_dictionary_table(parsed, asked, None) == "DT_1B8000H"
    found = {"recommendations": [{"tbl_id": "DT_1B8000H"}]}
    assert s._same_dictionary_table(parsed, None, found) == "DT_1B8000H"
    other = {"sources": [{"tbl_id": "DT_1B83A35"}]}
    assert s._same_dictionary_table(parsed, other, None) is None


def test_ungrounded_missing_region_goes_to_table_search() -> None:
    res = {"status": "missing_region", "request_type": s.NEW, "parsed": {"grounded": False}}
    assert s.ungrounded(res) is True
    res["parsed"]["grounded"] = True
    assert s.ungrounded(res) is False


def test_reply_turn_can_search_other_tables() -> None:
    res = {"status": "missing_data", "request_type": s.REPLY, "result": {}}
    assert s.searchable_after(res) is True
    assert s.searchable_after({**res, "request_type": s.CHART}) is False


def test_alternative_picked_by_its_words() -> None:
    answers = [{"answer": "2024년 부산의 값은 10명입니다.", "result": {"notes": ["귀화자 포함"]}}]
    assert s.alternative_by_words("귀화자까지 포함으로요", answers) == "0"
    assert s.alternative_by_words("응 그걸로", answers) == "0"
    assert s.alternative_by_words("서울은?", answers) is None
    two = [*answers, {"answer": "다른 값", "result": {}}]
    assert s.alternative_by_words("응", two) is None


def test_after_table_choice_computes_with_original_question(monkeypatch) -> None:
    seen = []

    async def fake_compute(question, parsed, found, trace):
        seen.append(question)
        trace["plan_cache_candidates"] = [{"key": "원래질문"}]
        return {"status": "ok", "answer": "값", "result": {"status": "ok", "value": 1}}

    async def no_cards(res, asked):
        return None

    monkeypatch.setattr(dynamic_indicator, "compute_from_handoff", fake_compute)
    monkeypatch.setattr(s, "_attach_cards", no_cards)
    monkeypatch.setattr(table_guide, "waiting_choice", lambda found: False)
    pending = {"missing": "table", "original_question": "원래 질문", "parsed": {"type": "value"}}
    found = {
        "status": "ok",
        "recommendations": [{"tbl_nm": "고른 표"}],
        "parsed": {"conditions": {"year": 2010}},
    }
    res = asyncio.run(s._after_table_choice(pending, found))
    assert res["question"] == "원래 질문" and res["request_type"] == s.REPLY
    assert seen == ["원래 질문"]
    assert "plan_cache_candidates" not in res["trace"]
    assert asyncio.run(s._after_table_choice({"missing": "table"}, {"status": "ok"})) is None


def test_turn_records_flow_with_final_answer(talk: Talk) -> None:
    res = talk.say("부산 출생아 최근 5년 보여 줘")
    last = res["trace"]["flow"][-1]
    assert last["stage"] == "최종 답" and last["result"] == res["status"]
    assert last["detail"].startswith("new · ")


ONE_PERSON = {**BASE, "type": "value", "indicator": "1인 가구", "term": "1인 가구",
              "regions": ["서울"], "year": 2020, "start_year": None, "end_year": None}  # fmt: skip
RATIO_SPEC = {"name": "1인 가구 중 70세 이상 비율", "unit": "%", "kind": "ratio", "dynamic": True}


@pytest.mark.parametrize("followup", ["부산은?", "부산은 어때?"])
def test_household_age_ratio_keeps_context_after_only_guiding_to_source(
    talk, monkeypatch, followup
):
    table = {"tbl_nm": "성 및 연령별 1인가구 - 시군구", "start_year": 2015, "end_year": 2025}
    monkeypatch.setattr(lookup, "_table", lambda tbl_id: table)
    calls = []

    async def try_table(tbl_id, org_id, question, parsed, trace, forced, slots):
        calls.append((tbl_id, question))
        if parsed["regions"] == ["서울"]:
            return None, None
        result = talk._result({**parsed, "dynamic_spec": RATIO_SPEC}, question)
        result["result"].update(unit="%", tbl_id=tbl_id)
        return result, None

    monkeypatch.setattr(dynamic_indicator, "_try", try_table)
    first = "2020년 서울 1인 가구 중 70세 이상 비율은?"
    client = TestClient(main.app)
    guide = client.post("/ask", json={"question": first}).json()
    assert guide["status"] == "tables"
    assert guide["tables"]["recommendations"][0]["tbl_id"] == "DT_1PL1502"
    response = client.post(
        "/ask", json={"question": followup, "session_id": guide["session_id"]}
    ).json()
    assert response["status"] == "ok" and response["request_type"] == s.CHANGE
    assert response["parsed"]["ages"] == [[70, None]]
    assert response["parsed"]["regions"] == ["부산"] and response["parsed"]["year"] == 2020
    assert response["result"]["unit"] == "%"
    assert calls == [
        ("DT_1PL1502", "2020년 서울 1인 가구 중 70세 이상 비율"),
        ("DT_1PL1502", "2020년 부산 1인 가구 중 70세 이상 비율"),
    ]
    assert talk.asked == talk.extracted == talk.searched == []


@pytest.mark.parametrize(
    ("question", "part"),
    [
        ("그중 여성 비율은?", "여성 비율은?"),
        ("그중 여성 인구 비율은?", "여성 비율은?"),
        ("그중 여성 인구는 몇 퍼센트야?", "여성 몇 퍼센트야?"),
        ("그중 일흔 살 이상 여성 인구 비율은?", "70세 이상 여성 비율은?"),
    ],
)
def test_ratio_follow_up_is_asked_with_last_conditions(
    talk: Talk, question: str, part: str
) -> None:
    talk.parsed = dict(ONE_PERSON)
    talk.say("2020년 서울 1인 가구 수는?")
    res = talk.say(question, request_type="change", changes={"sex": "여"})
    assert talk.extracted == []
    assert talk.asked[-1] == f"2020년 서울 1인 가구 중 {part}"
    assert res["request_type"] == "change" and res["question"] == talk.asked[-1]


def test_ratio_follow_up_keeps_population_sex_and_survey(talk: Talk) -> None:
    talk.parsed = {**ONE_PERSON, "sex": "여", "asked": {"survey": "인구총조사"}}
    talk.say("2020년 서울 인구총조사 기준 여성 1인 가구 수는?")
    talk.say("그중 70세 이상 비율은?")
    assert talk.extracted == []
    assert talk.asked[-1] == "2020년 서울 인구총조사 기준 여성 1인 가구 중 70세 이상 비율은?"


@pytest.mark.parametrize("age", [65, 85])
def test_ratio_follow_up_keeps_the_previous_age_population(talk: Talk, age: int) -> None:
    talk.parsed = {**ONE_PERSON, "sex": "여", "ages": [[70, None]]}
    talk.say("2020년 서울 70세 이상 여성 1인 가구 수는?")
    talk.parsed = {**ONE_PERSON, "ages": [[age, None]], "cross": {"dynamic": "both"}}
    result = talk.say(f"그중 {age}세 이상 비율은?")
    assert talk.extracted == []
    assert talk.asked[-1] == f"2020년 서울 여성 70세 이상 1인 가구 중 {age}세 이상 비율은?"
    assert result["parsed"]["scoped_age_ratio"] and result["parsed"]["cross"] is None
    assert result["parsed"]["unsupported"]


@pytest.mark.parametrize(
    "question",
    [
        "65세 이상 비율은?",
        "그중 고령인구 비율은?",
        "그중 여성 취업 인구 비율은?",
        "여성 인구 비율은?",
    ],
)
def test_ratio_follow_up_respects_a_named_indicator(question: str) -> None:
    state = {"conditions": {**ONE_PERSON, "ages": [[70, None]]}}
    assert s.ratio_followup(question, state) is None


@pytest.mark.parametrize(
    "question",
    [
        "전체 가구 중 나홀로 가구 비율은?",
        "서울 인구 중 노인 비율은?",
        "그중 여성 가운데 취업자 비율은?",
    ],
)
def test_ratio_follow_up_leaves_questions_that_name_their_own_base(question: str) -> None:
    conditions = {"type": "value", "indicator": "총인구", "regions": ["서울특별시"], "year": 2025}
    state = {"conditions": conditions}
    assert s.ratio_followup(question, state) is None


def test_ratio_follow_up_after_ratio_is_left_to_change_extraction(talk: Talk) -> None:
    talk.parsed = {**ONE_PERSON, "indicator": RATIO_SPEC["name"], "dynamic_spec": RATIO_SPEC}
    talk.say("2020년 서울 1인 가구 중 70세 이상 비율은?")
    talk.say("그중 여성 비율은?", request_type="change", changes={"sex": "여"})
    assert talk.extracted == ["그중 여성 비율은?"]


@pytest.mark.parametrize("followup", ["부산은?", "부산은 어때?"])
def test_region_only_follow_up_keeps_table_definition(talk: Talk, followup: str) -> None:
    talk.parsed = {**ONE_PERSON, "indicator": RATIO_SPEC["name"], "dynamic_spec": RATIO_SPEC}
    talk.say("2020년 서울 1인 가구 중 70세 이상 비율은?")
    res = talk.say(followup)
    assert talk.extracted == [] and res["request_type"] == "change"
    assert talk.answered[-1]["regions"] == ["부산"]
    assert talk.answered[-1]["dynamic_spec"] == RATIO_SPEC
    talk.say("서울도?")
    assert talk.answered[-1]["regions"] == ["부산", "서울"]


@pytest.mark.parametrize(
    ("question", "place"),
    [("부산은?", "부산의"), ("부산은 어때?", "부산의"), ("서울과 부산은?", "서울 · 부산의")],
)
def test_region_only_first_question_asks_what_to_see(talk: Talk, question, place) -> None:
    res = talk.say(question)
    assert res["status"] == "unclear" and res["request_type"] == s.UNCLEAR
    assert f"{place} 어떤 통계" in res["answer"] and "예)" in res["answer"]
    assert talk.asked == [] and talk.searched == [] and talk.answered == []
    talk.say("부산 출생아 최근 5년 보여 줘")
    assert talk.asked == ["부산 출생아 최근 5년 보여 줘"]


@pytest.mark.parametrize(
    ("first", "asked"),
    [
        ("부산은?", "부산 2020년 출생아 수는?"),
        ("서울과 부산은?", "서울, 부산 2020년 출생아 수는?"),
    ],
)
def test_answer_to_region_only_question_keeps_the_region(talk: Talk, first, asked) -> None:
    talk.say(first)
    res = talk.say("2020년 출생아 수는?")
    assert talk.asked == [asked] and res["request_type"] == "reply"
    assert res["question"] == asked
    talk.say("2021년 출생아 수는?")
    assert talk.asked[-1] != "부산 2021년 출생아 수는?"


@pytest.mark.parametrize(
    "question",
    [
        "2020년 서울 출생아 수는?",
        "2020년 전국 출생아 수는?",
        "우리나라 2020년 출생아 수는?",
        "우리 나라 2020년 출생아 수는?",
        "2020년 국내 출생아 수는?",
        "2020년 국내출생아 수는?",
        "2020년 국내 인구 몇 명이야?",
        "2020년 국내 합계출산율은?",
        "2020년 국내 전체 출생아 수는?",
    ],
)
def test_answer_to_region_only_question_can_name_another_region(talk: Talk, question) -> None:
    talk.say("부산은?")
    talk.say(question)
    assert talk.asked == [question]


@pytest.mark.parametrize(
    "metric",
    [
        "국내이동자 수",
        "국내 이동자 수",
        "국내 인구이동 수",
        "국내출생 다문화가구 자녀 수",
        "다문화가구 자녀 중 국내에서 태어난 자녀 수",
        "국내에서 태어난 다문화가구 자녀 수",
    ],
)
def test_region_only_reply_keeps_place_when_domestic_is_part_of_metric(talk: Talk, metric) -> None:
    talk.say("부산은?")
    question = f"2020년 {metric}는?"
    res = talk.say(question)
    assert res["request_type"] == "reply"
    assert talk.asked == [f"부산 {question}"]


def test_region_only_question_keeps_waiting_after_small_talk(talk: Talk) -> None:
    talk.say("부산은?")
    talk.say("고마워")
    talk.say("2020년 출생아 수는?")
    assert talk.asked == ["부산 2020년 출생아 수는?"]


def test_region_only_first_question_keeps_one_place_in_examples(talk: Talk) -> None:
    res = talk.say("서울 부산은?")
    assert res["answer"].startswith("서울 부산의 어떤 통계")
    assert "2025년 서울 부산 인구" in res["answer"]


def test_region_only_after_numeric_answer_still_changes_region(talk: Talk) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("서울은?")
    assert res["request_type"] == "change" and talk.answered[-1]["regions"] == ["서울"]


def test_region_only_rule_needs_nothing_but_regions() -> None:
    c = {"type": "value", "regions": ["서울"]}
    assert s.region_only_changes("부산은?", c) == {"regions": {"op": "set", "value": ["부산"]}}
    assert s.region_only_changes("서울도?", c) == {"regions": {"op": "add", "value": ["서울"]}}
    assert s.region_only_changes("부산 출생아 수는?", c) is None
    assert s.region_only_changes("부산은 몇 명이야?", c) is None
    assert s.region_only_changes("부산은?", {"type": "rank", "regions": []}) is None
    both = {"regions": {"op": "set", "value": ["서울", "부산"]}}
    assert s.region_only_changes("서울이랑 부산은?", c) == both


def test_region_only_first_question_with_irang_asks_what_to_see(talk: Talk) -> None:
    res = talk.say("서울이랑 부산은?")
    assert res["request_type"] == s.UNCLEAR and res["answer"].startswith("서울 · 부산의 어떤 통계")
    assert talk.asked == [] and talk.searched == []


def test_people_question_does_not_inherit_other_indicator(talk: Talk) -> None:
    talk.parsed = {**ONE_PERSON, "year": 2040}
    talk.say("2040년 서울 1인 가구는?")
    talk.parsed = {**ONE_PERSON, "type": "compare", "indicator": "총인구", "term": None,
                   "regions": ["노원구", "강남구"], "year": 2025}  # fmt: skip
    change = {"regions": {"op": "set", "value": ["노원구", "강남구"]}}
    res = talk.say("노원구가 강남구보다 사람이 많아 적어?", request_type="change", changes=change)
    assert talk.asked[-1] == "노원구가 강남구보다 사람이 많아 적어?"
    assert res["parsed"]["indicator"] == "총인구"
    assert next(a for a in res["applied"] if a["name"] == "지표")["source"] == "user"


def test_inherited_table_indicator_keeps_definition_and_search_text() -> None:
    prev = {**ONE_PERSON, "indicator": RATIO_SPEC["name"], "term": "1인 가구 중 70세 이상 비율",
            "dynamic_spec": RATIO_SPEC}  # fmt: skip
    parsed = {**ONE_PERSON, "indicator": "총인구", "term": None, "regions": ["부산"], "year": None}
    sources = {"indicator": "user", "regions": "user", "period": "default", "sex": "default"}
    p, src = s.inherit(parsed, sources, prev, USER, "부산은 어때?")
    assert src["indicator"] == "inherited" and p["dynamic_spec"] == RATIO_SPEC
    assert s.inherited_question(p) == "2020년 부산 1인 가구 중 70세 이상 비율"


def test_table_search_uses_inherited_conditions(talk: Talk) -> None:
    res = {
        "status": "unknown_indicator",
        "question": "부산은 어때?",
        "request_type": "new",
        "search_question": "2020년 부산 1인 가구",
        "parsed": dict(ONE_PERSON),
        "trace": {},
    }
    asyncio.run(s._attach_tables(res, None, "부산은 어때?", None))
    assert talk.searched[0][0] == "2020년 부산 1인 가구" and res["question"] == "부산은 어때?"


def test_off_domain_question_is_refused_before_asking_region(talk: Talk, monkeypatch) -> None:
    from app.services.retrieval import search

    async def no_tables():
        return []

    monkeypatch.setattr(search, "load_tables", no_tables)
    res = talk.say("우리 동네 청년 실업률 알려줘")
    assert res["status"] == "out_of_scope" and not res.get("clarification")
    assert "'청년 인구'는 볼 수 있습니다" in res["answer"] and talk.asked == []


def test_sex_ratio_is_not_reported_as_unsplit_sex() -> None:
    spec = {"kind": "ratio", "fixed": {"sex": "여", "ages": None}}
    parsed = {"sex": "여", "dynamic_spec": spec}
    result = {"status": "ok", "value": 53.19, "sex": "계"}
    assert not ask_conditions.sex_not_split(parsed, result)
    assert ask_conditions.sex_not_split({"sex": "여"}, result)


def test_changed_conditions_search_with_rebuilt_question(talk: Talk) -> None:
    talk.parsed = {**ONE_PERSON, "term": "1인 가구 중 70세 이상 비율"}
    talk.say("2020년 서울 1인 가구 중 70세 이상 비율은?")
    talk.store[talk.sid][0]["conditions"]["indicator"] = "반려동물 수"
    talk.searched.clear()
    talk.say("부산은?")
    assert talk.answered[-1]["regions"] == ["부산"]
    assert talk.searched[0][0] == "2020년 부산 1인 가구 중 70세 이상 비율"


@pytest.mark.parametrize("status_override", ["missing_data", None], ids=["missing_data", "lookup"])
def test_follow_up_retries_search_when_saved_definition_cannot_read_region(
    talk, monkeypatch, status_override
):
    stale = {
        "name": "1인 가구",
        "sources": [{"table": "T", "level": "전국", "national_only": True}],
    }
    talk.parsed = {**ONE_PERSON, "regions": ["전국"], "dynamic_spec": stale}
    talk.say("2020년 전국 1인 가구 수는?")

    async def regional_lookup(parsed, trace=None):
        year = parsed["year"]
        _, result = lookup._pick(parsed["dynamic_spec"], "시도", year, year, parsed["sex"])
        if status_override:
            result["status"] = status_override
        return {**await talk._answer(parsed, trace), "status": result["status"], "result": result}

    async def compute(question, parsed, found, trace):
        fresh = {**stale, "sources": [{"table": "T", "level": "시도"}]}
        return talk._result({**parsed, "dynamic_spec": fresh})

    monkeypatch.setattr(qa.service, "answer", regional_lookup)
    monkeypatch.setattr(dynamic_indicator, "compute_from_handoff", compute)
    talk.searched.clear()
    res = talk.say("부산은?")
    assert talk.searched[0][0] == "2020년 부산 1인 가구"
    assert res["status"] == "ok" and res["request_type"] == s.CHANGE
    assert res["parsed"]["dynamic_spec"]["sources"][0]["level"] == "시도"


@pytest.mark.parametrize("term", ["1인 가구", "남성 노인 1인 가구"])
def test_changed_sex_search_keeps_age_and_uses_new_sex(talk: Talk, term: str) -> None:
    talk.parsed = {
        **ONE_PERSON,
        "regions": ["부산"],
        "term": term,
        "ages": [[65, None]],
        "sex": "남",
    }
    talk.say("2020년 부산 남성 노인 1인 가구 수는?")
    talk.store[talk.sid][0]["conditions"]["indicator"] = "반려동물 수"
    talk.searched.clear()
    talk.say("여자는?", request_type="change", changes={"sex": "여"})
    age = "노인" if "노인" in term else "65세 이상"
    assert talk.searched[0][0] == f"2020년 부산 여성 {age} 1인 가구"


@pytest.mark.parametrize(
    ("term", "conditions", "expected"),
    [
        ("남성 인구", {"sex": "여"}, "여성 인구"),
        ("여성 인구 비율", {"sex": "남"}, "여성 인구 비율"),
        ("고령인구 비율", {"sex": "여"}, "여성 고령인구 비율"),
        ("남구 인구", {"sex": "여"}, "여성 남구 인구"),
        ("인구", {"sex": "남", "ages": [[65, None]]}, "남성 65세 이상 인구"),
        ("노인 인구", {"ages": [[65, None]]}, "노인 인구"),
        ("인구", {"sex": "계"}, "인구"),
    ],
)
def test_with_demographics(term, conditions, expected):
    assert s._with_demographics(term, conditions) == expected


@pytest.mark.parametrize("term", ["남성 1인 가구", "남성1인가구"])
def test_switching_to_all_sexes_removes_stale_filter_from_search(term):
    prev = {**ONE_PERSON, "term": term, "sex": "남"}
    changed, _ = ask_conditions.apply_changes(prev, {"sex": "계"})
    assert "남성" not in s.inherited_question(changed)
    changed, _ = ask_conditions.apply_changes(prev, {"sex": "여"})
    assert "남성" not in s.inherited_question(changed)
    assert "여성" in s.inherited_question(changed)


def test_same_number_matches_value_unit_and_year_only() -> None:
    a = {"status": "ok", "value": 12802, "unit": "건", "year": 2025}
    assert s.same_number(a, {**a, "indicator": "다른 이름"})
    assert not s.same_number(a, {**a, "value": 12803})
    assert not s.same_number(a, {**a, "unit": "명"})
    assert not s.same_number(a, {**a, "year": 2024})
    assert not s.same_number(a, {"status": "ok", "values": [1, 2]})
    assert not s.same_number(a, None)


@pytest.mark.parametrize(
    ("question", "term"),
    [
        ("20~24세로 보여줘", "20~24세"),
        ("스무 살부터 스물네 살까지로 보여줘", "20~24세"),
        ("스무 살부터 스물네 살까지로 보여줘", "스무 살부터 스물네 살까지"),
        ("스무 살부터 스물네 살까지로 보여줘", "스무 살부터 스물네 살까지로"),
    ],
)
def test_age_only_follow_up_keeps_the_indicator(question, term) -> None:
    """연령만 바꾼 말은 지표를 이어받는다.

    HCX가 '20~24세'를 지표로 적어도 '서울 청년 미혼 비율'의 연령만 바꾼다.
    """
    youth = {"expr": "청년", "range": "19~34세", "basis": "청년기본법 19~34세"}
    prev = {
        **BASE,
        "type": "value",
        "indicator": "미혼 비율",
        "term": "청년",
        "regions": ["서울"],
        "ages": [[19, 34]],
        "age_group": youth,
        "year": None,
        "start_year": None,
        "end_year": None,
        "grounded": True,
    }
    parsed = {
        "type": "value",
        "indicator": "20대 인구",
        "term": term,
        "regions": [],
        "ages": qa.extract_ages(question),
        "sex": "계",
        "grounded": None,
    }
    assert not s.names_indicator(question, parsed)
    p, src = s.inherit(
        parsed, ask_conditions.sources_of(question, parsed), prev, {**USER}, question
    )
    assert p["indicator"] == "미혼 비율" and src["indicator"] == "inherited"
    assert p["ages"] == [[20, 24]] and "age_group" not in p and p["term"] == "미혼 비율"
    assert p["regions"] == ["서울"] and p["grounded"] is True
    rebuilt = s.inherited_question(p)
    assert "20~24세" in rebuilt and "청년" not in rebuilt


def test_term_with_age_and_other_words_still_names_an_indicator() -> None:
    assert s.names_indicator("30대 미혼 인구는?", {"term": "30대 미혼 인구"})


def test_recent_years_follow_up_is_counted_by_code() -> None:
    """이어 묻는 '최근 5년간'도 마지막 해를 포함한 5개 해로 센다."""
    assert periods.recent_years("최근 5년간 어떻게 변했어?") == 5
    assert periods.recent_years("10년 동안은?") == 10
    assert periods.recent_years("2020년부터 5년간") is None
    assert periods.recent_years("작년은?") is None
    before = {**BASE, "type": "value", "asked": {"survey": "인구총조사"}}
    c, changed = ask_conditions.with_recent(before, set(), 5)
    assert c["type"] == "trend" and c["asked"] == {"survey": "인구총조사", "recent": 5}
    assert c["start_year"] is None and c["end_year"] is None and changed == {"period"}
    assert before["asked"] == {"survey": "인구총조사"}


def test_recent_years_follow_up_sends_recent_to_the_calculation(talk: Talk) -> None:
    talk.say("부산 출생아 2024년 알려줘")
    talk.fail_when = lambda p: bool((p.get("asked") or {}).get("recent"))
    talk.say(
        "최근 5년간 어떻게 변했어?",
        request_type="change",
        changes={"type": "trend", "start_year": 2019, "end_year": 2024},
    )
    asked = talk.answered[0]
    assert asked["type"] == "trend" and asked["asked"]["recent"] == 5
    assert asked["start_year"] is None and asked["end_year"] is None


def test_parse_restate_reads_relation_and_question() -> None:
    raw = (
        '{"relation": "Followup", "question": " 2024년  대구 출생아 수는? ", "why": "지역만 바꿈"}'
    )
    assert s.parse_restate(raw) == {
        "relation": "followup",
        "question": "2024년 대구 출생아 수는?",
        "why": "지역만 바꿈",
        "used_turns": [],
    }
    assert s.parse_restate("말로 답함")["relation"] == ""
    assert s.parse_restate('{"relation": "maybe", "question": "x"}')["relation"] == ""
    odd = '{"relation": "followup", "question": "x", "used_turns": [-1, -2, -1, 0, 3, "-3", true]}'
    assert s.parse_restate(odd)["used_turns"] == [-2, -1]


def _earlier(*turns: tuple[str, str, str, str]) -> list[dict]:
    return [
        {
            "line": "",
            "question": q,
            "figure": {"indicator": ind, "conditions": {"region": reg, "period": per}, "rows": []},
        }
        for q, ind, reg, per in turns
    ]


CHUNGBUK = ("2024년 충청북도 출생아 수", "출생아 수", "충청북도", "2024년")
CHUNGNAM = ("2024년 충청남도 출생아 수", "출생아 수", "충청남도", "2024년")
CHUNGNAM_COND = {"type": "value", "indicator": "출생아 수", "regions": ["충청남도"], "year": 2024}
BOTH = "2024년 충청북도와 충청남도 출생아 수 차이는?"


def test_earlier_text_numbers_turns_from_latest() -> None:
    text = turn_summary.earlier_text(_earlier(CHUNGBUK, CHUNGNAM))
    assert text.splitlines() == [
        "[-2] 2024년 충청북도 출생아 수 → 지표: 출생아 수 · 지역: 충청북도 · 기간: 2024년",
        "[-1] 2024년 충청남도 출생아 수 → 지표: 출생아 수 · 지역: 충청남도 · 기간: 2024년",
    ]
    assert turn_summary.earlier_text([]) == "(없음)"


def test_verify_restate_keeps_sentence_built_from_earlier_turns() -> None:
    """앞선 대화에서 가져온 턴은 기록만 하고, Gemma 문장은 그대로 쓴다."""
    r = {"relation": "followup", "question": BOTH, "used_turns": [-2, -1]}
    assert s.verify_restate(r, CHUNGNAM_COND, "두 지역 차이 알려줘") == ("followup", BOTH, "")


def test_verify_restate_keeps_gemma_sentence() -> None:
    """Gemma가 고른 관계와 문장을 그대로 쓰고, 앞 조건을 덧붙이거나 판단을 뒤집지 않는다."""
    cond = {"type": "value", "indicator": "출생아 수", "regions": ["부산광역시"], "year": 2024}
    assert s.verify_restate({"relation": "", "question": ""}, cond, "대구는?") == (
        "new",
        "대구는?",
        "복원 못 읽음 → 새 말 그대로",
    )
    assert s.verify_restate(
        {"relation": "followup", "question": "2024년 대구 혼인 건수는?"}, cond, "대구는?"
    ) == ("followup", "2024년 대구 혼인 건수는?", "")
    assert s.verify_restate(
        {"relation": "followup", "question": "대구 출생아 수는?"}, cond, "대구는?"
    ) == ("followup", "대구 출생아 수는?", "")
    assert (
        s.verify_restate({"relation": "unclear", "question": ""}, cond, "거기는?")[0] == "unclear"
    )


def test_verify_restate_replaces_llm_year_with_code_relative_year(monkeypatch) -> None:
    monkeypatch.setattr(periods, "follow_year", lambda q, c: 2025)
    cond = {"type": "value", "indicator": "혼인 건수", "regions": ["서울특별시"], "year": 2023}
    assert s.verify_restate(
        {"relation": "followup", "question": "2022년 서울 혼인 건수는?"}, cond, "작년은?"
    ) == ("followup", "2025년 서울 혼인 건수는?", "상대 시점은 코드로 2025년")
    assert s.verify_restate(
        {"relation": "new", "question": "서울 인구는?"}, cond, "작년 인구는?"
    ) == ("new", "작년 인구는?", "")


def test_verify_restate_keeps_recent_years_for_code(monkeypatch) -> None:
    monkeypatch.setattr(periods, "recent_years", lambda q: 5)
    cond = {"type": "value", "indicator": "고령인구 비율", "regions": ["전국"], "year": 2024}
    rel, q, note = s.verify_restate(
        {"relation": "followup", "question": "2023년부터 2020년까지 전국 고령인구 비율은?"},
        cond,
        "최근 5년은 어떻게 변했어?",
    )
    assert (rel, q, note) == (
        "followup",
        "최근 5년 전국 고령인구 비율은?",
        "상대 기간은 코드로 최근 5년",
    )


def test_restate_outcome_separates_broken_from_unfilled() -> None:
    ok = '{"relation": "new", "question": "2024년 대구 출생아 수는?", "why": "x"}'
    assert s.restate_outcome(s.parse_restate(ok), ok) == "ok"
    assert s.restate_outcome({"relation": "", "question": "", "why": "호출 실패"}, None) == "failed"
    assert s.restate_outcome(s.parse_restate("말로 답함"), "말로 답함") == "failed"
    odd = '{"relation": "maybe", "question": "2024년 대구 출생아 수는?"}'
    assert s.restate_outcome(s.parse_restate(odd), odd) == "failed"
    empty = '{"relation": "followup", "question": "", "why": "새로 언급한 대상이 없음"}'
    assert s.restate_outcome(s.parse_restate(empty), empty) == "unclear"
    unclear = '{"relation": "unclear", "question": "", "why": "x"}'
    assert s.restate_outcome(s.parse_restate(unclear), unclear) == "unclear"
    wrong = '{"relation": "same", "question": "", "why": "x"}'
    assert s.restate_outcome(s.parse_restate(wrong), wrong) == "failed"


@pytest.fixture
def restate_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s.get_settings(), "follow_restate", True)


def test_gemma_routes_later_questions_before_legacy_inheritance(talk: Talk, monkeypatch) -> None:
    settings = s.get_settings()
    monkeypatch.setattr(settings, "follow_restate", True)
    monkeypatch.setattr(settings, "follow_llm", "gemma")
    monkeypatch.setattr(settings, "gemma_base_url", "https://gemma.example.invalid/v1")
    calls = []

    async def route(question, system):
        calls.append(question)
        if question == "서울은?":
            return '{"relation":"followup","question":"2024년 서울 출생아 수"}'
        return '{"relation":"new","question":"2024년 서울 사망자 수"}'

    def no_inheritance(*args):
        pytest.fail("재작성 결과에 이전 조건이 다시 적용됐습니다")

    monkeypatch.setattr(s, "_follow_chat", route)
    monkeypatch.setattr(s, "inherit", no_inheritance)
    talk.parsed = {**BASE, "type": "value", "start_year": None, "end_year": None}
    talk.say("2024년 부산 출생아 수")
    assert calls == []
    talk.parsed = {**talk.parsed, "regions": ["서울"]}
    followup = talk.say("서울은?")
    assert followup["status"] == "ok" and followup["request_type"] == "change"
    assert followup["question"] == "2024년 서울 출생아 수"
    assert {row["name"]: row["source"] for row in followup["applied"]} == {
        "지표": "inherited",
        "지역": "user",
        "기간": "inherited",
        "성별": "default",
    }
    assert "기간 2024년" in followup["notice"]
    talk.parsed = {**talk.parsed, "indicator": "사망자 수", "regions": [], "year": 2025}
    independent = talk.say("사망자 수는?")
    assert independent["request_type"] == "new" and independent["question"] == "사망자 수는?"
    assert independent["parsed"]["regions"] == [] and independent["parsed"]["year"] == 2025
    assert calls == ["서울은?", "사망자 수는?"]
    assert talk.asked == ["2024년 부산 출생아 수", "2024년 서울 출생아 수", "사망자 수는?"]


def test_restate_prompt_shows_earlier_turns(
    gemma_restate: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """복원 프롬프트에 직전 턴 말고도 최근 답들이 [-n] 번호로 들어가고, used_turns를 읽는다."""
    systems: list[str] = []

    async def route(question, system):
        systems.append(system)
        return (
            f'{{"relation":"followup","question":"{BOTH}",'
            '"why":"두 지역 = 앞선 두 턴","used_turns":[-2,-1]}'
        )

    monkeypatch.setattr(s, "_follow_chat", route)
    older = _earlier(("2024년 부산 출생아 수", "출생아 수", "부산", "2024년"))
    state = {
        "conditions": CHUNGNAM_COND,
        "sources": {},
        "last": {"question": CHUNGNAM[0], "answer": "충청남도 출생아 수는 …"},
        "recent": [CHUNGBUK[0], CHUNGNAM[0]],
        "answered": [*older * 3, *_earlier(CHUNGBUK, CHUNGNAM)],
    }
    r = asyncio.run(s.restate(state, "두 지역 차이 알려줘", {}))
    earlier = systems[0].split("[앞선 대화]")[1].split("relation")[0]
    assert "[-2] 2024년 충청북도 출생아 수" in earlier
    assert "[-1] 2024년 충청남도 출생아 수" in earlier
    assert "[-4]" in earlier and "[-5]" not in earlier
    assert r["relation"] == "followup" and r["used_turns"] == [-2, -1]


@pytest.fixture
def gemma_restate(monkeypatch: pytest.MonkeyPatch) -> None:
    settings = s.get_settings()
    monkeypatch.setattr(settings, "follow_restate", True)
    monkeypatch.setattr(settings, "follow_llm", "gemma")
    monkeypatch.setattr(settings, "gemma_base_url", "https://gemma.example.invalid/v1")


@pytest.mark.parametrize("gemma_fails", ["raises", "prose"])
def test_restate_asks_hcx_again_when_gemma_fails(
    talk: Talk, gemma_restate: None, monkeypatch: pytest.MonkeyPatch, gemma_fails: str
) -> None:
    """Gemma 호출이 실패하거나 JSON을 내지 않으면 같은 프롬프트로 HCX에 한 번 더 묻는다."""
    hcx_systems: list[str] = []

    async def gemma(question, system):
        if gemma_fails == "raises":
            raise RuntimeError("gemma_unreachable")
        return "죄송하지만 이해하지 못했습니다"

    async def hcx(question, system):
        hcx_systems.append(system)
        return '{"relation":"followup","question":"2024년 서울 출생아 수"}'

    monkeypatch.setattr(s, "_follow_chat", gemma)
    monkeypatch.setattr(s, "_chat", hcx)
    talk.parsed = {**BASE, "type": "value", "start_year": None, "end_year": None}
    talk.say("2024년 부산 출생아 수")
    talk.parsed = {**talk.parsed, "regions": ["서울"]}
    res = talk.say("서울은?")
    assert len(hcx_systems) == 1 and "[직전 질문]" in hcx_systems[0]
    assert _has_step(res, "이어 묻기 판단", "HCX로 다시")
    assert res["request_type"] == "change" and res["question"] == "2024년 서울 출생아 수"


def test_restate_asks_hcx_again_when_gemma_json_has_wrong_relation(
    talk: Talk, gemma_restate: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gemma(Qwen) 답이 JSON이어도 relation이 틀려 쓸 수 없으면 HCX에 한 번 더 묻는다."""
    hcx_calls: list[str] = []

    async def gemma(question, system):
        return '{"relation":"same","question":"2024년 대구 출생아 수"}'

    async def hcx(question, system):
        hcx_calls.append(question)
        return '{"relation":"followup","question":"2024년 서울 출생아 수"}'

    monkeypatch.setattr(s, "_follow_chat", gemma)
    monkeypatch.setattr(s, "_chat", hcx)
    talk.parsed = {**BASE, "type": "value", "start_year": None, "end_year": None}
    talk.say("2024년 부산 출생아 수")
    talk.parsed = {**talk.parsed, "regions": ["서울"]}
    res = talk.say("서울은?")
    assert hcx_calls == ["서울은?"]
    assert _has_step(res, "이어 묻기 판단", "HCX로 다시")
    assert res["request_type"] == "change" and res["question"] == "2024년 서울 출생아 수"
    assert "2024년 대구 출생아 수" not in talk.asked


def test_restate_keeps_last_conditions_and_asks_back_when_gemma_and_hcx_fail(
    talk: Talk, gemma_restate: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """두 모델이 모두 실패하면 짧은 이어 묻기는 조회하지 않고 직전 정상 조건을 둔 채 되묻는다.

    다음 '서울은?'에는 되물었던 '2023년은?'을 함께 넘겨 2023년 서울 출생아 수로 잇는다.
    """
    working = False
    gemma_calls: list[tuple[str, str]] = []

    async def gemma(question, system):
        gemma_calls.append((question, system))
        if not working:
            raise RuntimeError("gemma_unreachable")
        if "2023" in question and "서울" in question and "부산" in system and "출생아" in system:
            return '{"relation":"followup","question":"2023년 서울 출생아 수"}'
        return '{"relation":"followup","question":"2024년 서울 출생아 수"}'

    async def hcx(question, system):
        if not working:
            raise RuntimeError("HCX 42901")
        pytest.fail("Gemma가 답했는데 HCX를 불렀습니다")

    monkeypatch.setattr(s, "_follow_chat", gemma)
    monkeypatch.setattr(s, "_chat", hcx)
    talk.parsed = {**BASE, "type": "value", "start_year": None, "end_year": None}
    talk.say("2024년 부산 출생아 수")

    res = talk.say("2023년은?")
    assert _has_step(res, "이어 묻기 판단", "HCX로 다시")
    assert _has_step(res, "이어 묻기 판단", "실패")
    assert res["request_type"] == "unclear" and res["answer"].startswith(s.RESTATE_FAILED)
    assert talk.asked == ["2024년 부산 출생아 수"]
    kept = talk.store[talk.sid][0]
    assert kept["conditions"]["regions"] == ["부산"] and kept["conditions"]["year"] == 2024
    assert kept["conditions"]["indicator"] == "출생아 수"
    assert kept["pending"] == {"missing": "followup", "words": ["2023년은?"]}

    working = True
    talk.parsed = {**talk.parsed, "regions": ["서울"], "year": 2023}
    res = talk.say("서울은?")
    assert gemma_calls[-1][0] == "앞서 판단하지 못한 말: 2023년은?\n지금 한 말: 서울은?"
    assert res["request_type"] == "change" and res["question"] == "2023년 서울 출생아 수"
    assert talk.asked[-1] == "2023년 서울 출생아 수"
    assert talk.store[talk.sid][0]["pending"] is None


def test_restate_message_lists_unresolved_words_apart() -> None:
    from app.services.ask.followups import turn_restatement

    assert turn_restatement.restate_message([], "서울은?") == "서울은?"
    assert turn_restatement.restate_message(["2023년은?", "남자만"], "서울은?") == (
        "앞서 판단하지 못한 말: 2023년은?\n앞서 판단하지 못한 말: 남자만\n지금 한 말: 서울은?"
    )


def test_restate_answers_indicator_question_as_new_when_gemma_and_hcx_fail(
    talk: Talk, gemma_restate: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """두 모델이 모두 실패해도 지표를 말한 질문은 사용자 말 그대로 새 질문으로 답한다."""

    async def broken(question, system):
        raise RuntimeError("down")

    monkeypatch.setattr(s, "_follow_chat", broken)
    monkeypatch.setattr(s, "_chat", broken)
    talk.say("2024년 부산 출생아 수")
    res = talk.say("사망자 수는?")
    assert _has_step(res, "이어 묻기 판단", "실패")
    assert res["request_type"] == "new" and res["question"] == "사망자 수는?"
    assert talk.asked[-1] == "사망자 수는?"


def test_verify_restate_does_not_override_gemma_on_explicit_region_or_year() -> None:
    prior = {**BASE, "regions": ["부산"]}
    sentence = {"relation": "followup", "question": "2023년 부산 출생아 수"}
    assert s.verify_restate(sentence, prior, "2023년 서울은?") == (
        "followup",
        "2023년 부산 출생아 수",
        "",
    )


def _has_step(res: dict, stage: str, result: str) -> bool:
    return any(x["stage"] == stage and x["result"] == result for x in res["trace"]["flow"])


def test_follow_restate_call_failure_answers_as_new_question(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """복원 호출이 실패하면 짧은 이어 묻기는 앞 조건을 코드로 잇지도, 조회하지도 않고 되묻는다."""
    tried: list[str] = []

    async def broken(state, question, trace):
        tried.append(question)
        raise RuntimeError("HCX 42901")

    def no_inheritance(*args):
        pytest.fail("복원 실패 뒤 앞 조건을 이어받았습니다")

    monkeypatch.setattr(s, "restate", broken)
    talk.say("부산 출생아 최근 5년 보여 줘")
    monkeypatch.setattr(s, "inherit", no_inheritance)
    res = talk.say("2022년만", request_type="change", changes={"year": 2022})
    assert tried == ["2022년만"]
    assert _has_step(res, "이어 묻기 판단", "실패")
    assert not _has_step(res, "후속 질문", "연도 변경")
    assert res["request_type"] == "unclear"
    assert talk.extracted == []
    assert talk.asked == ["부산 출생아 최근 5년 보여 줘"]


def test_follow_restate_unreadable_answer_answers_as_new_question(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """복원 답을 읽지 못하면 지표를 말한 질문은 사용자 말 그대로 새 질문으로 답한다."""
    tried: list[str] = []

    async def prose(question, system):
        tried.append(question)
        return "죄송하지만 이해하지 못했습니다"

    monkeypatch.setattr(s, "_chat", prose)
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("사망자 수 알려줘")
    assert tried == ["사망자 수 알려줘"]
    assert _has_step(res, "이어 묻기 판단", "실패")
    assert res["request_type"] == "new"
    assert talk.extracted == []
    assert talk.asked == ["부산 출생아 최근 5년 보여 줘", "사망자 수 알려줘"]


def test_follow_restate_unclear_shows_fixed_sentence_not_llm_note(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """복원이 불분명하면 LLM 메모가 아니라 정해 둔 문장을 보여 준다."""

    async def unclear(question, system):
        return '{"relation": "unclear", "question": "", "why": "새 말이 불완전함"}'

    monkeypatch.setattr(s, "_chat", unclear)
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("더")
    assert res["request_type"] == "unclear"
    assert res["answer"].startswith(s.RESTATE_UNCLEAR)
    assert "새 말이 불완전함" not in res["answer"]
    assert talk.extracted == []


def test_follow_restate_unfilled_sentence_asks_back(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """복원한 문장이 비어 있으면 되묻는다."""

    async def unfilled(question, system):
        return '{"relation": "followup", "question": "", "why": "새로 언급한 대상이 없음"}'

    monkeypatch.setattr(s, "_chat", unfilled)
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("거기는 작년에 어땠어?")
    assert res["request_type"] == "unclear"
    assert res["answer"].startswith(s.RESTATE_UNCLEAR)
    assert talk.extracted == []


def test_follow_restate_failure_keeps_llm_raw_in_flow(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """실패해 기존 경로로 가도 LLM 이 낸 원문은 처리 흐름에 남는다 (무엇이 깨졌는지 보려고)."""

    async def prose(question, system):
        return "죄송하지만 이해하지 못했습니다"

    monkeypatch.setattr(s, "_chat", prose)
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("2022년만", request_type="change", changes={"year": 2022})
    steps = [x for x in res["trace"]["flow"] if x["stage"] == "이어 묻기 판단"]
    assert steps and steps[0]["result"] == "실패"
    assert "죄송하지만 이해하지 못했습니다" in steps[0]["detail"]


@pytest.fixture
def sure_on(monkeypatch: pytest.MonkeyPatch) -> list:
    """확실한 규칙을 먼저 쓰는 설정을 켜고 복원 호출을 기록만 하는 가짜로 바꾼다."""
    monkeypatch.setattr(s.get_settings(), "follow_restate", True)
    monkeypatch.setattr(s.get_settings(), "follow_sure_rules", True)
    called: list = []

    async def spy(state, question, trace):
        called.append(question)
        return {"relation": "new", "question": question, "why": "spy"}

    monkeypatch.setattr(s, "restate", spy)
    return called


def test_sure_rule_picks_only_trusted_rules_after_an_ok_answer() -> None:
    ok = {"last": {"status": "ok"}, "conditions": dict(BASE)}
    assert asyncio.run(s._sure_rule(ok, "서울은?")) == "지역만"
    assert asyncio.run(s._sure_rule(ok, "구성비로 보여줘")) is None
    assert asyncio.run(s._sure_rule(ok, "작년은?")) is None
    refused = {"last": {"status": "partial_match"}, "conditions": dict(BASE)}
    assert asyncio.run(s._sure_rule(refused, "서울은?")) is None


def test_sure_rules_skip_restate_for_region_only(talk: Talk, sure_on: list) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("서울은?")
    assert sure_on == []
    assert talk.answered[-1]["regions"] == ["서울"] and res["request_type"] == "change"
    steps = [x for x in res["trace"]["flow"] if x["stage"] == "이어 묻기 판단"]
    assert steps and steps[0]["result"] == "규칙"


def test_sure_rules_skip_restate_for_ratio_follow_up(talk: Talk, sure_on: list) -> None:
    talk.parsed = dict(ONE_PERSON)
    talk.say("2020년 서울 1인 가구 수는?")
    talk.say("그중 여성 비율은?", request_type="change", changes={"sex": "여"})
    assert sure_on == []
    assert talk.asked[-1] == "2020년 서울 1인 가구 중 여성 비율은?"


def test_sure_rules_leave_other_follow_ups_to_restate(talk: Talk, sure_on: list) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    talk.say("작년은?")
    assert sure_on == ["작년은?"]


def test_sure_rule_names_develop_follow_up_rules() -> None:
    ok = {"last": {"status": "ok"}, "conditions": dict(BASE)}
    ratio = {"last": {"status": "ok"}, "conditions": {**BASE, "indicator": qa.BIRTH_SEX_RATIO}}
    assert asyncio.run(s._sure_rule(ratio, "그럼 반대로는?")) == "출생성비 반대로"
    assert asyncio.run(s._sure_rule(ratio, "1,000명 기준으로는?")) == "출생성비 기준 인원"
    assert asyncio.run(s._sure_rule(ok, "반대로는?")) is None
    assert asyncio.run(s._sure_rule(ok, "2022년만")) == "연도만"
    assert asyncio.run(s._sure_rule(ok, "재작년까지 5년간은?")) == "끝 연도 기간"
    refused = {"last": {"status": "partial_match"}, "conditions": dict(ratio["conditions"])}
    assert asyncio.run(s._sure_rule(refused, "반대로는?")) is None


BIRTH_RATIO_2024 = {**BASE, "type": "value", "indicator": qa.BIRTH_SEX_RATIO, "regions": ["전국"],
                    "year": 2024, "start_year": None, "end_year": None}  # fmt: skip
BIRTHS_2024 = {**BASE, "type": "value", "year": 2024, "start_year": None, "end_year": None}
TREND_2021_2025 = {"type": "trend", "start_year": 2021, "end_year": 2025}


def _follow_up(monkeypatch: pytest.MonkeyPatch, sure: bool, parsed: dict, first: str,
               second: str, delta: dict) -> tuple[dict, dict, list]:  # fmt: skip
    """같은 두 턴을 확실한 규칙을 끈 채로 또는 켠 채로 돌린다.

    Returns:
        (계산 조건, 답, 복원 호출).
    """

    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 24)

    monkeypatch.setattr(s, "date", FixedDate)
    monkeypatch.setattr(s.timeref, "date", FixedDate)
    monkeypatch.setattr(s.get_settings(), "follow_restate", sure)
    monkeypatch.setattr(s.get_settings(), "follow_sure_rules", sure)
    called: list = []

    async def spy(state, question, trace):
        called.append(question)
        return {"relation": "new", "question": question, "why": "spy"}

    monkeypatch.setattr(s, "restate", spy)
    talk = Talk(monkeypatch)
    talk.parsed = dict(parsed)
    talk.say(first)
    res = talk.say(second, **delta)
    return talk.answered[-1], res, called


@pytest.mark.parametrize(
    ("parsed", "first", "second", "delta", "rule"),
    [
        (BIRTH_RATIO_2024, "2024년 전국 출생성비는?", "반대로는?", {}, "출생성비 반대로"),
        (BIRTH_RATIO_2024, "2024년 전국 출생성비는?", "1000명 기준으로는?", {},
         "출생성비 기준 인원"),
        (BIRTHS_2024, "2024년 부산 출생아 수", "2022년은?", {}, "연도만"),
        (BIRTHS_2024, "2024년 부산 출생아 수", "재작년까지 5년간은?",
         {"request_type": "change", "changes": TREND_2021_2025}, "끝 연도 기간"),
    ],
)  # fmt: skip
def test_sure_rules_run_develop_follow_up_rules_before_restate(
    monkeypatch: pytest.MonkeyPatch, parsed, first, second, delta, rule
) -> None:
    """확실한 규칙이 잡는 말은 복원을 부르지 않고 끈 때와 같이 계산한다."""
    off, off_res, off_called = _follow_up(monkeypatch, False, parsed, first, second, delta)
    sure, res, called = _follow_up(monkeypatch, True, parsed, first, second, delta)
    assert off_called == [] and called == []
    assert sure == off
    assert res["request_type"] == off_res["request_type"] == "change"
    assert _has_step(res, "이어 묻기 판단", "규칙")
    assert any(rule in x["detail"] for x in res["trace"]["flow"] if x["stage"] == "이어 묻기 판단")


def test_sure_rules_follow_up_results_match_expected_conditions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """확실한 규칙이 잡은 네 말이 맞는 조건으로 바뀐다.

    규칙을 끈 때와 같다는 것만으로는 둘 다 틀릴 수 있다.
    """
    reverse, *_ = _follow_up(monkeypatch, True, BIRTH_RATIO_2024, "출생성비", "반대로는?", {})
    assert reverse["indicator"] == qa.REVERSE_BIRTH_SEX_RATIO and reverse["year"] == 2024
    count, *_ = _follow_up(
        monkeypatch, True, BIRTH_RATIO_2024, "출생성비", "1000명 기준으로는?", {}
    )
    assert count["indicator"] == qa.BIRTH_SEX_RATIO and count["birth_ratio_base"] == 1000
    year, *_ = _follow_up(monkeypatch, True, BIRTHS_2024, "출생아", "2022년은?", {})
    assert year["year"] == 2022 and year["regions"] == ["부산"]
    change = {"request_type": "change", "changes": TREND_2021_2025}
    span, *_ = _follow_up(monkeypatch, True, BIRTHS_2024, "출생아", "재작년까지 5년간은?", change)
    assert span["type"] == "trend" and (span["start_year"], span["end_year"]) == (2020, 2024)
    assert span["regions"] == ["부산"]


def test_follow_llm_gemma_uses_gemma_client(monkeypatch: pytest.MonkeyPatch) -> None:
    """FOLLOW_LLM이 gemma면 복원에 HCX가 아니라 GemmaClient를 쓴다."""
    monkeypatch.setattr(s.get_settings(), "follow_llm", "gemma")
    sent: list = []

    class Fake:
        def __init__(self, **kw):
            pass

        async def chat(self, model, messages, **options):
            sent.append(messages)
            return type("R", (), {"content": '{"verdict": "ok"}'})()

    async def no_hcx(prompt, system):
        pytest.fail("FOLLOW_LLM=gemma 인데 HCX 를 불렀습니다")

    monkeypatch.setattr(s.search_llm, "GemmaClient", Fake)
    monkeypatch.setattr(s, "_chat", no_hcx)
    assert asyncio.run(s._follow_chat("대구는?", "SYS")) == '{"verdict": "ok"}'
    assert sent[0][0] == {"role": "system", "content": "SYS"}
    assert sent[0][1]["content"] == "대구는?"


@pytest.mark.parametrize("question", ["재작년까지 5년간은?", "2024년까지 최근 5년은?"])
def test_follow_up_keeps_user_specified_end_year(talk: Talk, monkeypatch, question):
    class FixedDate(date):
        @classmethod
        def today(cls):
            return cls(2026, 11, 24)

    monkeypatch.setattr(s, "date", FixedDate)
    monkeypatch.setattr(s.timeref, "date", FixedDate)
    talk.parsed = {
        **BASE,
        "type": "value",
        "regions": ["서울"],
        "year": 2025,
        "start_year": None,
        "end_year": None,
    }
    talk.say("서울 출생아 수")
    talk.fail_when = lambda p: bool((p.get("asked") or {}).get("recent"))
    result = talk.say(
        question,
        request_type="change",
        changes={"type": "trend", "start_year": 2021, "end_year": 2025},
    )
    assert result["status"] == "ok"
    assert [p["year"] for p in result["result"]["series"]] == list(range(2020, 2025))
    assert {"name": "기간", "value": "2020~2024년", "source": "user"} in result["applied"]


def test_verify_restate_does_not_repeat_recent_years(monkeypatch) -> None:
    monkeypatch.setattr(periods, "recent_years", lambda q: 10)
    cond = {"type": "trend", "indicator": "출생아 수", "regions": ["서울"]}
    rel, q, _ = s.verify_restate(
        {"relation": "followup", "question": "최근 10년간 서울 출생아 수 추이는?"},
        cond,
        "10년으로 늘려줘",
    )
    assert (rel, q) == ("followup", "최근 10년 서울 출생아 수 추이는?")


def test_other_subject_question_puts_previous_region_and_period(monkeypatch) -> None:
    monkeypatch.setattr(
        s.indicators,
        "resolve_region",
        lambda name: {"status": "ok" if name == "강남" else "unknown_region"},
    )
    value = {"type": "value", "indicator": "출생아 수", "regions": ["서울"], "year": 2025}
    assert s.other_subject_question("혼인도 알려줘", value) == "2025년 서울 혼인도 알려줘"
    rank = {"type": "rank", "indicator": "총인구", "level": "시군구", "sido": "경기도"}
    rank["year"] = 2025
    assert s.other_subject_question("이혼은?", rank) == "2025년 경기도 이혼은?"
    assert s.other_subject_question("강남은?", value) is None
    assert s.other_subject_question("사망자 수도 알려줘", value) is None
    assert s.other_subject_question("몇명이야?", value) is None


def test_inherit_judges_subject_by_what_was_said_alone() -> None:
    prev = {"type": "value", "indicator": "출생아 수", "regions": ["서울"], "year": 2025}
    parsed = {"type": "value", "regions": ["서울"], "year": 2025}
    p, _ = s.inherit(parsed, {}, prev, {}, "2025년 서울 혼인도 알려줘", "혼인도 알려줘")
    assert p.get("indicator") != "출생아 수" and p.get("term") == "혼인"


def test_parse_delta_reads_report() -> None:
    d = s.parse_delta('{"request_type": "report", "changes": {}, "chart": null, "unclear": null}')
    assert d["request_type"] == s.REPORT


def test_restate_report_needs_no_question() -> None:
    raw = '{"relation": "report", "question": "", "why": "지금까지 정리"}'
    r = s.parse_restate(raw)
    assert r["relation"] == s.REPORT
    assert s.restate_outcome(r, raw) == s.REPORT


REPORT_STATE = {
    "conditions": {"type": "value", "indicator": "출생아 수", "regions": ["서울"], "year": 2025},
    "sources": {},
    "last": {"status": "ok"},
}


async def _async(value):
    return value


def _scoped_turn(tid: int, indicator: str, region: str, period: str, headline: str) -> dict:
    figure = {"kind": "value", "indicator": indicator}
    figure["conditions"] = {"region": region, "period": period}
    response = {"reportable": True, "figure": figure, "summary": {"headline": headline}}
    return {"id": tid, "question": headline, "response": response}


SCOPED_TURNS = [
    _scoped_turn(31, "출생아 수", "서울", "2025년", "2025년 서울 출생아 수는 45,516명입니다."),
    _scoped_turn(32, "사망자 수", "서울", "2025년", "2025년 서울 사망자 수는 52,535명입니다."),
    _scoped_turn(33, "출생아 수", "부산", "2021~2025년", "부산 출생아 수는 5년 동안 줄었습니다."),
]


SCOPED_ASK = "지금까지 물어본 서울 사망자 수 정리해줘"


def test_scoped_talk_summary_lists_only_the_named_answers(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """범위를 말한 정리는 앞 답 가운데 그 답만 정리한다.

    가짜 사전을 써서 지표는 사망자 수이고, 로그인하지 않은 대화는 대화 상태의 요약 줄을 쓴다.
    """
    talk.user_id = None
    talk.say("부산 출생아 최근 5년 보여 줘")
    talk.say("서울은?")
    talk.store[talk.sid][0]["answered"] = ANSWERED
    asked_before = len(talk.asked)
    res = talk.say(SCOPED_ASK, request_type="new")
    assert res["request_type"] == s.SUMMARY and len(talk.asked) == asked_before
    assert res["answer"] == "2025년 서울 사망자 수"
    res = talk.say("지금까지 물어본 서울 출생아 수 정리해줘", request_type="new")
    assert res["request_type"] == s.NEW and len(talk.asked) == asked_before + 1


def test_logged_in_talk_summary_is_text_not_report(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """로그인해도 '정리'와 '요약'은 보고서가 아니라 차트 없는 글로 답한다."""
    talk.say("부산 출생아 최근 5년 보여 줘")
    talk.say("서울은?")
    talk.store[talk.sid][0]["answered"] = ANSWERED
    made: list = []
    monkeypatch.setattr(s.reports, "create", lambda *a, **k: made.append(1))
    res = talk.say(SCOPED_ASK, request_type="new")
    assert res["request_type"] == s.SUMMARY and res["answer"] == "2025년 서울 사망자 수"
    assert res.get("chart") is None and not res.get("report_ref") and made == []


def test_scatter_notice_when_last_result_has_no_chart() -> None:
    chart, answer = chart_views.redraw(None, "scatter", "ok")
    assert chart is None
    assert answer.startswith("산점도는 여러 지역(4곳 이상)의 두 지표를 함께 본 결과에만 씁니다.")
    assert "값이 하나" in answer and "최근 5년 추이" in answer


def test_report_choice_in_multi_turn_is_text_summary(monkeypatch) -> None:
    state = {
        **REPORT_STATE,
        "last": {"status": "ok", "answer": "2025년 서울 출생아 수는 1명입니다."},
        "history": ["2025년 서울 출생아 수는 1명입니다.", "2025년 부산 출생아 수는 2명입니다."],
        "recent": ["2025년 서울 출생아 수"],
    }
    monkeypatch.setattr(s, "_chat", lambda prompt, system: _async('{"request_type": "report"}'))
    made: list = []
    monkeypatch.setattr(s.reports, "create", lambda *a, **k: made.append(1))
    for q in ("앞에서 본 결과들 묶어서 정리해줘", "앞에서 본 결과들 묶어서 보고서로 만들어줘"):
        res, _, _ = asyncio.run(s._turn(state, q, None, 7))
        assert res["request_type"] == s.SUMMARY and res["chart"] is None
        assert "지금까지 본 내용 2가지" in res["answer"]
    assert made == []


def test_parse_requests_keeps_order_and_rejects_bad_items() -> None:
    raw = (
        '{"requests": [{"kind": "question", "text": "서울 출생아 수 구하고"},'
        ' {"kind": "summary", "text": "x"}, {"kind": "summary", "text": ""}]}'
    )
    assert s.parse_requests(raw) == [
        {"kind": "question", "text": "서울 출생아 수 구하고"},
        {"kind": "summary", "text": ""},
    ]
    assert s.parse_requests('{"requests": [{"kind": "chart", "text": "막대로"}]}') is None
    assert s.parse_requests('{"requests": [{"kind": "question", "text": ""}]}') is None
    assert s.parse_requests("모르겠음") is None


def test_talk_summary_words_lets_indicator_and_region_through() -> None:
    assert s.talk_summary_words("지금까지 요약해주고 서울 출생아 수도 구해줘")
    assert s.talk_summary_words("혼인 구하고 지금까지 정리해줘")
    assert not s.talk_summary_words("서울 출생아 수 알려줘")


def _talk_state() -> dict:
    return {
        **REPORT_STATE,
        "last": {"status": "ok", "answer": "2025년 서울 출생아 수는 1명입니다."},
        "history": ["2025년 서울 출생아 수는 1명입니다.", "2025년 부산 출생아 수는 2명입니다."],
    }


def test_talk_split_summary_then_question_answers_both(monkeypatch, ask_sessions) -> None:
    """정리와 새 질문을 함께 말하면 정리 글과 새 답을 모두 낸다."""
    asked: list[str] = []

    async def split(question, trace):
        return [{"kind": "summary", "text": ""}, {"kind": "question", "text": "혼인도 구해줘"}]

    real_turn = s._turn

    async def turn(state, question, selections=None, user_id=None):
        if s._talk_split_inner.get():
            asked.append(question)
            return {"status": "ok", "answer": "2025년 서울 혼인 건수는 3건입니다.",
                    "request_type": s.NEW, "trace": {}}, {}, None  # fmt: skip
        return await real_turn(state, question, selections, user_id)

    monkeypatch.setattr(s, "split_talk", split)
    monkeypatch.setattr(s, "_turn", turn)
    ask_sessions["sessions"]["talk"] = {**_talk_state(), "user_id": None}
    res = asyncio.run(s.handle("talk", "앞에서 본 거 정리해주고 혼인도 구해줘"))
    assert asked == ["혼인도 구해줘"]
    assert res["answer"].startswith("지금까지 본 내용 2가지")
    assert res["answer"].endswith("2025년 서울 혼인 건수는 3건입니다.")
    assert res["request_type"] == s.NEW and res["talk_summary"]["asked"] == "혼인도 구해줘"


def test_talk_split_question_first_keeps_spoken_order(monkeypatch, ask_sessions) -> None:
    async def split(question, trace):
        return [
            {"kind": "question", "text": "서울 출생아 수 구하고"},
            {"kind": "summary", "text": ""},
        ]

    real_turn = s._turn

    async def turn(state, question, selections=None, user_id=None):
        if s._talk_split_inner.get():
            return {"status": "ok", "answer": "새 답", "request_type": s.NEW, "trace": {}}, {}, None
        return await real_turn(state, question, selections, user_id)

    monkeypatch.setattr(s, "split_talk", split)
    monkeypatch.setattr(s, "_turn", turn)
    ask_sessions["sessions"]["talk"] = {**_talk_state(), "user_id": None}
    res = asyncio.run(s.handle("talk", "서울 출생아 수 구하고 지금까지 본 거 요약해줘"))
    assert res["answer"].startswith("새 답") and "지금까지 본 내용 2가지" in res["answer"]


def test_talk_summary_remains_after_new_question_refusal(monkeypatch, ask_sessions):
    from app.schemas.ask import AskResponse

    question = "지금까지 요약해주고 해운대동 혼인 건수도 구해줘"
    asked = "해운대동 혼인 건수 구해줘"
    summary = {"answer": "이전 대화 요약", "request_type": s.SUMMARY}
    real_turn = s._turn

    async def split(q, trace):
        return [{"kind": "summary", "text": ""}, {"kind": "question", "text": asked}]

    async def turn(state, q, selections=None, user_id=None):
        if s._talk_split_inner.get():
            assert q == asked
            return (
                {
                    "status": "unknown_region",
                    "answer": "임시 응답",
                    "request_type": s.NEW,
                    "result": {"status": "unknown_region", "region": "해운대동"},
                    "parsed": {},
                    "sources": [],
                },
                {},
                None,
            )
        return await real_turn(state, q, selections, user_id)

    async def attach(res, state, q, uid):
        assert q == asked
        res.pop("talk_summary")

    ask_sessions["sessions"]["talk"] = {**_talk_state(), "user_id": 7}
    monkeypatch.setattr(s, "_turn", turn)
    monkeypatch.setattr(s, "split_talk", split)
    monkeypatch.setattr(s, "_talk_summary", lambda *args: _async((summary, {}, None)))
    monkeypatch.setattr(s, "_attach_tables", attach)
    response = AskResponse.model_validate(asyncio.run(s.handle("talk", question, 7)))

    assert response.status == "no_region_level"
    assert response.answer.startswith("이전 대화 요약\n\n")
    assert "해운대동" in response.answer and "읍면동" in response.answer
    assert response.report_ref is None
    assert response.talk_summary.asked == asked


def test_talk_split_failure_with_indicator_keeps_the_old_path(monkeypatch) -> None:
    """말 나누기가 실패하면 지표나 지역이 있는 말은 요약으로 보지 않는다."""
    monkeypatch.setattr(s, "_chat", lambda prompt, system: _async('{"request_type": "new"}'))
    called = {}

    async def new(question, state, **kw):
        called["q"] = question
        return {"status": "ok", "answer": "x", "request_type": s.NEW, "trace": {}}, {}, None

    monkeypatch.setattr(s, "_new", new)
    asyncio.run(s._turn(_talk_state(), "지금까지 요약해주고 서울 출생아 수도 구해줘"))
    assert called.get("q") is not None


def test_talk_split_summary_only_follows_the_old_rule(monkeypatch) -> None:
    """말 나누기가 정리로만 읽어도 지표와 지역이 있는 말은 새 질문으로 본다."""

    async def split(question, trace):
        return [{"kind": "summary", "text": ""}]

    monkeypatch.setattr(s, "split_talk", split)
    monkeypatch.setattr(s, "_chat", lambda prompt, system: _async('{"request_type": "new"}'))
    called = {}

    async def new(question, state, **kw):
        called["q"] = question
        return {"status": "ok", "answer": "x", "request_type": s.NEW, "trace": {}}, {}, None

    monkeypatch.setattr(s, "_new", new)
    res, _, _ = asyncio.run(s._turn(_talk_state(), "서울 인구 전체 정리해줘"))
    assert called.get("q") is not None and res["request_type"] != s.SUMMARY


def _split(*names: str) -> dict:
    parts = [{"status": "ok", "indicator": n, "ranking": []} for n in names]
    return {"status": "ok", "result": {"status": "ok", "split_by": "indicator", "split": parts}}


def test_composite_rate_limit_is_not_replaced_by_the_dictionary_answer(monkeypatch) -> None:
    """복합 계산이 호출 제한에 걸리면 사전 답으로 바꾸지 않고 예외를 올린다.

    API가 잠시 뒤 다시 묻도록 429로 답한다.
    """
    from app.services.calculation import composite
    from app.services.llm.hcx_client import RATE_LIMIT_CODE, HcxError

    async def found(*args, **kwargs):
        return {}

    async def limited(*args, **kwargs):
        raise HcxError(RATE_LIMIT_CODE, "Too many requests", 429)

    monkeypatch.setattr(table_guide, "find_tables", found)
    monkeypatch.setattr(composite, "answer", limited)
    res = {"status": "ok", "parsed": {}, "trace": {}}
    with pytest.raises(HcxError):
        asyncio.run(s._composite("고령인구 비율이 전국보다 높은 시도는?", res, None))


def test_composite_answer_that_drops_an_indicator_keeps_the_dictionary() -> None:
    """복합 답이 물은 지표를 빠뜨리면 사전 답을 남긴다."""
    dictionary = _split("출생아 수", "사망자 수")
    last_step = {"status": "ok", "result": {"status": "ok", "indicator": "사망자 수"}}
    assert s._indicators_dropped_by(dictionary, last_step) == {"출생아 수"}


def test_composite_answer_with_a_new_measure_is_kept() -> None:
    """지표 사이를 계산한 복합 답('사망자 수 - 출생아 수')은 사전 답의 일부가 아니라 그대로 쓴다."""
    dictionary = _split("출생아 수", "사망자 수")
    computed = {"status": "ok", "result": {"status": "ok", "indicator": "사망자 수 - 출생아 수"}}
    assert s._indicators_dropped_by(dictionary, computed) == set()
    single = {"status": "ok", "result": {"status": "ok", "indicator": "출생아 수"}}
    assert s._indicators_dropped_by(single, single) == set()
    assert s._indicators_dropped_by(dictionary, _split("출생아 수", "사망자 수")) == set()


def test_asks_new_numbers() -> None:
    """지표나 연도를 말한 문장은 대화 보고서 요청으로 보지 않는다."""
    for said in ("서울 출생아 수 전체 정리해줘", "2023~2025년 정리해줘", "2023년 것도 정리해줘"):
        assert s.asks_new_numbers(said), said
    for said in ("지금까지 정리해줘", "지금까지 본 서울 자료 묶어줘", "물어본 것들 모아줘"):
        assert not s.asks_new_numbers(said), said


def _answered(indicator: str, region: str, period: str) -> dict:
    figure = {"indicator": indicator, "conditions": {"region": region, "period": period}}
    return {"line": f"{period} {region} {indicator}", "figure": figure}


ANSWERED = [
    _answered("사망자 수", "서울", "2025년"),
    _answered("출생아 수", "부산", "2021~2025년"),
]


def test_named_scope_is_a_summary_only_when_the_talk_has_that_answer() -> None:
    """범위를 말한 정리 요청은 그 답이 대화에 있을 때만 정리로 본다.

    없으면 새 통계를 묻는 말이다.
    """
    for said in ("지금까지 물어본 서울 사망자 수 정리해줘", "앞에서 본 2024년 출생아 수 정리해줘"):
        assert s.whole_talk_summary_request(said, ANSWERED), said
        assert not s.asks_new_numbers(said, ANSWERED), said
    for said in ("지금까지 물어본 서울 출생아 수 정리해줘", "지금까지 2019년 출생아 수 정리해줘"):
        assert not s.whole_talk_summary_request(said, ANSWERED), said
        assert s.asks_new_numbers(said, ANSWERED), said
    assert not s.asks_new_numbers("지금까지 물어본 서울 사망자 수를 보고서로 정리해줘", ANSWERED)


def _report_spy(monkeypatch: pytest.MonkeyPatch) -> list:
    called: list = []

    async def talk_summary(state, question):
        called.append(question)
        res = s._reuse(state, "요약", None, s.SUMMARY)
        return res, state["sources"], None

    async def no_split(question, trace):
        return None

    monkeypatch.setattr(s, "_talk_summary", talk_summary)
    monkeypatch.setattr(s, "split_talk", no_split)
    return called


def test_follow_up_naming_indicator_and_view_is_a_new_question(talk: Talk) -> None:
    """지표와 보는 방식을 함께 말한 후속 질문은 새 질문으로 읽는다.

    '시도별 출생아 수 순위는?'에 변경 추출이 지표만 바꿔도 앞 질문의 모양으로 답하지 않고, 지역과
    기간만 이어받는다.
    """
    talk.parsed = {**BASE, "type": "value", "start_year": None, "end_year": None, "year": 2025}
    talk.say("2025년 부산 인구")
    asked = len(talk.asked)
    talk.parsed = {**BASE, "type": "rank", "level": "시도", "regions": [], "year": None}
    res = talk.say(
        "시도별 출생아 수 순위는?", request_type="change", changes={"indicator": "출생아 수"}
    )
    assert talk.asked[asked:] == ["시도별 출생아 수 순위는?"]
    assert res["request_type"] == s.NEW
    asked = len(talk.asked)
    changes = {"indicator": "사망자 수", "type": "rank", "level": "시도"}
    res = talk.say("사망자 수 순위는?", request_type="change", changes=changes)
    assert talk.asked[asked:] == [] and res["request_type"] == s.CHANGE
    asked = len(talk.asked)
    res = talk.say("시도별 사망자 수 순위는?", request_type="change", changes=changes)
    assert talk.asked[asked:] == ["시도별 사망자 수 순위는?"]
    assert res["request_type"] == s.NEW


def test_report_pick_with_an_indicator_is_a_new_question(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """변경 추출이 보고서로 골라도 지표를 말한 문장은 새 질문으로 읽는다."""
    called = _report_spy(monkeypatch)
    talk.say("부산 출생아 최근 5년 보여 줘")
    res = talk.say("서울 전체 사망자 수 정리해줘", request_type="report")
    assert called == []
    assert res["request_type"] == s.NEW and talk.asked[-1] == "서울 전체 사망자 수 정리해줘"


def test_split_table_answer_follow_up_asks_each_measure() -> None:
    """표 경로로 지표마다 계산한 답의 이어 묻기는 지표마다 바뀐 조건으로 다시 찾는다."""
    spec = {"name": "개 보유 가구", "dynamic": True}
    measures = {
        "강아지 키우는 집": {**BASE, "type": "value", "regions": ["서울"], "dynamic_spec": spec},
        "고양이 키우는 집": {**BASE, "type": "value", "regions": ["서울"], "dynamic_spec": spec},
    }
    conditions = {**BASE, "indicators": list(measures), "measure_conditions": measures}
    asks = s.measure_questions(conditions)
    assert [name for name, _ in asks] == list(measures)
    assert all("서울" in asked and name in asked for name, asked in asks)
    plain = {
        **conditions,
        "measure_conditions": {k: {**v, "dynamic_spec": None} for k, v in measures.items()},
    }
    assert s.measure_questions(plain) == []


def test_follow_up_asks_dictionary_and_table_measures_apart() -> None:
    """사전 지표에 표에서 계산한 지표를 붙인 답도 지표마다 나눠 다시 묻는다.

    조건을 남기지 않은 지표는 답 전체의 조건으로 묻는다.
    """
    spec = {"name": "1인 가구 수", "dynamic": True}
    table = {**BASE, "type": "value", "regions": ["서울"], "dynamic_spec": spec}
    conditions = {
        **BASE,
        "type": "value",
        "regions": ["서울"],
        "indicators": ["출생아 수", "1인 가구 수"],
        "measure_conditions": {"1인 가구 수": table},
    }
    asks = s.measure_questions(conditions)
    assert [name for name, _ in asks] == ["출생아 수", "1인 가구 수"]
    assert all("서울" in asked and name in asked for name, asked in asks)


def test_also_asked_table_measure_is_asked_again_on_follow_up(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """사전 답에 표에서 계산한 지표를 붙이면 그 지표의 표 조건을 대화에 남긴다.

    칸 여러 개를 더한 표 계산은 함께 다시 계산하지 못해 이어 묻는 말('부산은?')이 지표마다 나눠 다시
    묻는다. 붙인 지표의 말은 사전에 없는 이름이어도 앞 지표(출생아 수)를 이어받지 않는다.
    """
    value = {**BASE, "type": "value", "year": 2020, "start_year": None, "end_year": None}
    talk.parsed = {
        **value,
        "indicator": "출생아 수",
        "grounded": False,
        "also_asked": "개 키우는 가구 수",
    }
    plain = talk._result

    def named(parsed, question=""):
        res = plain(parsed, question)
        if not parsed.get("indicator"):
            res["status"] = "unknown_indicator"
            res["result"] = {"status": "unknown_indicator"}
            return res
        region = (parsed.get("regions") or ["전국"])[0]
        res["result"].update(indicator=parsed["indicator"], region=region, year=2020)
        return res

    talk._result = named
    spec = {"name": "개 보유 가구", "fixed": {"type": "parts"}, "parts_op": {"op": "sum"}}
    one = {"indicator": "개 보유 가구", "region": "서울특별시", "year": 2020, "unit": "가구"}
    talk.cached = {
        "status": "ok",
        "answer": "개 보유 가구",
        "parsed": {**value, "indicator": "개 보유 가구", "dynamic_spec": spec},
        "result": {"status": "ok", "value": 7, **one, "method": "dynamic"},
        "sources": [],
        "trace": {},
    }
    res = talk.say("2020년 서울 출생아 수랑 개 키우는 가구 수 알려줘")
    assert res["result"]["split_by"] == "indicator"
    measures = talk.store[talk.sid][0]["conditions"]["measure_conditions"]
    assert list(measures) == ["출생아 수", "개 키우는 가구 수"]
    assert measures["개 키우는 가구 수"]["dynamic_spec"] == spec
    assert not measures["출생아 수"].get("dynamic_spec")

    async def ask(question, adjust=None):
        talk.asked.append(question)
        said = "출생아 수" if "출생아" in question else None
        parsed = {**value, "indicator": said, "regions": ["부산"]}
        return named(adjust(parsed) if adjust else parsed, question)

    monkeypatch.setattr(qa.service, "ask", ask)
    asked = len(talk.asked)
    res = talk.say("부산은?", request_type="change", changes={"regions": {"value": ["부산"]}})
    assert sorted(talk.asked[asked:]) == ["2020년 부산 개 키우는 가구 수", "2020년 부산 출생아 수"]
    names = [p.get("indicator") for p in res["result"]["split"]]
    assert names == ["출생아 수", "개 보유 가구"]
    measures = talk.store[talk.sid][0]["conditions"]["measure_conditions"]
    assert list(measures) == ["출생아 수", "개 키우는 가구 수"]
    assert measures["개 키우는 가구 수"]["dynamic_spec"] == spec


def test_lost_measures_are_table_measures_compute_cannot_redo() -> None:
    fits = {"name": "1인 가구 수", "fixed": {"sex": "계"}}
    parts = {"name": "개 보유 가구", "fixed": {"type": "parts"}}
    conditions = {
        "measure_conditions": {
            "출생아 수": {**BASE, "dynamic_spec": None},
            "1인 가구 수": {**BASE, "indicator": "1인 가구 수", "dynamic_spec": fits},
            "개 키우는 가구 수": {**BASE, "indicator": "개 보유 가구", "dynamic_spec": parts},
        }
    }
    assert s.lost_measures(conditions) == ["개 키우는 가구 수"]


def test_split_measure_follow_up_keeps_the_recent_period(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    talk.user_id = None
    value = {**BASE, "type": "value", "year": 2020, "start_year": None, "end_year": None}
    talk.parsed = value
    first = "2020년 부산 출생아 수"
    talk.say(first)
    table_measure = "개 보유 가구"
    table = {
        **value,
        "indicator": table_measure,
        "dynamic_spec": {"name": table_measure, "fixed": {"type": "parts"}},
    }
    measures = {"출생아 수": value, table_measure: table}
    talk.store[talk.sid][0]["conditions"].update(
        indicators=list(measures), measure_conditions=measures
    )

    async def ask(question, adjust=None):
        talk.asked.append(question)
        name = table_measure if table_measure in question else "출생아 수"
        parsed = {**BASE, "indicator": name, "year": 2025, "start_year": 2021, "end_year": 2025}
        res = talk._result(adjust(parsed) if adjust else parsed, question)
        res["result"]["sex"] = "계"
        return res

    monkeypatch.setattr(qa.service, "ask", ask)

    res = talk.say("최근 5년은?")

    assert res["status"] == "ok" and res["request_type"] == s.CHANGE
    assert res["parsed"]["type"] == "trend"
    assert talk.asked[1:] == ["최근 5년 부산 출생아 수 추이", "최근 5년 부산 개 보유 가구 추이"]
    assert [len(p["series"]) for p in res["result"]["split"]] == [5, 5]


def test_measure_question_does_not_inherit_the_previous_indicator() -> None:
    """지표마다 나눠 묻는 말은 앞 지표를 이어받지 않는다.

    사전에 없는 이름이어도 마찬가지며 지역과 기간은 이어받는다.
    """
    prev = {**BASE, "type": "value", "indicator": "출생아 수"}
    parsed = {"type": "value", "indicator": None, "term": None, "regions": [], "year": None}
    question = "개 키우는 가구 수"
    sources = ask_conditions.sources_of(question, parsed)
    p, _ = s.inherit(parsed, sources, prev, USER, question)
    assert p["indicator"] == "출생아 수"
    p, src = s.inherit(parsed, sources, prev, USER, question, subject="개 키우는 가구 수")
    assert p["indicator"] is None and src.get("indicator") != "inherited"
    assert p["regions"] == ["부산"]


def test_measure_questions_keep_the_rank_shape() -> None:
    """지표마다 나눠 다시 묻는 말에도 순위의 모양(단위 · 순서 · 개수)을 넣는다.

    넣지 않으면 '2024년 서울 강아지 키우는 집' 같은 값 질문으로 다시 계산한다.
    """
    spec = {"name": "개 보유 가구", "dynamic": True}
    rank = {**BASE, "type": "rank", "year": 2024, "start_year": None, "end_year": None,
            "level": "시도", "top": 3, "ascending": False, "dynamic_spec": spec}  # fmt: skip
    conditions = {
        **rank,
        "indicators": ["강아지 키우는 집", "고양이 키우는 집"],
        "measure_conditions": {"강아지 키우는 집": rank, "고양이 키우는 집": rank},
    }
    asks = dict(s.measure_questions(conditions))
    assert asks["강아지 키우는 집"] == "2024년 시도별 강아지 키우는 집 상위 3곳"
    low = {**rank, "level": "시군구", "sido": "경기도", "top": None, "ascending": True}
    assert (
        s.rank_question({**low, "indicator": "출생아 수"})
        == "2024년 경기도 시군구별 출생아 수 낮은 순으로 순위"
    )


def test_inherited_question_names_every_split_indicator() -> None:
    parsed = {
        "type": "value",
        "regions": ["서울"],
        "indicators": ["강아지 키우는 집", "고양이 키우는 집"],
    }
    assert s.inherited_question(parsed) == "서울 강아지 키우는 집과 고양이 키우는 집"


@pytest.mark.parametrize(
    ("before", "changes", "within", "sido"),
    [
        ({"level": "시군구", "within": "수원시"}, {"level": "시도"}, None, None),
        ({"level": "시군구", "sido": "경기도"}, {"level": "시도"}, None, None),
        ({"level": "시군구", "within": "수원시"}, {"level": "시군구"}, "수원시", None),
        ({"level": "시", "within": "수원시"}, {"level": "시군구"}, None, None),
        ({"level": "시", "sido": "경기도"}, {"level": "시군구"}, None, "경기도"),
        (
            {"level": "시군구", "sido": "경기도"},
            {"level": "시도", "sido": "경기도"},
            None,
            "경기도",
        ),
    ],
)
def test_level_change_clears_the_old_scope(before, changes, within, sido) -> None:
    """지역 단위를 바꾸면 앞 범위를 지운다.

    '수원시 구별' 뒤의 '시도별로는?'에 앞 범위가 남으면 수원시 구 순위가 다시 나온다.
    """
    base = {"type": "rank", "indicator": "총인구", "regions": [], "within": None, "sido": None}
    out, _ = ask_conditions.apply_changes({**base, **before}, changes)
    assert (out["level"], out["within"], out["sido"]) == (changes["level"], within, sido)


def test_report_agent_state_survives_a_refusal_turn() -> None:
    """보고서 제안과 보고서 번호가 답변 불가와 표 안내 뒤에도 남는다."""
    prev = {"turn_no": 3, "report_agent": {"declined": True, "offered": True, "report_id": 7}}
    refused = {"status": "out_of_scope", "result": {"status": "out_of_scope"}, "question": "q"}
    valued = {"status": "ok", "result": {"status": "ok", "value": 1}, "parsed": {}, "question": "q"}
    for res in (refused, valued):
        after = s.next_state(prev, "q", res, {})
        assert after["report_agent"]["declined"] is True and after["report_agent"]["report_id"] == 7
    assert "report_agent" not in s.next_state({"turn_no": 1}, "q", valued, {})


def test_follow_up_keeps_the_year_a_latest_annual_answer_used() -> None:
    """'최신'을 그해 연간 값으로 답했으면 이어 묻는 말도 그해로 (월 값으로 답했으면 최신 그대로)."""
    latest = {**BASE, "type": "rank", "year": None, "asked": {"latest": True}}
    annual = ask_conditions.effective(latest, {"status": "ok", "year": 2025, "ranking": []})
    assert annual["year"] == 2025 and annual["asked"]["latest"] is False
    monthly = ask_conditions.effective(
        latest, {"status": "ok", "year": 2026, "as_of": "2026년 10월 말"}
    )
    assert monthly["asked"]["latest"] is True


def test_unanswered_turn_after_a_rate_limit_asks_to_retry(talk: Talk, monkeypatch) -> None:
    """호출 제한 때문에 답을 내지 못했으면 잠시 뒤 다시 묻도록 알린다.

    답을 냈으면 그 답을 둔다.
    """
    from app.services.llm import llm_calls
    from app.services.llm.hcx_client import HcxError

    status = {"now": "partial_match"}

    async def turn(state, question, selections=None, user_id=None):
        limited = HcxError("42901", "Too many requests", 429, retry_after=38.0)
        llm_calls.record(
            llm="hcx", model="m", ms=1, options={}, attempts=1, waited_ms=0, error=limited
        )
        res = {"status": status["now"], "answer": "계산하지 못했습니다.", "request_type": s.NEW}
        return {**res, "parsed": {}, "result": {"status": status["now"]}, "trace": {}}, {}, None

    monkeypatch.setattr(s, "_turn", turn)
    with pytest.raises(HcxError) as raised:
        asyncio.run(s.handle(None, "2024년 출생아 수가 사망자 수보다 많은 시도는?"))
    assert raised.value.is_rate_limit and raised.value.retry_after == 38.0
    status["now"] = "ok"
    assert asyncio.run(s.handle(None, "서울 출생아 수"))["status"] == "ok"


def test_rate_limit_after_the_answer_does_not_replace_a_table_guide(
    talk: Talk, monkeypatch
) -> None:
    """답이 정해진 뒤의 단계(거절 사유 안내)만 호출 제한에 걸렸으면 통계표 안내 답을 그대로 둔다."""
    from app.services.llm import llm_calls
    from app.services.llm.hcx_client import HcxError

    async def turn(state, question, selections=None, user_id=None):
        with llm_calls.stage("refusal_reason"):
            limited = HcxError("42901", "Too many requests", 429, retry_after=38.0)
            llm_calls.record(
                llm="gemma", model="m", ms=1, options={}, attempts=1, waited_ms=0, error=limited
            )
        res = {"status": "tables", "answer": "통계표를 안내합니다", "request_type": s.NEW}
        return {**res, "parsed": {}, "result": {"status": "tables"}, "trace": {}}, {}, None

    monkeypatch.setattr(s, "_turn", turn)
    assert asyncio.run(s.handle(None, "인구총조사 통계표 알려줘"))["status"] == "tables"


def test_rate_limit_during_table_calculation_is_returned_if_still_unanswered(
    talk: Talk, monkeypatch
):
    from app.services.llm import llm_calls
    from app.services.llm.hcx_client import HcxError

    async def turn(*args):
        return {"status": "unknown_indicator", "request_type": s.NEW, "result": {}}, {}, None

    async def attach(res, *args):
        limited = HcxError("42901", "Too many requests", 429, retry_after=12.0)
        llm_calls.record(
            llm="hcx", model="m", ms=1, options={}, attempts=1, waited_ms=0, error=limited
        )
        res.update(status="tables", answer="통계표 안내", result={"status": "tables"})

    monkeypatch.setattr(s, "_turn", turn)
    monkeypatch.setattr(s, "_attach_tables", attach)
    with pytest.raises(HcxError) as raised:
        asyncio.run(s.handle(None, "저체중아 출생아 수"))
    assert raised.value.is_rate_limit and raised.value.retry_after == 12.0


def test_table_search_cannot_replace_a_pair_sum_failure_with_a_single_value(monkeypatch) -> None:
    pairs = [["서울", 2024], ["부산", 2025]]
    res = {
        "status": "missing_data",
        "request_type": s.NEW,
        "answer": "2025년 부산 자료가 없어 요청한 합계를 계산할 수 없습니다.",
        "parsed": {"pairs": pairs, "aggregate": "sum"},
        "result": {"status": "missing_data"},
    }

    async def find(*args):
        return {"status": "ok", "recommendations": [{"tbl_id": "TEST"}]}

    async def partial(*args):
        return {"status": "ok", "result": {"year": 2024, "region": "서울", "value": 100}}

    monkeypatch.setattr(table_guide, "find_tables", find)
    monkeypatch.setattr(dynamic_indicator, "compute_from_handoff", partial)
    assert asyncio.run(s._search_after(res, None, "서울과 부산의 합계", None))
    assert res["status"] == "missing_data" and "합계를 계산할 수 없습니다" in res["answer"]


def test_follow_up_naming_an_indicator_keeps_the_month(talk: Talk) -> None:
    """지표를 말한 후속 질문에서도 함께 말한 달을 지킨다."""
    talk.parsed = {**BASE, "type": "value", "start_year": None, "end_year": None, "year": 2025}
    talk.say("2025년 부산 인구")
    talk.say("출생아 수 3월은?", request_type="change", changes={"indicator": "출생아 수"})
    asked = talk.answered[-1]
    assert asked["indicator"] == "출생아 수" and asked["months_each"] == [[3, 3]]


def test_month_reply_changes_the_month_like_a_year_reply() -> None:
    """'12월은?' · '2026년 12월은?' · '상반기는?'은 달(과 연도)만 바꾸는 말이다.

    다른 말이 섞이면 규칙이 잡지 않는다 (변경 추출로).
    """
    assert periods.month_reply("12월은?") == {"months_each": [[12, 12]]}
    assert periods.month_reply("2026년 12월은?") == {"months_each": [[12, 12]], "year": 2026}
    assert periods.month_reply("상반기로 보여줘") == {"months_each": [[1, 6]]}
    assert periods.month_reply("8~10월은?") == {"months_each": [[8, 10]]}
    assert periods.month_reply("부산 12월은?") is None
    assert periods.month_reply("2020년은?") is None
    value = {**BASE, "type": "value", "start_year": None, "end_year": None, "year": 2026}
    c, changed = ask_conditions.apply_changes(
        {**value, "months_each": [[9, 9]], "asked": {"latest": True}},
        {"months_each": [[12, 12]]},
    )
    assert c["months_each"] == [[12, 12]] and c["year"] == 2026 and "period" in changed
    assert ask_conditions.period_text(c) == "2026년 12월"
    dated = {**value, "type": "value", "start_year": 2024, "end_year": 2025, "year": 2025,
             "months": [1, 3], "dated_months": True}  # fmt: skip
    c, _ = ask_conditions.apply_changes(dated, {"months_each": [[6, 6]]})
    assert c["type"] == "value" and (c["start_year"], c["end_year"], c["year"]) == (
        None,
        None,
        2025,
    )


def test_pairs_keep_through_follow_ups_that_do_not_change_region_or_period() -> None:
    """지역과 기간을 바꾸지 않는 후속 질문은 지역과 연도 묶음을 남긴다."""
    pairs = {
        **BASE,
        "type": "value",
        "start_year": None,
        "end_year": None,
        "year": 2025,
        "regions": ["서울", "부산"],
        "pairs": [["서울", 2020], ["부산", 2025]],
    }
    assert ask_conditions.period_text(pairs) == "2020년(서울) · 2025년(부산)"
    assert ask_conditions.apply_changes(pairs, {"sex": "남"})[0]["pairs"] == pairs["pairs"]
    assert "pairs" not in ask_conditions.apply_changes(pairs, {"year": 2023})[0]
    assert (
        "pairs"
        not in ask_conditions.apply_changes(pairs, {"regions": {"op": "set", "value": ["대구"]}})[0]
    )
    left = ask_conditions.apply_changes(pairs, {"regions": {"op": "remove", "value": ["부산"]}})[0]
    assert left["regions"] == ["서울"] and left["year"] == 2020 and "pairs" not in left
    more = ask_conditions.apply_changes(pairs, {"regions": {"op": "add", "value": ["대구"]}})[0]
    assert more["pairs"] == [["서울", 2020], ["부산", 2025], ["대구", 2025]]
    new = {**pairs, "indicator": "사망자 수", "regions": [], "year": None, "pairs": None}
    plain = {"indicator": "user", "regions": "default", "period": "default", "sex": "default"}
    p, src = s.inherit(new, plain, pairs, USER)
    assert p["pairs"] == pairs["pairs"] and p["type"] == "value"
    assert src["regions"] == src["period"] == "inherited"


def test_removing_a_region_preserves_different_months_of_the_same_year() -> None:
    pairs = [["서울", 2024, [3, 3]], ["부산", 2024, [5, 5]], ["대구", 2025, [1, 1]]]
    conditions = {
        **BASE,
        "type": "value",
        "start_year": None,
        "end_year": None,
        "regions": ["서울", "부산", "대구"],
        "pairs": pairs,
    }
    out, _ = ask_conditions.apply_changes(
        conditions, {"regions": {"op": "remove", "value": ["대구"]}}
    )
    assert out["year"] == 2024 and out["pairs"] == pairs[:2]
    assert ask_conditions.period_text(out) == "2024년 3월(서울) · 2024년 5월(부산)"


def test_full_ascending_rank_preserves_order_when_rebuilding_the_question() -> None:
    text = s.rank_question({"type": "rank", "indicator": "총인구", "ascending": True, "year": 2024})
    assert "낮은 순" in text and s.qa.ASCENDING.search(text)


@pytest.mark.parametrize("kind", ["rank", "trend"])
def test_rank_or_trend_follow_up_does_not_take_the_pairs(kind: str) -> None:
    """순위나 추이를 물은 후속 질문은 지역과 연도 묶음을 이어받지 않는다."""
    pairs = {
        **BASE,
        "type": "value",
        "start_year": None,
        "end_year": None,
        "year": 2025,
        "regions": ["서울", "부산"],
        "pairs": [["서울", 2020], ["부산", 2025]],
    }
    asked = {"type": kind, "indicator": "출생아 수", "regions": [], "year": None, "pairs": None}
    plain = {"indicator": "user", "regions": "default", "period": "default", "sex": "default"}
    p, _ = s.inherit(asked, plain, pairs, USER)
    assert p["type"] == kind and not p.get("pairs")
    changed, _ = ask_conditions.apply_changes(pairs, {"type": kind})
    assert changed["type"] == kind and "pairs" not in changed
    assert "pairs" not in ask_conditions.with_recent(pairs, set(), 5)[0]
    changed, _ = ask_conditions.apply_changes(pairs, {"indicator": "출생아 수", "level": "시군구"})
    assert "pairs" not in changed


def test_age_change_drops_the_birth_year() -> None:
    """연령을 바꾸면 앞 질문의 출생 연도를 버린다."""
    born = {"expr": "1990년생", "spans": [[1990, 1990]]}
    base = {"type": "value", "indicator": "총인구", "ages": [[33, 33]], "born": born}
    out, changed = ask_conditions.apply_changes(base, {"ages": [[20, 29]]})
    assert out["ages"] == [[20, 29]] and "born" not in out and "ages" in changed


def _gate_answer(talk: Talk, monkeypatch: pytest.MonkeyPatch, blocked_word: str) -> list:
    """사전 게이트 흉내: 넘겨받은 말에 사전 표가 담지 못한 낱말이 있으면 gate_reasons 를 단다."""
    seen: list = []

    async def answer(parsed, trace=None, question=""):
        seen.append((question, dict(parsed)))
        res = talk._result(parsed)
        if blocked_word in question:
            res["parsed"] = {**parsed, "grounded": False, "gate_reasons": ["사전 표에 없음"]}
        return res

    monkeypatch.setattr(qa.service, "answer", answer)
    spec = indicators.spec
    monkeypatch.setattr(
        indicators, "spec", lambda name: {"name": name} if name == "조이혼율" else spec(name)
    )
    return seen


def _after_table_path(talk: Talk) -> None:
    """앞 질문이 표 경로로 답했다: 조건에 근거 없음 · 게이트 사유 · 표 계산 명세가 남아 있다."""
    talk.say("2025년 외국인 아내와 이혼한 건 수")
    talk.store[talk.sid][0]["conditions"].update(
        grounded=False, gate_reasons=["질문의 '외국인'이 사전 지표 표의 칸에 없음"],
        dynamic_spec={"name": "외국인 아내 이혼 건수"},
    )  # fmt: skip
    talk.asked.clear()


def test_follow_up_swapped_to_a_dictionary_indicator_goes_through_the_dictionary_gate(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """바꾼 사전 지표가 조건을 담지 못하면 새 질문으로 다시 답한다."""
    _after_table_path(talk)
    seen = _gate_answer(talk, monkeypatch, "외국인")
    said = "전체 이혼 수 중 외국인 아내와 이혼한 수의 비율"
    res = talk.say(said, request_type="change", changes={"indicator": "조이혼율"})
    assert seen[0][0] == said
    assert talk.asked == [said] and res["request_type"] == s.NEW


def test_follow_up_dictionary_swap_that_passes_the_gate_stays_a_change(
    talk: Talk, monkeypatch: pytest.MonkeyPatch
) -> None:
    """앞 지표의 게이트 사유를 물려받아 넘기지 않는다: 바뀐 사전 지표로 게이트를 새로 본다."""
    _after_table_path(talk)
    seen = _gate_answer(talk, monkeypatch, "외국인")
    res = talk.say("조이혼율은?", request_type="change", changes={"indicator": "조이혼율"})
    assert res["request_type"] == s.CHANGE and talk.asked == []
    carried = seen[0][1]
    assert not {"grounded", "gate_reasons", "dynamic_spec"} & set(carried)


def _shape_turn(monkeypatch, kind: str, read: str | None) -> None:
    """표 검색이 처음 답을 모양이 없는 새 답으로 바꾸는 상황을 재현한다."""

    def line() -> dict:
        return {"type": "line", "series": [{"name": "부산", "points": []}]}

    async def turn(state, question, selections=None, user_id=None):
        res = {"status": "ok", "answer": "처음 답", "request_type": kind, "trace": {},
               "chart": line()}  # fmt: skip
        if read:
            res[s.CHART_READ] = read
        return res, {}, None

    async def attach_tables(res, state, question, user_id):
        kept = res.get("request_type")
        res.clear()
        res.update({"status": "ok", "answer": "다시 한 답", "trace": {}, "chart": line()})
        res["request_type"] = kept

    async def nothing(*args, **kwargs):
        return None

    monkeypatch.setattr(s, "_turn", turn)
    monkeypatch.setattr(s, "_attach_tables", attach_tables)
    monkeypatch.setattr(s.refusal, "finalize", nothing)


def test_asked_shape_survives_a_table_answer_replacement(monkeypatch, ask_sessions) -> None:
    """표 검색이 답을 바꿔도 질문이 말한 차트 모양으로 그린다."""
    _shape_turn(monkeypatch, s.NEW, None)
    res = asyncio.run(s.handle(None, "부산 출생아 수 최근 5년 막대그래프로"))
    assert res["answer"].startswith("다시 한 답") and res["chart"]["view"] == "bar"
    assert s.CHART_READ not in res


def test_change_shape_read_by_extraction_is_kept_to_the_end(monkeypatch, ask_sessions) -> None:
    """조건 변경에서 변경 추출이 읽은 모양('그래프로'처럼 정하지 않은 말)도 마지막 답에 붙인다."""
    _shape_turn(monkeypatch, s.CHANGE, "bar")
    res = asyncio.run(s.handle(None, "남자만 그래프로"))
    assert res["chart"]["view"] == "bar" and s.CHART_READ not in res


def test_no_joint_each_value_is_built_from_the_classified_parts(monkeypatch) -> None:
    """거절 사유 분류가 낸 두 질문을 각각 계산해 나란히 보인다."""
    values = {"등록외국인 수": 1604920, "미혼모 수": 20074}

    async def new(question, state, **_):
        result = {
            "status": "ok", "indicator": question, "kind": "count", "unit": "명",
            "value": values[question], "region": "전국", "year": 2025, "sex": "계",
            "source": "표", "basis": "기준", "tbl_id": "T", "url": None, "notes": [],
        }  # fmt: skip
        return {"status": "ok", "result": result, "parsed": {}}, {}, None

    monkeypatch.setattr(s, "_new", new)
    monkeypatch.setattr(indicators, "spec", lambda name: {"name": name} if name in values else None)
    res = {
        "status": "no_joint_table",
        "request_type": "new",
        "question": "외국인 미혼모 몇 명 있어?",
        "parsed": {},
        "trace": {"refusal_reason": {"code": "no_joint_table", "parts": list(values)}},
    }
    each = asyncio.run(s._each_instead(res, "외국인 미혼모 몇 명 있어?"))
    assert each["status"] == "ok" and each["request_type"] == "new"
    assert "그 수는 알 수 없습니다" in each["answer"].split("\n")[0]
    assert "1,604,920" in each["answer"] and "20,074" in each["answer"]
    res["trace"]["refusal_reason"]["parts"] = ["등록외국인 수"]
    assert asyncio.run(s._each_instead(res, "q")) is None


def test_unknown_town_goes_on_to_table_search() -> None:
    """지역 목록에 없는 읍면동('조치원읍')은 거절 전에 통계표 찾기까지 간다 (읍면동 표가 있다)."""
    town = {"status": "unknown_region", "request_type": s.NEW}
    assert s.searchable_after({**town, "parsed": {"regions": ["조치원읍"]}})
    assert s.searchable_after({**town, "parsed": {"regions": ["역삼1동"]}})
    assert not s.searchable_after({**town, "parsed": {"regions": ["가나다시"]}})
    assert not s._asks_town({"parsed": {"regions": ["부산 동구"]}})


@pytest.mark.parametrize(
    ("question", "view"),
    [
        ("누적 막대그래프로 보여줘", "stack"),
        ("쌓은 막대로 보여줘", "stack"),
        ("인구 피라미드로 보여줘", "pyramid"),
        ("묶음 막대그래프로 보여줘", "bar"),
        ("증감 막대로 보여줘", "change"),
    ],
)
def test_chart_request_tells_bar_kinds_apart(question, view) -> None:
    assert chart_views.chart_request(question) == view


def _pair_tables(monkeypatch: pytest.MonkeyPatch) -> list:
    def table(tbl_id: str, sex: str, family: str = "F1", target: str = "기타") -> dict:
        return {
            "tbl_id": tbl_id, "org_id": "110", "table_name": f"취득한 자-{target}({sex})",
            "family_id": family, "target": target, "edition": "2007~2015", "sex": sex,
        }  # fmt: skip

    tables = [
        table("OTHER", "남", family="F2"),
        table("ALL", "남", target="전체"),
        table("M", "남"),
        table("F", "여"),
    ]

    async def load_tables():
        return tables

    tried: list = []

    async def _try(tbl_id, org_id, question, parsed, trace, forced, slots=None):
        tried.append((tbl_id, question, forced, slots))
        return {"status": "ok", "parsed": parsed, "result": {"status": "ok", "value": 1}}, None

    monkeypatch.setattr(s.search, "load_tables", load_tables)
    monkeypatch.setattr(dynamic_indicator, "_try", _try)
    return tried


def _one_sex_conditions(sex: str, table: str = "F") -> dict:
    spec = {
        "name": "취득한 자 중 기타 수",
        "fixed": {"sex": "여"},
        "sources": [{"table": table, "item_id": "A6", "filters": {"c2_id": "T"}}],
    }
    return {
        **BASE, "type": "value", "indicator": spec["name"], "term": spec["name"],
        "year": 2015, "sex": sex, "dynamic_spec": spec,
    }  # fmt: skip


def test_other_sex_is_read_from_the_paired_table_with_the_same_cells(monkeypatch) -> None:
    tried = _pair_tables(monkeypatch)
    res = asyncio.run(s._other_sex_table(_one_sex_conditions("남"), {}))
    assert res["status"] == "ok"
    ((tbl_id, question, forced, slots),) = tried
    assert tbl_id == "M" and forced == {2: "T"}
    assert slots["table_sex"] == "남" and slots["table_target"] == "기타"
    assert "기타" not in question


@pytest.mark.parametrize(
    ("sex", "table"),
    [
        ("여", "F"),
        ("계", "F"),
        ("남", "NOT_LISTED"),
    ],
)
def test_other_sex_without_a_paired_table_goes_the_usual_way(monkeypatch, sex, table) -> None:
    tried = _pair_tables(monkeypatch)
    assert asyncio.run(s._other_sex_table(_one_sex_conditions(sex, table), {})) is None
    assert not tried


@pytest.mark.parametrize(
    "question",
    [
        "국적 취득한 외국인 통계 찾아줘",
        "국적 취득한 외국인 통계 보여줘",
        "기관 및 시설 이용 여부 통계",
        "성별 통근 통학지별 통근통학 인구 시군구 통계표 찾아줘",
        "사할린동포 자료 검색해줘",
    ],
)
def test_naming_other_statistics_does_not_inherit_the_previous_question(
    talk: Talk, question: str
) -> None:
    talk.say("부산 출생아 최근 5년 보여 줘")
    talk.parsed = {**BASE, "type": "value", "indicator": "", "term": "", "regions": []}
    res = talk.say(question)
    assert res["request_type"] == "new" and talk.extracted == []
    assert talk.asked[-1] == question
    assert not res["parsed"].get("indicator") and not res["parsed"].get("regions")
    assert "이어받았습니다" not in (res.get("notice") or "")


@pytest.mark.parametrize(
    "question",
    [
        "부산 통계 찾아줘",
        "작년 자료 찾아줘",
        "30대 여자 통계 찾아줘",
        "시도별 통계 보여줘",
        "출생아 수 통계 찾아줘",
        "서울도 통계 찾아줘",
        "다른 통계 찾아줘",
        "방금 본 통계 보여줘",
        "통계표 찾아줘",
        "여자는?",
    ],
)
def test_changing_a_condition_is_not_naming_other_statistics(question: str) -> None:
    assert not s.wants_other_statistics(question)


def test_dictionary_value_of_another_cell_does_not_beat_another_table() -> None:
    """다른 표가 조건을 바꿔 낸 값이라도, 묻지 않은 칸의 사전 값보다는 낫다."""
    changed = {"changed_condition": {"name": "연도", "from": "2022년", "to": "2015년"}}
    computed = {"status": "ok", "result": {"status": "ok", **changed}}
    res = {"status": "ok", "result": {"status": "ok", "value": 1}, "parsed": {}}
    assert s._exact_over_alternative(res, computed) is True
    assert s._exact_over_alternative({**res, "parsed": {"other_cell": True}}, computed) is False


SURVEY_SPEC = {
    "name": "이용 여부",
    "parts_op": {"op": "list", "survey": True},
    "sources": [{"table": "USE", "by_sex": {"계": {}, "남": {}, "여": {}}}],
}


def test_survey_answer_is_read_again_for_the_other_sex(monkeypatch) -> None:
    seen = []

    def parts_answer(parsed, spec, question):
        seen.append((parsed["sex"], question))
        return {"status": "ok", "answer": "값", "result": {"status": "ok"}}

    monkeypatch.setattr(dynamic_indicator, "parts_answer", parts_answer)
    conditions = {**BASE, "sex": "여", "dynamic_spec": SURVEY_SPEC}
    res = asyncio.run(s._survey_by_sex(conditions, "여자는?", {"k": 1}))
    assert res["answer"] == "값" and res["trace"] == {"k": 1}
    assert seen == [("여", "여자는?")]


@pytest.mark.parametrize(
    "spec",
    [
        None,
        {**SURVEY_SPEC, "parts_op": {"op": "list"}},
        {**SURVEY_SPEC, "sources": [{"table": "USE"}]},
    ],
)
def test_only_a_survey_with_both_sexes_is_read_by_sex(spec) -> None:
    conditions = {**BASE, "sex": "여", "dynamic_spec": spec}
    assert asyncio.run(s._survey_by_sex(conditions, "여자는?", {})) is None


def test_survey_answer_can_be_split_by_sex() -> None:
    state = {"conditions": {**BASE, "dynamic_spec": SURVEY_SPEC}, "last": {}}
    assert s.sex_view_changes("남녀로 나눠줘", state) == {"split_sex": True}


def test_chosen_table_is_computed_after_understanding_the_first_question(monkeypatch) -> None:
    """'… 통계 있어?'는 표만 찾아 질문 이해가 없다: 카드를 고르면 그때 원래 질문을 이해한다."""
    asked = []

    async def understand(question):
        asked.append(question)
        return {"type": "parse_error"} if question == "??" else {"type": "value"}

    monkeypatch.setattr(s.qa.understanding, "understand", understand)
    pending = {"missing": "table", "original_question": "국적 취득한 외국인 통계 있어?"}
    filled = asyncio.run(s._with_understanding(pending))
    assert filled["parsed"] == {"type": "value"} and "parsed" not in pending
    assert asyncio.run(s._with_understanding(filled)) is filled
    failed = {**pending, "original_question": "??"}
    assert asyncio.run(s._with_understanding(failed)) is failed
    assert asyncio.run(s._with_understanding(None)) is None
    assert asked == ["국적 취득한 외국인 통계 있어?", "??"]


@pytest.mark.parametrize(
    ("question", "other"),
    [
        ("2025년 통학 인구", True),
        ("통학 인구는?", True),
        ("2025년 통근 인구", False),
        ("서울은?", False),
        ("2020년은?", False),
        ("통학 인구도 같이", False),
        ("아무말 대잔치", False),
    ],
)
def test_question_naming_other_statistics_is_not_unclear(question, other) -> None:
    conditions = {**BASE, "indicator": "통근 인구(12세 이상) 수", "term": "통근 인구"}
    assert s.names_other_statistics(question, conditions) is other


def _dictionary(monkeypatch) -> None:
    known = {"총인구", "귀화자 수"}
    monkeypatch.setattr(indicators, "spec", lambda n: {"name": n} if n in known else None)
    monkeypatch.setattr(indicators, "find_regions", lambda text: ["전국"] * ("전국" in text))


@pytest.mark.parametrize(
    ("question", "parsed", "kept"),
    [
        ("통학 인구는?", {"indicator": "총인구", "grounded": False}, ("", "통학 인구")),
        (
            "2022년 전국 혼인 귀화자 수",
            {"indicator": "귀화자 수", "grounded": False},
            ("", "혼인 귀화자 수"),
        ),
        ("2025년 서울 인구", {"indicator": "총인구", "grounded": True}, ("총인구", None)),
        ("통학 인구는?", {"indicator": "통학 인구", "grounded": False}, ("통학 인구", None)),
    ],
)
def test_uncomputed_question_is_kept_by_the_name_it_said(
    monkeypatch, question, parsed, kept
) -> None:
    _dictionary(monkeypatch)
    got = s.asked_by_name(question, parsed)
    assert (got["indicator"], got.get("term")) == kept


@pytest.mark.parametrize("status", ["tables", "partial_match"])
def test_follow_up_of_an_uncomputed_question_does_not_use_the_dictionary(
    monkeypatch, status
) -> None:
    _dictionary(monkeypatch)
    parsed = {**BASE, "type": "value", "indicator": "귀화자 수", "grounded": False}
    res = {
        "status": status,
        "request_type": s.NEW,
        "question": "2022년 전국 혼인 귀화자 수",
        "parsed": {**parsed, "gate_reasons": ["다른 칸"], "year": 2022},
        "answer": "표 안내",
        "result": {"status": status},
    }
    conditions = s.next_state(None, res["question"], res, {})["conditions"]
    assert conditions["term"] == "혼인 귀화자 수" and not conditions["indicator"]
    assert conditions["year"] == 2022 and not conditions.get("gate_reasons")


@pytest.mark.parametrize(
    ("question", "sex"),
    [
        ("여자는?", "여"),
        ("그럼 남성만 보여줘", "남"),
        ("남녀 비교해줘", None),
        ("여자 인구는?", None),
    ],
)
def test_sex_only_reply(question, sex) -> None:
    assert s.sex_only_changes(question, {"type": "value"}) == ({"sex": sex} if sex else None)
    assert s.sex_only_changes(question, {}) is None


def test_asking_one_of_two_joined_is_a_new_question(talk: Talk) -> None:
    joined = "통근·통학 인구(12세 이상) 수"
    talk.parsed = {**BASE, "type": "value", "indicator": joined, "term": joined}
    talk.say("2025년 통근통학 인구")

    def moved(question: str, region: str) -> str:
        changes = {"regions": {"op": "set", "value": [region]}, "indicator": joined}
        return talk.say(question, request_type="change", changes=changes)["request_type"]

    assert moved("대전 통근 통학 인구", "대전") == "change"
    assert moved("대구 통근하는 사람 수", "대구") == "new"


def test_naming_other_statistics_is_asked_anew_even_if_unclear(talk: Talk) -> None:
    talk.parsed = {**BASE, "type": "value", "indicator": "통근 인구 수", "term": "통근 인구"}
    talk.say("2025년 통근 인구")
    unclear = {"request_type": "unclear", "unclear": "지원 지표 목록에 없습니다"}
    assert talk.say("2025년 통학 인구", **unclear)["request_type"] == "new"
    assert talk.say("그거 좀", **unclear)["request_type"] == "unclear"


def _clarify_llm(monkeypatch: pytest.MonkeyPatch, answer: str) -> list[tuple[str, str]]:
    """되묻기 답 다시 쓰기 LLM(HCX 자리)을 answer로 고정하고 받은 (답, 프롬프트)를 모은다."""
    asked: list[tuple[str, str]] = []

    async def hcx(question, system):
        asked.append((question, system))
        return answer

    monkeypatch.setattr(s, "_follow_chat", hcx)
    return asked


def test_typed_clarification_reply_is_rewritten_with_original_question(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """되물은 말에 직접 쓴 답은 원래 질문 · 되물은 말과 합쳐 LLM이 완전한 질문으로 다시 쓴다."""
    llm = _clarify_llm(
        monkeypatch, '{"relation":"reply","question":"2020년부터 강남구 출생아 수","why":"지역"}'
    )
    assert talk.say("우리 동네 출생아 수")["status"] == "clarify_question"
    res = talk.say("강남구, 2020년부터")
    assert [q for q, _ in llm] == ["강남구, 2020년부터"]
    assert "우리 동네 출생아 수" in llm[0][1] and "어느 지역" in llm[0][1]
    assert res["request_type"] == "reply" and res["question"] == "2020년부터 강남구 출생아 수"
    assert talk.asked[-1] == "2020년부터 강남구 출생아 수"
    assert _has_step(res, "되묻기 답", "reply")


def test_clicked_clarification_option_skips_llm(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def no_llm(question, system):
        pytest.fail("선택지를 눌러 고른 답을 LLM에 보냈습니다")

    monkeypatch.setattr(s, "_follow_chat", no_llm)
    assert talk.say("7개 광역시 출생아 수 비교")["clarification"]["kind"] == "metro_count"
    pick = {"clarification_kind": "metro_count", "clarification_value": "서울 + 6개 광역시"}
    res = talk.say("서울 + 6개 광역시", selections=pick)
    assert res["request_type"] == "reply" and "서울과 6대 광역시" in talk.asked[-1]


def test_clarification_reply_llm_new_answers_users_words(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clarify_llm(monkeypatch, '{"relation":"new","question":"전국 혼인 건수","why":"새 질문"}')
    talk.say("우리 동네 출생아 수")
    res = talk.say("전국 혼인 건수", request_type="new")
    assert res["status"] != "clarify_question"
    assert res["question"] == "전국 혼인 건수" and talk.asked[-1] == "전국 혼인 건수"


def test_clarification_reply_llm_unclear_asks_again(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    _clarify_llm(monkeypatch, '{"relation":"unclear","question":"","why":"답 아님"}')
    talk.say("우리 동네 출생아 수")
    res = talk.say("서울이요")
    assert res["status"] == "clarify_question" and res["question"] == "우리 동네 출생아 수"
    assert talk.asked == []


def test_clarification_reply_falls_back_to_code_merge_when_llm_fails(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def broken(question, system):
        raise RuntimeError("HCX 42901")

    monkeypatch.setattr(s, "_follow_chat", broken)
    talk.say("2024년 우리 동네 출생아 수")
    talk.parsed = {**BASE, "regions": ["서울"]}
    res = talk.say("서울이요")
    assert _has_step(res, "되묻기 답", "실패 → 코드 규칙으로")
    assert res["request_type"] == "reply" and talk.asked[-1] == "2024년 서울 출생아 수"


def test_year_clarification_reply_is_rewritten_by_llm(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    llm = _clarify_llm(
        monkeypatch, '{"relation":"reply","question":"2000년과 2024년 인구수 비교해줘"}'
    )
    assert talk.say("과거와 최근 인구수 비교해줘")["status"] == "missing_year"
    res = talk.say("2000년이랑 2024년")
    assert "과거와 최근 인구수 비교해줘" in llm[0][1]
    assert res["request_type"] == "reply" and res["question"] == "2000년과 2024년 인구수 비교해줘"
    assert res["status"] == "ok" and talk.extracted == []


def test_rewritten_clarification_reply_does_not_inherit_earlier_conditions(
    talk: Talk, restate_on: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LLM이 다시 쓴 되묻기 답은 되묻기 전 대화의 연도 · 지역을 잇지 않는다."""
    _clarify_llm(monkeypatch, '{"relation":"reply","question":"강남구 출생아 수"}')
    talk.say("2020년 부산 출생아 수")

    def no_inheritance(*args):
        pytest.fail("되묻기 답을 다시 쓴 질문에 앞 조건을 이어받았습니다")

    monkeypatch.setattr(s, "inherit", no_inheritance)
    talk.say("우리 동네 출생아 수")
    res = talk.say("강남구")
    assert res["request_type"] == "reply" and talk.asked[-1] == "강남구 출생아 수"
