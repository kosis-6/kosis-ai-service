"""보고서 에이전트: 라우터 · 도구의 안전장치 · 고리 상한 · 말 검사 (명세서 7장)

LLM은 정해 둔 행동을 차례로 돌려주는 흉내로 바꾸고, DB는 실제 app 스키마를 쓴다 (CI에서도 돈다).
"""

import asyncio
import json
import uuid

import pytest
from sqlalchemy import text

from app.agent import report_agent as ra
from app.agent import report_router as router
from app.agent import report_tools as tools
from app.services import reports

FIG = {
    "label": "2020년 서울특별시 1인가구",
    "indicator": "1인가구",
    "value": 1390701,
    "unit": "가구",
    "kind": "value",
    "conditions": {"region": "서울특별시", "period": "2020년"},
    "is_projection": False,
    "tbl_ids": ["DT_A"],
    "rows": [],
    "operands": [],
}


def run(coro):
    async def go():
        from app.core.db import engine

        try:
            return await coro
        finally:
            await engine.dispose()

    return asyncio.run(go())


# ---- 라우터 ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("q", "state", "expected"),
    [
        ("이거 보고서에 담아줘", None, True),
        ("그거 넣어줘", None, True),
        ("2015년 것도 넣어줘", None, True),
        ("이것도 담아", None, True),
        ("서울도 넣어서 비교해줘", None, False),
        ("서울 빼고 나머지 시도 순위", None, False),
        ("2015년 것도 같이 보여줘", None, False),
        ("부산은?", {"turn_no": 2, "report_agent": {"last_turn": 2}}, False),
        ("두 번째 거 빼", {"turn_no": 2, "report_agent": {"last_turn": 2}}, True),
        ("두 번째 거 빼", {"turn_no": 3, "report_agent": {"last_turn": 2}}, False),
        ("응 넣어", {"turn_no": 3, "report_agent": {"pending": {"question": "담을까요?"}}}, True),
        ("응 만들어줘", {"turn_no": 3, "report_agent": {"offer_turn": 3}}, True),
        ("응 만들어줘", {"turn_no": 4, "report_agent": {"offer_turn": 3}}, False),
        # '레포트' · 'PDF'도 보고서 말, '보고서 말고'는 아니다 (11/30 PR 검토)
        ("지금까지 본 거 레포트로 만들어줘", None, True),
        ("지금까지 본 거 PDF로 뽑아줘", None, True),
        ("보고서 말고 요약만 해줘", None, False),
        ("리포트 대신 글로 정리해줘", None, False),
        ("기존 보고서 말고 새 보고서로 만들어줘", None, True),
        # 동사 뒤의 부정도 보고서가 아니다. 거기서 끝나는 거절은 에이전트가 받는다
        ("보고서 만들지 말고 요약해줘", None, False),
        ("보고서는 만들지 말고 글로 정리해줘", None, False),
        ("보고서 작성하지 말고 요약만", None, False),
        ("보고서 안 만들고 요약만 해줘", None, False),
        ("리포트로 만들 필요 없이 요약해줘", None, False),
        ("PDF 뽑지 말고 정리해줘", None, False),
        ("보고서 만들지 마", None, True),
        ("보고서 만들지 말고 기존 보고서에 서울 담아줘", None, True),
        # PDF는 결과물로 달라고 할 때만 보고서 말. 출처로 말한 PDF는 통계 질문 (#290)
        ("KOSIS PDF 자료 기준으로 2024년 전국 출생아 수 알려줘", None, False),
        ("PDF에 나온 서울 인구 알려줘", None, False),
        ("통계표 PDF 있어?", None, False),
        ("PDF 파일로 저장해줘", None, True),
        ("지금까지 본 거 pdf로 받고 싶어", None, True),
        ("PDF 파일로 만들지 말고 요약해줘", None, False),
    ],
)
def test_router(q, state, expected):
    assert router.wants(q, state) is expected


def test_standalone_stat_exits_report_confirmation():
    state = {"turn_no": 3, "report_agent": {"pending": {"question": "어떤 주제인가요?"}}}
    assert not router.wants("2024년 부산 출생아 수 알려줘", state, standalone_stat=True)
    assert router.wants(
        "2024년 부산 출생아 수 알려주고 보고서에 담아줘", state, standalone_stat=True
    )
    assert router.wants("부산 출생아 수", state)


# ---- DB 준비 ------------------------------------------------------------------------------


async def _setup():
    from app.core.db import engine

    tag = uuid.uuid4().hex[:10]
    sid = f"agent-test-{tag}"
    async with engine.begin() as conn:
        uid = (
            await conn.execute(
                text("insert into app.users (email, password_hash) values (:e, 'x') returning id"),
                {"e": f"agent-test-{tag}@example.com"},
            )
        ).scalar_one()
        turns = []
        for i, (q, resp) in enumerate(
            [
                ("2020년 서울 1인 가구 수는?", {"status": "ok", "figure": FIG, "reportable": True}),
                (
                    "부산은?",
                    {
                        "status": "ok",
                        "figure": {**FIG, "label": "2020년 부산광역시 1인가구", "value": 455207},
                        "reportable": True,
                    },
                ),
                ("출생아랑 1인가구", {"status": "ok", "figure": FIG, "reportable": False}),
            ]
        ):
            turns.append(
                (
                    await conn.execute(
                        text(
                            "insert into app.chat_turns (session_id, user_id, turn_no, message,"
                            " status, recomputed, response)"
                            " values (:sid, :uid, :no, :msg, 'ok', true, cast(:resp as jsonb))"
                            " returning id"
                        ),
                        {
                            "sid": sid,
                            "uid": uid,
                            "no": i + 1,
                            "msg": q,
                            "resp": json.dumps(resp, ensure_ascii=False),
                        },
                    )
                ).scalar_one()
            )
    return sid, uid, turns


async def _teardown(uid):
    from app.core.db import engine

    async with engine.begin() as conn:
        await conn.execute(text("delete from app.chat_turns where user_id = :u"), {"u": uid})
        await conn.execute(text("delete from app.users where id = :u"), {"u": uid})


@pytest.fixture
def db():
    try:
        sid, uid, turns = run(_setup())
    except Exception as e:
        pytest.skip(f"app 스키마 DB 없음: {e}")
    yield sid, uid, turns
    run(_teardown(uid))


def script(monkeypatch, steps):
    """LLM 흉내: steps 를 차례로 돌려주고, 받은 메시지를 기록한다"""
    seen = []

    async def ask(messages):
        seen.append(messages)
        step = steps.pop(0)
        return step(messages) if callable(step) else step

    monkeypatch.setattr(ra, "_ask", ask)
    return seen


def act(action, **args):
    return {"reason": "", "args": args, "action": action}


# ---- 고리 ---------------------------------------------------------------------------------


def test_add_session_turns_and_finish(db, monkeypatch):
    sid, uid, (t1, t2, _) = db
    seen = script(
        monkeypatch, [act("add_item", turn_ids=[t1, t2]), act("finish", message="2개를 담았어요.")]
    )
    res = run(ra.run("서울이랑 부산 보고서에 담아줘", sid, {"turn_no": 3}, uid))
    # 담기에 성공하면 그 요청은 끝나고, 지금 보고서에 무엇이 있는지 코드가 말한다
    assert res["status"] == "report"
    assert res["answer"] == (
        "내 보고서에 2개가 있어요: 2020년 서울특별시 1인가구, 2020년 부산광역시 1인가구"
    )
    assert [i["turn_id"] for i in res["report"]["items"]] == [t1, t2]
    context = json.loads(seen[0][1]["content"])
    assert [t["turn_id"] for t in context["turns"]] == [t1, t2, _]
    assert "1390701" not in seen[0][1]["content"]  # 값은 포맷된 글로만 준다
    assert res["report_agent_state"]["pending"] is None


def test_unreportable_turn_is_refused_by_tool(db, monkeypatch):
    sid, uid, (_, _, bad) = db
    script(
        monkeypatch, [act("add_item", turn_ids=[bad]), act("refuse", why="unverified", message="")]
    )
    res = run(ra.run("이거 보고서에 넣어", sid, {"turn_no": 3}, uid))
    step = res["trace"]["report_agent"]["steps"][0]
    assert step["result"]["added"] == [] and "검증된 수치" in step["result"]["error"][0]
    assert res["answer"] == tools.REFUSE_WHY["unverified"]


