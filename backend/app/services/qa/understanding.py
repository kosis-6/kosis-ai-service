"""LLM으로 질문을 읽어 조건(dict)으로 바꾸는 단계."""

import copy
import json
import logging
import re
from contextvars import ContextVar
from datetime import date

from starlette.concurrency import run_in_threadpool

from app.core.config import get_settings
from app.prompts import understand_merged as merged_prompt
from app.prompts.qa import PARSE_SYSTEM
from app.services.llm import llm_calls, llm_json, search_llm
from app.services.llm.hcx_client import HcxClient, HcxError
from app.services.memory_cache import MISSING, MemoryCache
from app.services.observability import flow, progress
from app.services.qa import correction, understand_merged
from app.services.qa.patterns import YEAR_ARITH
from app.services.retrieval import slots
from app.services.statistics import indicators

logger = logging.getLogger(__name__)


MODEL = "HCX-007"
UNDERSTAND_MAX_TOKENS = 1024


@llm_calls.staged("understand")
async def _chat(prompt, system, temperature=0.1, trace=None):
    result = await HcxClient().chat(
        MODEL,
        [
            {"role": "system", "content": system},
            {"role": "user", "content": [{"type": "text", "text": prompt}]},
        ],
        thinking={"effort": "none"},
        topP=0.8,
        topK=0,
        maxCompletionTokens=UNDERSTAND_MAX_TOKENS,
        temperature=temperature,
        repetitionPenalty=1.1,
    )
    if trace is not None:
        trace["understand_usage"] = dict(result.usage)
        trace["understand_max_completion_tokens"] = UNDERSTAND_MAX_TOKENS
    return result.content


UNDERSTAND_CACHE = MemoryCache("understand", maxsize=1024, ttl=3600)
_UNDERSTAND_CACHE_CANDIDATE: ContextVar[dict | None] = ContextVar(
    "understand_cache_candidate", default=None
)
_UNDERSTAND_CACHE_HIT: ContextVar[tuple[tuple, dict] | None] = ContextVar(
    "understand_cache_hit", default=None
)


CACHE_TAIL = re.compile(r"[\s?？!！.。~]+$")


def _cache_key(question, latest):
    text = CACHE_TAIL.sub("", re.sub(r"\s+", " ", question).strip())
    return (text, date.today().isoformat(), latest)


async def understand(question, trace=None):
    progress.now(progress.UNDERSTAND)
    lo, hi = await run_in_threadpool(indicators._data_years)
    use_cache = get_settings().question_cache
    key = _cache_key(question, hi)
    if use_cache and (hit := UNDERSTAND_CACHE.get(key)) is not MISSING:
        _UNDERSTAND_CACHE_HIT.set((key, hit))
        if trace is not None:
            trace["hcx_raw"], trace["understand_cached"] = hit["raw"], True
        flow.add("질문 이해", "캐시", _understood(hit["parsed"]))
        return copy.deepcopy(hit["parsed"])
    merged = None
    if get_settings().understand_merged == "gemma":
        merged = await _understand_merged(question, hi, trace)
    if merged is not None:
        text, parsed = merged
        llm = "Gemma(합침)"
    else:
        system = PARSE_SYSTEM.replace("{INDICATORS}", _indicator_list())
        system = system.replace("{LATEST}", str(hi))
        text = await _chat(question, system, trace=trace)
        if trace is not None:
            trace["hcx_raw"] = text
        objects = [o for o in _json_objects(YEAR_ARITH.sub(": null", text)) if "type" in o]
        if not objects:
            flow.add("질문 이해", "parse_error", "HCX 출력에서 JSON을 읽지 못함")
            return {"type": "parse_error", "raw": text}
        parsed = objects[0]
        if len({json.dumps(o.get("sex"), ensure_ascii=False) for o in objects}) > 1:
            parsed["sex"] = "계"
        llm = "HCX"
    result = await run_in_threadpool(correction.correct, question, parsed)
    flow.add("질문 이해", llm, _understood(result))
    if use_cache:
        # 질문 해석만 성공해도 정답인 것은 아니다. 최종 답 판정이 통과한 요청에서만
        # finish_understand_cache()가 저장하도록 후보로 보류한다.
        if trace is not None:
            candidate = {
                "key": key,
                "value": {"raw": text, "parsed": copy.deepcopy(result)},
            }
            trace["understand_candidate"] = candidate
            # 표 계산으로 res/trace 객체가 교체돼도 최종 판정까지 후보를 보존한다.
            # ContextVar 는 동시에 처리되는 요청마다 분리된다.
            _UNDERSTAND_CACHE_CANDIDATE.set(candidate)
    return result


