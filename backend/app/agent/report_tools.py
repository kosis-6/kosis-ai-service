"""보고서 에이전트의 도구 (명세서 7.3)

에이전트(LLM)는 다음 행동만 고르고, 검사는 모두 여기 코드가 한다.
  - 담을 수 있는 답(reportable) · 본인 답만 담긴다 (reports 서비스가 다시 확인)
  - 이번 요청에서 새로 조회했거나(ask_stat) 다른 대화에서 찾은(find_turns all) 답은
    사용자가 확인하기 전에는 담지 못한다: ask_user 로 물은 뒤 다음 요청에서만 담긴다
  - ask_stat 은 한 요청에 MAX_ASK_STAT 번까지
"""

import logging
import math
import re
from typing import Any

from sqlalchemy import text

from app.agent import report_router
from app.askflow.llm import LLMBadOutput, LLMRequestError, LLMUnavailable
from app.services import figure, report_compare, reports
from app.services.hcx_client import HcxError
from app.services.reports import ReportError

logger = logging.getLogger(__name__)

MAX_ASK_STAT = 3
# 사용자 말에 이런 요청이 있어야 그 도구가 움직인다
# (LLM이 시키지 않은 일을 하지 않게)
ASKS_WRITE = re.compile(r"만들|써|쓰|작성|정리|생성|뽑|(?:보고서|리포트|레포트|pdf)로", re.I)
DEFERS_WRITE = re.compile(
    r"(?:보고서|리포트|레포트)\s*(?:(?:작성|생성|만들기)\s*)?(?:는|은|를|을)?\s*"
    r"(?:나중(?:에)?|다음에|됐|필요\s*없|잠깐\s*보류|보류)"
    r"|(?:만들|쓰|작성하?|정리하?|생성하?)\s*지\s*(?:마|말|않)"
    r"|(?<![가-힣])안\s*(?:만들|쓰|작성|생성)"
)
ADD_ONLY = re.compile(r"(?:담|넣)(?:기\s*(?:까지)?|아|어)\s*만|(?:추가|포함)만")
CANCEL_CONFIRMATION = re.compile(
    r"\s*(?:아니(?:요)?|괜찮(?:아(?:요)?|습니다)|됐(?:어(?:요)?|습니다)|그만(?:두기|둘래요?)?|취소(?:해\s*줘)?)"
    r"[\s.!?…]*"
)


def carried_write(saved: dict, question: str) -> bool:
    """앞 요청의 '만들어 달라'를 되묻기 너머로 이어받았나: 되물었고(pending) 그 요청이 만들기
    였으며(wants_write) 지금 답이 거절("괜찮아요" · "아니")이 아닐 때"""
    from app.agent.report_router import NO

    return bool(saved.get("pending") and saved.get("wants_write")) and not NO.search(question)


ASKS_REVISE = re.compile(
    r"짧게|간단|간결|간략|축약|길게|자세|요약|문체|말투|어투|표현|다듬|줄여|늘려"
    r"|다시\s*(?:써|쓰|정리|작성)"
    # "결론부터 나오게 해줘"는 담은 결과의 순서가 아니라 문장 고치기
    r"|(?:결론|요점|핵심)(?:을|이|만)?\s*(?:부터|먼저|앞)"
    # 인사이트 보고서 고치기 (12/07): 초점 · 인사이트 빼기 · 제목 · 다시 만들기 · 형식
    r"|인사이트|위주|중심으로|초점|강조|다시\s*만들|목록으로|표처럼"
)
ASKS_SHORTER = re.compile(
    r"(?:짧게|간단히|간단하게|간결하게|간략히|축약|줄여)(?!\s*(?:말고|하지\s*마))"
)
# 만든 보고서에 담을 때 묻는 두 선택지 (11/29 세진 '다': 기존 보고서에 더할지 새 보고서로 만들지)
WHERE_EXISTING, WHERE_NEW = "기존 보고서에 더하기", "새 보고서로 만들기"
WHERE_OPTIONS = [WHERE_EXISTING, WHERE_NEW]
PICKS_EXISTING = re.compile(r"기존|그\s*보고서|거기|원래|더해|더하|추가")
PICKS_NEW = re.compile(r"새\s*보고서|새로|따로|새\s*거|별도")