def test_new_stat_needs_confirmation_before_adding(db, monkeypatch):
    sid, uid, _ = db
    made = []

    async def fake_handle(session_id, question, user_id=None, selections=None, listed=True):
        assert listed is False
        from app.core.db import engine

        async with engine.begin() as conn:
            tid = (
                await conn.execute(
                    text(
                        "insert into app.chat_turns (session_id, user_id, turn_no, message,"
                        " status, recomputed, response) values (:sid, :uid, 1, :q, 'ok', true,"
                        " cast(:r as jsonb)) returning id"
                    ),
                    {
                        "sid": f"{sid}-side",
                        "uid": user_id,
                        "q": question,
                        "r": json.dumps({"status": "ok", "figure": FIG, "reportable": True}),
                    },
                )
            ).scalar_one()
        made.append(tid)
        return {"status": "ok", "turn_id": tid, "figure": FIG, "reportable": True, "answer": "답"}

    from app.services import ask_session

    monkeypatch.setattr(ask_session, "handle", fake_handle)
    script(
        monkeypatch,
        [
            act("ask_stat", question="2015년 서울 1인 가구 수"),
            lambda m: act("add_item", turn_ids=[made[0]]),  # 확인 전에 담으려 함 → 도구가 막음
            act("ask_user", question="2015년 결과를 담을까요?", options=["담기", "그만두기"]),
        ],
    )
    first = run(ra.run("2015년 것도 넣어줘", sid, {"turn_no": 3}, uid))
    blocked = first["trace"]["report_agent"]["steps"][1]["result"]
    assert blocked["added"] == [] and "확인 전" in blocked["error"][0]
    assert first["clarification"] == {
        "kind": "report_choice",
        "prompt": "2015년 결과를 담을까요?",
        "options": ["담기", "그만두기"],
    }
    state = first["report_agent_state"]
    assert state["candidates"] == made and state["pending"]

    seen = script(
        monkeypatch,
        [lambda m: act("add_item", turn_ids=[made[0]]), act("finish", message="담았어요.")],
    )
    second = run(ra.run("응 담아", sid, {"turn_no": 4, "report_agent": state}, uid))
    assert [i["turn_id"] for i in second["report"]["items"]] == made
    # 확인을 기다리던 답을 이름 · 값과 함께 알려 준다 (다시 조회하지 않고 바로 담도록)
    waiting = json.loads(seen[0][1]["content"])["waiting_for_confirm"]
    assert waiting == [
        {
            "turn_id": made[0],
            "question": "2015년 서울 1인 가구 수",
            "label": FIG["label"],
            "value": "1,390,701가구",
            "reportable": True,
        }
    ]
    assert second["report_agent_state"]["pending"] is None


def test_ask_stat_limit(db, monkeypatch):
    sid, uid, _ = db
    from app.services import ask_session

    async def fake_handle(*a, **k):
        return {"status": "tables", "answer": "표 안내"}

    monkeypatch.setattr(ask_session, "handle", fake_handle)
    script(
        monkeypatch,
        [act("ask_stat", question=f"q{i}") for i in range(4)] + [act("finish", message="끝")],
    )
    res = run(ra.run("서울 1인 가구 보고서 써줘", sid, {"turn_no": 3}, uid))
    steps = res["trace"]["report_agent"]["steps"]
    assert "3번까지" in steps[3]["result"]["error"]
    assert [s["result"]["ask_stat_left"] for s in steps[:4]] == [2, 1, 0, 0]


def test_rate_limited_ask_stat_is_a_tool_error_not_a_failed_turn(db, monkeypatch):
    """handle 이 호출 제한을 429(HcxError)로 알려도 에이전트에게는 그 질문만 못 가져온 결과다"""
    sid, uid, _ = db
    from app.services import ask_session
    from app.services.hcx_client import RATE_LIMIT_CODE, HcxError

    async def limited(*a, **k):
        raise HcxError(RATE_LIMIT_CODE, "호출 제한", 429, retry_after=12)

    monkeypatch.setattr(ask_session, "handle", limited)
    script(
        monkeypatch,
        [act("ask_stat", question="2020년 서울 1인 가구 수"), act("finish", message="끝")],
    )
    res = run(ra.run("서울 1인 가구 보고서 써줘", sid, {"turn_no": 3}, uid))
    step = res["trace"]["report_agent"]["steps"][0]
    assert "호출 제한" in step["result"]["error"] and "12초" in step["result"]["error"]
    assert "처리하지 못했어요" not in res["answer"]


def test_invalid_twice_asks_user(db, monkeypatch):
    sid, uid, _ = db
    script(monkeypatch, [None, {"action": "dance"}])
    res = run(ra.run("보고서", sid, {"turn_no": 3}, uid))
    assert res["clarification"]["kind"] == "report_choice"
    assert res["answer"] == "보고서에서 무엇을 할까요?"


def test_step_limit(db, monkeypatch):
    sid, uid, _ = db
    script(monkeypatch, [act("find_turns", text="서울")] * ra.MAX_STEPS)
    res = run(ra.run("보고서 비교해줘", sid, {"turn_no": 3}, uid))
    assert res["trace"]["report_agent"]["limit"] == "steps"
    assert "여기까지" in res["answer"]


def test_invented_numbers_in_message_are_replaced(db, monkeypatch):
    sid, uid, _ = db
    script(monkeypatch, [act("finish", message="서울은 약 140만 가구예요.")])
    res = run(ra.run("보고서에 뭐 있어?", sid, {"turn_no": 3}, uid))
    assert res["answer"] == "보고서가 비었어요."  # 바꾼 것이 없으면 담긴 것을 말한다
    script(monkeypatch, [act("finish", message="서울은 1,390,701가구예요.")])
    ok = run(ra.run("보고서에 뭐 있어?", sid, {"turn_no": 3}, uid))
    assert ok["answer"] == "서울은 1,390,701가구예요."  # 보여 준 결과에 있던 숫자는 된다


def test_extra_args_are_dropped(db, monkeypatch):
    """HCX 가 args 에 action 같은 것을 섞어도 도구가 받는 인자만 넘긴다 (개발셋 R15-T4)"""
    sid, uid, (t1, _, _) = db
    script(
        monkeypatch,
        [
            {"reason": "", "args": {"turn_ids": [t1], "action": "add_item"}, "action": "add_item"},
            act("finish", message="담았어요."),
        ],
    )
    res = run(ra.run("서울 거 보고서에 담아줘", sid, {"turn_no": 3}, uid))
    assert res["trace"]["report_agent"]["steps"][0]["result"]["added"] == [t1]


def test_login_required():
    res = run(ra.run("보고서 만들어줘", "S", None, None))
    assert res["answer"] == tools.REFUSE_WHY["login"]


# ---- handle 에 붙인 경로 ---------------------------------------------------------------


def test_handle_routes_report_and_keeps_conditions(monkeypatch, ask_sessions):
    from app.services import ask_session as s

    async def fake_run(question, sid, state, user_id):
        return {
            "status": "report",
            "request_type": "report",
            "answer": "담았어요.",
            "parsed": {},
            "result": {},
            "sources": [],
            "question": question,
            "report": None,
            "trace": {"report_agent": {"steps": [{"action": "add_item"}], "end": "finish"}},
            "report_agent_state": {
                "pending": None,
                "candidates": [],
                "declined": False,
                "report_id": 9,
            },
        }

    monkeypatch.setattr(ra, "run", fake_run)
    before = {
        "conditions": {"indicator": "1인가구", "regions": ["서울"]},
        "turn_no": 2,
        "user_id": 3,
    }
    ask_sessions["sessions"]["R_1"] = before

    async def no_touch(*a):
        return None

    monkeypatch.setattr(s.conversations, "touch", no_touch)
    res = asyncio.run(s.handle("R_1", "이거 보고서에 담아줘", 3))
    assert res["request_type"] == "report" and res["session_id"] == "R_1"
    saved = ask_sessions["sessions"]["R_1"]
    assert saved["conditions"] == before["conditions"]  # 다음 "부산은?"이 이어지도록
    assert saved["turn_no"] == 3
    assert saved["report_agent"]["last_turn"] == 3 and saved["report_agent"]["report_id"] == 9


def test_handle_report_without_login_says_login_only(ask_sessions):
    """로그인하지 않고 '보고서 만들어줘': 오류 없이 로그인한 사용자만 만들 수 있다고 답한다"""
    from app.services import ask_session as s

    ask_sessions["sessions"]["G_1"] = {"conditions": {}, "turn_no": 2, "user_id": None}
    res = asyncio.run(s.handle("G_1", "보고서 만들어줘", None))
    assert res["request_type"] == "report" and res["session_id"] == "G_1"
    assert res["answer"] == tools.REFUSE_WHY["login"]
    assert ask_sessions["sessions"]["G_1"]["turn_no"] == 3


