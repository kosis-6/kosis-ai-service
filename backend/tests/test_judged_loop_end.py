"""답 판정 고리의 끝 처리 (ask_session._loop_end): 고리가 답을 바꾸지 못하고 끝났을 때
경우 1 값은 냈는데 판정이 거절 → 거부된 값을 버리고 답변 불가
경우 2 어느 시도도 값을 못 냄  → 답변 불가 (마지막 실패 사유, 없으면 partial_match)
경우 3 다시 계산이 되묻기를 냄 → 그 되묻기를 전달
"""

import asyncio
import time

import pytest

from app.services import agent_action, answer_judge, ask_session, dynamic_indicator, flow, refusal

RETRY = {"reason": "대상이 다름", "missing": "다른 대상을 봄", "verdict": "retry"}
OK = {"reason": "없음", "missing": "", "verdict": "ok"}


def _first_answer() -> dict:
    return {
        "status": "ok",
        "answer": "2025년 서울 인구는 933만 명입니다.",
        "parsed": {"indicator": "총인구", "dynamic_spec": None},
        "result": {"status": "ok", "value": 9330000},
        "sources": [{"tbl_id": "DT_1B04006"}],
        "request_type": ask_session.NEW,
        "question": "서울 인구",
    }


def _actions(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    """행동 고르기를 정해진 순서로 (마지막은 give_up)"""
    seq = iter([*names, agent_action.GIVE_UP])

    def choose(verdict, tried=0, llm_tried=0, done=frozenset(), **kw):
        return agent_action.Action(next(seq), "시험")

    monkeypatch.setattr(agent_action, "choose", choose)


def _judge(monkeypatch: pytest.MonkeyPatch, *verdicts: dict) -> None:
    seq = iter(verdicts)

    async def verdict(question, parsed, result):
        return next(seq)

    monkeypatch.setattr(answer_judge, "enabled", lambda: True)
    monkeypatch.setattr(answer_judge, "verdict", verdict)


def _retry(monkeypatch: pytest.MonkeyPatch, *outcomes) -> None:
    """다시 계산 결과를 순서대로. (답, 방법, outcome): outcome 은 _retry_outcome 에 둔다"""
    seq = iter(outcomes)

    async def retry(action, res, verdict, state, asked, user_id, done=None):
        attempt = next(seq)
        if isinstance(attempt, Exception):
            raise attempt
        again, how, outcome = attempt
        ask_session._retry_outcome.set(outcome)
        return again, how

    monkeypatch.setattr(ask_session, "_retry", retry)


def _run(res: dict) -> dict:
    flow.start()
    asyncio.run(ask_session._judged(res, None, res["question"], None))
    return res


def test_case2_no_value_from_any_retry_becomes_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    _judge(monkeypatch, RETRY)
    _actions(monkeypatch, agent_action.RETABLE, agent_action.REPLAN)
    _retry(
        monkeypatch,
        (None, "다음 후보 표", {"status": "band_mismatch", "clarification": None}),
        (None, "재계획", {"status": "no_region_level", "clarification": None}),
    )
    res = _run(_first_answer())
    assert res["status"] == "no_region_level"  # 마지막 실패 사유가 답변 불가 코드이면 그것
    assert res["answer"] == refusal.TEMPLATES["no_region_level"]
    assert "933만" not in res["answer"]
    assert res["request_type"] == ask_session.NEW and res["question"] == "서울 인구"
    end = res["trace"]["answer_judge"]["end"]
    assert end["case"] == "답변 불가" and end["how"] == "give_up"


def test_case2_unknown_failure_code_falls_to_partial_match(monkeypatch: pytest.MonkeyPatch) -> None:
    _judge(monkeypatch, RETRY)
    _actions(monkeypatch, agent_action.RETABLE)
    _retry(monkeypatch, (None, "다음 후보 표", {"status": "band_mismatch", "clarification": None}))
    res = _run(_first_answer())
    assert res["status"] == "partial_match"
    assert res["trace"]["answer_judge"]["end"]["last_status"] == "band_mismatch"


def test_case2_without_any_failure_code_is_partial_match(monkeypatch: pytest.MonkeyPatch) -> None:
    _judge(monkeypatch, RETRY)
    _actions(monkeypatch, agent_action.RETABLE)
    _retry(monkeypatch, (None, "다음 후보 표", None))
    res = _run(_first_answer())
    assert res["status"] == "partial_match"


def test_retry_exception_does_not_return_the_rejected_value(monkeypatch) -> None:
    _judge(monkeypatch, RETRY)
    _actions(monkeypatch, agent_action.RETABLE)
    _retry(monkeypatch, RuntimeError("조회 실패"))

    res = _run(_first_answer())

    assert res["status"] == "partial_match" and "value" not in res["result"]
    assert "933만" not in res["answer"]
    record = res["trace"]["answer_judge"]
    assert record["attempts"][0]["error"] is True and record["end"]["case"] == "답변 불가"


def test_retry_exception_allows_a_later_verified_answer(monkeypatch) -> None:
    _judge(monkeypatch, RETRY, OK)
    _actions(monkeypatch, agent_action.RETABLE, agent_action.REPLAN)
    again = {**_first_answer(), "answer": "검증된 다른 답", "trace": {}}
    _retry(monkeypatch, RuntimeError("조회 실패"), (again, "재계획", None))

    res = _run(_first_answer())

    assert res["status"] == "ok" and res["answer"] == "검증된 다른 답"
    assert res["trace"]["answer_judge"]["replaced"]["attempt"] == 2


def test_case1_discards_rejected_first_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    _judge(monkeypatch, RETRY, RETRY)  # 처음 판정 · 다시 한 답의 판정
    _actions(monkeypatch, agent_action.RETABLE)
    again = {**_first_answer(), "answer": "2025년 서울 인구는 100만 명입니다.", "trace": {}}
    _retry(monkeypatch, (again, "다음 후보 표", None))
    res = _run(_first_answer())
    assert res["status"] == "partial_match"
    assert "933만" not in res["answer"]
    assert res["trace"]["answer_judge"]["end"]["case"] == "답변 불가"


def test_case1_mixed_value_and_failure_discards_first_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """한 시도는 값을 냈어도(거절) 검증된 대체 값이 없으면 거부된 처음 답을 내지 않는다"""
    _judge(monkeypatch, RETRY, RETRY)
    _actions(monkeypatch, agent_action.RETABLE, agent_action.REPLAN)
    again = {**_first_answer(), "answer": "다른 값", "trace": {}}
    _retry(
        monkeypatch,
        (again, "다음 후보 표", None),
        (None, "재계획", {"status": "partial_match", "clarification": None}),
    )
    res = _run(_first_answer())
    assert res["status"] == "partial_match" and "933만" not in res["answer"]


def _partial_answer() -> dict:
    """지표 둘 중 하나만 계산하고, 못 구한 지표는 답 끝에 밝힌 답"""
    res = _first_answer()
    res["answer"] = (
        "2020년 서울 출생아 수는 47,445명입니다.\n"
        "※ 고령자 가구 비율은 통계표에서 바로 계산하지 못했습니다"
    )
    res["result"] = {"status": "ok", "value": 47445, "missed": ["고령자 가구 비율"]}
    return res


MISSED = {
    "reason": "대상이 다름",
    "missing": "고령자 가구 비율에 대한 정보가 누락됨",
    "verdict": "retry",
}


@pytest.mark.parametrize(
    "outcome",
    [
        (None, "다음 후보 표", {"status": "partial_match", "clarification": None}),
        (
            {
                **_first_answer(),
                "status": "no_joint_table",
                "answer": "함께 담은 표 없음",
                "trace": {},
            },
            "다음 후보 표",
            None,
        ),
    ],
)
def test_disclosed_missing_measure_keeps_the_answered_one(monkeypatch, outcome) -> None:
    """판정이 짚은 것이 못 구했다고 밝힌 지표면, 다시 찾아도 못 구했을 때 답한 지표를 버리지 않는다
    (다시 찾은 것이 값 없음 · 답변 불가 어느 쪽이든)"""
    _judge(monkeypatch, MISSED)
    _actions(monkeypatch, agent_action.RETABLE)
    _retry(monkeypatch, outcome)
    res = _run(_partial_answer())
    assert (
        res["status"] == "ok"
        and "47,445" in res["answer"]
        and "계산하지 못했습니다" in res["answer"]
    )
    assert res["trace"]["answer_judge"]["end"]["case"] == "처음 답 그대로 (밝히고 못 구한 지표)"


def test_other_complaints_on_a_partial_answer_still_discard_it(monkeypatch) -> None:
    """판정이 밝힌 지표가 아닌 다른 것을 짚으면 지금처럼 거부된 답을 내지 않는다"""
    _judge(monkeypatch, RETRY)
    _actions(monkeypatch)
    res = _run(_partial_answer())
    assert res["status"] == "partial_match" and "47,445" not in res["answer"]


def test_no_attempt_at_all_discards_rejected_first_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """첫 행동이 give_up 이면 검증된 대체 값이 없으므로 거부된 처음 답을 내지 않는다"""
    _judge(monkeypatch, RETRY)
    _actions(monkeypatch)
    res = _run(_first_answer())
    assert res["status"] == "partial_match" and "933만" not in res["answer"]


@pytest.mark.parametrize("later_failure", [False, True])
def test_case3_clarification_from_retry_is_passed_through(
    monkeypatch: pytest.MonkeyPatch, later_failure: bool
) -> None:
    _judge(monkeypatch, RETRY)
    _actions(monkeypatch, agent_action.RETABLE, agent_action.REPLAN)
    asking = {
        "status": "clarify_question",
        "answer": "'표' 표에서 연령별 중 어느 것을 볼까요?",
        "parsed": {},
        "result": {"status": "clarify_question"},
        "sources": [],
        "trace": {},
        "question": "서울 인구",
        "clarification": {"kind": "table_cell", "prompt": "어느 것을?", "options": ["a", "b"]},
    }
    _retry(
        monkeypatch,
        (None, "다음 후보 표", {"status": "clarify_question", "clarification": asking}),
        RuntimeError("조회 실패")
        if later_failure
        else (None, "재계획", {"status": "partial_match", "clarification": None}),
    )
    res = _run(_first_answer())
    assert res["status"] == "clarify_question"
    assert res["clarification"]["kind"] == "table_cell"
    assert res["request_type"] == ask_session.NEW
    assert res["trace"]["answer_judge"]["end"]["case"] == "되묻기"
    assert res["trace"]["answer_judge"]["attempts"][0]["clarification"] is True


def test_success_after_clarification_wins_over_it(monkeypatch: pytest.MonkeyPatch) -> None:
    """되묻기가 나왔더라도 뒤 행동이 판정을 통과한 값을 내면 그 값으로 (되묻기는 버린다)"""
    _judge(monkeypatch, RETRY, OK)
    _actions(monkeypatch, agent_action.RETABLE, agent_action.REPLAN)
    asking = {"status": "clarify_question", "answer": "?", "clarification": {"kind": "table_cell"}}
    again = {**_first_answer(), "answer": "2025년 서울 인구는 940만 명입니다.", "trace": {}}

    async def no_cards(res, asked):
        return None

    monkeypatch.setattr(ask_session, "_attach_cards", no_cards)
    _retry(
        monkeypatch,
        (None, "다음 후보 표", {"status": "clarify_question", "clarification": asking}),
        (again, "재계획", None),
    )
    res = _run(_first_answer())
    assert res["status"] == "ok" and "940만" in res["answer"]


def test_ok_verdict_leaves_the_answer_alone(monkeypatch: pytest.MonkeyPatch) -> None:
    _judge(monkeypatch, OK)
    res = _run(_first_answer())
    assert res["answer"] == "2025년 서울 인구는 933만 명입니다."
    assert "end" not in res["trace"]["answer_judge"]


def test_recompute_reports_clarification_and_failure(monkeypatch: pytest.MonkeyPatch) -> None:
    """_retable 이 값을 못 내면 그 이유(status · 되묻기)를 _retry_outcome 에 둔다"""
    asking = {"status": "clarify_question", "clarification": {"kind": "table_cell"}}
    outs = iter([asking, {"status": "band_mismatch"}, None])

    async def compute(question, parsed, found, trace):
        return next(outs)

    monkeypatch.setattr(dynamic_indicator, "compute_from_handoff", compute)
    found = {"handoff": {"targets": [{"candidates": [{"tbl_id": "DT_1B04006"}, {"tbl_id": "B"}]}]}}
    res = {**_first_answer(), "parsed": {"indicator": "x", "dynamic_spec": {"name": "x"}}}

    # asyncio.run 은 컨텍스트를 복사하므로 outcome 은 같은 태스크 안에서 읽는다
    async def one(expected_status, expect_ask):
        ask_session._found_now.set(found)
        ask_session._retry_outcome.set(None)
        again, how = await ask_session._retable(res, None, "q", None)
        out = ask_session._retry_outcome.get()
        assert again is None and how == "다음 후보 표"
        assert out["status"] == expected_status
        assert (out["clarification"] is not None) is expect_ask

    asyncio.run(one("clarify_question", True))
    asyncio.run(one("band_mismatch", False))
    asyncio.run(one(None, False))


# ---------------------------------------------------------------- 이어 묻기 (11/28)


def _follow_answer(changed: list[str]) -> dict:
    return {
        **_first_answer(),
        "answer": "2025년 부산 인구는 325만 명입니다.",
        "request_type": ask_session.CHANGE,
        "question": "부산은?",
        "changed": changed,
        "search_question": "2025년 부산 총인구",
    }


def test_short_follow_up_is_not_judged() -> None:
    """지역 · 연도만 바꾼 이어 묻기는 판정하지 않는다 (앞 질문의 모양을 그대로 따름)"""
    assert not ask_session.judgeable(_follow_answer(["regions"]))
    assert not ask_session.judgeable(_follow_answer(["year", "sex"]))


def test_follow_up_changing_the_form_or_indicator_is_judged() -> None:
    assert ask_session.judgeable(_follow_answer(["regions", "type"]))
    assert ask_session.judgeable(_follow_answer(["indicator"]))
    restated = {**_follow_answer([]), "trace": {"restate": {"question": "부산 총인구는?"}}}
    assert ask_session.judgeable(restated)


def test_judge_question_for_follow_up_shows_the_previous_question() -> None:
    state = {"recent": ["서울 인구", "서울 강남3구 인구"]}
    shown, searched = ask_session.judge_question(_follow_answer(["type"]), state, "부산은?")
    assert shown == "서울 강남3구 인구 → 이어서: 부산은?"
    assert searched == "2025년 부산 총인구"  # 다시 계산은 이어받은 조건으로 찾는다
    new = {**_first_answer()}
    assert ask_session.judge_question(new, state, "서울 인구") == ("서울 인구", "서울 인구")


def _run_follow(res: dict) -> dict:
    flow.start()
    asyncio.run(ask_session._judged(res, {"recent": ["서울 강남3구 인구"]}, "부산은?", None))
    return res


def test_follow_up_does_not_return_rejected_previous_answer(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """조건 변경 뒤에는 이전 답을 현재 조건의 답처럼 반환하지 않는다"""
    _judge(monkeypatch, RETRY)
    _actions(monkeypatch, agent_action.RETABLE)
    _retry(
        monkeypatch, (None, "다음 후보 표", {"status": "no_region_level", "clarification": None})
    )
    res = _run_follow(_follow_answer(["type"]))
    assert res["status"] == "no_region_level"
    assert "325만" not in res["answer"]
    assert res["trace"]["answer_judge"]["end"]["case"] == "답변 불가"


def test_follow_up_passes_through_clarification_when_recompute_needs_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ask = {"status": "clarify_question", "clarification": {"question": "어느 것을 볼까요?"}}
    _judge(monkeypatch, RETRY)
    _actions(monkeypatch, agent_action.RETABLE)
    _retry(
        monkeypatch, (None, "다음 후보 표", {"status": "clarify_question", "clarification": ask})
    )
    res = _run_follow(_follow_answer(["type"]))
    assert res["status"] == "clarify_question"
    assert res["clarification"] == ask["clarification"]
    assert res["request_type"] == ask_session.CHANGE and res["question"] == "부산은?"


def test_changed_for_judge_counts_form_changes_but_not_region_count_side_effects() -> None:
    three = ["서울 강남구", "서울 서초구", "서울 송파구"]
    # 같은 세 지역인데 값 → 비교: 묻는 방식을 바꾼 말
    got = ask_session.changed_for_judge(
        {"type": "value", "regions": three}, {"type": "compare", "regions": three}, {"regions"}, {}
    )
    assert got == ["regions", "type"]
    # 세 곳 비교 → 한 곳('부산은?'): 지역 수가 바뀌어 따라 바뀐 것이라 빼고
    got = ask_session.changed_for_judge(
        {"type": "compare", "regions": three},
        {"type": "value", "regions": ["부산"]},
        {"regions"},
        {},
    )
    assert got == ["regions"]
    # 지표를 바꾸면 판정
    got = ask_session.changed_for_judge(
        {"indicator": "총인구"},
        {"indicator": "출생아 수"},
        {"indicator"},
        {"indicator": "출생아 수"},
    )
    assert got == ["indicator"]


def test_refuse_on_recomputed_answer_does_not_end_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    """처음 판정 retry(답할 수 있는 질문) 뒤 다시 한 답에 refuse: 그 refuse 로 give_up 하지 않고
    처음 이유로 다음 행동을 고른다 (11/26). 다음 행동이 통과하면 그 답이 나간다"""
    refuse = {"reason": "답할 수 없는 질문", "missing": "평가 질문", "verdict": "refuse"}
    seen: list[str] = []

    def choose(verdict, tried=0, llm_tried=0, done=frozenset(), **kw):
        seen.append(verdict["reason"])
        names = [agent_action.RETABLE, agent_action.REPLAN]
        return agent_action.Action(names[len(seen) - 1], "시험")

    monkeypatch.setattr(agent_action, "choose", choose)
    _judge(monkeypatch, RETRY, refuse, OK)
    second = {**_first_answer(), "answer": "2024년 값 하나", "trace": {}}
    third = {**_first_answer(), "answer": "2020~2024년 추이", "trace": {}}
    second["result"], third["result"] = {"status": "ok", "value": 1}, {"status": "ok", "value": 2}
    _retry(monkeypatch, (second, "경로 바꿈", None), (third, "계획 다시", None))
    res = _run(_first_answer())
    # refuse 가 아니라 처음 이유로 두 번째 행동을 골랐다
    assert seen == ["대상이 다름", "대상이 다름"]
    assert res["answer"].startswith("2020~2024년 추이")


def test_time_limit_also_stops_work_already_started(monkeypatch) -> None:
    """상한은 다시 계산을 시작하기 전만이 아니라 그 안의 일(후보 칸마다 계산 · 판정)에도 걸린다:
    오래 걸리는 다시 계산을 상한에서 끊는다. 검증된 대체 답이 없어 거부된 처음 답은 내지 않는다"""
    _actions(monkeypatch, agent_action.REPICK)
    _judge(monkeypatch, RETRY)
    monkeypatch.setattr(agent_action, "MAX_SECONDS", 0.2)

    async def slow(action, res, verdict, state, asked, user_id, done=None):
        await asyncio.sleep(5)
        return None, "후보 칸 다시"

    monkeypatch.setattr(ask_session, "_retry", slow)
    started = time.monotonic()
    res = _run(_first_answer())
    assert res["status"] == "partial_match" and "933만" not in res["answer"]
    record = res["trace"]["answer_judge"]
    assert record["end"]["how"] == "timeout" and record["attempts"][0]["how"] == "timeout"
    assert time.monotonic() - started < 2


def test_time_limit_covers_judging_the_new_answer(monkeypatch) -> None:
    _actions(monkeypatch, agent_action.REPICK)
    monkeypatch.setattr(agent_action, "MAX_SECONDS", 0.2)
    calls = iter([RETRY])

    async def verdict(question, parsed, result):
        if (v := next(calls, None)) is not None:
            return v
        await asyncio.sleep(5)
        return OK

    monkeypatch.setattr(answer_judge, "enabled", lambda: True)
    monkeypatch.setattr(answer_judge, "verdict", verdict)
    again = {**_first_answer(), "answer": "다시 한 답", "result": {"status": "ok", "value": 1}}
    _retry(monkeypatch, (again, "후보 칸 다시", None))
    res = _run(_first_answer())
    record = res["trace"]["answer_judge"]
    assert record["end"]["how"] == "timeout" and record["attempts"][0].get("timed_out")
    assert res["status"] == "partial_match" and "933만" not in res["answer"]


def test_time_limit_covers_evidence_before_choosing_an_action(monkeypatch) -> None:
    _judge(monkeypatch, RETRY)
    monkeypatch.setattr(agent_action, "MAX_SECONDS", 0.02)
    cancelled = False

    async def slow_evidence(*args):
        nonlocal cancelled
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            cancelled = True
            raise

    monkeypatch.setattr(ask_session, "repick_cells", slow_evidence)
    res = _run(_first_answer())

    record = res["trace"]["answer_judge"]
    assert cancelled and record["end"]["how"] == "timeout" and not record["attempts"]
    assert res["status"] == "partial_match" and "933만" not in res["answer"]
