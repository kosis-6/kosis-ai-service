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


def _plan_with(*inds, op="none"):
    return {"shared": {}, "indicators": list(inds), "combine": {"op": op}}


def _fixed(p):
    async def fake(question, call=True):
        return p

    return fake


BIRTH = {"span": "출생아 수", "search": "시도별 출생아 수", "dict": "출생아 수", "scope": "in"}
HOME = {"span": "1인 가구 수", "search": "시도별 1인 가구", "dict": "1인 가구 수", "scope": "in"}
INCOME = {"span": "월평균 가구 소득", "search": "가구 소득", "scope": "out"}


def test_gap_finds_out_of_scope_targets_the_answer_left_out(monkeypatch):
    """'1인 가구 수랑 월평균 가구 소득': 소득을 말없이 빼고 담을 수 있는 답이 됐다 (11/29)"""
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(HOME, INCOME)))
    result = {"status": "ok", "indicator": "1인 가구 수", "value": 1}
    need = asyncio.run(asked.gap("q", {}, result))
    assert need == {"missing": [], "out": ["월평균 가구 소득"], "targets": 2}


def test_gap_counts_from_the_plan(monkeypatch):
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(BIRTH, HOME)))
    one = {"status": "ok", "indicator": "출생아 수", "value": 1}
    assert asyncio.run(asked.gap("q", {}, one))["missing"] == ["1인 가구 수"]
    both = {
        "status": "ok",
        "split_by": "indicator",
        "split": [
            {"status": "ok", "indicator": "출생아 수"},
            {"status": "ok", "indicator": "1인가구"},
        ],
    }
    # 이름이 조금 달라도('1인가구') 답한 수가 대상 수와 같으면 빠진 것이 없다
    assert asyncio.run(asked.gap("q", {}, both))["missing"] == []


def test_gap_leaves_other_combines_and_no_plan_to_the_current_path(monkeypatch):
    one = {"status": "ok", "indicator": "출생아 수", "value": 1}
    monkeypatch.setattr(asked, "plan", _fixed(_plan_with(BIRTH, HOME, op="ratio")))
    assert asyncio.run(asked.gap("q", {}, one)) is None
    monkeypatch.setattr(asked, "plan", _fixed(None))
    assert asyncio.run(asked.gap("q", {}, one)) is None


def test_also_asked_word_is_matched_to_an_out_of_scope_target():
    assert asked.said("난임 시술", ["난임 시술 건수"]) == "난임 시술 건수"
    assert asked.said("사망자 수", ["난임 시술 건수"]) is None
    assert asked.out_note(["난임 시술 건수"]) == (
        "'난임 시술 건수'는 인구 통계 제공 범위 밖이라 답에 넣지 않았습니다."
    )


def test_judge_sees_and_passes_the_disclosed_left_out_indicator():
    from app.services import answer_judge, ask_session

    result = {"status": "ok", "indicator": "출생아 수", "value": 1, "left_out": ["난임 시술 건수"]}
    assert "함께 물었지만 뺀 지표: '난임 시술 건수'" in answer_judge.describe(result)
    res = {"result": result}
    assert ask_session._disclosed_left_out(
        res, {"reason": "조건이 빠짐", "missing": "난임 시술 건수"}
    )
    assert not ask_session._disclosed_left_out(res, {"reason": "조건이 빠짐", "missing": "성별"})


def _res(also=None):
    return {
        "status": "ok",
        "request_type": "new",
        "answer": "2020년 서울특별시의 출생아 수는 47,445명입니다.",
        "parsed": {"indicator": "출생아 수", "also_asked": also},
        "result": {"status": "ok", "indicator": "출생아 수", "value": 47445},
    }


def test_fill_out_of_scope_target_without_searching_tables(monkeypatch):
    """'출생아 수랑 난임 시술 건수': 범위 밖 지표를 찾느라 LLM 을 13번 불렀다 (11/29)"""
    from app.services import ask_session

    searched = []

    async def gap(question, parsed, result):
        return {"missing": [], "out": ["난임 시술 건수"], "targets": 2}

    async def also(res, parsed, asked_q, sid, user_id, trace):
        searched.append(parsed["also_asked"])
        return False

    async def cards(res, asked_q):
        return None

    monkeypatch.setattr(asked, "gap", gap)
    monkeypatch.setattr(ask_session, "_with_also_asked", also)
    monkeypatch.setattr(ask_session, "_attach_cards", cards)
    res = _res(also="난임 시술 건수")
    assert asyncio.run(ask_session._fill_asked(res, None, "q", None))
    assert searched == []  # 표를 찾지 않았다
    assert res["answer"].endswith(
        "'난임 시술 건수'는 인구 통계 제공 범위 밖이라 답에 넣지 않았습니다."
    )
    assert res["also_missing"] == "난임 시술 건수" and res["reportable"] is False
    assert res["result"]["left_out"] == ["난임 시술 건수"]
    assert res["parsed"]["also_asked"] is None


def test_fill_missing_target_through_the_also_asked_path(monkeypatch):
    from app.services import ask_session

    searched = []

    async def gap(question, parsed, result):
        return {"missing": ["1인 가구 수"], "out": [], "targets": 2}

    async def also(res, parsed, asked_q, sid, user_id, trace):
        searched.append(parsed["also_asked"])
        return True

    async def cards(res, asked_q):
        return None

    monkeypatch.setattr(asked, "gap", gap)
    monkeypatch.setattr(ask_session, "_with_also_asked", also)
    monkeypatch.setattr(ask_session, "_attach_cards", cards)
    assert asyncio.run(ask_session._fill_asked(_res(), None, "q", None))
    assert searched == ["1인 가구 수"]


def test_fill_leaves_composite_answers_alone(monkeypatch):
    from app.services import ask_session

    async def gap(question, parsed, result):
        raise AssertionError("복합 질문의 답은 보지 않는다")

    monkeypatch.setattr(asked, "gap", gap)
    res = _res()
    res["parsed"]["composite"] = True
    assert not asyncio.run(ask_session._fill_asked(res, None, "q", None))