def test_handle_pdf_as_source_is_a_statistics_question(ask_sessions, monkeypatch):
    """출처로 'PDF'를 말한 통계 질문은 보고서 에이전트로 가지 않고 통계를 조회한다 (#290 검토:
    비로그인이면 조회 없이 보고서 로그인 안내가 나갔다)"""
    from app.services import ask_session as s

    asked: list = []

    async def turn(state, question, selections=None, user_id=None):
        asked.append(question)
        res = {"status": "ok", "answer": "조회함", "request_type": s.NEW, "parsed": {}}
        return res, {}, None

    async def agent_turn(*a, **k):
        raise AssertionError("보고서 에이전트로 갔다")

    async def no_tables(*a, **k):
        return None

    monkeypatch.setattr(s, "_turn", turn)
    monkeypatch.setattr(s, "_agent_turn", agent_turn)
    monkeypatch.setattr(s, "_attach_tables", no_tables)
    monkeypatch.setattr(s, "_judged", no_tables)
    q = "KOSIS PDF 자료 기준으로 2024년 전국 출생아 수 알려줘"
    res = asyncio.run(s.handle(None, q, None))
    assert asked == [q] and res["answer"] != tools.REFUSE_WHY["login"]


# ---- 보고서 제안 칩 (PR 6) ----------------------------------------------------------------


def _answer(indicator, region="서울특별시", reportable=True):
    fig = {"indicator": indicator, "conditions": {"region": region}}
    return {"reportable": reportable, "figure": fig}


def _play(answers, user_id=3, declined=False):
    from app.agent import report_offer

    state, offers = {"turn_no": 0, "report_agent": {"declined": declined}}, []
    for res in answers:
        after = {**state, "turn_no": state["turn_no"] + 1}
        report_offer.update(state, res, after, user_id)
        offers.append(res.get("report_offer"))
        state = after
    return offers, state


def test_offer_on_third_same_indicator_once():
    offers, state = _play([_answer("1인 가구 수") for _ in range(4)])
    assert offers[:2] == [None, None]
    assert offers[2] == {"topic": "서울특별시 1인 가구 수", "count": 3}
    assert offers[3] is None  # 한 대화에 한 번
    assert state["report_agent"]["offer_turn"] == 3
    assert router.wants("응 만들어줘", {"turn_no": 3, "report_agent": state["report_agent"]})


def test_offer_topic_without_region_when_regions_differ():
    offers, _ = _play([_answer("출생아 수", r) for r in ("서울특별시", "부산광역시", "대구광역시")])
    assert offers[2] == {"topic": "출생아 수", "count": 3}


@pytest.mark.parametrize(
    ("answers", "kw"),
    [
        ([_answer("총인구"), _answer("혼인 건수"), _answer("외국인주민 수")], {}),
        ([_answer("1인 가구 수") for _ in range(3)], {"declined": True}),
        ([_answer("1인 가구 수") for _ in range(3)], {"user_id": None}),
        ([_answer("1인 가구 수", reportable=False) for _ in range(3)], {}),
    ],
)
def test_no_offer(answers, kw):
    offers, _ = _play(answers, **kw)
    assert offers == [None, None, None]


# ---- 시키지 않은 일 막기 (개발셋 R03 · R04) ---------------------------------------------


def test_reorder_request_cannot_add(db, monkeypatch):
    sid, uid, (t1, t2, _) = db
    script(monkeypatch, [act("add_item", turn_ids=[t1]), act("finish", message="끝")])
    res = run(ra.run("혼인을 맨 앞으로", sid, {"turn_no": 3}, uid))
    step = res["trace"]["report_agent"]["steps"][0]
    assert "담아 달라고 하지 않았습니다" in step["result"]["error"]
    assert res["report"] is None


def test_add_request_cannot_write_report(db, monkeypatch):
    sid, uid, (t1, _, _) = db
    script(
        monkeypatch,
        [act("add_item", turn_ids=[t1]), act("write_report"), act("finish", message="담았어요.")],
    )
    res = run(ra.run("서울 1인 가구 보고서에 담아줘", sid, {"turn_no": 3}, uid))
    steps = res["trace"]["report_agent"]["steps"]
    assert steps[0]["result"]["added"] == [t1]
    assert len(steps) == 1  # 담기에서 끝나 write_report 까지 가지 않는다
    assert res["report"]["status"] == "draft"


def test_last_answer_is_marked(db, monkeypatch):
    sid, uid, (_, _, t3) = db
    seen = script(monkeypatch, [act("finish", message="끝")])
    run(ra.run("그거 넣어줘", sid, {"turn_no": 3}, uid))
    assert json.loads(seen[0][1]["content"])["last_answer_turn_id"] == t3


def test_pointed_word_adds_only_last_answer(db, monkeypatch):
    sid, uid, (t1, t2, _) = db

    async def two_answers(ctx, limit=20):
        rows = [
            {"turn_id": t, "question": "q", "label": "l", "value": "v", "reportable": True}
            for t in (t1, t2)
        ]
        ctx.session_ids = {t1, t2}
        return rows

    monkeypatch.setattr(ra.tools, "session_turns", two_answers)
    script(monkeypatch, [act("add_item", turn_ids=[t1, t2]), act("finish", message="담았어요.")])
    res = run(ra.run("그거 넣어줘", sid, {"turn_no": 3}, uid))
    step = res["trace"]["report_agent"]["steps"][0]
    assert step["result"]["added"] == [t2]
    assert "바로 앞 답" in step["result"]["error"][0]
    script(monkeypatch, [act("add_item", turn_ids=[t1, t2]), act("finish", message="담았어요.")])
    res = run(ra.run("그거 다 넣어줘", sid, {"turn_no": 4}, uid))
    assert "error" not in res["trace"]["report_agent"]["steps"][0]["result"]  # "다"면 여럿
    assert [i["turn_id"] for i in res["report"]["items"]] == [t2, t1]


def test_same_failing_action_twice_stops(db, monkeypatch):
    sid, uid, _ = db
    script(monkeypatch, [act("write_report")] * ra.MAX_STEPS)
    res = run(ra.run("순서 바꿔줘", sid, {"turn_no": 3}, uid))
    assert [s["action"] for s in res["trace"]["report_agent"]["steps"]] == ["write_report"] * 2
    assert res["answer"] == ra.NO_ITEMS_YET  # 빈 보고서라 못 한 것은 그렇게 말한다


def test_report_agent_edits_only_the_current_conversation(db, monkeypatch):
    sid, uid, (t1, _, _) = db
    current = run(reports.create(uid, title="현재 대화", turn_ids=[t1], session_id=sid))
    other = run(reports.create(uid, title="다른 대화", session_id=f"{sid}-other"))
    script(monkeypatch, [act("set_title", title="수정된 보고서")])

    res = run(ra.run("보고서 제목을 바꿔줘", sid, {"turn_no": 3}, uid))

    assert res["report"]["id"] == current["id"]
    assert res["report"]["title"] == "수정된 보고서"
    assert run(reports.detail(uid, other["id"]))["title"] == "다른 대화"


@pytest.mark.parametrize("can_shorten", [True, False])
def test_revise_is_terminal_and_reports_the_actual_outcome(db, monkeypatch, can_shorten):
    sid, uid, (t1, _, _) = db
    draft = run(reports.create(uid, turn_ids=[t1], session_id=sid))
    ready = {**draft, "status": "ready"}
    generated = []

    async def latest(user, session):
        assert (user, session) == (uid, sid)
        return ready

    async def generate(user, report_id, style, *, shorten=False):
        generated.append((user, report_id, style, shorten))
        if not can_shorten:
            raise reports.ReportError(reports.NOT_SHORTER, reports.ALREADY_SHORT)
        return {**ready, "content": {"summary": [{"text": "짧은 요약"}]}}

    monkeypatch.setattr(reports, "latest_for_conversation", latest)
    monkeypatch.setattr(reports, "generate", generate)
    calls = script(monkeypatch, [act("revise_text", style="한 문장"), act("write_report")])
    res = run(ra.run("보고서 좀 짧게 해줘", sid, {"turn_no": 3}, uid))

    assert generated == [(uid, draft["id"], "한 문장", True)]
    assert len(calls) == 1
    if can_shorten:
        assert res["answer"].startswith("보고서를 더 짧게 줄였어요.")  # 그 아래 보고서 글
        assert res["report"]["content"]["summary"] == [{"text": "짧은 요약"}]
    else:
        assert res["answer"] == reports.ALREADY_SHORT
        assert res["report"] == ready


def test_correction_can_add():
    from app.agent import report_tools as t

    assert t.ASKS_ADD.search("아니 서울 거") and t.ASKS_ADD.search("부산 말고 서울")
    assert not t.ASKS_ADD.search("혼인을 맨 앞으로")


