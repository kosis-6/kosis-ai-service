"""새 흐름(askflow)을 기존 /ask 자리에서 돌리기 (설정 ASK_FLOW=askflow, 기본은 기존 경로).

지금 화면(frontend/src/chat)은 /ask 의 AskResponse 모양을 읽는다. 여기서는
  1. 그래프를 돌려 respond.build 로 새 응답을 만들고 (/ask/v2 와 같은 일)
  2. 그것을 화면이 읽는 모양으로 바꾸고 (to_legacy — 모양만 바꾼다. 답 · 값은 고치지 않는다)
  3. 기존 대화 기록(app.chat_turns · 대화 목록 · 'ask:' 상태)에 남겨
     지난 대화 · 보고서가 그대로 돈다.
보고서 말("보고서 만들어줘", 제안 칩 수락 등)은 기존 보고서 에이전트로 보낸다 (보고서를 만드는 길은
하나 — ask_session._agent_turn). 되묻기의 기다림은 askflow 세션('flow:')이 따로 들고 있다.
"""

import asyncio
import json
import logging
import secrets
import time
from typing import Any

from app.askflow import follow, graph, reflect, respond, session, tables

logger = logging.getLogger(__name__)

# 이어 묻기 갈래 → 화면 request_type (화면은 chart · summary 면 '수치와 계산식 보기'를 숨기고,
# detail 이면 펼쳐 둔다)
REQUEST_TYPE = {
    "new": "new",
    "followup": "change",
    "clarify_reply": "reply",
    "chart": "chart",
    "summary": "summary",
    "explain": "detail",
    "unclear": "new",
}

# 새 응답 status → 화면 status. 화면은 'ok'(수치 답) · 'tables'(표 안내)만 따로 그리고
# 나머지는 말풍선 + (있으면) 선택지 버튼으로 그린다
STATUS = {"answered": "ok", "tables": "tables", "clarify": "clarify", "failed": "failed"}


def to_legacy(
    resp: dict[str, Any], pending_used: bool = False, state: dict | None = None
) -> dict[str, Any]:
    """respond.build 결과 → 지금 화면의 AskResponse 모양 (AskResponse(**out) 가 통과하는 모양)"""
    status = resp["status"]
    if status == "refused":
        legacy_status = (resp.get("refusal") or {}).get("reason_code") or "out_of_scope"
    else:
        legacy_status = STATUS.get(status, "failed")
    out: dict[str, Any] = {
        "status": legacy_status,
        "answer": _answer_text(resp),
        "parsed": {},
        "result": {"status": legacy_status, "flow": "askflow"},
        "sources": resp.get("sources") or [],
        "chart": resp.get("chart"),
        "summary": resp.get("summary"),
        "session_id": resp.get("session_id"),
        "request_type": "reply" if pending_used else "new",
        "applied": applied(state) if state and status == "answered" else [],
        "notice": resp.get("notice"),
        "tables": _tables(resp),
        "question": resp.get("question"),
        "clarification": _clarification(resp.get("clarification")),
        "trace": {"askflow": resp.get("trace") or [], "basis": resp.get("basis")},
        "analysis": resp.get("analysis") or None,
    }
    figs = resp.get("figures") or []
    out["figure"] = figs[0] if len(figs) == 1 else None
    out["figures"] = figs if len(figs) > 1 else None
    return out


# 노드가 끝난 뒤 다음에 할 일 (화면의 '기다리는 동안 처리 단계', 기존 /ask 와 같은 단계 이름)
NEXT_STEP = {
    "route": "통계표 찾기",
    "pick": "통계 조회·계산",
    "check": "통계 조회·계산",
    "compute": "답변 정리",
}