def where_choice(question: str) -> str | None:
    """'기존 보고서에 더하기' · '새 보고서로 만들기'(또는 그런 뜻의 말) → existing · new"""
    q = " ".join(question.split())
    new, old = bool(PICKS_NEW.search(q)), bool(PICKS_EXISTING.search(q))
    if new and not old:
        return "new"
    if old and not new:
        return "existing"
    return None


# "아니 서울 거" · "부산 말고 서울"은 바꿔 담으라는 말
ASKS_ADD = re.compile(r"담|넣|추가|포함|만들|써|작성|정리|보고서로|^\s*아니|말고")
# "그거 · 이거"는 바로 앞 답 하나. "다 · 모두 · 전부"가 있으면 여럿
ONE_POINTED = re.compile(r"(그거|이거|그것|이것|저거)(?!들)")
# 바로 앞에 담은 것을 고치는 말: 새로 담으면 앞에서 담은 것은 뺀다 (바꿔 담기)
CORRECTION = re.compile(r"^\s*아니|말고")
ASKS_REMOVE = re.compile(r"빼(?!고)|지워|삭제|제거")
# '서울이랑 부산만 남겨줘': 남길 대상 ('서울', '부산')
KEEP_ONLY = re.compile(r"(?P<keep>.+?)만\s*(?:남겨|남기|놔둬|놔두)")
KEEP_SEP = re.compile(r"(?:이랑|랑|하고|과|와|및|,|·|\s)+")
MANY = re.compile(r"다\s|다$|모두|전부|둘|두\s*개|세\s*개")
STOP = {
    "보고서",
    "보고서에",
    "넣어줘",
    "넣어",
    "담아",
    "담아줘",
    "어제",
    "아까",
    "본",
    "것",
    "거",
    "그거",
    "좀",
    "그",
}
WORD = re.compile(r"[가-힣A-Za-z0-9]{2,}")
# 조건 없이 '보고서 만들어줘'만 한 말: 이 낱말들과 조사 · 어미뿐이다
# (12/08 세진: 그러면 지금까지 대화의 답을 모두 담아 만든다).
# '서울 · 1인 가구 · 짧게 · 다시'처럼 다른 말이 하나라도 있으면 아니다
_BARE_WORDS = (
    r"(?:보고서|리포트|레포트|pdf|지금까지|여태까지|여태|이제까지|여기까지|지금|대화|내용|전체|전부"
    r"|모두|다|한번|좀|위|앞|답|결과|기존|이번|합쳐|합치|모아|묶어|만들|작성|정리|생성|써|쓰|뽑|해|하"
    r"|파일)"
)
BARE_TOKEN = re.compile(
    rf"(?:{_BARE_WORDS}+(?:들)?(?:으로|로|를|을|은|는|이|가|에서|에|의|도|까지)?"
    r"(?:어|아|어서|아서|서|고)?)?(?:줘|줘요|주세요|줄래|줄래요|봐|요)?[.!?~]*",
    re.I,
)


def bare_write(question: str) -> bool:
    """조건 없이 보고서를 만들어 달라는 말인가
    ('보고서 만들어줘' · '지금까지 대화로 보고서 써줘')"""
    tokens = question.replace(",", " ").split()
    return (
        report_router.says_report(question)
        and bool(tokens)
        and all(BARE_TOKEN.fullmatch(t) for t in tokens)
    )