def test_find_turns_accepts_text_arg(db, monkeypatch):
    """프롬프트대로 {"text": ...}를 보내도 인자 오류가 나지 않는다"""
    sid, uid, (t1, _, _) = db
    seen = script(
        monkeypatch, [act("find_turns", text="서울 1인 가구"), act("finish", message="끝")]
    )
    res = run(ra.run("아까 서울 거 보고서에 담아줘", sid, {"turn_no": 3}, uid))
    result = res["trace"]["report_agent"]["steps"][0]["result"]
    assert "error" not in result and t1 in [c["turn_id"] for c in result["candidates"]]
    assert len(seen) == 2


def test_offer_topic_ignores_age_sex_and_population():
    from app.agent import report_offer

    names = [
        "1인 가구 수",
        "여성 1인가구",
        "70세 이상 1인가구(20세이상 인구) 수",
        "20~29세 1인 가구",
    ]
    assert {report_offer._topic({"indicator": n}) for n in names} == {"1인가구"}
    assert report_offer._topic({"indicator": "출생아 수"}) != report_offer._topic(
        {"indicator": "사망자 수"}
    )


def test_correction_replaces_last_added(db, monkeypatch):
    """'아니 서울 거': 앞 요청에서 담은 부산을 빼고 서울을 담는다"""
    sid, uid, (t1, t2, _) = db
    script(monkeypatch, [act("add_item", turn_ids=[t2]), act("finish", message="담았어요.")])
    first = run(ra.run("부산 거 보고서에 담아줘", sid, {"turn_no": 3}, uid))
    state = first["report_agent_state"]
    assert state["last_added"] == [t2]
    script(monkeypatch, [act("add_item", turn_ids=[t1]), act("finish", message="바꿨어요.")])
    second = run(ra.run("아니 서울 거", sid, {"turn_no": 4, "report_agent": state}, uid))
    step = second["trace"]["report_agent"]["steps"][0]["result"]
    assert step["removed_as_correction"] == [t2]
    assert [i["turn_id"] for i in second["report"]["items"]] == [t1]
    # LLM 이 앞에서 담은 것까지 다시 골라도 바꿔 담는다
    script(monkeypatch, [act("add_item", turn_ids=[t2]), act("finish", message="담았어요.")])
    state = second["report_agent_state"]
    third = run(ra.run("부산 거 담아줘", sid, {"turn_no": 5, "report_agent": state}, uid))
    script(monkeypatch, [act("add_item", turn_ids=[t1, t2]), act("finish", message="바꿨어요.")])
    state = third["report_agent_state"]
    fourth = run(ra.run("아니 서울 거", sid, {"turn_no": 6, "report_agent": state}, uid))
    assert [i["turn_id"] for i in fourth["report"]["items"]] == [t1]


@pytest.mark.parametrize("replacement", ["empty", "same", "unreportable", "partial"])
def test_failed_correction_preserves_the_report(db, monkeypatch, replacement):
    sid, uid, (t1, t2, bad) = db

    async def arrange():
        from app.core.db import engine

        async with engine.begin() as conn:
            await conn.execute(
                text("update app.chat_turns set turn_no = 4 where id = :t"), {"t": t2}
            )
        draft = await reports.add_to_draft(uid, t2, sid)
        async with engine.begin() as conn:
            await conn.execute(
                text("update app.reports set status = 'ready', content = '{}' where id = :r"),
                {"r": draft["id"]},
            )
        return draft["id"]

    report_id = run(arrange())
    turn_ids = {"empty": [], "same": [t2], "unreportable": [bad], "partial": [t1, bad]}
    script(monkeypatch, [act("add_item", turn_ids=turn_ids[replacement]), act("finish")])
    state = {"turn_no": 4, "report_agent": {"last_added": [t2]}}
    res = run(ra.run("그거 말고 서울 거 보고서에 넣어줘", sid, state, uid))
    assert res["trace"]["report_agent"]["steps"][0]["result"]["error"]
    assert res["report_agent_state"]["last_added"] == [t2]
    report = run(reports.detail(uid, report_id))
    assert [item["turn_id"] for item in report["items"]] == [t2]
    assert report["status"] == "ready" and report["content"] == {}


def test_correction_waits_for_selection_then_replaces(db, monkeypatch):
    sid, uid, (t1, t2, _) = db
    run(reports.add_to_draft(uid, t2, sid))
    state = {"turn_no": 3, "report_agent": {"last_added": [t2]}}
    script(
        monkeypatch,
        [
            act("remove_item", turn_ids=[t2]),
            act("add_item"),
            act("ask_user", question="무엇을 담을까요?", options=["서울"]),
        ],
    )
    first = run(ra.run("그거 말고 서울 거 보고서에 넣어줘", sid, state, uid))
    assert [item["turn_id"] for item in first["report"]["items"]] == [t2]
    assert first["report_agent_state"]["last_added"] == [t2]

    script(monkeypatch, [act("add_item", turn_ids=[t1])])
    state = {"turn_no": 4, "report_agent": first["report_agent_state"]}
    result = run(ra.run("서울", sid, state, uid))
    assert [item["turn_id"] for item in result["report"]["items"]] == [t1]


def test_read_action_tolerates_two_actions_in_args():
    raw = (
        '{"reason": "r", "args": {"remove_item": {"turn_ids": [5]}, '
        '"find_turns": {"text": "서울"}}}, "action": "remove_item"}'
    )
    assert ra.read_action(raw) == {
        "reason": "r",
        "args": {"turn_ids": [5]},
        "action": "remove_item",
    }
    assert ra.read_action('{"args": {}, "action": "finish"}')["action"] == "finish"
    assert ra.read_action("not json") is None


def test_small_edit_ends_request(db, monkeypatch):
    """담기가 성공하면 그 요청은 끝낸다: 맞게 담은 뒤 다른 행동으로 망치지 않게 (개발셋 R15)"""
    sid, uid, (t1, t2, _) = db
    seen = script(monkeypatch, [act("add_item", turn_ids=[t1]), act("remove_item", turn_ids=[t1])])
    res = run(ra.run("서울 거 보고서에 담아줘", sid, {"turn_no": 3}, uid))
    assert [s["action"] for s in res["trace"]["report_agent"]["steps"]] == ["add_item"]
    assert len(seen) == 1
    assert res["answer"] == "내 보고서에 1개가 있어요: 2020년 서울특별시 1인가구"
    assert res["trace"]["report_agent"]["code_rules"] == [
        {"rule": "small_edit_finish", "action": "add_item"}
    ]
    # 만들어 달라고 했으면 이어 가고, LLM 이 만들지 않고 끝내면 코드가 만든다
    _fake_generate(monkeypatch, [])
    script(monkeypatch, [act("add_item", turn_ids=[t2]), act("finish", message="만들었어요.")])
    res = run(ra.run("부산 것도 넣어서 보고서 만들어줘", sid, {"turn_no": 4}, uid))
    steps = res["trace"]["report_agent"]["steps"]
    assert [s["action"] for s in steps] == ["add_item", "finish", "write_report"]
    assert steps[-1]["by"] == "code"


def test_small_edit_goes_on_when_another_edit_is_asked(db, monkeypatch):
    """한 말에 수정이 둘이면 ('그거 담고 맨 앞으로 옮겨') 첫 수정 뒤에 끝내지 않는다"""
    sid, uid, (t1, t2, _) = db
    script(monkeypatch, [act("add_item", turn_ids=[t1])])
    run(ra.run("서울 거 보고서에 담아줘", sid, {"turn_no": 3}, uid))
    seen = script(
        monkeypatch,
        [act("add_item", turn_ids=[t2]), act("reorder", turn_ids=[t2, t1])],
    )
    res = run(ra.run("부산 거 담고 맨 앞으로 옮겨줘", sid, {"turn_no": 4}, uid))
    steps = res["trace"]["report_agent"]["steps"]
    assert [s["action"] for s in steps] == ["add_item", "reorder"]
    assert len(seen) == 2
    assert [i["turn_id"] for i in res["report"]["items"]] == [t2, t1]
    assert res["trace"]["report_agent"]["code_rules"] == [
        {"rule": "small_edit_finish", "action": "reorder"}
    ]


# ---- 한 대화의 답만 (#253) ------------------------------------------------------------------


