"""엔진 → 대화 계층 결과 (engine.result)"""

from app.askflow import engine


def test_result_carries_compared_span(monkeypatch):
    """증감 결과가 비교한 두 시점을 대화 계층에도 넘긴다 (12/07: 5년 증감을 '전년 대비'로 씀)"""
    state = {
        "route": {"route": "numeric", "question_full": "q"},
        "pick": {"tbl_id": "T"},
        "plan": {"restated": "q", "steps": []},
        "facts": {
            "shown": [
                {"from": "s1", "label": "증감", "unit": "명", "meta": {"compare": [[2021, 2025]]},
                 "cells": [{"region": "춘천시", "period": 2025, "value": -4042.0,
                            "text": "-4,042명"}]},
            ],
            "values": {},
        },
        "answer": {"status": "answered"},
    }  # fmt: skip
    monkeypatch.setattr(engine.respond, "_sources", lambda st: [])
    out = engine.result(state)
    assert out["results"][0]["compared"] == "비교한 두 시점: 2021년 → 2025년, 4년 사이"


def test_result_carries_test_and_forecast_method(monkeypatch):
    """검정 · 예측의 기법 · 귀무가설 · p값 · 주의를 대화 계층에 넘긴다 (12/07)"""
    cell = [{"region": "전국", "period": 2030, "value": 1.0, "text": "예측 1건"}]
    trend = {
        "test": "trend",
        "title": "추세 검정",
        "h0": "추세 없음",
        "alpha": 0.05,
        "how": "기울기 -1, t 검정 p < 0.001",
        "caveats": ["원인 아님"],
        "series": [1],
        "svg": "<svg/>",
    }
    fc = {
        "test": "forecast",
        "title": "추세 예측 (직선 추세)",
        "alpha": 0.05,
        "how": "평균 오차율 9.0%",
        "caveats": ["공식 통계 아님"],
        "series": [1],
    }
    state = {
        "route": {"route": "numeric", "question_full": "q"},
        "pick": {"tbl_id": "T"},
        "plan": {"restated": "q", "steps": []},
        "facts": {
            "shown": [
                {"from": "s1", "label": "추세", "meta": trend, "cells": cell},
                {"from": "s2", "label": "예측", "meta": fc, "cells": cell},
                {"from": "v1", "label": "값", "meta": {}, "cells": cell},
            ],
            "values": {},
        },
        "answer": {"status": "answered"},
    }  # fmt: skip
    monkeypatch.setattr(engine.respond, "_sources", lambda st: [])
    t, f, v = engine.result(state)["results"]
    assert t["method"] == {
        "kind": "test", "title": "추세 검정", "h0": "추세 없음", "alpha": 0.05,
        "h1": "시간에 따른 추세가 있다 (기울기 ≠ 0)",
        "how": "기울기 -1, t 검정 p < 0.001", "caveats": ["원인 아님"],
    }  # fmt: skip
    assert f["method"]["kind"] == "forecast" and "h0" not in f["method"]
    assert f["method"]["caveats"] == ["공식 통계 아님"]
    assert "method" not in v


def test_result_over_limit_says_cut_not_missing(monkeypatch):
    """칸이 한도(40)를 넘으면 앞 40칸 + '한 번에 40개까지만' 글
    (12/06: 2005 이후를 '근거에 없다'고 씀)"""
    cells = [
        {"region": "서울특별시", "period": y, "value": 1.0, "text": "1명"}
        for y in range(1981, 2026)
    ]
    state = {
        "route": {"route": "numeric", "question_full": "q"},
        "pick": {"tbl_id": "T"},
        "plan": {"restated": "q", "steps": []},
        "facts": {"shown": [{"from": "v1", "label": "출생아 수", "cells": cells},
                            {"from": "v2", "label": "짧은", "cells": cells[:3]}], "values": {}},
        "answer": {"status": "answered"},
    }  # fmt: skip
    monkeypatch.setattr(engine.respond, "_sources", lambda st: [])
    long, short = engine.result(state)["results"]
    assert len(long["cells"]) == 40 and long["more"] == 5
    assert "한 번에 40개까지만 가져올 수 있어" in long["cut"]
    assert "넘기지 않은 5개: 서울특별시 2021 ~ 서울특별시 2025" in long["cut"]
    assert "cut" not in short and short["more"] == 0


def test_one_period_result_passes_up_to_120(monkeypatch):
    """시점 하나짜리 결과는 120칸까지 (12/08: 1세 단위 나이 61칸이 40칸에서 잘림)"""
    ages = [{"region": "대구광역시", "period": 2025, "label": f"{a}세", "value": 1.0, "text": "1건"}
            for a in range(15, 145)]
    state = {
        "route": {"route": "numeric", "question_full": "q"},
        "pick": {"tbl_id": "T"},
        "plan": {"restated": "q", "steps": []},
        "facts": {"shown": [{"from": "v1", "label": "혼인", "cells": ages[:61]},
                            {"from": "v2", "label": "많은", "cells": ages}], "values": {}},
        "answer": {"status": "answered"},
    }  # fmt: skip
    monkeypatch.setattr(engine.respond, "_sources", lambda st: [])
    some, many = engine.result(state)["results"]
    assert len(some["cells"]) == 61 and some["more"] == 0 and "cut" not in some
    assert len(many["cells"]) == 120 and many["more"] == 10
    assert "한 번에 120개까지만" in many["cut"]
