"""질문 분해(services/asked.py)와 대상마다 보는 사전 게이트(dict_binding.shadow_each)"""

import asyncio

from app.services import asked, dict_binding

PLAN = {
    "shared": {"region": "서울", "year": 2020},
    "indicators": [
        {"span": "출생아 수", "search": "시도별 출생아 수", "dict": "출생아 수", "scope": "in"},
        {"span": "1인 가구 수", "search": "시도별 1인 가구", "dict": "1인 가구 수", "scope": "in"},
        {"span": "난임 시술 건수", "search": "난임 시술 건수", "scope": "out"},
    ],
    "combine": {"op": "none"},
}


def test_targets_come_from_the_plan_including_out_of_scope():
    got = asked.targets(PLAN, {"indicators": ["출생아 수"]})
    assert [(t["name"], t["scope"]) for t in got][:2] == [
        ("출생아 수", "in"),
        ("1인 가구 수", "in"),
    ]
    assert got[2]["scope"] == "out" and got[2]["span"] == "난임 시술 건수"


def test_without_a_plan_the_understood_indicators_are_the_targets():
    got = asked.targets(None, {"indicators": ["출생아 수", "1인 가구 수"]})
    assert [t["name"] for t in got] == ["출생아 수", "1인 가구 수"]
    assert asked.targets(None, {"indicator": "총인구"})[0]["name"] == "총인구"


def test_match_parts_to_targets_and_report_the_ones_left():
    targets = asked.targets(PLAN, {})[:2]
    pairs, left = asked.match([{"indicator": "1인 가구 수"}], targets)
    assert pairs[0][1]["name"] == "1인 가구 수"
    assert [t["name"] for t in left] == ["출생아 수"]
    # 포함만으로는 잇지 않는다 ('다문화 출생아 수' ≠ '출생아 수')
    pairs, _ = asked.match([{"indicator": "다문화 출생아 수"}], targets)
    assert pairs[0][1] is None


def test_gate_checks_each_indicator_against_its_own_table(monkeypatch):
    """질문 전체를 첫 표(출생아 수)에 견주면 '1인 가구'가 그 표의 칸으로 읽혀 넘겼다 (11/29)"""
    seen = []

    async def fake_plan(question, call=True):
        return PLAN

    async def fake_shadow(question, parsed, result):
        seen.append((question, parsed["indicator"], result["tbl_id"]))
        return {"decision": dict_binding.KEEP, "reasons": [], "understanding": {"topic": "t"}}

    monkeypatch.setattr(asked, "plan", fake_plan)
    monkeypatch.setattr(dict_binding, "shadow", fake_shadow)
    result = {
        "status": "ok",
        "split_by": "indicator",
        "split": [
            {"status": "ok", "indicator": "출생아 수", "tbl_id": "DT_BIRTH"},
            {"status": "ok", "indicator": "1인 가구 수", "tbl_id": "DT_HOME"},
        ],
    }
    q = "2020년 서울 출생아 수랑 1인 가구 수 알려줘"
    rec = asyncio.run(
        dict_binding.shadow_each(q, {"indicators": ["출생아 수", "1인 가구 수"]}, result)
    )
    assert rec["decision"] == dict_binding.KEEP and rec["plan"]
    assert [(i, t) for _, i, t in seen] == [("출생아 수", "DT_BIRTH"), ("1인 가구 수", "DT_HOME")]
    assert seen[1][0] == "2020년 서울 1인 가구 수 알려줘"  # 그 대상의 말 + 공통 조건
    assert rec["out_of_scope"] == ["난임 시술 건수"] and rec["missing"] == []


def test_gate_hands_off_naming_the_indicator_that_failed(monkeypatch):
    async def no_plan(question, call=True):
        return None

    async def fake_shadow(question, parsed, result):
        bad = parsed["indicator"] == "1인 가구 수"
        return {
            "decision": dict_binding.HAND_OFF if bad else dict_binding.KEEP,
            "reasons": ["item '70세 이상': 맞는 칸 없음"] if bad else [],
        }

    monkeypatch.setattr(asked, "plan", no_plan)
    monkeypatch.setattr(dict_binding, "shadow", fake_shadow)
    result = {
        "status": "ok",
        "split_by": "indicator",
        "split": [
            {"status": "ok", "indicator": "출생아 수", "tbl_id": "A"},
            {"status": "ok", "indicator": "1인 가구 수", "tbl_id": "B"},
        ],
    }
    rec = asyncio.run(
        dict_binding.shadow_each("q", {"indicators": ["출생아 수", "1인 가구 수"]}, result)
    )
    assert rec["decision"] == dict_binding.HAND_OFF and not rec["plan"]
    assert rec["reasons"] == ["1인 가구 수: item '70세 이상': 맞는 칸 없음"]