REFUSE_WHY = {
    "out_of_scope": "제공 범위(KOSIS 인구 통계) 밖이라 보고서에 넣을 수 없어요.",
    "unverified": "검증된 수치로 답한 결과만 보고서에 담을 수 있어요.",
    "numbers": "보고서의 숫자는 원자료 값 그대로만 쓸 수 있어요.",
    "causal": "통계 값이 달라진 원인은 판단하지 않아요. 관련 통계를 더 담아 비교해 볼 수 있어요.",
    "login": "보고서는 로그인한 사용자만 만들 수 있어요. 로그인한 뒤 다시 말씀해 주세요.",
    "other_talk": "보고서는 한 대화의 답으로 만들어요. 그 대화에서 [보고서]를 눌러 주세요.",
}


class Ctx:
    """한 요청 동안 도구들이 함께 쓰는 상태"""

    def __init__(
        self, sid: str, user_id: int, question: str, saved: dict, turn_no: int | None = None
    ):
        self.sid = sid
        self.user_id = user_id
        self.question = question
        self.saved = saved  # 앞 요청에서 넘어온 report_agent 상태
        self.confirmable: set[int] = set(saved.get("candidates") or [])
        self.session_ids: set[int] = set()
        self.new_candidates: list[int] = []  # 이번 요청에서 처음 본, 확인이 필요한 답
        self.ask_stat_calls = 0
        self.report: dict | None = None
        self.declined = False
        self.turn_no = turn_no
        self.ask_where: dict | None = None  # 만든 보고서에 담기 전 물을 것 (turn_ids · 보고서)
        self.written = False  # 이번 요청에서 보고서를 만들었나 (답을 보고서 글로 보인다)
        self.added_now: list[int] = []
        self.lead_note = ""  # 보고서 글 앞에 덧붙일 코드의 말 (대화 전체로 만들 때 빠진 답)
        # 코드가 LLM 대신 정하거나 흐름을 바꾼 곳 (report_agent._rule). trace 의 code_rules
        self.code_rules: list[dict] = []
        # 담기 전에 부른 write_report 의 제목 · 목적. None 이면 부르지 않았다
        # (끝나기 전 만들기 report_agent._write_before_finish 가 쓴다)
        self.write_args: dict | None = None
        pending = saved.get("pending") or {}
        original = pending.get("request") or ""
        offered = bool(
            saved.get("offer_topic")
            and turn_no is not None
            and saved.get("offer_turn") == turn_no
            and report_router.YES.search(question)
            and not report_router.NO.search(question)
        )
        cancelled = bool(CANCEL_CONFIRMATION.fullmatch(question))
        writes_now = bool(ASKS_WRITE.search(question))
        # 보고서를 만들어 달라는 요청인가. 되물은 뒤의 답("응 넣어" · "다 넣어")에는 만들라는 말이
        # 없으므로 되묻기 전 요청의 뜻을 이어 받는다.
        # 마지막 답이 미루거나("보고서는 나중에") 담기만 하라고 하면 이어받지 않는다
        carried = carried_write(saved, question)
        self.wants_write = (
            not cancelled
            and not DEFERS_WRITE.search(question)
            and (writes_now or ((carried or offered) and not ADD_ONLY.search(question)))
        )
        self.wants_add = not cancelled and bool(
            ASKS_ADD.search(question) or ASKS_ADD.search(original) or self.confirmable or offered
        )
        self.corrects_add = not cancelled and bool(
            CORRECTION.search(question) or CORRECTION.search(original)
        )
        self.previous_items = list(saved.get("last_added") or []) if self.corrects_add else []


def _lookup_results(response: dict) -> list[dict]:
    """통합판 답(report_data.lookups)의 결과들. figure 가 없는 답이라 이것으로 이름 · 값을 보인다"""
    data = response.get("report_data") or {}
    return [r for lk in data.get("lookups") or [] for r in lk.get("results") or []]


def _cells_text(response: dict) -> list[str]:
    """통합판 답의 칸 글 ("서울 2023 · 9,386,034명"). 엔진이 쓴 글 그대로 (코드가 계산하지 않음)"""
    return [
        f"{c.get('where')} {c.get('text')}".strip()
        for r in _lookup_results(response)
        for c in r.get("cells") or []
        if c.get("text")
    ]


