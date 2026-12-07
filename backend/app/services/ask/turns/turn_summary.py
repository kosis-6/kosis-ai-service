from __future__ import annotations

import asyncio
import re
from contextvars import ContextVar

from app.core.config import get_settings
from app.prompts.qa import TALK_SPLIT_SYSTEM
from app.services import qa
from app.services.ask import ask_followup, ask_session, chart_views, rephrase
from app.services.ask import conditions as ask_conditions
from app.services.ask.answers import turn_answer, turn_search
from app.services.ask.followups import turn_inheritance
from app.services.ask.turns import turn_request_kinds, turn_responses
from app.services.language import timeref
from app.services.llm import llm_calls, search_llm
from app.services.llm.hcx_client import HcxClient
from app.services.observability import flow
from app.services.presentation import answer_summary
from app.services.qa.patterns import CAUSE
from app.services.reporting import reports
from app.services.statistics import indicators


def summary_request(question: str) -> bool:
    return len(question.strip()) <= ask_session.REPLY_MAX_CHARS and bool(
        ask_session.SUMMARY_REQUEST.search(question)
    )


WHOLE_TALK = re.compile(
    r"(?:지금까지|여태(?:까지)?|이때까지|이제까지|그동안|처음부터|앞에서|앞서|위에서"
    r"|전체(?!적)|전부|모두|(?<![가-힣])다(?![가-힣])|대화|물어본|나눈|본\s*(?:것|거|내용))"
    r".{0,15}?(?:요약|정리)"
)


HISTORY = 10


def whole_talk_summary_request(question: str, answered: list[dict] | None = None) -> bool:
    """대화 전체를 정리해 달라는 말인지 본다.

    지표, 지역, 연도를 말했으면 그 답이 대화에 있을 때만 정리다. 없으면 새 통계를 묻는 말이다.

    Args:
        question: 사용자 질문.
        answered: 이 대화에서 이미 낸 답 목록.

    Returns:
        대화를 정리해 달라는 말이면 True.
    """
    q = question.strip()
    if len(q) > chart_views.CHART_MAX_CHARS or not WHOLE_TALK.search(q):
        return False
    scope = talk_scope(q)
    if not any(scope.values()) and not ask_followup.has_explicit_year(q):
        return True
    return turn_inheritance.talked_about(answered, scope)


def answered_entry(res: dict, line: str, asked: str = "") -> dict | None:
    """대화 상태에 남길 답 하나: 정리 범위를 견줄 조건(지표 · 지역 · 기간)과 요약 줄."""
    fig = res.get("figure") or {}
    if not fig:
        return None
    cond = fig.get("conditions") or {}
    kept = {
        "indicator": fig.get("indicator"),
        "conditions": {"region": cond.get("region"), "period": cond.get("period")},
        "rows": [{"label": r.get("label")} for r in fig.get("rows") or []],
    }
    return {"line": line, "figure": kept, "question": asked or res.get("question") or ""}


EARLIER_TURNS = 4


def earlier_turns(state: dict | None) -> list[dict]:
    """이어 묻기 복원에 참고로 보일 최근 답들 (오래된 것부터). 마지막 것이 [-1]이다."""
    return list((state or {}).get("answered") or [])[-EARLIER_TURNS:]


def earlier_text(earlier: list[dict]) -> str:
    """앞선 대화를 [-n] 번호를 붙여 한 줄씩 쓴다. [-1]이 가장 최근 답이다."""
    if not earlier:
        return "(없음)"
    lines = []
    for i, entry in enumerate(earlier):
        fig = entry.get("figure") or {}
        cond = fig.get("conditions") or {}
        facts = " · ".join(
            f"{name}: {value}"
            for name, value in (
                ("지표", fig.get("indicator")),
                ("지역", cond.get("region")),
                ("기간", cond.get("period")),
            )
            if value
        )
        said = entry.get("question") or entry.get("line") or ""
        lines.append(f"[{i - len(earlier)}] {said} → {facts}")
    return "\n".join(lines)


