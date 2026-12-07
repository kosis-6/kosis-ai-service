"""미래 값 질문: '아무도 알 수 없다' + 볼 방법 보기 (12/07 세진)"""

from datetime import date

import pytest

from app.askflow.nodes import plan as P

META = {
    "OBS": {"name": "주민등록 인구", "survey": "주민등록인구현황"},
    "PROJ": {"name": "시도별 장래인구추계", "survey": "장래인구추계"},
}
SPANS = {"OBS": {"A": (2011, 2025)}, "PROJ": {"A": (2022, 2052)}}


@pytest.fixture(autouse=True)
def fake_db(monkeypatch):
    monkeypatch.setattr(P.tables, "meta", lambda t: META.get(t))
    monkeypatch.setattr(P.catalog, "periods", lambda t: SPANS.get(t, {}))


def test_with_projection_table():
    got = P.future_choice(
        {"tbl_id": "PROJ", "fallback": ["OBS"]}, "2035년 부산 인구는?", date(2026, 12, 7)
    )
    assert got["ask"].startswith("2035년의 값은 아직 아무도 알 수 없습니다")
    assert "공식 장래추계 자료가 있습니다" in got["ask"]
    assert got["options"][0] == "지금까지의 실제 값 보기 — 주민등록 인구 (2011~2025년)"
    assert got["options"][1].startswith("공식 장래추계 값 보기 — 시도별 장래인구추계")
    assert "2052년까지" in got["options"][1]


def test_without_projection_table(monkeypatch):
    monkeypatch.setattr(P, "STATS", True)
    got = P.future_choice(
        {"tbl_id": "OBS", "fallback": []}, "앞으로 혼인 건수는?", date(2026, 12, 7)
    )
    assert got["ask"].startswith("앞으로의 값은")
    assert "공식 장래추계 자료가 없습니다" in got["ask"] and "예측일 뿐" in got["ask"]
    assert got["options"][-1].startswith("지난 추세로 예상값 계산하기")
    assert not any("장래추계 값 보기" in o for o in got["options"])


def _forecast_plan(table):
    return {
        "status": "ready",
        "values": [{"id": "v1", "table": table, "period": {"kind": "last_n_years", "n": 20}}],
        "steps": [{"id": "s1", "op": "forecast", "in": ["v1"], "args": {"to_year": 2040}}],
    }


def test_forecast_on_projection_table_is_rejected():
    # 8003 실측: '지난 추세로 예측'이 장래추계 표의 지난 해 + 추계 해를 바탕으로 예측함
    errors = P.forecast_base_errors(_forecast_plan("PROJ"))
    assert len(errors) == 1
    assert "values[0].table 'PROJ'" in errors[0]
    assert "table 을 비워" in errors[0]


def test_forecast_on_observed_table_passes():
    assert P.forecast_base_errors(_forecast_plan("OBS")) == []
    # 예측이 아닌 계획 · 되묻는 계획은 보지 않는다
    plain = {**_forecast_plan("PROJ"), "steps": [{"id": "s1", "op": "value", "in": ["v1"]}]}
    assert P.forecast_base_errors(plain) == []
    assert P.forecast_base_errors({**_forecast_plan("PROJ"), "status": "clarify"}) == []