def _label(response: dict) -> str | None:
    """지표 여럿을 함께 물은 답은 지표 이름을 ' · '로 잇는다"""
    names = [f.get("label") for f in figure.figures(response) if f.get("label")]
    if not names:
        names = list(dict.fromkeys(r["label"] for r in _lookup_results(response) if r.get("label")))
    return " · ".join(names) or None


def _value(response: dict) -> str | None:
    shown = [
        report_compare.value_text({"figure": f})
        for f in figure.figures(response)
        if f.get("value") is not None
    ]
    if not shown and (cells := _cells_text(response)):
        shown = [cells[-1]]  # 대표 값 하나: 마지막 칸 (추이면 마지막 해). 전부는 values
    return " · ".join(shown) or None


# 값 목록에 적을 줄 수 상한 (17개 시도 순위 · 긴 추이도 문맥을 많이 쓰지 않게)
MAX_VALUE_ROWS = 20


def _values(response: dict) -> str | None:
    """여러 해 · 여러 지역 답의 값 전부를 코드가 쓴 글로 ("2023년 9,386,034명 · 2024년 …").
    value 는 대표 값 하나(추이면 마지막 해)라, 이것이 없으면 에이전트가 중간 해의 값이 없다고 보고
    다시 조회한다. 줄이 하나뿐이면 value 로 충분해 None"""
    shown = []
    for fig in figure.figures(response):
        rows = [r for r in fig.get("rows") or [] if r.get("value") is not None]
        if len(rows) < 2:
            continue
        unit = "%" if fig.get("kind") == "parts" else str(fig.get("unit") or "")
        shown += [f"{r.get('label')} {report_compare._fmt(r['value'], unit)}" for r in rows]
    if not shown and len(cells := _cells_text(response)) > 1:
        shown = cells
    if not shown:
        return None
    if len(shown) > MAX_VALUE_ROWS:
        shown = shown[:MAX_VALUE_ROWS] + [f"외 {len(shown) - MAX_VALUE_ROWS}개"]
    return " · ".join(shown)


def _turn_row(r: dict) -> dict:
    resp = r["response"] or {}
    row = {
        "turn_id": r["id"],
        "question": r["question"],
        "label": _label(resp),
        "value": _value(resp),
        "reportable": bool(resp.get("reportable")),
    }
    if values := _values(resp):
        row["values"] = values
    return row


async def session_turns(ctx: Ctx, limit: int = 20) -> list[dict]:
    """이 대화의 답들 (최근 limit 개). 에이전트에게 보여 줄 목록"""
    from app.core.db import engine

    async with engine.begin() as conn:
        rows = await conn.execute(
            text(
                "select id, message as question, response from app.chat_turns"
                " where session_id = :sid and user_id = :uid"
                " and coalesce(request_type, '') <> 'report'"
                " order by turn_no desc, id desc limit :limit"
            ),
            {"sid": ctx.sid, "uid": ctx.user_id, "limit": limit},
        )
        out = [_turn_row(dict(r)) for r in rows.mappings().all()][::-1]
    ctx.session_ids = {t["turn_id"] for t in out}
    return out


async def describe(ctx: Ctx, turn_ids: list[int]) -> list[dict]:
    """확인을 기다리는 답들의 이름 · 값 (에이전트가 무엇을 담을지 알도록)"""
    if not turn_ids:
        return []
    from app.core.db import engine

    async with engine.begin() as conn:
        rows = await conn.execute(
            text(
                "select id, message as question, response from app.chat_turns"
                " where user_id = :uid and id = any(:ids)"
            ),
            {"uid": ctx.user_id, "ids": list(turn_ids)},
        )
        return [_turn_row(dict(r)) for r in rows.mappings().all()]


async def current_report(ctx: Ctx) -> dict | None:
    if ctx.report is not None:
        return ctx.report
    ctx.report = await reports.latest_for_conversation(ctx.user_id, ctx.sid)
    return ctx.report