def talk_scope(question: str) -> dict[str, set]:
    """정리 요청이 말한 지표, 지역, 연도 범위를 읽는다.

    Returns:
        조건 이름마다의 집합. 말하지 않은 조건은 빈 집합이고, 그 조건으로는 거르지 않는다.
    """
    regions = set()
    for name in indicators.find_regions(question):
        reg = indicators.resolve_region(name)
        if reg.get("status") != "ok":
            continue
        if reg.get("kind") == "전국":
            continue
        regions.add(reg.get("display") or name)
    if indicators.NATIONAL_WORDS.search(question):
        regions.add("전국")
    return {
        "indicators": {name for *_, name in indicators.find_in_text(question) or []},
        "regions": regions,
        "years": {int(y) for y in timeref.BARE_YEAR.findall(question)},
    }


def scope_text(scope: dict[str, set]) -> str:
    years = [f"{y}년" for y in sorted(scope["years"])]
    return " ".join([*sorted(scope["regions"]), *years, *sorted(scope["indicators"])])


def in_scope(fig: dict, scope: dict[str, set]) -> bool:
    """답의 figure 가 정리 범위 안에 드는가.

    말한 조건마다 모두 맞아야 한다.
    """
    cond = fig.get("conditions") or {}
    if scope["indicators"]:
        shown = str(fig.get("indicator") or "")
        name = indicators.canonical_name(shown) or shown
        if not any(n == name or n in shown for n in scope["indicators"]):
            return False
    if scope["regions"]:
        labels = " ".join(
            str(x)
            for x in [cond.get("region"), *(r.get("label") for r in fig.get("rows") or [])]
            if x
        )
        if not any(region in labels for region in scope["regions"]):
            return False
    if scope["years"]:
        said = [int(y) for y in timeref.BARE_YEAR.findall(str(cond.get("period") or ""))]
        if not said or not any(min(said) <= y <= max(said) for y in scope["years"]):
            return False
    return True


TALK_MAX_CHARS = 100


TALK_KINDS = ("summary", "question")


def talk_summary_words(question: str) -> bool:
    """요약 · 정리 말(대화 전체를 가리키는)이 문장 어디에든 있나.

    문장을 자르지 않고 LLM 에 맡길지만 정한다 (split_talk). 지표 · 지역 · 연도가 함께 있어도 막지
    않는다 ('지금까지 요약해주고 서울 출생아 수도 구해줘').
    """
    q = question.strip()
    return len(q) <= TALK_MAX_CHARS and bool(WHOLE_TALK.search(q))


def parse_requests(raw: str) -> list[dict] | None:
    """split_talk의 LLM 답을 요청 목록으로 읽는다.

    Returns:
        말한 순서대로의 {kind, text} 목록. 쓸 수 없으면 None.
    """
    objects = qa._json_objects(raw or "")
    items = (objects[0] if objects else {}).get("requests")
    if not isinstance(items, list) or not items:
        return None
    out: list[dict] = []
    for it in items:
        if not isinstance(it, dict) or it.get("kind") not in TALK_KINDS:
            return None
        text = str(it.get("text") or "").strip()
        if it["kind"] == "question" and not text:
            return None
        if it["kind"] == "summary" and any(o["kind"] == "summary" for o in out):
            continue
        out.append({"kind": it["kind"], "text": text if it["kind"] == "question" else ""})
    return out


async def split_talk(question: str, trace: dict) -> list[dict] | None:
    """대화 정리와 새 질문이 섞인 말을 요청별로 나눈다.

    정규식으로 자르면 어순이 섞인 말을 놓쳐 LLM을 한 번 부른다.

    Returns:
        요청 목록. 실패하면 None.
    """
    try:
        raw = await ask_session._chat(question, TALK_SPLIT_SYSTEM)
    except Exception as e:
        trace["talk_split"] = {"error": f"{type(e).__name__}: {e}"[:160]}
        return None
    reqs = parse_requests(raw)
    trace["talk_split"] = {"raw": raw[:300], "requests": reqs}
    return reqs