async def run_with_progress(
    question: str,
    pending: dict | None,
    context: dict | None = None,
    reflection: dict | None = None,
) -> dict:
    """graph.run 과 같은 일을 하되, 노드가 끝날 때마다 다음 처리 단계를 화면에 알린다
    (/ask/progress). 그래프 · 노드는 건드리지 않고 단계 흐름(astream)만 지켜본다"""
    from app.services.observability import progress

    init = {
        "question": question,
        "pending": pending,
        "context": context,
        "notices": [],
        "trace": [],
    }
    if reflection:  # 자기 점검이 다시 돌릴 때 붙이는 문제 · 힌트 (graph.run 과 같은 칸)
        init["reflection"] = reflection
    progress.now("질문 이해")
    final: dict = init
    async for mode, data in graph.build().astream(init, stream_mode=["updates", "values"]):
        if mode == "values":
            final = data
            continue
        for node in data or {}:
            if step := NEXT_STEP.get(node):
                progress.now(step)
    return final


# 뒤에서 도는 자기 점검 (번호 → 상태). 시험 단계라 서버 메모리에만, 10분 뒤 지움
REFLECT_KEEP = 600
_reflect_jobs: dict[str, dict] = {}


def start_reflect(state: dict, rerun, sid: str) -> str | None:
    """첫 답 뒤에 점검을 뒤에서 돌린다. 점검할 답(수치 답 · 답하지 못함)이 아니면 None"""
    if (state.get("answer") or {}).get("status") not in reflect.CHECKED:
        return None
    now = time.monotonic()
    for key in [k for k, v in _reflect_jobs.items() if v["at"] + REFLECT_KEEP < now]:
        _reflect_jobs.pop(key, None)
    rid = secrets.token_urlsafe(9)
    _reflect_jobs[rid] = {"status": "checking", "at": now}
    task = asyncio.create_task(_reflect_job(rid, state, rerun, sid))
    _reflect_tasks.add(task)
    task.add_done_callback(_reflect_tasks.discard)
    return rid


_reflect_tasks: set = set()  # 끝나기 전에 사라지지 않게 잡아 둠


async def _reflect_job(rid: str, first: dict, rerun, sid: str) -> None:
    """reflect.stream 과 같은 순서: 점검 → (고칠 것이 있으면) 안내 · 다시 계산 → 고친 답"""
    job = _reflect_jobs[rid]
    try:
        r = await reflect.check(first)
        if r["retry"] == "none":
            job.update(status="same")
            return
        note = (r.get("user_note") or "").strip() or reflect.DEFAULT_NOTE
        job.update(status="rechecking", note=note)
        r["prev"] = {"tbl_id": (first.get("pick") or {}).get("tbl_id"), "plan": first.get("plan")}
        second = await rerun({**r, "text": reflect.hint_text(r)})
        s1 = (first.get("answer") or {}).get("status")
        s2 = (second.get("answer") or {}).get("status")
        if s2 != "answered" and s1 == "answered":  # 다시 돈 답이 값을 못 냄 → 첫 답 유지
            job.update(status="kept", why=f"다시 계산했지만 값을 내지 못함 ({s2})")
            return
        resp = await asyncio.to_thread(respond.build, second, sid)
        answer = to_legacy(resp, state=second)
        answer["reportable"] = False  # 고친 답은 대화 기록에 아직 없어 보고서에 담지 않는다
        job.update(status="revised", answer=answer)
    except Exception as e:  # 점검이 깨져도 첫 답은 이미 나갔다 — 화면에는 '점검 못 함'만
        logger.exception("자기 점검 실패")
        job.update(status="error", why=type(e).__name__)


def reflect_result(rid: str) -> dict | None:
    """화면이 읽는 점검 상태:
    checking · rechecking(note) · same · kept · revised(note, answer) · error"""
    job = _reflect_jobs.get(rid)
    return None if job is None else {k: v for k, v in job.items() if k != "at"}


# 계획 시점 꼴 중 사용자가 시점을 말하지 않아 기본(최신)으로 둔 것
DEFAULT_PERIOD_KINDS = ("latest",)