def report_view(report: dict | None) -> dict | None:
    """에이전트에게 보여 줄 보고서 요약 (snapshot 전체는 주지 않는다)"""
    if not report:
        return None
    content = report.get("content") or {}
    extra = {}
    if content.get("kind") == "insight":
        # 인사이트 보고서: 지금 실린 인사이트 (사용자가 'N번 인사이트'라고 가리킬 때)
        extra = {
            "kind": "insight",
            "insights": [
                {"n": i.get("n") or n, "headline": i.get("headline") or i.get("statement")}
                for n, i in enumerate(content.get("insights") or [], 1)
            ],
        }
    return {
        "id": report["id"],
        "title": report["title"],
        "status": report["status"],
        **extra,
        "items": [
            {
                "turn_id": i["turn_id"],
                "label": _label(i["snapshot"]) or i["snapshot"].get("question"),
                "value": _value(i["snapshot"]),
            }
            for i in report["items"]
        ],
    }


# ---- 도구 ---------------------------------------------------------------------------


async def find_turns(ctx: Ctx, text_: str = "", **args: Any) -> dict:
    """이 대화의 답에서 찾기. 보고서는 한 대화의 답으로만 만든다: 다른 대화는 찾지 않는다"""
    # 프롬프트는 {"text": ...}로 보내라고 한다 (text 는 이 모듈의 SQL 함수 이름이라 text_ 로 받는다)
    text_ = str(args.get("text") or text_ or "")
    words = [w for w in WORD.findall(text_) if w not in STOP]
    turns = await session_turns(ctx)
    hits = [
        t
        for t in turns
        if not words or any(w in (t["label"] or t["question"] or "") for w in words)
    ]
    out: dict[str, Any] = {"candidates": hits[-5:]}
    if not hits:
        out["note"] = (
            "이 대화에서 찾지 못했습니다. 다른 대화의 답은 담을 수 없습니다 (refuse other_talk)"
        )
    return out


async def ask_stat(ctx: Ctx, question: str = "") -> dict:
    if ctx.ask_stat_calls >= MAX_ASK_STAT:
        return {
            "error": f"ask_stat 은 한 요청에 {MAX_ASK_STAT}번까지입니다."
            " 지금까지 결과로 ask_user 하세요",
            "ask_stat_left": 0,
        }
    if not question.strip():
        return {"error": "question 이 비었습니다"}
    ctx.ask_stat_calls += 1
    from app.core.config import get_settings
    from app.services import ask_session

    try:
        if get_settings().ask_flow == "integrated":
            # 통합판 화면이면 따로 조회도 통합판으로
            # (답 모양이 같아야 인사이트 보고서에 함께 담긴다)
            from app.agent import integrated_screen

            res = await integrated_screen.handle(None, question, ctx.user_id, listed=False)
        else:
            res = await ask_session.handle(None, question, ctx.user_id, listed=False)
    except (LLMUnavailable, LLMRequestError, LLMBadOutput) as e:
        logger.warning("보고서 에이전트 따로 조회 실패 (통합판 AI 서버): %s", e)
        return {
            "error": "AI 서버에 연결하지 못해 통계를 가져오지 못했습니다."
            " 지금까지 결과로 ask_user 하세요",
            "ask_stat_left": MAX_ASK_STAT - ctx.ask_stat_calls,
        }
    except HcxError as e:
        if not e.is_rate_limit:
            raise
        # handle 은 호출 제한으로 못 낸 답을 429 로 알린다 (/ask 가 잠시 뒤 다시 묻게).
        # 에이전트에게는 이 질문만 못 가져온 결과다: 턴 전체를 실패로 끝내지 않는다
        wait = f" (약 {math.ceil(e.retry_after)}초 뒤)" if e.retry_after else ""
        return {
            "error": f"호출 제한으로 통계를 가져오지 못했습니다{wait}."
            " 지금까지 결과로 ask_user 하세요",
            "ask_stat_left": MAX_ASK_STAT - ctx.ask_stat_calls,
        }
    tid = res.get("turn_id")
    if tid:
        await _join_talk(ctx, tid)
    out = {
        "turn_id": tid,
        "status": res.get("status"),
        "label": _label(res),
        "value": _value(res),
        "reportable": bool(res.get("reportable")),
        "answer": (res.get("answer") or "").split("\n")[0][:200],
    }
    if values := _values(res):
        out["values"] = values
    if tid and out["reportable"]:
        ctx.new_candidates.append(tid)
    out["ask_stat_left"] = MAX_ASK_STAT - ctx.ask_stat_calls
    return out