async def _talk_summary(state: dict, question: str):
    """지금까지의 대화를 차트 없는 글로 정리한다.

    차트를 담은 보고서는 '보고서'라고 했을 때 보고서 에이전트가 만든다.
    """
    if not state.get("last"):
        return _nothing_to_summarize(), state.get("sources") or {}, None
    said = state.get("history") or [answer_line(state["last"])]
    if any((scope := talk_scope(question)).values()):
        said = [
            a["line"] for a in state.get("answered") or [] if in_scope(a.get("figure") or {}, scope)
        ]
        flow.add("후속 질문", "대화 정리 범위", f"{scope_text(scope)}: 답 {len(said)}개")
        if not said:
            text = talk_scope_missing(scope)
            return (
                turn_responses._reuse(state, text, None, turn_request_kinds.SUMMARY),
                state["sources"],
                None,
            )
    flow.add("후속 질문", "대화 전체 요약", f"답 {len(said)}개")
    return (
        turn_responses._reuse(state, talk_lines(said), None, turn_request_kinds.SUMMARY),
        state["sources"],
        None,
    )


def talk_scope_missing(scope: dict[str, set]) -> str:
    return f"지금까지의 답 중 '{scope_text(scope)}'에 해당하는 답이 없습니다."


_talk_split_inner: ContextVar[bool] = ContextVar("ask_talk_split_inner", default=False)


def talk_lines(said: list[str]) -> str:
    if len(said) == 1:
        return said[0]
    return "\n".join([f"지금까지 본 내용 {len(said)}가지입니다.", *(f"- {s}" for s in said)])


def answer_line(last: dict) -> str:
    """답 하나의 핵심 문장 (요약 대상): 요약이 있으면 그 첫 문장, 없으면 답의 첫 단락."""
    return (last.get("summary") or {}).get("headline") or lead(last.get("answer") or "")


def lead(answer: str) -> str:
    return answer.split("\n\n")[0].strip()


DETAIL_REQUEST = re.compile(r"자세히|자세하게|상세히|상세하게|구체적으로|풀어서")


SPLIT_ASK = re.compile(r"나눠|나누|쪼개|구분해|별\s|별$")


NEW_VIEW = re.compile(r"추이|추세|비교|순위|몇\s*위|가장|제일|구성|별로|마다|어디(?!서)")


def about_last_answer(question: str) -> bool:
    q = question.strip()
    return not (
        len(q) > ask_session.REPLY_MAX_CHARS
        or indicators.find_in_text(q)
        or ask_followup.has_explicit_year(q)
        or ask_conditions.SEX_WORDS.search(q)
        or NEW_VIEW.search(q)
        or SPLIT_ASK.search(q)
        or indicators.find_regions(q)
    )


def detail_request(question: str) -> bool:
    return bool(DETAIL_REQUEST.search(question)) and about_last_answer(question)


_END = r"[\s.!~?ㅎㅋ^]*$"


HELLO = re.compile(r"^\s*(안녕(하세요|하십니까)?|하이|헬로|hi|hello|ㅎㅇ)" + _END, re.I)


THANKS = re.compile(
    r"^\s*(정말\s*|너무\s*)?(고마워요?|고맙습니다|감사(합니다|해요|드려요)?|땡큐|thanks?|thank you"
    r"|ㄳ|ㄱㅅ|수고(하세요|했어요|하셨습니다)?)" + _END,
    re.I,
)


OKAY = re.compile(
    r"^\s*(네|넵|넹|응|ㅇㅇ|ㅇㅋ|오케이|ok|okay|알겠어요?|알겠습니다|알았어요?|좋아요?|굿|good"
    r"|잘\s*가요?|바이|bye)" + _END,
    re.I,
)