def finish_understand_cache(res: dict, accepted: bool | None) -> None:
    """최종 답 판정을 통과한 질문 해석만 캐시에 저장한다. 미검증 후보는 요청 종료 때 버린다."""
    trace = res.setdefault("trace", {})
    if hit := _UNDERSTAND_CACHE_HIT.get():
        trace["understand_cached"] = True
        if accepted is False:
            key, entry = hit
            UNDERSTAND_CACHE.delete(key, value=entry)
    _UNDERSTAND_CACHE_HIT.set(None)
    candidate = trace.pop("understand_candidate", None) or _UNDERSTAND_CACHE_CANDIDATE.get()
    _UNDERSTAND_CACHE_CANDIDATE.set(None)
    if not accepted or not candidate or not get_settings().question_cache:
        return
    # 판정은 최종 답에 대한 것이다. 표 검색이나 조건 대안으로 해석이 바뀌었으면 최초 해석을
    # 승인한 것이 아니다. 풀이 과정에 붙는 기록만 빼고 두 해석이 같은지 확인한다.
    diagnostics = {"corrections", "raw", "gate_reasons", "dictionary_shortcut"}
    before, after = candidate["value"]["parsed"], res.get("parsed") or {}
    if {k: v for k, v in before.items() if k not in diagnostics} != {
        k: v for k, v in after.items() if k not in diagnostics
    }:
        return
    UNDERSTAND_CACHE.set(candidate["key"], candidate["value"])


MERGED_MAX_TOKENS = 512


async def _understand_merged(question, latest, trace=None):
    if not search_llm.is_gemma() or search_llm.falling_back():
        return None
    system = merged_prompt.system(_indicator_list(), date.today(), latest)
    messages = [{"role": "system", "content": system}, {"role": "user", "content": question}]
    try:
        with llm_calls.stage("understand"):
            result = await search_llm.GemmaClient(retry_waits=()).chat(
                MODEL,
                messages,
                thinking={"effort": "none"},
                topP=0.8,
                topK=0,
                maxCompletionTokens=MERGED_MAX_TOKENS,
                temperature=0.1,
                repetitionPenalty=1.1,
                responseFormat={"type": "json_object"},
            )
    except HcxError as e:
        logger.warning("합친 질문 이해(Gemma) 실패 → HCX 질문 이해: %s", e)
        return None
    text = result.content
    objects = _json_objects(text)
    obj = objects[0] if objects else llm_json.loads(text)[0]
    numeric, search = understand_merged.split(obj) if isinstance(obj, dict) else (None, None)
    if numeric is None:
        logger.warning("합친 질문 이해(Gemma) 출력을 읽지 못함 → HCX 질문 이해")
        return None
    if trace is not None:
        trace["hcx_raw"], trace["understand_llm"] = text, "gemma_merged"
        trace["understand_usage"] = dict(result.usage)
    if search is not None:
        try:
            slots_out = await run_in_threadpool(
                lambda: slots.correct(question, slots.normalize(question, search))
            )
            understand_merged.keep(question, slots_out)
        except Exception:
            logger.exception("합친 질문 이해의 조건 추출 몫 정리 실패")
    return text, numeric


def _understood(parsed):
    fixes = parsed.get("corrections") or []
    tail = f" · 코드 보정: {'; '.join(map(str, fixes[:3]))}" if fixes else ""
    return flow.summary_of(parsed) + tail


def _json_objects(text):
    decoder, out, i = json.JSONDecoder(), [], 0
    while (i := text.find("{", i)) != -1:
        try:
            obj, end = decoder.raw_decode(text, i)
        except json.JSONDecodeError:
            i += 1
            continue
        if isinstance(obj, dict):
            out.append(obj)
        i = end
    return out


def _indicator_list():
    out = []
    for name, sp in indicators.specs().items():
        if name in indicators.SET_BY_CODE:
            continue
        desc = sp.get("desc")
        out.append(f"{name}({sp['unit']}{': ' + desc if desc else ''})")
    return "; ".join(out)
