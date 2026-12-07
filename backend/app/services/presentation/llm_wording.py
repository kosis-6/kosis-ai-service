import logging
import re
import time
from typing import Any

from app.core.config import get_settings
from app.prompts.answer_wording import SYSTEM
from app.services.language.josa import has_final, ro
from app.services.llm import llm_calls, llm_json, search_llm
from app.services.presentation import wording

logger = logging.getLogger(__name__)

MODEL = "HCX-007"  # GemmaClient는 GEMMA_MODEL로 바꿔 보낸다
MAX_TOKENS = 1024
SCHEMA = {
    "type": "object",
    "properties": {"text": {"type": "string"}},
    "required": ["text"],
}
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_SLOTS = 16  # 숫자가 이보다 많은 답(긴 목록)은 다시 쓰지 않는다
MAX_CHARS = 600
UNITS = (
    "명/㎢", "%p", "%", "‰", "가구", "시간", "천명", "만명", "명", "건", "세", "년", "월", "일",
    "곳", "배", "위", "원", "개", "쌍", "회", "분", "호",
)  # fmt: skip
# 연 · 월은 한 자리표시자로 ('2026년 11월 말', '2025년 1~6월'): 쪼개면 LLM 이 '{1}년 {2}월'로 쓴다
DATE = r"\d{4}년(?:\s*\d{1,2}(?:\s*~\s*\d{1,2})?월(?:\s*말)?)?"
NUMBER = re.compile(
    DATE + r"|[+\-−]?\d[\d,]*(?:\.\d+)?(?:\s*~\s*\d[\d,]*(?:\.\d+)?)?"
    r"(?:" + "|".join(re.escape(u) for u in UNITS) + r")?"
)
SLOT = re.compile(r"\{(\d+)\}")
SLOT_OR_NUMBER = re.compile(r"\{\d+\}|" + NUMBER.pattern)
DIGIT = re.compile(r"\d|[一二三四五六七八九十]")

# 뜻이 같은 말끼리 묶는다: LLM 이 쓴 말의 묶음이 템플릿에 하나도 없으면 새 해석으로 본다
MEANING_GROUPS = {
    "늘어남": ("증가", "늘었", "늘어", "늘고", "상승", "올랐", "오르"),
    "줄어듦": ("감소", "줄었", "줄어", "줄고", "하락", "내려", "떨어"),
    "높음": ("높", "많", "큰", "커"),
    "낮음": ("낮", "적은", "적습", "적었", "적게", "작은", "작아"),
    "유입": ("순유입", "들어온", "들어왔"),
    "유출": ("순유출", "빠져나"),
    "같음": ("같습", "같았", "변화가 없", "변함없"),
}
# 템플릿에 없으면 쓰지 못하는 말: 정도 · 원인 · 전망 · 평가
NEW_CLAIMS = (
    "크게", "대폭", "소폭", "약간", "조금", "급증", "급감", "폭증", "급격", "꾸준", "지속적",
    "절반", "과반", "대부분", "역대", "처음", "유일", "최고", "최저", "사상",
    "때문", "영향", "원인", "덕분", "효과", "정책", "전망", "예상", "추정", "것으로 보",
    "우려", "심각", "긍정", "부정",
    "한 배", "두 배", "세 배", "네 배", "다섯 배",
)  # fmt: skip
THAN = re.compile(r"([가-힣A-Za-z·]+)보다")


def enabled() -> bool:
    """답 문장을 다시 쓸 수 있는가: ANSWER_LLM이 고른 LLM의 주소 · 키가 있다."""
    settings = get_settings()
    if settings.answer_llm == "gemma":
        return bool(settings.gemma_base_url.strip())
    if settings.answer_llm == "claude":
        return bool(settings.anthropic_api_key.strip())
    return False


_claude = None


def _anthropic():
    global _claude
    if _claude is None:
        import anthropic

        settings = get_settings()
        _claude = anthropic.AsyncAnthropic(
            api_key=settings.anthropic_api_key,
            timeout=settings.answer_llm_timeout,
            max_retries=0,
        )
    return _claude


def mask(text: str) -> tuple[str, dict[str, str]]:
    """숫자(와 바로 붙은 단위)를 {1}, {2} … 로. 같은 숫자 글은 같은 자리표시자"""
    slots: dict[str, str] = {}
    by_text: dict[str, str] = {}

    def put(m: re.Match[str]) -> str:
        token = m.group(0)
        if token not in by_text:
            key = str(len(slots) + 1)
            by_text[token] = key
            slots[key] = token
        return "{" + by_text[token] + "}"

    return NUMBER.sub(put, text), slots