def chat_reply(question: str) -> str | None:
    more = "더 궁금한 통계가 있으면 이어서 질문해 주세요."
    if HELLO.search(question):
        return "안녕하세요. 인구 통계를 질문해 주세요 (예: 최근 5년 부산 출생아 수 추이)."
    if THANKS.search(question):
        return f"도움이 되었다니 다행입니다. {more}"
    if OKAY.search(question):
        return f"네. {more}"
    return None


SOURCE_REQUEST = re.compile(
    r"출처|근거|어디서\s*(나온|나왔|가져|난|온)"
    r"|기준이?\s*(뭐|언제|어떻게)|언제\s*기준|계산식|어떻게\s*(계산|구한|구했)"
)


WHICH_DATA = r"(어느|무슨|어떤)\s*(통계표?|자료|조사|데이터)"


WHICH_DATA_ONLY = re.compile(
    rf"^\s*{WHICH_DATA}\s*(이?야|예요|이에요|인가요?|이?지|인지|죠)?\s*[?.!]*$"
)


WHICH_DATA_USED = re.compile(
    rf"(^|\s)(이|그|이거|그거|이건|그건|이게|그게|방금|위|직전|앞)(\s|의\s).*{WHICH_DATA}"
    rf"|{WHICH_DATA}\S*\s*(에서\s*)?(나온|나왔|쓴|썼|가져|만든|계산)"
)


LOOKING_FOR = re.compile(r"있(어|나|니|을까|습니까|는지)|보면|알\s*수|찾")


SOURCE_LINE = re.compile(r"^(※ 계산식:|출처:|통계표:)")


def source_request(question: str) -> bool:
    asked = SOURCE_REQUEST.search(question) or (
        (WHICH_DATA_ONLY.search(question) or WHICH_DATA_USED.search(question))
        and not LOOKING_FOR.search(question)
    )
    return bool(asked) and about_last_answer(question)


def source_text(last: dict) -> str | None:
    lines = [ln for ln in (last.get("answer") or "").split("\n") if SOURCE_LINE.match(ln)]
    if not lines or not last.get("sources"):
        return None
    return "\n".join(["직전 답은 아래 통계표의 수치로 만들었습니다.", *dict.fromkeys(lines)])


WHY_REQUEST = re.compile(rf"(^|\s)왜(\s|[?.!~]|$|그래|그런|이래|죠|지\b)|이유|{CAUSE}|때문|어째서")


NO_CAUSE = "원인이나 정책 효과는 통계 수치만으로 판단할 수 없어 수치 변화만 보여드립니다."


def why_request(question: str) -> bool:
    return bool(WHY_REQUEST.search(question)) and about_last_answer(question)


VIEW_ASK = re.compile(r"추이|변화|추세|비교|차이|순위|몇\s*위|가장|제일|구성|별로|마다|어디")


KEEP_VIEW = ("type", "year", "start_year", "end_year", "level", "sido", "top", "ascending")


TABLE_ASK = re.compile(rf"{WHICH_DATA}|통계표|(통계|자료|조사)(가|는|도)?\s*있")


def table_question(question: str) -> bool:
    return (
        bool(TABLE_ASK.search(question))
        and not indicators.find_in_text(question)
        and not source_request(question)
    )


TABLES_WANTED = re.compile(
    r"통계\s*표(?:들|목록)?\s*(?:를|을|가|는|은|도|만|로|좀)?\s*"
    r"(?:좀\s*)?(?:찾|있|알려|보여|추천|목록|뭐|무엇|어떤|몇|주소|링크|[?.!]*$)"
    r"|(?:어느|무슨|어떤)\s*통계\s*표"
    r"|(?:통계|자료|데이터)\s*(?:는|은|를|을|표는)?\s*어디(?:서|에서|에|로)?\s*"
    r"(?:가면\s*)?(?:볼|보|찾|확인|나와|나오|있)"
)


