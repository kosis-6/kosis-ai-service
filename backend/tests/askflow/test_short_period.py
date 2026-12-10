"""12/09: 여러 해를 원했는데 한 해만 읽힌 값을 다른 해에 나눠 쓰지 않기 (E2b: 2025년 65세 이상 ÷
2021~2025년 총인구로 5년치 비율이 나오던 것). '2015년 대비'처럼 처음부터 한 해만 원한 값은 그대로."""

from app.askflow.exec import ops_arith
from app.askflow.exec.frame import Frame, Key
from app.askflow.nodes.cells import wants_many


def _series(values, region="서울특별시"):
    return Frame({Key(region, y): v for y, v in values.items()}, kind="count", unit="명")


def test_short_numerator_only_same_year():
    old = Frame({Key("서울특별시", 2025): 1849382.0}, kind="count", unit="명", short_period=2025)
    total = _series({2021: 9472127.0, 2022: 9417469.0, 2025: 9300000.0})
    out = ops_arith.ratio([old, total], {"scale": 100})
    got = {k.period: v for k, v in out.cells.items()}
    assert got[2021] is None and got[2022] is None and round(got[2025], 1) == 19.9
    assert any("한 시점뿐" in m for m in out.missing)


def test_short_denominator_only_same_year():
    births = _series({2023: 10.0, 2024: 12.0})
    pop = Frame({Key("서울특별시", 2024): 100.0}, kind="count", unit="명", short_period=2024)
    got = {k.period: v for k, v in ops_arith.ratio([births, pop], {"scale": 100}).cells.items()}
    assert got == {2023: None, 2024: 12.0}


def test_base_year_broadcast_still_allowed():
    base = Frame(
        {Key("서울특별시", 2015): 100.0}, kind="count", unit="명"
    )  # 표시 없음 = 일부러 한 해
    series = _series({2015: 100.0, 2020: 90.0})
    got = {k.period: v for k, v in ops_arith.ratio([series, base], {"scale": 100}).cells.items()}
    assert got == {2015: 100.0, 2020: 90.0}


def test_short_flag_not_inherited_by_results():
    old = Frame({Key("서울특별시", 2025): 1.0}, short_period=2025)
    assert old.derive({Key("서울특별시", 2025): 2.0}).short_period is None


def test_wants_many():
    assert wants_many({"kind": "last_n_years", "n": 5})
    assert not wants_many({"kind": "last_n_years", "n": 1})
    assert wants_many({"kind": "range", "from": 2015, "to": 2020})
    assert not wants_many({"kind": "latest"}) and not wants_many({"kind": "year", "year": 2015})
    assert wants_many([{"kind": "last_n_years", "n": 5}, {"kind": "latest", "grain": "month"}])


def test_recent_years_on_table_ending_long_ago_is_tentative(monkeypatch):
    """'최근 5년'을 2023년에 끝난 표에서 읽으면 임시 (2026년 기준). 2025년까지 있으면 확정"""
    from datetime import date
    from types import SimpleNamespace

    from app.askflow.nodes import cells

    today = date(2026, 12, 10)
    ends = {
        "OLD": {"A": [2019, 2020, 2021, 2022, 2023]},
        "NEW": {"A": [2021, 2022, 2023, 2024, 2025]},
    }
    monkeypatch.setattr(cells.catalog, "periods", lambda t, item=None: ends[t])
    recent = {"kind": "last_n_years", "n": 5}
    assert (
        cells.stale_last_year(SimpleNamespace(table="OLD", item=None, period=recent), today) == 2023
    )
    assert (
        cells.stale_last_year(SimpleNamespace(table="NEW", item=None, period=recent), today) is None
    )
    latest = {"kind": "latest"}  # '최신'은 12/05 기준(올해 − 3) 그대로
    assert (
        cells.stale_last_year(SimpleNamespace(table="OLD", item=None, period=latest), today) is None
    )
    fixed = {"kind": "range", "from": 2019, "to": 2023}  # 연도를 말한 범위는 보지 않음
    assert (
        cells.stale_last_year(SimpleNamespace(table="OLD", item=None, period=fixed), today) is None
    )