async def _join_talk(ctx: Ctx, turn_id: int) -> None:
    """따로 조회한 답을 이 대화의 답으로 옮긴다. 보고서는 한 대화의 답만 담으므로
    옮기지 않으면 담을 수 없다. 대화를 다시 열면 이 질문 · 답도 대화 안에 보인다"""
    from app.core.db import engine

    async with engine.begin() as conn:
        await conn.execute(
            text(
                "update app.chat_turns set session_id = :sid, turn_no = :no"
                " where id = :tid and user_id = :uid"
            ),
            {"sid": ctx.sid, "no": ctx.turn_no or 0, "tid": turn_id, "uid": ctx.user_id},
        )


async def reportable_turns(ctx: Ctx, limit: int = 50) -> list[tuple[int, int]]:
    """이 대화에서 보고서에 담을 수 있는 답 (turn_id, 차지하는 수치 수), 오래된 것부터.
    담을 수 있는 조건 · 수치 수는 reports._turn · _add 와 같다"""
    from app.core.db import engine

    async with engine.begin() as conn:
        rows = await conn.execute(
            text(
                "select id, response from app.chat_turns"
                " where session_id = :sid and user_id = :uid"
                " and coalesce(request_type, '') <> 'report'"
                " order by turn_no desc, id desc limit :limit"
            ),
            {"sid": ctx.sid, "uid": ctx.user_id, "limit": limit},
        )
        out = []
        for r in rows.mappings().all():
            resp = r["response"] or {}
            figs = figure.figures(resp)
            if resp.get("reportable") and (figs or resp.get("report_data")):
                out.append((r["id"], max(1, len(figs))))
    return out[::-1]