def wants_table_list(question: str) -> bool:
    """값이 아니라 통계표 자체를 찾아 달라는 말인가 ('인구총조사 통계표 찾아줘')."""
    return bool(TABLES_WANTED.search(question)) and not source_request(question)


def summary_text(last: dict, question: str) -> str:
    if last.get("summary"):
        return answer_summary.text(last["summary"], answer_summary.one_line(question))
    return lead(last["answer"])


def state_text(conditions: dict, sources: dict) -> str:
    kinds = {
        "value": "값 하나",
        "trend": "연도별 추이",
        "compare": "지역 비교",
        "rank": "지역 순위",
    }
    rows = [f"{row['name']}: {row['value']}" for row in ask_conditions.applied(conditions, sources)]
    if ages := conditions.get("ages"):
        rows.append("연령: " + ", ".join(indicators.age_label(band) for band in ages))
    kind = conditions.get("type")
    rows.append(f"보는 방식: {kinds.get(kind, '구성비' if kind == 'composition' else kind)}")
    if kind == "rank":
        order = "낮은 순" if conditions.get("ascending") else "높은 순"
        rows.append(f"순위: {order}, {conditions.get('top') or '전체'}개")
    return "\n".join(rows)


def last_text(last: dict | None) -> str:
    if not last:
        return "(없음)"
    lines = [lead(last.get("answer") or "")]
    rows = (last.get("chart") or {}).get("rows") or []
    lines += [f"{i}. {r['label']}: {r['value']}" for i, r in enumerate(rows[:10], start=1)]
    return "\n".join(line for line in lines if line)


@llm_calls.staged("follow_restate")
async def _follow_chat(prompt: str, system: str) -> str:
    """이어 묻기 복원 LLM (FOLLOW_LLM).

    hcx 는 변경 추출과 같은 _chat, gemma 는 GemmaClient를 쓴다. gemma 실패는 여기서 HCX로 넘기지
    않고, 부른 쪽(turn_restatement.restate)이 HCX로 한 번 더 묻는다.
    """
    if get_settings().follow_llm != "gemma":
        return await ask_session._chat(prompt, system)
    result = await search_llm.GemmaClient(retry_waits=()).chat(
        qa.MODEL,
        [{"role": "system", "content": system}, {"role": "user", "content": prompt}],
        thinking={"effort": "none"},
        maxCompletionTokens=ask_session.FOLLOW_MAX_TOKENS,
        temperature=0,
    )
    return result.content


@llm_calls.staged("follow_up")
async def _chat(prompt: str, system: str) -> str:
    result = await HcxClient().chat(
        qa.MODEL,
        [
            {"role": "system", "content": system},
            {"role": "user", "content": [{"type": "text", "text": prompt}]},
        ],
        thinking={"effort": "none"},
        topP=0.8,
        topK=0,
        maxCompletionTokens=ask_session.FOLLOW_MAX_TOKENS,
        temperature=0.1,
        repetitionPenalty=1.1,
    )
    return result.content


def _nothing_to_summarize() -> dict:
    reason = "요약할 답이 아직 없습니다."
    return {
        "status": "unclear",
        "answer": f"{reason} 먼저 통계 질문을 해 주세요 (예: 최근 5년 부산 출생아 수 추이).",
        "parsed": {},
        "result": {"status": "unclear", "reason": reason},
        "sources": [],
        "chart": None,
        "request_type": turn_request_kinds.UNCLEAR,
        "trace": {},
    }