def applied(state: dict) -> list[dict]:
    """조건 칩 (지역 · 기간 · 성별). 계획이 적은 조건을 화면 모양으로만 옮긴다 — 새로 판단하지
    않는다. 지표 칩은 순수 지표 이름(결정 A)이 생긴 뒤에 붙인다"""
    values = [v for v in (state.get("plan") or {}).get("values") or [] if isinstance(v, dict)]
    out: list[dict] = []
    regions: list[str] = []
    for v in values:  # 계획 칸이 글자 · 목록으로 와도 칩 때문에 답이 깨지지 않게
        region = v.get("region")
        names = region.get("names") if isinstance(region, dict) else None
        for n in names if isinstance(names, list) else []:
            if str(n) not in regions:
                regions.append(str(n))
    if regions:
        shown = regions if len(regions) <= 3 else [*regions[:3], f"외 {len(regions) - 3}곳"]
        out.append({"name": "지역", "value": ", ".join(shown), "source": "user"})
    times = sorted(
        {
            c["period"]
            for s in (state.get("facts") or {}).get("shown") or []
            for c in s.get("cells") or []
            if c.get("period")
        }
    )
    if times:
        kinds = set()
        for v in values:
            period = v.get("period")
            for p in period if isinstance(period, list) else [period]:
                kinds.add(p.get("kind") if isinstance(p, dict) else None)
        default = bool(kinds) and kinds <= set(DEFAULT_PERIOD_KINDS)
        text = respond._period_text(times)
        out.append({"name": "기간", "value": text, "source": "default" if default else "user"})
    sexes = {
        (v.get("breakdown") or {}).get("sex")
        for v in values
        if isinstance(v.get("breakdown"), dict)
    } - {None, "계", ""}
    if len(sexes) == 1:
        out.append({"name": "성별", "value": sexes.pop(), "source": "user"})
    return out


def _answer_text(resp: dict) -> str:
    """화면은 첫 빈 줄 앞을 답 말풍선, 뒤를 '수치와 계산식 보기'로, '※' 줄은 작은 안내로 그린다.
    답 쓰기가 쓴 근거(summary.points) · 주의(cautions)를 그 자리에 둔다 (새로 쓰지 않는다)"""
    text = (resp.get("answer") or "").strip()
    summary = resp.get("summary") or {}
    detail = [f"- {p}" for p in summary.get("points") or []]
    notes = [f"※ {c}" for c in summary.get("cautions") or []]
    if resp["status"] == "clarify":
        proposal = (resp.get("clarification") or {}).get("proposal")
        if proposal:
            notes.append(f"※ 제안한 정의: {_proposal_text(proposal)}")
    rest = "\n".join(detail + notes)
    return f"{text}\n\n{rest}" if rest else text


# 계획 스키마의 정의 제안 칸 이름 → 화면 말 (모르는 칸은 이름 그대로)
PROPOSAL_WORDS = {
    "name": "이름",
    "definition": "정의",
    "formula": "식",
    "unit": "단위",
    "note": "참고",
}


def _proposal_text(proposal: Any) -> str:
    if isinstance(proposal, dict):
        return " · ".join(
            f"{PROPOSAL_WORDS.get(k, k)}: {v}" for k, v in proposal.items() if v not in (None, "")
        )
    return str(proposal)


def _clarification(c: dict | None) -> dict | None:
    if not c:
        return None
    return {
        "kind": c.get("kind") or "route",
        "prompt": c.get("prompt") or "",
        "options": [str(o) for o in c.get("options") or []],
    }


def _tables(resp: dict) -> dict | None:
    """화면의 통계표 카드 모양 (/search 의 recommendations). 표 안내는 항상 한다 (세진 12/05).

    - 표 안내(tables): 후보 표들
    - 수치 답(answered): 답에 쓴 표('이 수치의 통계표') + 나머지 후보는 related('관련 통계표')
    - 답하지 못함(failed · refused 중 표를 고른 경우): 고른 표와 후보를 카드로
    """
    status = resp["status"]
    candidates = [t["tbl_id"] for t in resp.get("tables") or [] if t.get("tbl_id")]
    if status == "answered":
        used = [s["tbl_id"] for s in resp.get("sources") or [] if s.get("tbl_id")]
        ids, rest = used, [t for t in candidates if t not in used]
    elif status in ("tables", "failed", "refused"):
        ids, rest = candidates, []
    else:
        return None
    cards = [r for r in (_card(t) for t in ids) if r]
    related = [r for r in (_card(t) for t in rest) if r]
    if not cards and not related:
        return None
    return {
        "status": "ok",
        "answer": (resp.get("answer") or "") if status == "tables" else "",
        "parsed": {},
        "clarify": None,
        "notice": None,
        "recommendations": cards,
        "related": related,
    }