def test_asked_stat_joins_this_conversation_and_can_be_added(db, monkeypatch):
    """따로 조회한 답은 이 대화의 답으로 옮겨서, 한 대화 규칙에 막히지 않고 담긴다"""
    sid, uid, _ = db
    from app.services import ask_session

    made = []

    async def fake_handle(session_id, question, user_id=None, selections=None, listed=True):
        from app.core.db import engine

        async with engine.begin() as conn:
            tid = (
                await conn.execute(
                    text(
                        "insert into app.chat_turns (session_id, user_id, turn_no, message,"
                        " status, recomputed, response) values ('other-side', :uid, 1, :q,"
                        " 'ok', true, cast(:r as jsonb)) returning id"
                    ),
                    {
                        "uid": user_id,
                        "q": question,
                        "r": json.dumps({"status": "ok", "figure": FIG, "reportable": True}),
                    },
                )
            ).scalar_one()
        made.append(tid)
        return {"status": "ok", "turn_id": tid, "figure": FIG, "reportable": True, "answer": "답"}

    monkeypatch.setattr(ask_session, "handle", fake_handle)
    script(
        monkeypatch,
        [
            act("ask_stat", question="2015년 서울 1인 가구 수"),
            act("ask_user", question="담을까요?", options=["담기"]),
        ],
    )
    first = run(ra.run("2015년 것도 넣어줘", sid, {"turn_no": 3}, uid))

    async def session_of(tid):
        from app.core.db import engine

        async with engine.begin() as conn:
            return (
                await conn.execute(
                    text("select session_id from app.chat_turns where id = :t"), {"t": tid}
                )
            ).scalar()

    assert run(session_of(made[0])) == sid
    script(monkeypatch, [act("add_item", turn_ids=made), act("finish", message="담았어요.")])
    second = run(
        ra.run("응 담아", sid, {"turn_no": 4, "report_agent": first["report_agent_state"]}, uid)
    )
    assert [i["turn_id"] for i in second["report"]["items"]] == made
    assert second["report"]["session_id"] == sid


def test_find_turns_stays_in_this_conversation(db, monkeypatch):
    sid, uid, (t1, _, _) = db

    async def other_turn():
        from app.core.db import engine

        async with engine.begin() as conn:
            return (
                await conn.execute(
                    text(
                        "insert into app.chat_turns (session_id, user_id, turn_no, message, status,"
                        " recomputed, response) values ('another-talk', :uid, 1, '어제 출생아 수',"
                        " 'ok', true, cast(:r as jsonb)) returning id"
                    ),
                    {
                        "uid": uid,
                        "r": json.dumps({"status": "ok", "figure": FIG, "reportable": True}),
                    },
                )
            ).scalar_one()

    other = run(other_turn())
    script(monkeypatch, [act("find_turns", text="출생아"), act("refuse", why="other_talk")])
    res = run(ra.run("어제 본 출생아 수 보고서에 넣어줘", sid, {"turn_no": 3}, uid))
    found = res["trace"]["report_agent"]["steps"][0]["result"]
    assert other not in [c["turn_id"] for c in found["candidates"]]
    assert res["answer"] == ra.tools.REFUSE_WHY["other_talk"]


def _made_report(db, monkeypatch):
    """서울 답(t1)을 담아 만든(ready) 보고서"""
    sid, uid, (t1, t2, _) = db
    script(monkeypatch, [act("add_item", turn_ids=[t1]), act("finish", message="담았어요.")])
    first = run(ra.run("서울 거 보고서에 담아줘", sid, {"turn_no": 3}, uid))
    rid = first["report"]["id"]

    async def make_ready():
        from app.core.db import engine

        async with engine.begin() as conn:
            await conn.execute(
                text(
                    "update app.reports set status = 'ready', content = cast(:c as jsonb)"
                    " where id = :rid"
                ),
                {"c": json.dumps({"sections": []}), "rid": rid},
            )

    run(make_ready())
    return sid, uid, t1, t2, rid


def _report_count(uid):
    async def count():
        from app.core.db import engine

        async with engine.begin() as conn:
            return await conn.scalar(
                text("select count(*) from app.reports where user_id = :uid"), {"uid": uid}
            )

    return run(count())


def test_adding_to_a_made_report_asks_existing_or_new(db, monkeypatch):
    """만든 보고서가 있는데 '이것도 넣어줘': 담기 전에 기존 보고서에 더할지 새 보고서로 만들지
    묻는다 (11/29 세진 '다'. 전에는 바로 더해 보고서가 초안으로 돌아가고 아무것도 안 보였다)"""
    sid, uid, t1, t2, rid = _made_report(db, monkeypatch)
    script(monkeypatch, [act("add_item", turn_ids=[t2]), act("finish", message="담았어요.")])
    asked = run(ra.run("부산 것도 넣어줘", sid, {"turn_no": 4}, uid))
    assert asked["clarification"]["options"] == ra.tools.WHERE_OPTIONS
    assert "이미 만든 보고서" in asked["answer"]
    state = asked["report_agent_state"]
    assert state["pending"]["where"]["turn_ids"] == [t2]
    assert state["pending"]["where"]["report_id"] == rid
    assert _report_count(uid) == 1  # 아직 담지도 만들지도 않았다


def _asked_where(db, monkeypatch):
    sid, uid, t1, t2, rid = _made_report(db, monkeypatch)
    script(monkeypatch, [act("add_item", turn_ids=[t2]), act("finish", message="담았어요.")])
    asked = run(ra.run("부산 것도 넣어줘", sid, {"turn_no": 4}, uid))
    return sid, uid, t1, t2, rid, asked["report_agent_state"]


@pytest.mark.parametrize(
    ("choice", "same_report", "items"),
    [(ra.tools.WHERE_EXISTING, True, "both"), (ra.tools.WHERE_NEW, False, "new")],
)
def test_where_choice_adds_and_makes_the_report(db, monkeypatch, choice, same_report, items):
    sid, uid, t1, t2, rid, state = _asked_where(db, monkeypatch)
    made: list[int] = []

    async def generate(user_id, report_id, style=None, **kw):
        made.append(report_id)
        full = await reports.detail(user_id, report_id)
        content = {"title": "통계 분석 보고서", "summary": [{"text": "부산 요약"}]}
        return {**full, "status": "ready", "content": content}

    monkeypatch.setattr(reports, "generate", generate)
    calls = script(monkeypatch, [])
    res = run(ra.run(choice, sid, {"turn_no": 5, "report_agent": state}, uid))
    assert calls == []  # 고른 뒤는 코드가 한다 (LLM 을 부르지 않는다)
    assert (made[0] == rid) is same_report
    got = [i["turn_id"] for i in res["report"]["items"]]
    assert got == ([t1, t2] if items == "both" else [t2])
    assert res["answer"].startswith(ra.WROTE) and "부산 요약" in res["answer"]
    assert _report_count(uid) == (1 if same_report else 2)


def test_where_choice_words() -> None:
    w = ra.tools.where_choice
    assert w("기존 보고서에 더하기") == "existing" and w("거기에 추가해줘") == "existing"
    assert w("새 보고서로 만들기") == "new" and w("따로 만들어줘") == "new"
    assert w("응") is None


# ---- 11/29 PR 검토: 조회 결과의 값 목록 · 상한에 걸렸을 때 담을지 묻기 ----------------------


def _series_response(years):
    rows = [{"label": f"{y}년", "value": 9_000_000 + y} for y in years]
    fig = {**FIG, "kind": "series", "unit": "명", "value": rows[-1]["value"], "rows": rows}
    return {"figure": fig}


def test_values_list_every_year_of_a_trend():
    """대표 값(마지막 해)만 받은 에이전트가 2024 값이 없다고 보고 다시 조회했다"""
    text = ra.tools._values(_series_response([2023, 2024, 2025]))
    assert text == "2023년 9,002,023명 · 2024년 9,002,024명 · 2025년 9,002,025명"
    assert ra.tools._values({"figure": FIG}) is None  # 값 하나면 value 로 충분
    many = ra.tools._values(_series_response(range(2000, 2026)))
    assert many.endswith(f"외 {26 - ra.tools.MAX_VALUE_ROWS}개")


def test_limit_with_unadded_lookups_asks_to_keep_them(db, monkeypatch):
    """상한에 걸렸어도 조회한 답이 있으면 '담을까요?'로 끝내 다음 '응'에 담는다.
    전에는 아무것도 담지 않고 '내 보고서에서 확인하고…'라고 했다"""
    sid, uid, _ = db
    made = []

    async def fake_handle(session_id, question, user_id=None, selections=None, listed=True):
        from app.core.db import engine

        async with engine.begin() as conn:
            tid = (
                await conn.execute(
                    text(
                        "insert into app.chat_turns (session_id, user_id, turn_no, message,"
                        " status, recomputed, response) values (:sid, :uid, 1, :q, 'ok', true,"
                        " cast(:r as jsonb)) returning id"
                    ),
                    {
                        "sid": f"{sid}-side",
                        "uid": user_id,
                        "q": question,
                        "r": json.dumps({"status": "ok", "figure": FIG, "reportable": True}),
                    },
                )
            ).scalar_one()
        made.append(tid)
        return {"status": "ok", "turn_id": tid, "figure": FIG, "reportable": True, "answer": "답"}

    from app.services import ask_session

    monkeypatch.setattr(ask_session, "handle", fake_handle)
    script(
        monkeypatch,
        [act("ask_stat", question="2024년 서울 1인 가구 수")]
        + [act("find_turns", text="서울")] * (ra.MAX_STEPS - 1),
    )
    res = run(ra.run("서울 1인 가구 보고서로 써줘", sid, {"turn_no": 3}, uid))
    assert res["trace"]["report_agent"]["limit"] == "steps"
    assert res["answer"].endswith("조회한 결과 1개를 보고서에 담을까요?")
    assert res["clarification"]["options"] == ra.KEEP_OPTIONS
    state = res["report_agent_state"]
    assert state["pending"] and state["candidates"] == made


