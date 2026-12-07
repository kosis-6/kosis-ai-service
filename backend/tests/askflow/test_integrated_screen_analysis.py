"""통합판 화면: 조회마다 엔진이 낸 검정 · 예측 그림을 응답 analysis 로 모으는지 (12/06)."""

from app.agent import integrated_screen
from app.askflow import stat_viz


def test_analysis_gathered_from_every_lookup(monkeypatch) -> None:
    def fake(shown):
        return [{"from": s["from"], "svg": "<svg/>"} for s in shown if s.get("meta")]

    monkeypatch.setattr(stat_viz, "analyses", fake)
    states = {
        "S1": {"facts": {"shown": [{"from": "v1"}, {"from": "t1", "meta": {"test": "normality"}}]}},
        "S2": {"facts": {"shown": [{"from": "f1", "meta": {"test": "forecast"}}]}},
        "S3": {"plan": {}},  # 답하지 못한 조회: facts 없음
    }
    got = integrated_screen._analysis(states)  # noqa: SLF001
    assert [a["from"] for a in got] == ["t1", "f1"]


def test_no_analysis_is_none(monkeypatch) -> None:
    monkeypatch.setattr(stat_viz, "analyses", lambda shown: [])
    assert integrated_screen._analysis({"S1": {"facts": {"shown": [{"from": "v1"}]}}}) is None  # noqa: SLF001