def _flow_lines(state: dict) -> list[tuple[str, str, str]]:
    """관리 화면 처리 흐름(chat_turns.flow)에 남길 노드별 한 줄 (디버깅용, 화면에는 안 보임).
    갈래 · 고른 표 · 계획(값의 나누기 · 단계) · 칸 고르기(칸 지정 · 못 찾은 값) · 계산 결과 수"""
    out: list[tuple[str, str, str]] = []
    route = state.get("route") or {}
    if route:
        out.append(("갈래", str(route.get("route")), str(route.get("question_full") or "")[:120]))
    pick = state.get("pick") or {}
    if pick:
        out.append(
            (
                "표 고르기",
                str(pick.get("tbl_id")),
                f"후보 {len(pick.get('fallback') or [])}개 · {str(pick.get('why') or '')[:100]}",
            )
        )
    plan = state.get("plan") or {}
    if plan:
        vals = [
            f"{v.get('id')}[{v.get('table')}] {json.dumps(v.get('breakdown'), ensure_ascii=False)}"
            for v in plan.get("values") or []
            if isinstance(v, dict)
        ]
        steps = [
            f"{x.get('id')}={x.get('op')}({','.join(map(str, x.get('in') or []))})"
            for x in plan.get("steps") or []
            if isinstance(x, dict)
        ]
        out.append(("계획", str(plan.get("status") or ""), " ; ".join(vals + steps)[:600]))
    cells = state.get("cells") or {}
    if cells:
        found = [
            f"{vid}: {str(c.get('spec') or '')[:200]}"
            for vid, c in (cells.get("found") or {}).items()
            if isinstance(c, dict)
        ]
        missing = cells.get("missing") or []
        out.append(
            ("칸 고르기", f"찾음 {len(found)} · 못 찾음 {len(missing)}", " ; ".join(found)[:800])
        )
    facts = state.get("facts") or {}
    if facts:
        shown = [f"{s['from']}({len(s.get('cells') or [])}칸)" for s in facts.get("shown") or []]
        out.append(("계산", f"결과 {len(shown)}", " · ".join(shown)[:200]))
    return out


def _card(tbl_id: str) -> dict | None:
    m = tables.meta(tbl_id)
    if not m:
        return None
    got = tables.rows(
        "select start_year, end_year from catalog.table_meta where tbl_id = ?", (tbl_id,)
    )
    years = got[0] if got else {}
    period = (
        f"{years.get('start_year')}~{years.get('end_year')}"
        if years.get("start_year") and years.get("end_year")
        else ""
    )
    return {
        "tbl_id": tbl_id,
        "tbl_nm": m["name"],
        "org_nm": m["org"],
        "survey_nm": m["survey"] or "",
        "period": period,
        "url": m["url"],
    }