def remask(text: str, slots: dict[str, str]) -> str:
    """LLM 이 자리표시자 대신 값을 옮겨 적었으면 되돌린다 (Gemma · HCX 모두 자주 그런다).
    값과 글자가 똑같은 숫자만 되돌리고, 나머지 숫자는 그대로 두어 check 가 막는다"""
    by_text = {v: k for k, v in slots.items()}

    def back(m: re.Match[str]) -> str:
        if m[0].startswith("{"):  # 이미 자리표시자: 값이 맨숫자 '1'이면 '{1}' 속 1 을 바꿨다
            return m[0]
        return "{" + by_text[m[0]] + "}" if m[0] in by_text else m[0]

    return SLOT_OR_NUMBER.sub(back, text)


def dedupe_units(text: str, slots: dict[str, str]) -> str:
    """자리표시자 바로 뒤에 값의 단위를 또 쓴 것('{1}년' · 값을 옮겨 적은 '8.1세세')을 하나로.
    뜻이 바뀌지 않는 겹침만 고친다 (띄어 쓴 '{1} 명'은 check 가 막는다)"""

    def drop(m: re.Match[str]) -> str:
        unit = _unit(slots.get(m.group(1), ""))
        rest = m.group(2)
        return (
            "{" + m.group(1) + "}" + (rest[len(unit) :] if unit and rest.startswith(unit) else rest)
        )

    return re.sub(r"\{(\d+)\}([^\s{]*)", drop, text)


# 자리표시자 바로 뒤 조사: LLM 은 값을 보지 않고 고를 수 있어 채운 뒤 값에 맞춰 다시 고른다
JOSA_AFTER_SLOT = re.compile(r"\{(\d+)\}(으로|로|은|는|이|가|을|를|과|와)(?![가-힣])")
# '였' · '이었'은 뒤에 '습니다'가 붙어 위 꼴(뒤에 한글 없음)로 잡히지 않는다
PAST_AFTER_SLOT = re.compile(r"\{(\d+)\}(이었|였)")
JOSA_PAIRS = {"은": "은는", "는": "은는", "이": "이가", "가": "이가",
              "을": "을를", "를": "을를", "과": "과와", "와": "과와"}  # fmt: skip


def _josa_fixed(m: re.Match[str], slots: dict[str, str]) -> str:
    value, particle = slots.get(m.group(1)), m.group(2)
    if value is None:
        return m.group(0)
    if particle in ("으로", "로"):
        return "{" + m.group(1) + "}" + ro(value)[len(value) :]
    final = has_final(value)
    if final is None:
        return m.group(0)
    pair = JOSA_PAIRS[particle]
    return "{" + m.group(1) + "}" + (pair[0] if final else pair[1])


def _past_fixed(m: re.Match[str], slots: dict[str, str]) -> str:
    final = has_final(slots.get(m.group(1)) or "")
    if final is None:
        return m.group(0)
    return "{" + m.group(1) + "}" + ("이었" if final else "였")


def fill(text: str, slots: dict[str, str]) -> str:
    text = JOSA_AFTER_SLOT.sub(lambda m: _josa_fixed(m, slots), text)
    text = PAST_AFTER_SLOT.sub(lambda m: _past_fixed(m, slots), text)
    return SLOT.sub(lambda m: slots.get(m.group(1), m.group(0)), text)


def _unit(token: str) -> str:
    return next((u for u in UNITS if token.endswith(u)), "")


def names(result: dict[str, Any]) -> set[str]:
    """답에 나오는 지역 · 지표 · 구성 이름 (템플릿에 있으면 다시 쓴 문장에도 있어야 한다)"""
    found: set[str] = set()

    def walk(r: Any) -> None:
        if isinstance(r, list):
            for x in r:
                walk(x)
            return
        if not isinstance(r, dict):
            return
        for key in ("region", "indicator", "subject", "label", "a", "b"):
            if isinstance(v := r.get(key), str) and len(v) >= 2:
                found.add(v)
        for key in ("split", "values", "ranking", "parts", "members", "target", "ratio"):
            walk(r.get(key))

    walk(result)
    return found


def _groups(text: str) -> set[str]:
    return {g for g, words in MEANING_GROUPS.items() if any(w in text for w in words)}


