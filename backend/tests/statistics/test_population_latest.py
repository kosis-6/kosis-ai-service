import pytest

from app.services import qa
from app.services.presentation import charts
from app.services.statistics import indicators, population_latest

pytestmark = pytest.mark.needs_data

ROWS = [
    {"PRD_DE": "202610", "C2_NM": "계", "DT": "9274392"},
    {"PRD_DE": "202610", "C2_NM": "0세", "DT": "49818"},
    {"PRD_DE": "202610", "C2_NM": "14세", "DT": "50000"},
    {"PRD_DE": "202610", "C2_NM": "15세", "DT": "60000"},
    {"PRD_DE": "202610", "C2_NM": "65세", "DT": "70000"},
    {"PRD_DE": "202610", "C2_NM": "100세 이상", "DT": "1504"},
]


def test_parse_latest_month() -> None:
    comp = population_latest._parse(ROWS)
    assert (comp["year"], comp["month"], comp["total"]) == (2026, 10, 9274392)
    assert comp["young"] == 49818 + 50000 and comp["working"] == 60000
    assert comp["old"] == 70000 + 1504
    assert population_latest.band(comp, 20, 29) is None
    assert population_latest._parse([]) is None


def test_fetch_failure_is_cached_as_none(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def boom(code, item, period=None):
        calls.append(code)
        raise RuntimeError("40: 호출 초과 (https://x?apiKey=SECRET)")

    monkeypatch.undo()
    monkeypatch.setattr(population_latest, "_fetch_month", boom)
    monkeypatch.setattr(population_latest, "_cache", {})
    assert population_latest.components("11") is None
    assert population_latest.components("11") is None
    assert calls == ["11"]


def test_many_regions_are_fetched_in_chunks(monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def fetch(codes, item, period=None):
        calls.append(codes)
        return [{**r, "C1": c} for c in codes.split("+") if c != "99" for r in ROWS]

    monkeypatch.undo()
    monkeypatch.setattr(population_latest, "_fetch_month", fetch)
    monkeypatch.setattr(population_latest, "_cache", {})
    monkeypatch.setattr(population_latest, "CHUNK", 2)
    got = population_latest.components_many(["11", "26", "27", "99"])
    assert calls == ["11+26", "27+99"] and set(got) == {"11", "26", "27"}
    population_latest.components_many(["11", "26", "99"])
    assert len(calls) == 2


@pytest.fixture
def october(monkeypatch: pytest.MonkeyPatch) -> dict:
    hi = indicators._data_years()[1]
    comp = population_latest._parse([{**r, "PRD_DE": f"{hi + 1}10"} for r in ROWS])
    monkeypatch.setattr(
        population_latest,
        "components_many",
        lambda codes, sex="계", period=None: dict.fromkeys(codes, comp),
    )
    return comp


def test_next_year_is_answered_with_latest_month(october: dict) -> None:
    year = october["year"]
    r = indicators.value("총인구", "서울", year)
    assert r["status"] == "ok" and r["value"] == 9274392
    assert r["tbl_id"] == "DT_1B04006" and "DT_1BPB002" not in r["url"]
    assert r["as_of"] == f"{year}년 10월 말" and "월별" in r["basis"]
    assert qa.summary(r).startswith(f"{year}년 10월 말 서울특별시의 총인구는 9,274,392명")


def test_latest_month_keeps_region_validity_check(october: dict) -> None:
    year = october["year"]
    r = indicators.trend("총인구", "대구 군위군", 2020, year)
    assert r["status"] == "region_not_in_year" and "2023년부터" in r["reason"]


def test_without_latest_month_projection_is_kept() -> None:
    year = indicators._data_years()[1] + 1
    r = indicators.value("총인구", "서울", year)
    assert r["status"] == "out_of_range"


def test_recent_question_uses_latest_month(october: dict) -> None:
    q = qa.correct(
        "최근 서울 인구수 알려줘",
        {"type": "value", "indicator": "총인구", "regions": ["서울"], "year": 2025, "sex": "계"},
    )
    assert q["asked"]["latest"] is True
    r = qa.compute(q)
    assert r["year"] == october["year"] and r["value"] == 9274392
    assert "latest" not in qa.correct("최근 5년 서울 인구", {"type": "trend"}).get("asked", {})
    assert "latest" not in qa.correct("2024년 서울 인구", {"type": "value"}).get("asked", {})


def test_rank_with_latest_month(october: dict) -> None:
    r = indicators.rank("총인구", october["year"], "시도", top=3)
    assert r["status"] == "ok" and r["as_of"] == f"{october['year']}년 10월 말"
    assert r["total_regions"] == 16 and r["ranking"][0]["value"] == 9274392
    every = indicators.rank("총인구", october["year"], "시도")["ranking"]
    assert "전남광주통합특별시" in [i["region"] for i in every]
    assert qa.summary(r).startswith(f"{october['year']}년 10월 말")
    assert charts.build(r)["title"].startswith(f"{october['year']}년 10월 말 총인구")


def test_latest_month_rank_notes_regions_it_could_not_get(monkeypatch: pytest.MonkeyPatch) -> None:
    hi = indicators._data_years()[1]
    comp = population_latest._parse([{**r, "PRD_DE": f"{hi + 1}10"} for r in ROWS])
    monkeypatch.setattr(
        population_latest,
        "components_many",
        lambda codes, sex="계", period=None: {c: comp for c in codes if c != "11"},
    )
    r = indicators.rank("총인구", hi + 1, "시도")
    assert r["status"] == "ok" and "서울특별시" not in [i["region"] for i in r["ranking"]]
    assert any("순위에서 빠졌습니다" in n and "서울특별시" in n for n in r["notes"])


def test_composition_with_latest_month(october: dict) -> None:
    r = indicators.composition("서울", october["year"], "age")
    assert r["status"] == "ok" and r["as_of"] == f"{october['year']}년 10월 말"
    assert [p["count"] for p in r["parts"]] == [99818, 60000, 71504]


def test_recent_rank_and_composition_use_latest_month(october: dict) -> None:
    rank = qa.correct(
        "현재 서울 구별 인구 순위",
        {"type": "rank", "indicator": "총인구", "regions": ["서울"], "year": 2025, "sex": "계"},
    )
    assert qa.compute(rank)["year"] == october["year"]
    rank = qa.correct(
        "현재 시도별 인구 순위", {"type": "rank", "indicator": "총인구", "year": 2025, "sex": "계"}
    )
    assert qa.compute(rank)["year"] == indicators._data_years()[1]
    comp = qa.correct(
        "현재 서울 인구의 연령대별 구성비",
        {"type": "composition", "indicator": "총인구", "regions": ["서울"], "year": 2025},
    )
    assert qa.compute(comp)["year"] == october["year"]


def test_year_already_passed_uses_december(monkeypatch: pytest.MonkeyPatch) -> None:
    hi = indicators._data_years()[1]
    jan = population_latest._parse([{**r, "PRD_DE": f"{hi + 2}01"} for r in ROWS])
    dec = population_latest._parse([{**r, "PRD_DE": f"{hi + 1}12"} for r in ROWS])
    asked = []

    def many(codes, sex="계", period=None):
        asked.append(period)
        return dict.fromkeys(codes, dec if period else jan)

    monkeypatch.setattr(population_latest, "components_many", many)
    r = indicators.value("총인구", "서울", hi + 1)
    assert r["status"] == "ok" and r["as_of"] == f"{hi + 1}년 12월 말"
    assert f"{hi + 1}12" in asked


@pytest.fixture
def march(monkeypatch: pytest.MonkeyPatch) -> list:
    """수집한 해의 3월 말 월별 인구만 있는 KOSIS"""
    hi = indicators._data_years()[1]
    comp = population_latest._parse([{**r, "PRD_DE": f"{hi}03"} for r in ROWS])
    asked = []

    def many(codes, sex="계", period=None):
        asked.append(period)
        return dict.fromkeys(codes, comp) if period == f"{hi}03" else {}

    monkeypatch.setattr(population_latest, "components_many", many)
    return asked


def test_asked_month_is_that_month_end_value(march: list) -> None:
    """'2025년 서울 인구' 뒤 '3월은?': 수집본은 연간(12월 말)이라도 그달 말 값을 KOSIS 월별
    자료로 받아 답한다 (연간 값을 3월 값처럼 적지 않는다)"""
    hi = indicators._data_years()[1]
    base = {"type": "value", "indicator": "총인구", "regions": ["서울"], "year": hi, "sex": "계"}
    for extra in ({"months_each": [[3, 3]]}, {"months": [3, 3]}):
        r = qa.compute({**base, **extra})
        assert r["status"] == "ok" and r["value"] == 9274392
        assert r["as_of"] == f"{hi}년 3월 말" and not any("연간 값" in n for n in r["notes"])
        assert qa.summary(r).startswith(f"{hi}년 3월 말 서울특별시의 총인구는 9,274,392명")
    assert f"{hi}03" in march


def test_asked_month_rank_and_ratio(march: list) -> None:
    hi = indicators._data_years()[1]
    r = qa.compute({"type": "rank", "indicator": "총인구", "year": hi, "sex": "계",
                    "months_each": [[3, 3]]})  # fmt: skip
    assert r["status"] == "ok" and r["as_of"] == f"{hi}년 3월 말"
    assert r["ranking"][0]["value"] == 9274392
    old = qa.compute({"type": "value", "indicator": "고령인구 비율", "regions": ["서울"],
                      "year": hi, "sex": "계", "months_each": [[3, 3]]})  # fmt: skip
    assert old["as_of"] == f"{hi}년 3월 말" and old["value"] == round(71504 / 9274392 * 100, 2)


def test_cross_year_months_and_annual_only_parts_stay_annual(march: list) -> None:
    """인구는 한 시점의 값이라 해를 넘는 연월 범위('2024년 11월~2025년 2월')를 더하지 않는다.
    세대수처럼 연간 자료만 있는 값을 쓰는 지표는 그달 인구와 섞지 않는다. 둘 다 연간 값이다"""
    hi = indicators._data_years()[1]
    base = {"type": "value", "regions": ["서울"], "year": hi, "sex": "계"}
    spread = qa.compute({**base, "indicator": "총인구", "months": [11, 2],
                         "start_year": hi - 1, "end_year": hi})  # fmt: skip
    assert not spread.get("as_of") and spread["value"] != 9274392
    assert any("여러 달(11~2월)을 더할 수 없어" in n for n in spread["notes"])
    homes = qa.compute({**base, "indicator": "세대당 인구", "months_each": [[3, 3]]})
    assert homes["status"] == "ok" and not homes.get("as_of")
    assert any("그달 월별 자료가 없어" in n for n in homes["notes"])


def test_asked_month_not_yet_published_is_out_of_range(march: list) -> None:
    hi = indicators._data_years()[1]
    r = qa.compute({"type": "value", "indicator": "총인구", "regions": ["서울"], "year": hi + 1,
                    "sex": "계", "months_each": [[3, 3]]})  # fmt: skip
    assert r["status"] == "out_of_range"


@pytest.mark.parametrize("question", ["2025년 3월 서울 인구", "2025년 3월 말 서울 인구"])
def test_first_question_with_a_month_uses_that_month(march: list, question: str) -> None:
    """첫 질문의 달('2025년 3월 서울 인구' · '3월 말')도 그달 말 인구다 (연간 값이 아니다)"""
    hi = indicators._data_years()[1]
    parsed = {"type": "value", "indicator": "총인구", "regions": ["서울"], "year": hi, "sex": "계"}
    q = qa.correct(question.replace("2025", str(hi)), parsed)
    assert q["months_each"] == [[3, 3]]
    r = qa.compute(q)
    assert r["as_of"] == f"{hi}년 3월 말" and r["value"] == 9274392


@pytest.mark.parametrize(
    "question", ["2025년 1~3월 서울 인구", "2025년 1월부터 2025년 3월까지 서울 인구"]
)
def test_month_range_of_population_is_each_month_end(march: list, question: str) -> None:
    """인구는 한 시점의 값이라 달 범위를 더하지 않는다: 달마다 그달 말 값 (받은 달만 값)"""
    hi = indicators._data_years()[1]
    parsed = {"type": "value", "indicator": "총인구", "regions": ["서울"], "year": hi, "sex": "계"}
    q = qa.correct(question.replace("2025", str(hi)), parsed)
    assert q["months_each"] == [[1, 1], [2, 2], [3, 3]] and not q.get("months")
    r = qa.compute(q)
    leaves = [x for x in qa._leaves(r) if x.get("as_of")]
    assert [x["as_of"] for x in leaves] == [f"{hi}년 3월 말"] and leaves[0]["value"] == 9274392


def test_month_range_follow_up_is_each_month_end(march: list) -> None:
    """이어 묻기('1~3월은?')는 보정을 거치지 않고 달 범위를 붙인다: 계산에서 달마다 나눈다"""
    hi = indicators._data_years()[1]
    q = {"type": "value", "indicator": "총인구", "regions": ["서울"], "year": hi, "sex": "계",
         "months_each": [[1, 3]]}  # fmt: skip
    r = qa.compute(q)
    assert [x.get("as_of") for x in qa._leaves(r)][-1] == f"{hi}년 3월 말"
    assert not any("여러 달" in n for x in qa._leaves(r) for n in x.get("notes") or [])


def test_latest_year_is_the_latest_year_all_regions_share(monkeypatch: pytest.MonkeyPatch) -> None:
    """연도 없는 비교: 올해 월별 값이 있는 지역과 지난해 통합 · 폐지된 지역을 견주면 둘이 함께 있는
    마지막 해로 본다 (첫 지역만 보고 올해로 정하면 '그해에 없는 지역'으로 거절된다)"""
    from app.services.statistics import indicators, population_latest

    regions = {
        "서울": {"status": "ok", "region_code": "11", "valid_to": None},
        "통합된 도": {"status": "ok", "region_code": "46", "valid_to": 2025},
    }
    monkeypatch.setattr(indicators, "_data_years", lambda: (2008, 2025))
    monkeypatch.setattr(
        indicators, "resolve_region", lambda name, year=None, sigungu=False: regions[name]
    )
    monkeypatch.setattr(
        population_latest, "components", lambda code, sex="계": {"year": 2026, "month": 10}
    )
    assert indicators.latest_year(["서울"]) == 2026
    assert indicators.latest_year(["서울", "통합된 도"]) == 2025
    assert indicators.latest_year(["통합된 도", "서울"]) == 2025
    assert indicators.latest_year([]) == 2026