async def add_item(ctx: Ctx, turn_ids: list[int] | None = None) -> dict:
    if not ctx.wants_add or ctx.declined:
        return {"error": "사용자가 담아 달라고 하지 않았습니다. 요청한 일만 하고 finish 하세요"}
    turns = await session_turns(ctx)
    problems = []
    turn_ids = list(dict.fromkeys(turn_ids or []))
    pointed = (
        not ctx.corrects_add and ONE_POINTED.search(ctx.question) and not MANY.search(ctx.question)
    )
    if not turn_ids:
        # 빈 add_item 이 {"added": []}로 끝나면 LLM 은 담을 답이 없다고 읽고 새로 조회한다.
        # "그거 · 이거"면 바로 앞 답이고, 아니면 고르라고 알린다
        if pointed and turns:
            turn_ids = [turns[-1]["turn_id"]]
        else:
            return {"error": "turn_ids 가 비었습니다. turns 에서 담을 turn_id 를 골라 넣으세요"}
    if pointed and turns:
        last = turns[-1]["turn_id"]
        if len(turn_ids) > 1 or (turn_ids and turn_ids[0] != last and not ctx.confirmable):
            problems.append(f"'그거 · 이거'는 바로 앞 답({last}) 하나입니다")
            turn_ids = [last] if last in turn_ids else []
    valid = []
    for tid in turn_ids:
        if tid in ctx.previous_items:
            continue
        if tid in ctx.new_candidates or (tid not in ctx.session_ids and tid not in ctx.confirmable):
            problems.append(
                f"{tid}: 사용자 확인 전에는 담을 수 없습니다 (ask_user 로 먼저 물으세요)"
            )
            continue
        valid.append(tid)
    if ctx.previous_items:
        if problems or not valid:
            return {"error": problems or "바꿔 담을 새 결과를 먼저 골라 주세요"}
        report = await current_report(ctx)
        if report and any(item["turn_id"] in ctx.previous_items for item in report["items"]):
            try:
                ctx.report, replaced = await reports.replace_items(
                    ctx.user_id, report["id"], ctx.previous_items, valid
                )
            except ReportError as e:
                return {"error": e.message}
            ctx.added_now.extend(valid)
            return {
                "added": valid,
                "report": report_view(ctx.report),
                "removed_as_correction": replaced,
            }
    current = await current_report(ctx) if valid else None
    if current is not None and current["status"] == "ready":
        # 이미 만든 보고서: 더하면 그 보고서가 초안으로 돌아간다. 기존에 더할지 새 보고서로 만들지
        # 사용자에게 묻는다 (11/29 세진 '다'). 묻기 · 고른 뒤 담기 · 만들기는 코드가 한다
        ctx.ask_where = {
            "turn_ids": valid,
            "report_id": current["id"],
            "title": current["title"],
            "count": len(current["items"]),
        }
        return {"waiting": "이미 만든 보고서가 있어 코드가 사용자에게 물었습니다. finish 하세요"}
    done = []
    for tid in valid:
        try:
            # 이 대화에 보고서가 있으면 그 보고서에 담는다 (만든 보고서도). 빼기 · 순서 · 제목처럼
            # current_report 를 쓴다: 새 초안을 따로 만들면 다음 '다시 만들어줘'가 새 항목만 담는다
            current = await current_report(ctx)
            if current is not None:
                ctx.report = await reports.add_item(ctx.user_id, current["id"], tid)
            else:
                ctx.report = await reports.add_to_draft(ctx.user_id, tid, ctx.sid)
            done.append(tid)
            ctx.added_now.append(tid)
        except ReportError as e:
            problems.append(f"{tid}: {e.message}")
    out: dict[str, Any] = {"added": done, "report": report_view(ctx.report)}
    if problems:
        out["error"] = problems
    return out


def kept_words(question: str) -> list[str]:
    """'~만 남겨'로 남기라고 한 대상 낱말 (두 글자 이상)"""
    said = KEEP_ONLY.search(question)
    return [w for w in KEEP_SEP.split(said["keep"]) if len(w) >= 2] if said else []


async def remove_item(ctx: Ctx, turn_ids: list[int] | None = None) -> dict:
    if ctx.previous_items and not ASKS_REMOVE.search(ctx.question):
        return {"error": "바꿔 담을 새 결과를 add_item으로 먼저 골라 주세요"}
    report = await current_report(ctx)
    if not report:
        return {"error": "보고서가 없습니다"}
    if "인사이트" in ctx.question and (report.get("content") or {}).get("kind") == "insight":
        # '2번 인사이트 빼줘'는 담은 답을 지우는 게 아니라 보고서 글 고치기
        return {"error": "인사이트를 빼거나 바꾸는 것은 revise_text 로 하세요 (담은 답은 그대로)"}
    if keep := kept_words(ctx.question):
        # 남기라고 한 대상이 든 결과는 지우지 않는다. 결과 하나에 여러 지역이 함께 들어 있으면
        # 일부만 남길 수 없다 (결과를 통째로 지우면 남기라던 것까지 사라진다)
        labels = {i["turn_id"]: _label(i["snapshot"]) or "" for i in report.get("items") or []}
        held = [t for t in turn_ids or [] if any(w in labels.get(t, "") for w in keep)]
        if held:
            return {
                "error": f"지우려는 결과에 남길 대상({' · '.join(keep)})이 함께 들어 있어 지울 수 "
                "없습니다. 결과 하나 안의 일부만 남길 수는 없으니, ask_user 로 남길 대상만 다시 "
                "조회할지 물으세요"
            }
    for tid in turn_ids or []:
        report = await reports.remove_item(ctx.user_id, report["id"], tid)
    ctx.report = report
    return {"report": report_view(report)}