async def _new_as_read(
    question: str, state: dict | None, user_id: int | None
) -> tuple[dict, dict, str | None]:
    """앞 조건을 이어받지 않는 질문.

    일상 말이거나 앞 답에 기대는 말이면 먼저 풀어 쓴다.
    """
    if wants_table_list(question):
        return await turn_search._find_tables(question, state, user_id)
    if not await asyncio.to_thread(turn_search._says_statistics, question):
        if refused := await turn_search._off_domain(question):
            return refused, {}, None
        if reading := await rephrase.read(question, turn_answer.talk_text(state)):
            return await turn_answer._as_read(reading, state, user_id)
    return await ask_session._new(question, None)


def report_text(content: dict) -> str:
    """보고서 content(report_writer.write)를 답 글로."""
    if content.get("kind") == "insight":
        return _insight_report_text(content)
    lines = [content.get("title") or reports.DEFAULT_TITLE]
    if overall := " ".join(s["text"] for s in content.get("overview") or [] if s.get("text")):
        lines += ["", "전체 요약", overall]
    for name, key in (("주요 결과", "summary"), ("비교 · 분석", "analysis")):
        if said := [s["text"] for s in content.get(key) or [] if s.get("text")]:
            lines += ["", name, *[f"- {t}" for t in said]]
    if limits := [x for x in content.get("limits") or [] if x]:
        lines += ["", "한계", *[f"- {x}" for x in limits]]
    lines += [f"※ {w}" for w in content.get("warnings") or []]
    return "\n".join(lines)


def _insight_report_text(content: dict) -> str:
    """인사이트 보고서(통합판, services/insight_report)를 답 글로: 블록 순서 그대로 · 한계.
    인사이트는 뜻(headline) 아래 숫자 근거(statement)"""
    lines = [content.get("title") or content.get("topic") or reports.DEFAULT_TITLE]
    for b in content.get("blocks") or []:
        kind = b.get("type")
        if kind == "heading":
            lines += ["", b.get("text") or ""]
        elif kind == "text":
            lines += ["", b.get("text") or ""]
        elif kind == "list":
            lines += [f"- {x.get('text')}" for x in b.get("items") or []]
        elif kind == "insight":
            head = b.get("headline") or b.get("statement") or ""
            lines += ["", f"{b.get('n')}. {head}"]
            if b.get("headline") and b.get("statement"):
                lines.append(f"   근거: {b['statement']}")
    if not content.get("blocks"):  # v1 (12/07 이전) 인사이트 보고서
        found = [i["statement"] for i in content.get("insights") or [] if i.get("statement")]
        lines += ["", "인사이트", *[f"{n}. {t}" for n, t in enumerate(found, 1)]]
    if limits := [x for x in content.get("limits") or [] if x]:
        lines += ["", "한계", *[f"- {x}" for x in limits]]
    notes = [content.get("notice"), *(content.get("warnings") or [])]
    lines += [f"※ {w}" for w in notes if w]
    return "\n".join(lines)


async def _talk_and_ask(
    state: dict,
    question: str,
    reqs: list[dict],
    selections: dict | None,
    user_id: int | None,
    split_trace: dict,
) -> tuple[dict, dict, str | None]:
    """대화 정리와 새 질문을 함께 처리해 말한 순서대로 답을 잇는다.

    새 질문은 그 말만 원래 흐름으로 계산하고, 그 답이 다음 질문의 직전 답이 된다.
    """
    asks = [r["text"] for r in reqs if r["kind"] == "question"]
    said = question
    for part in asks:
        said = said.replace(part, " ")
    summary_res, _, _ = await ask_session._talk_summary(state, " ".join(said.split()))
    asked = " ".join(asks)
    flow.add("후속 질문", "정리 + 질문", asked)
    token = _talk_split_inner.set(True)
    try:
        res, sources, notice = await ask_session._turn(state, asked, selections, user_id)
    finally:
        _talk_split_inner.reset(token)
    res.setdefault("trace", {}).update(split_trace)
    res["talk_summary"] = {
        "answer": summary_res.get("answer") or "",
        "first": reqs[0]["kind"],
        "request_type": summary_res.get("request_type"),
        "asked": asked,
    }
    return res, sources, notice