async def handle(session_id: str | None, question: str, user_id: int | None) -> dict[str, Any]:
    """기존 /ask 자리의 새 흐름. 응답은 AskResponse 모양"""
    from app.agent import report_offer, report_router
    from app.services.ask import ask_session
    from app.services.ask.turns import turn_state
    from app.services.llm import llm_calls
    from app.services.observability import flow, progress
    from app.services.presentation import figure
    from app.services.statistics import indicators

    sid = session_id or session.new_id()
    steps = flow.start()
    calls = llm_calls.start()
    async with ask_session._lock(sid):
        legacy, expired = await turn_state._load(sid) if session_id else (None, False)
        moved = legacy is not None and not ask_session.same_owner(legacy, user_id)
        if moved:
            sid, legacy, expired = session.new_id(), None, False
        # 보고서 말은 기존 보고서 에이전트로 (기존 /ask 와 같은 판단 — ask_session.handle)
        if report_router.wants(question, legacy):
            standalone_stat = bool(
                report_router.STAT_REQUEST.search(question)
                and await asyncio.to_thread(indicators.find_in_text, question)
            )
            if report_router.wants(question, legacy, standalone_stat=standalone_stat):
                return await ask_session._agent_turn(
                    sid, legacy, question, user_id, steps, calls, expired, moved
                )

        stored = None if moved else await session.load(sid if session_id else None)
        pending = (stored or {}).get("pending")
        # 이어 묻기 (멀티턴 세션 12/05): 앞 대화가 있으면 갈래를 고르고 완전한 질문으로 다시 쓴다.
        # 다시 쓴 질문은 첫 질문처럼 그래프로
        # (되묻기 대답도 follow 가 합치므로 pending 은 넘기지 않음)
        fol = None
        if (stored or {}).get("turns"):
            from app.services.observability import progress

            progress.now("이어 묻기 확인")
            fol = await follow.decide(question, stored)
            if fol:
                conf = f" {fol.confidence:.2f}" if fol.confidence is not None else ""
                flow.add(
                    "이어 묻기 판단",
                    f"{fol.relation} ({fol.by}{conf})",
                    f"{question} → {fol.question}" if fol.question else question,
                )
        fixed = None
        if fol and fol.relation not in follow.REWRITE:
            state, resp = None, follow.reply(fol, stored, sid)
        else:
            asked = fol.question if fol else question
            ctx = follow.context(fol, stored) if fol else None
            again = None if fol else pending
            state = await run_with_progress(asked, again, ctx)
            if reflect.ENABLED and state:
                # 답 뒤 자기 점검 (ASKFLOW_REFLECT, 12/06 실험, 세진: 답을 먼저 주고 돌아간다).
                # 첫 답은 지금 돌려주고, 점검 · 다시 계산은 뒤에서 (화면이 /ask/reflect/{id})
                fixed = start_reflect(
                    state,
                    lambda r, a=asked, g=again, c=ctx: run_with_progress(a, g, c, reflection=r),
                    sid,
                )
            if fol:
                state = follow.mark(state, fol)
            for stage, result, detail in _flow_lines(state):  # 관리 화면 처리 흐름 (디버깅)
                flow.add(stage, result, detail)
            resp = await asyncio.to_thread(respond.build, state, sid)
        await session.save(
            sid,
            {
                "status": resp["status"],
                "pending": session.pending_from(state) if state else None,
                "last_question": resp["question"],
                "user_id": user_id,
                **follow.remember(stored, question, fol, state, resp),
            },
        )
        res = to_legacy(resp, pending_used=bool(pending) and not fol, state=state)
        res["reflect_id"] = fixed  # 뒤에서 도는 자기 점검의 번호 (없으면 점검 안 함)
        if fol:
            res["request_type"] = REQUEST_TYPE.get(fol.relation, "new")
        res["reportable"] = figure.reportable(res)
        res["unreportable"] = None if res["reportable"] else figure.why_not(res)

        notes = [res.get("notice")]
        if expired:
            notes.insert(0, "시간이 지나 이전 조건이 초기화됐습니다.")
        if moved:
            notes.insert(0, "로그인 상태가 바뀌어 새 대화로 시작했습니다.")
        res["notice"] = " ".join(n for n in notes if n) or None

        prev = legacy or {}
        after = {
            **prev,
            "conditions": {},
            "sources": {},
            "turn_no": (prev.get("turn_no") or 0) + 1,
            "user_id": user_id,
            "last": {"status": res["status"], "question": res["question"]},
        }
        report_offer.update(legacy, res, after, user_id)
        res["trace"]["flow"] = list(steps)
        res["trace"]["llm_calls"] = list(calls)
        await ask_session._save(sid, after, res, legacy, question, user_id)
    return res
