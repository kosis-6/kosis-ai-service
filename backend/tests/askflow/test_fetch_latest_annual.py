"""'최신' 월 값이 몇 달째 비면 연간 최신 값으로 (12/07: 주민등록 '전라남도'는 2026년 7월 통합으로
월 칸이 6월에 끝나 '최신 2026년 11월'이 비었다), 칸 검사는 주기마다 최신 시점을 본다"""

from app.askflow.exec import catalog, fetch
from app.askflow.exec.fetch import CellSpec, Fetched
from app.askflow.exec.frame import Frame, Key
from app.askflow.plan.period import Resolved

MONTHS = (202601, 202602, 202603, 202604, 202605, 202606, 202607, 202608, 202609, 202610, 202611)


def _got(grain, period, value):
    cells = {Key("전라남도", period, ""): value}
    return Fetched(Frame(cells, kind="count", unit="명"), Resolved(grain, [period]), "M")


def _fake(spec, today=None):
    p = spec.period
    if p.get("grain") == "year":
        return _got("year", 2025, 1778545.0)
    if p.get("kind") == "month":
        month = p["year"] * 100 + p["month"]
        return _got("month", month, 1.0 if month <= 202606 else None)
    return _got("month", 202611, None)


def test_monthly_empty_falls_back_to_annual(monkeypatch):
    monkeypatch.setattr(fetch, "_fetch_once", _fake)
    monkeypatch.setattr(catalog, "periods", lambda t, i=None: {"M": MONTHS, "A": (2024, 2025)})
    got = fetch.fetch(CellSpec("T", 1, {1: [1]}, {"kind": "latest"}))
    assert got.resolved.grain == "year" and got.resolved.periods == [2025]
    assert "연간 최신 2025년" in got.resolved.changed and got.resolved.missing == [202611]


def test_recent_month_still_wins(monkeypatch):
    """바로 앞 달에 값이 있으면 지금처럼 그 달 (연간으로 가지 않음)"""
    months = (*MONTHS[:-1], 202611)

    def fake(spec, today=None):
        if spec.period.get("kind") == "month" and spec.period["month"] == 10:
            return _got("month", 202610, 5.0)
        return _got("month", 202611, None)

    monkeypatch.setattr(fetch, "_fetch_once", fake)
    monkeypatch.setattr(catalog, "periods", lambda t, i=None: {"M": months})
    got = fetch.fetch(CellSpec("T", 1, {1: [1]}, {"kind": "latest"}))
    assert got.resolved.periods == [202610] and "직전 시점" in got.resolved.changed


def test_asked_year_is_not_changed(monkeypatch):
    monkeypatch.setattr(fetch, "_fetch_once", lambda spec, today=None: _got("month", 202611, None))
    got = fetch.fetch(CellSpec("T", 1, {1: [1]}, {"kind": "year", "year": 2026}))
    assert got.resolved.changed is None