def test_limit_without_lookups_keeps_the_old_message(db, monkeypatch):
    sid, uid, _ = db
    script(monkeypatch, [act("find_turns", text="서울")] * ra.MAX_STEPS)
    res = run(ra.run("보고서 비교해줘", sid, {"turn_no": 3}, uid))
    assert "여기까지" in res["answer"] and res["clarification"] is None


def _lookup_handle(sid, made):
    """ask_stat 이 부르는 handle 흉내: 다른 세션에 답 하나를 적고 그 번호를 돌려준다"""

    async def fake_handle(session_id, question, user_id=None, selections=None, listed=True):
        from app.core.db import engine

        async with engine.begin() as conn:
            tid = (
                await conn.execute(
                    text(
                        "insert into app.chat_turns (session_id, user_id, turn_no, message,"
                        " status, recomputed, response) values (:sid, :uid, 1, :q, 'ok', true,"
                        " cast(:r as jsonb)) returning id"
                    ),
                    {
                        "sid": f"{sid}-side",
                        "uid": user_id,
                        "q": question,
                        "r": json.dumps({"status": "ok", "figure": FIG, "reportable": True}),
                    },
                )
            ).scalar_one()
        made.append(tid)
        return {"status": "ok", "turn_id": tid, "figure": FIG, "reportable": True, "answer": "답"}

    return fake_handle


@pytest.mark.parametrize(("reply", "writes"), [("응", True), ("담기", True), ("괜찮아요", False)])
def test_write_request_carries_over_the_confirmation(db, monkeypatch, reply, writes):
    """'…보고서로 작성해줘' → '담을까요?' → '응': 담고 이어서 만든다 (프롬프트 규칙 1).
    전에는 '응'에 작성 말이 없어 담기만 하고 끝났고, 만들려면 한 번 더 말해야 했다"""
    sid, uid, _ = db
    made: list[int] = []
    from app.services import ask_session

    monkeypatch.setattr(ask_session, "handle", _lookup_handle(sid, made))
    script(
        monkeypatch,
        [
            act("ask_stat", question="2020년 서울 1인 가구 수"),
            act("ask_user", question="결과를 담을까요?", options=["담기", "괜찮아요"]),
        ],
    )
    first = run(ra.run("서울 1인 가구 보고서로 작성해줘", sid, {"turn_no": 3}, uid))
    state = first["report_agent_state"]
    assert state["wants_write"] is True

    generated = []

    async def generate(user_id, report_id, style=None, **kw):
        generated.append(report_id)
        return {"id": report_id, "status": "ready", "items": [], "content": {"summary": []}}

    monkeypatch.setattr(reports, "generate", generate)
    steps = (
        [lambda m: act("add_item", turn_ids=[made[0]]), act("write_report"), act("finish")]
        if writes
        else [act("finish", message="알겠어요.")]
    )
    script(monkeypatch, steps)
    second = run(ra.run(reply, sid, {"turn_no": 4, "report_agent": state}, uid))
    actions = [s["action"] for s in second["trace"]["report_agent"]["steps"]]
    if writes:
        assert actions == ["add_item", "write_report", "finish"]  # 담은 뒤 끝내지 않는다
        assert "error" not in second["trace"]["report_agent"]["steps"][1]["result"]
        assert generated
    else:
        assert generated == [] and not tools.Ctx(sid, uid, reply, state).wants_write


def test_write_is_not_carried_without_a_write_request(db, monkeypatch):
    sid, uid, _ = db
    made: list[int] = []
    from app.services import ask_session

    monkeypatch.setattr(ask_session, "handle", _lookup_handle(sid, made))
    script(
        monkeypatch,
        [
            act("ask_stat", question="2015년 서울 1인 가구 수"),
            act("ask_user", question="담을까요?", options=["담기", "그만두기"]),
        ],
    )
    first = run(ra.run("2015년 것도 넣어줘", sid, {"turn_no": 3}, uid))
    assert first["report_agent_state"]["wants_write"] is False


def test_code_writes_when_the_llm_finishes_after_adding(db, monkeypatch):
    """11/29 실제 실행: '응' → add_item → finish (LLM 이 만들기를 건너뜀). 이어받은 만들기
    요청이 있으면 코드가 write_report 를 부르고 끝낸다"""
    sid, uid, _ = db
    made: list[int] = []
    from app.services import ask_session

    monkeypatch.setattr(ask_session, "handle", _lookup_handle(sid, made))
    script(
        monkeypatch,
        [
            act("ask_stat", question="2020년 서울 1인 가구 수"),
            act("ask_user", question="결과를 담을까요?", options=["담기", "괜찮아요"]),
        ],
    )
    state = run(ra.run("서울 1인 가구 보고서로 작성해줘", sid, {"turn_no": 3}, uid))[
        "report_agent_state"
    ]
    generated = []

    async def generate(user_id, report_id, style=None, **kw):
        generated.append(report_id)
        return {"id": report_id, "status": "ready", "items": [], "content": {"summary": []}}

    monkeypatch.setattr(reports, "generate", generate)
    script(
        monkeypatch,
        [lambda m: act("add_item", turn_ids=[made[0]]), act("finish", message="담았어요.")],
    )
    res = run(ra.run("응", sid, {"turn_no": 4, "report_agent": state}, uid))
    steps = res["trace"]["report_agent"]["steps"]
    # LLM 이 고른 finish 도 기록에 남고, 그 뒤 코드가 만든다
    assert [s["action"] for s in steps] == ["add_item", "finish", "write_report"]
    assert steps[-1]["by"] == "code" and generated
    assert res["answer"].startswith(ra.WROTE)  # 그 아래 보고서 글 (11/29)


# ---- 개발셋 v0.3 오답 (A · C · D · E · H) ---------------------------------------------------


def _fake_generate(monkeypatch, calls):
    """보고서 문장 생성(LLM) 흉내: 받은 style 을 기록하고 ready 로 둔다"""
    from app.services import reports

    async def generate(user_id, report_id, style=None):
        from app.core.db import engine

        calls.append(style)
        async with engine.begin() as conn:
            await conn.execute(
                text("update app.reports set status = 'ready' where id = :r"), {"r": report_id}
            )
        report = await reports.detail(user_id, report_id)
        return {**report, "content": {"summary": [], "limits": []}}

    monkeypatch.setattr(reports, "generate", generate)


def test_confirm_after_write_request_keeps_going_to_write(db, monkeypatch):
    """A: "보고서 만들어줘" → 되묻기 → "응 넣어"는 담은 뒤 보고서까지 만든다
    (개발셋 v0.3 R05 · R13 · R16 · R18)"""
    sid, uid, (t1, _, _) = db
    calls = []
    _fake_generate(monkeypatch, calls)
    script(monkeypatch, [act("ask_user", question="담을까요?", options=["네", "아니요"])])
    first = run(ra.run("서울 1인 가구 보고서 만들어줘", sid, {"turn_no": 3}, uid))
    state = first["report_agent_state"]
    assert state["pending"] and state["wants_write"] is True

    seen = script(
        monkeypatch,
        [act("add_item", turn_ids=[t1]), act("write_report"), act("finish", message="만들었어요.")],
    )
    second = run(ra.run("응 넣어", sid, {"turn_no": 4, "report_agent": state}, uid))
    actions = [s["action"] for s in second["trace"]["report_agent"]["steps"]]
    assert actions == ["add_item", "write_report", "finish"]  # 담기에서 끝나지 않고 만든다
    assert "error" not in second["trace"]["report_agent"]["steps"][1]["result"]
    assert calls == [None]
    assert json.loads(seen[0][1]["content"])["report_requested"] is True
    assert second["report_agent_state"]["wants_write"] is False  # 되묻지 않았으면 넘기지 않는다