def check(draft: str, template: str, slots: dict[str, str], result: dict[str, Any]) -> str | None:
    """다시 쓴 문장(자리표시자 그대로)이 쓸 만한지. 문제가 있으면 그 까닭, 없으면 None"""
    if not draft.strip():
        return "빈 문장"
    used = SLOT.findall(draft)
    if unknown := sorted(set(used) - set(slots)):
        return f"없는 자리표시자 {unknown}"
    if missing := sorted(set(slots) - set(used), key=int):
        return f"빠진 자리표시자 {missing}"
    if DIGIT.search(SLOT.sub("", draft)):
        return "자리표시자 밖의 숫자"
    for m in SLOT.finditer(draft):
        unit = _unit(slots[m.group(1)])
        if unit and draft[m.end() :].lstrip().startswith(unit):
            return f"단위 겹침 {{{m.group(1)}}}{unit}"
    filled = fill(draft, slots)
    if lost := sorted(n for n in names(result) if n in template and n not in filled):
        return f"빠진 이름 {lost}"
    if new := sorted(_groups(filled) - _groups(template)):
        return f"새 방향 말 {new}"
    if claims := [w for w in NEW_CLAIMS if w in filled and w not in template]:
        return f"새 해석 {claims}"
    than = {m.group(1) for m in THAN.finditer(template)}
    if flipped := sorted(m.group(1) for m in THAN.finditer(filled) if m.group(1) not in than):
        return f"비교 대상이 다름 {flipped}"
    return None


def user_text(question: str, masked: str, slots: dict[str, str]) -> str:
    table = "\n".join(f"{{{k}}} = {v}" for k, v in slots.items())
    return f"질문: {question}\n답 문장: {masked}\n자리표시자 값:\n{table}"


@llm_calls.staged("answer_wording")
async def _ask(text: str) -> str | None:
    """ANSWER_LLM이 고른 LLM에 다시 쓴 문장을 묻는다. JSON이 아니면 None."""
    if get_settings().answer_llm == "claude":
        raw = await _ask_claude(text)
    else:
        result = await search_llm.GemmaClient(
            timeout=get_settings().answer_llm_timeout, retry_waits=()
        ).chat(
            MODEL,
            [{"role": "system", "content": SYSTEM}, {"role": "user", "content": text}],
            thinking={"effort": "none"},
            maxCompletionTokens=MAX_TOKENS,
            temperature=0,
            responseFormat={"type": "json", "schema": SCHEMA},
        )
        raw = result.content
    out = llm_json.loads(raw)[0] if raw else None
    return str(out.get("text") or "") if out else None


async def _ask_claude(text: str) -> str | None:
    """Claude(ANSWER_LLM_CLAUDE_MODEL)에 묻는다.

    생각(thinking)은 끄고 effort는 low로 둔다: 말만 고르는 일이라 빠른 게 낫다. 안전 분류기가
    거절하면 서버 쪽 fallback이 다른 모델로 한 번 더 쓰고, 그래도 거절하면 None (템플릿 그대로).
    """
    response = await _anthropic().beta.messages.create(
        model=get_settings().answer_llm_claude_model,
        max_tokens=MAX_TOKENS,
        system=SYSTEM,
        thinking={"type": "between_tools"},
        output_config={"effort": "low"},
        betas=[FALLBACK_BETA],
        fallbacks="default",
        messages=[{"role": "user", "content": text}],
    )
    if response.stop_reason != "end_turn":
        return None
    return "".join(block.text for block in response.content if block.type == "text")


async def reword(question: str, result: dict[str, Any]) -> dict[str, Any]:
    """{"used": bool, "why", "template", "llm", "text"?, "ms"?}. used 면 text 가 새 문장"""
    template = wording.summary(result)
    record: dict[str, Any] = {"used": False, "template": template}
    masked, slots = mask(template)
    if not slots:
        record["why"] = "숫자 없음"
        return record
    if len(slots) > MAX_SLOTS or len(template) > MAX_CHARS:
        record["why"] = "너무 긺"
        return record
    start = time.perf_counter()
    try:
        draft = await _ask(user_text(question, masked, slots))
    except Exception as e:
        logger.warning("답 문장 다시 쓰기 실패 → 템플릿 그대로: %s: %s", type(e).__name__, e)
        record["why"] = f"LLM 실패: {type(e).__name__}"
        return record
    record["ms"] = round((time.perf_counter() - start) * 1000)
    record["llm"] = draft
    if draft is None:
        record["why"] = "JSON 아님"
        return record
    draft = dedupe_units(remask(draft, slots), slots)
    if why := check(draft, template, slots, result):
        record["why"] = why
        return record
    record.update(used=True, text=fill(draft, slots).strip())
    return record


async def rewrite(res: dict[str, Any], question: str) -> None:
    """마지막 답의 템플릿 문장을 다시 쓴 문장으로 바꾼다. 기록은 trace["answer_wording"]"""
    if not enabled() or res.get("status") != "ok":
        return
    result = res.get("result") or {}
    if result.get("status") != "ok" or result.get("reused"):
        return
    template = wording.summary(result)
    answer = res.get("answer") or ""
    if not template or template not in answer:
        return  # 이 답은 템플릿 문장으로 시작하지 않는다 (다시 쓴 응답 · 다른 길에서 만든 답)
    record = await reword(question, result)
    res.setdefault("trace", {})["answer_wording"] = record
    if record["used"]:
        res["answer"] = answer.replace(template, record["text"], 1)