async def reorder(ctx: Ctx, turn_ids: list[int] | None = None) -> dict:
    report = await current_report(ctx)
    if not report:
        return {"error": "보고서가 없습니다"}
    try:
        ctx.report = await reports.update(ctx.user_id, report["id"], order=list(turn_ids or []))
    except ReportError as e:
        return {"error": e.message}
    return {"report": report_view(ctx.report)}


async def set_title(ctx: Ctx, title: str | None = None, purpose: str | None = None) -> dict:
    report = await current_report(ctx)
    if not report:
        return {"error": "보고서가 없습니다"}
    ctx.report = await reports.update(ctx.user_id, report["id"], title=title, purpose=purpose)
    return {"report": report_view(ctx.report)}


async def check_compare(ctx: Ctx) -> dict:
    report = await current_report(ctx)
    if not report or not report["items"]:
        return {"error": "담긴 결과가 없습니다"}
    items = report_compare.items_of(report["items"])
    cmp = report_compare.compare(items)
    ids = {it["id"]: it["turn_id"] for it in items}
    return {
        "not_comparable": [
            {"turn_ids": [ids[p] for p in x["pair"]], "why": x["why"]}
            for x in cmp["not_comparable"]
        ],
        "trend_ok": cmp["trend_ok"],
    }


async def write_report(
    ctx: Ctx, title: str | None = None, purpose: str | None = None, style: str | None = None
) -> dict:
    if not ctx.wants_write or ctx.declined:
        return {
            "error": "사용자가 보고서를 만들어 달라고 하지 않았습니다."
            " 요청한 일만 하고 finish 하세요"
        }
    report = await current_report(ctx)
    if not report or not report["items"]:
        return {"error": "담긴 결과가 없습니다. 먼저 add_item 으로 담으세요", "needs_items": True}
    if title or purpose:
        report = await reports.update(ctx.user_id, report["id"], title=title, purpose=purpose)
    return await _generate(ctx, report["id"], style)


async def _generate(ctx: Ctx, report_id: int, style: str | None, *, shorten: bool = False) -> dict:
    try:
        options = {"shorten": True} if shorten else {}
        ctx.report = await reports.generate(ctx.user_id, report_id, style, **options)
    except ReportError as e:
        if e.code == reports.NOT_SHORTER:
            return {"unchanged": e.message}
        return {"error": e.message}
    content = ctx.report.get("content") or {}
    if ctx.report["status"] != "ready":
        return {"error": content.get("error") or "보고서 문장을 만들지 못했습니다."}
    ctx.written = True
    return {
        "status": ctx.report["status"],
        # 인사이트 보고서(통합판)는 정리(wrapup.summary)가 요약
        "summary": [
            s["text"]
            for s in content.get("summary") or (content.get("wrapup") or {}).get("summary") or []
        ][:3],
        "limits": content.get("limits") or [],
        **({"shortened": True} if shorten else {}),
    }


async def revise_text(ctx: Ctx, style: str = "") -> dict:
    if not ASKS_REVISE.search(ctx.question):
        return {"error": "사용자가 보고서 문장 수정을 요청하지 않았습니다."}
    report = await current_report(ctx)
    if not report or report["status"] != "ready":
        return {"error": "아직 만든 보고서가 없습니다. write_report 를 먼저 부르세요"}
    return await _generate(
        ctx, report["id"], style or ctx.question, shorten=bool(ASKS_SHORTER.search(ctx.question))
    )


async def decline_offer(ctx: Ctx) -> dict:
    ctx.declined = True
    return {"ok": True}


TOOLS = {
    "find_turns": find_turns,
    "ask_stat": ask_stat,
    "add_item": add_item,
    "remove_item": remove_item,
    "reorder": reorder,
    "set_title": set_title,
    "check_compare": check_compare,
    "write_report": write_report,
    "revise_text": revise_text,
    "decline_offer": decline_offer,
}
# 이 행동을 고르면 이번 요청이 끝난다 (사용자에게 말을 돌려준다)
ENDINGS = {"finish", "ask_user", "refuse"}