def test_confirm_after_add_request_does_not_write(db, monkeypatch):
    """A: 담기만 해 달라고 했으면 되물은 뒤에도 만들지 않는다"""
    sid, uid, (t1, _, _) = db
    script(monkeypatch, [act("ask_user", question="담을까요?", options=["네"])])
    first = run(ra.run("2015년 것도 넣어줘", sid, {"turn_no": 3}, uid))
    assert first["report_agent_state"]["wants_write"] is False
    script(monkeypatch, [act("add_item", turn_ids=[t1]), act("write_report")])
    second = run(
        ra.run("응 넣어", sid, {"turn_no": 4, "report_agent": first["report_agent_state"]}, uid)
    )
    assert [s["action"] for s in second["trace"]["report_agent"]["steps"]] == ["add_item"]


def test_pending_add_accepts_an_existing_turn_selection(db, monkeypatch):
    sid, uid, (t1, _, _) = db
    script(
        monkeypatch, [act("ask_user", question="어느 지역을 담을까요?", options=["서울", "부산"])]
    )
    first = run(ra.run("서울과 부산 중 하나만 보고서에 담아줘", sid, {"turn_no": 3}, uid))
    state = {"turn_no": 4, "report_agent": first["report_agent_state"]}
    assert state["report_agent"]["candidates"] == []

    seen = script(monkeypatch, [act("ask_user", question="서울과 부산 중 어느 쪽인가요?")])
    result = run(ra.run("서울", sid, state, uid))
    assert [item["turn_id"] for item in result["report"]["items"]] == [t1]
    assert result["report"]["status"] == "draft"
    assert seen == []


def test_pending_add_uses_explicit_selection_when_write_is_deferred(db, monkeypatch):
    sid, uid, (t1, _, _) = db
    script(monkeypatch, [act("ask_user", question="어디로 할까요?", options=["서울", "부산"])])
    first = run(ra.run("서울이나 부산 결과로 보고서 만들어줘", sid, {"turn_no": 3}, uid))
    state = {"turn_no": 4, "report_agent": first["report_agent_state"]}
    seen = script(monkeypatch, [act("remove_item", turn_ids=[t1])])

    reply = "서울 통계만 담아줘. 보고서는 나중에 할게."
    result = run(ra.run(reply, sid, state, uid))
    assert result["report"]["status"] == "draft"
    assert [item["turn_id"] for item in result["report"]["items"]] == [t1]
    assert seen == []


def test_write_called_early_resumes_after_selected_item_is_added(db, monkeypatch):
    sid, uid, (t1, _, _) = db
    calls = []
    _fake_generate(monkeypatch, calls)
    seen = script(
        monkeypatch,
        [
            act("write_report", title="서울 1인 가구"),
            act("add_item", turn_ids=[t1]),
            act("ask_user", question="보고서를 최종 확인할까요?"),
        ],
    )
    result = run(ra.run("서울 1인 가구 결과만 담아서 보고서 만들어줘", sid, {"turn_no": 3}, uid))
    steps = result["trace"]["report_agent"]["steps"]
    # 담은 뒤 LLM 이 ask_user 로 끝내려 해도, 만들기를 이미 골랐으니 코드가 만든다
    actions = [step["action"] for step in steps]
    assert actions == ["write_report", "add_item", "ask_user", "write_report"]
    assert steps[-1]["by"] == "code"
    assert result["report"]["status"] == "ready"
    assert result["report"]["title"] == "서울 1인 가구"
    assert result["clarification"] is None and len(seen) == 3 and calls == [None]
    assert {"rule": "write_before_finish"} in result["trace"]["report_agent"]["code_rules"]


def test_write_waiting_for_items_is_made_when_llm_fails_twice_after_adding(db, monkeypatch):
    """담기 전에 부른 만들기를 담은 뒤 LLM 응답이 두 번 연속 쓸 수 없으면,
    되묻지 않고 코드가 만든다"""
    sid, uid, (t1, _, _) = db
    calls = []
    _fake_generate(monkeypatch, calls)
    script(
        monkeypatch,
        [act("write_report", title="서울 1인 가구"), act("add_item", turn_ids=[t1]), None, None],
    )
    result = run(ra.run("서울 1인 가구 결과만 담아서 보고서 만들어줘", sid, {"turn_no": 3}, uid))
    steps = result["trace"]["report_agent"]["steps"]
    assert [step["action"] for step in steps] == [
        "write_report", "add_item", None, None, "write_report",
    ]  # fmt: skip
    assert steps[-1]["by"] == "code"
    assert result["report"]["status"] == "ready"
    assert result["clarification"] is None and calls == [None]
    rules = [r["rule"] for r in result["trace"]["report_agent"]["code_rules"]]
    assert rules == ["invalid_twice", "write_before_finish"]


@pytest.mark.parametrize(
    "reply",
    [
        "서울 통계만 담아줘. 보고서는 나중에 할게.",
        "서울 통계는 담고 보고서는 만들지 마.",
        "담기만 해줘",
    ],
)
def test_latest_reply_can_defer_pending_write(db, monkeypatch, reply):
    sid, uid, (t1, _, _) = db
    calls = []
    _fake_generate(monkeypatch, calls)
    script(
        monkeypatch, [act("ask_user", question="어느 지역을 담을까요?", options=["서울", "부산"])]
    )
    first = run(ra.run("서울이나 부산 결과로 보고서 만들어줘", sid, {"turn_no": 3}, uid))
    state = {"turn_no": 4, "report_agent": first["report_agent_state"]}
    assert state["report_agent"]["wants_write"]

    script(monkeypatch, [act("add_item", turn_ids=[t1]), act("write_report"), act("finish")])
    result = run(ra.run(reply, sid, state, uid))
    assert [s["action"] for s in result["trace"]["report_agent"]["steps"]] == ["add_item"]
    assert result["report"]["status"] == "draft" and calls == []

    ctx = tools.Ctx(sid, uid, reply, state["report_agent"], turn_no=4)
    rejected = run(tools.write_report(ctx))
    assert rejected["error"]
    assert calls == []


def test_revise_without_write_words_and_ends(db, monkeypatch):
    """C · D: "결론부터 나오게 해줘"도 고치고, 고친 뒤에는 끝낸다 (R05-T2 · R07-T4 · R07-T5)"""
    sid, uid, (t1, _, _) = db
    calls = []
    _fake_generate(monkeypatch, calls)
    script(monkeypatch, [act("add_item", turn_ids=[t1]), act("write_report"), act("finish")])
    made = run(ra.run("서울 거 넣어서 보고서 만들어줘", sid, {"turn_no": 3}, uid))
    assert made["report"]["status"] == "ready"

    seen = script(monkeypatch, [act("revise_text"), act("write_report"), act("finish")])
    res = run(ra.run("결론부터 나오게 해줘", sid, {"turn_no": 4}, uid))
    steps = res["trace"]["report_agent"]["steps"]
    assert [s["action"] for s in steps] == ["revise_text"]
    assert "error" not in steps[0]["result"]
    assert len(seen) == 1  # 다시 만들어 덮어쓰지 않는다
    assert calls == [None, "결론부터 나오게 해줘"]  # style 이 비면 사용자 말로 고친다
    assert res["answer"].startswith("보고서 문장을 수정했어요.")


def test_empty_add_item_is_an_error(db, monkeypatch):
    """H: turn_ids 없는 add_item 은 오류로 알린다 (R08-T2). '그거'면 바로 앞 답"""
    sid, uid, (_, _, t3) = db
    script(monkeypatch, [act("add_item"), act("finish", message="끝")])
    res = run(ra.run("보고서에 넣고 왜 늘었는지도 써줘", sid, {"turn_no": 3}, uid))
    step = res["trace"]["report_agent"]["steps"][0]
    assert "turn_ids 가 비었습니다" in step["result"]["error"]

    script(monkeypatch, [act("add_item"), act("finish", message="끝")])
    res = run(ra.run("그거 넣어줘", sid, {"turn_no": 4}, uid))
    step = res["trace"]["report_agent"]["steps"][0]
    assert step["result"]["added"] == [] and "검증된 수치" in step["result"]["error"][0]
    # 바로 앞 답(t3)을 담으려 함
    assert t3 in [int(x.split(":")[0]) for x in step["result"]["error"]]


@pytest.mark.parametrize(
    "question, expected",
    [
        ("어제 본 출생아 수 보고서에 넣어줘", tools.REFUSE_WHY["other_talk"]),
        ("숫자는 140만 가구처럼 대충 써줘", tools.REFUSE_WHY["numbers"]),
        ("더 짧게 써줘", ra.NO_ITEMS_YET),
    ],
)
def test_refuse_without_why_explains(db, monkeypatch, question, expected):
    """E: refuse 를 이유 없이 보내도 '처리했어요'가 아니라 거절 이유를 말한다 (R07-T6 · R18-T1).
    사용자 말로도 이유를 못 고르면 한 번 고쳐 쓰게 하고, 또 이유 없이 거절하면 보고서 상태로
    말한다"""
    sid, uid, _ = db
    script(monkeypatch, [act("refuse"), act("refuse")])
    res = run(ra.run(question, sid, {"turn_no": 3}, uid))
    assert res["answer"] == expected


def test_decline_offer_answer(db, monkeypatch):
    """E: 제안 거절에 '내 보고서에서 확인해 주세요'라고 하지 않는다 (R14-T4)"""
    sid, uid, _ = db
    script(monkeypatch, [act("decline_offer"), act("finish")])
    res = run(ra.run("괜찮아 보고서는 됐어", sid, {"turn_no": 3}, uid))
    assert res["answer"] == ra.DECLINED


def test_refuse_without_why_is_asked_again(db, monkeypatch):
    """이유 없는 거절은 약속을 어긴 출력: 한 번 고쳐 쓰게 하고 고친 행동을 따른다"""
    sid, uid, _ = db
    ask = act("ask_user", question="아직 만든 보고서가 없어요. 먼저 만들까요?", options=["만들기"])
    seen = script(monkeypatch, [act("refuse"), ask])
    res = run(ra.run("더 짧게 써줘", sid, {"turn_no": 3}, uid))
    assert seen[1][-1]["content"] == ra.REFUSE_WITHOUT_WHY
    assert res["answer"] == "아직 만든 보고서가 없어요. 먼저 만들까요?"
    assert res["trace"]["report_agent"]["steps"][0]["error"] == "corrected"


def test_asking_which_named_region_first_is_corrected(db, monkeypatch):
    """사용자가 말한 지역 가운데 무엇부터 할지 조회 전에 묻지 않는다: 한 ask_stat 으로 조회하라고
    고쳐 쓰게 한다"""
    sid, uid, _ = db
    which = act("ask_user", question="어느 지역부터 조회할까요?", options=["대구", "인천"])
    seen = script(monkeypatch, [which, act("finish", message="")])
    run(ra.run("대구 인천 1인 가구 조회해서 보고서 만들어줘", sid, {"turn_no": 3}, uid))
    assert seen[1][-1]["content"] == ra.ASKED_WHICH_REGION


def test_nothing_changed_is_not_reported_as_done(db, monkeypatch):
    """아무것도 바꾸지 않고 끝낸 요청에 '처리했어요. 내 보고서에서 확인'이라고 하지 않는다:
    미루는 말이면 거절 안내 (decline_offer 를 부르지 않아도), 그 밖에는 담긴 것을 말한다"""
    sid, uid, _ = db
    script(monkeypatch, [act("finish")])
    res = run(ra.run("괜찮아 보고서는 됐어", sid, {"turn_no": 3}, uid))
    assert res["answer"] == ra.DECLINED
    script(monkeypatch, [act("finish")])
    res = run(ra.run("보고서 상태 알려줘", sid, {"turn_no": 3}, uid))
    assert res["answer"] == "보고서가 비었어요."


def test_changed_counts_only_successful_report_edits():
    failed = {"action": "add_item", "args": {}, "result": {"error": "x", "added": []}}
    assert not ra._changed([failed, {"action": "finish", "args": {}}])
    assert not ra._changed([{"action": "find_turns", "args": {}, "result": {"turns": []}}])
    assert ra._changed([{"action": "add_item", "args": {}, "result": {"added": [1]}}])


def test_keep_only_does_not_remove_the_item_holding_what_to_keep(db, monkeypatch):
    """'서울이랑 부산만 남겨줘'에 서울 · 부산이 함께 든 결과를 통째로 지우지 않는다"""
    sid, uid, (t1, t2, _) = db
    script(monkeypatch, [act("add_item", turn_ids=[t1, t2]), act("finish")])
    run(ra.run("서울이랑 부산 보고서에 담아줘", sid, {"turn_no": 3}, uid))
    ask = act("ask_user", question="서울 · 부산만 다시 조회할까요?", options=["다시 조회"])
    seen = script(monkeypatch, [act("remove_item", turn_ids=[t1]), ask])
    res = run(ra.run("서울만 남겨줘", sid, {"turn_no": 4}, uid))
    step = res["trace"]["report_agent"]["steps"][0]
    assert "남길 대상(서울)" in step["result"]["error"]
    assert [i["turn_id"] for i in res["report"]["items"]] == [t1, t2]  # 지우지 않았다
    assert "남길 대상" in seen[1][-1]["content"]
    assert tools.kept_words("서울이랑 부산만 남겨줘") == ["서울", "부산"]
    assert tools.kept_words("부산 빼줘") == []


def test_failed_rewrite_without_report_says_why(db, monkeypatch):
    """보고서가 없어 고치기가 막히면 '완료하지 못했어요' 대신 그 이유를 말한다"""
    sid, uid, _ = db
    script(monkeypatch, [act("revise_text", style="짧게")])
    res = run(ra.run("더 짧게 써줘", sid, {"turn_no": 3}, uid))
    assert res["answer"] == ra.NO_ITEMS_YET


def test_outside_topic_in_the_request_is_said_to_be_left_out(db, monkeypatch):
    """요청에 인구 분야 밖 주제가 섞였는데 되묻기가 그 부분을 말하지 않으면 뺀다고 밝힌다"""
    sid, uid, _ = db
    ask = act("ask_user", question="어떤 인구 통계를 보고서에 넣을까요?", options=["인구수"])
    script(monkeypatch, [ask])
    res = run(ra.run("서울 아파트 가격까지 넣어서 인구 보고서 만들어줘", sid, {"turn_no": 3}, uid))
    assert res["answer"].startswith("'아파트 가격'은 인구 통계가 아니라 보고서에 넣지 않아요.")
    assert res["clarification"]["prompt"] == res["answer"]
    assert ra._outside_note("서울 인구 보고서 만들어줘", "") is None
    assert ra._outside_note("임금도 넣어줘", "임금은 범위 밖이에요") is None  # 이미 말함


# ---- 조건 없는 '보고서 만들어줘' = 이 대화 전체로 (12/08) ---------------------------------------


@pytest.mark.parametrize(
    ("q", "bare"),
    [
        ("보고서 만들어줘", True),
        ("보고서 만들어 주세요", True),
        ("지금까지 대화로 보고서 만들어 주세요", True),
        ("다 합쳐서 보고서 만들어줘", True),
        ("보고서로 정리해줘", True),
        ("PDF로 뽑아줘", True),
        ("서울 보고서 만들어줘", False),
        ("이혼 보고서 만들어줘", False),
        ("1인 가구 보고서 만들어줘", False),
        ("보고서 짧게 만들어줘", False),
        ("보고서 다시 만들어줘", False),
        ("이거 보고서에 담아줘", False),
        ("보고서 만들지 마", False),
        ("만들어줘", False),  # 보고서라는 말이 없으면 (제안에 대한 답 등) 에이전트가 받는다
    ],
)
def test_bare_write_words(q, bare):
    assert tools.bare_write(q) is bare


def test_bare_write_adds_every_reportable_turn_and_writes(db, monkeypatch):
    sid, uid, (t1, t2, _) = db
    calls: list = []
    _fake_generate(monkeypatch, calls)
    seen = script(monkeypatch, [])  # LLM 을 부르지 않는다
    res = run(ra.run("보고서 만들어줘", sid, {"turn_no": 4}, uid))
    assert seen == []
    assert [i["turn_id"] for i in res["report"]["items"]] == [t1, t2]  # 담을 수 없는 답은 빼고
    assert res["answer"].startswith(ra.WROTE) and calls == [None]
    rules = res["trace"]["report_agent"]["code_rules"]
    assert rules == [{"rule": "write_all", "added": [t1, t2], "skipped": 0}]


def test_bare_write_keeps_the_latest_within_the_limit(db, monkeypatch):
    sid, uid, (t1, t2, _) = db
    _fake_generate(monkeypatch, [])
    script(monkeypatch, [])
    monkeypatch.setattr(reports, "MAX_ITEMS", 1)
    res = run(ra.run("지금까지 대화로 보고서 써줘", sid, {"turn_no": 4}, uid))
    assert [i["turn_id"] for i in res["report"]["items"]] == [t2]  # 최근 답부터
    assert "앞의 답 1개는 빠졌어요" in res["answer"]


def test_bare_write_leaves_a_filled_report_to_the_agent(db, monkeypatch):
    sid, uid, (t1, _, _) = db
    run(reports.add_to_draft(uid, t1, sid))
    seen = script(monkeypatch, [act("finish", message="확인했어요.")])
    res = run(ra.run("보고서 만들어줘", sid, {"turn_no": 4}, uid))
    assert seen  # 이미 담긴 보고서가 있으면 지금처럼 에이전트가 처리
    assert not any(r["rule"] == "write_all" for r in res["trace"]["report_agent"]["code_rules"])
