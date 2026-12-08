import asyncio
import importlib.util
import json
import logging
import os
import weakref
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import get_settings
from app.services.llm.hcx_client import HcxClient, HcxError

logger = logging.getLogger(__name__)
FALLBACK_NOTICE = "모델 연결에 실패해 답변 품질이 보장되지 않습니다."
DEFAULT_MODEL = "qwen4-35b-a3b"
HCX_MODEL = "HCX-007"
RETRIES = 2
RETRY_WAIT = 2.0
TIMEOUT = httpx.Timeout(180.0, connect=5.0)
_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = (
    weakref.WeakKeyDictionary()
)


def http_client() -> httpx.AsyncClient:
    """이벤트 루프마다 하나인 공용 HTTP 클라이언트.

    연결을 다시 써서 한 질문의 LLM · 임베딩 호출 십여 번마다 드는 연결 시간을 줄인다. 시간 제한은
    호출마다 넘긴다. 루프가 끝나면(테스트 · 스크립트의 asyncio.run) 함께 버린다.
    """
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=16)
        )
        _clients[loop] = client
    return client


REPEAT_PENALTY = 1.05
MAX_TOKENS_CAP = 24000


CLAUDE_MODEL = "claude-sonnet-5-5"
CLAUDE_JSON_RULE = (
    "\n\n## 출력 형식\n아래 JSON 스키마를 따르는 JSON 객체 하나만 출력한다. "
    "코드 블록 · 설명 글 없이 JSON만.\n"
)


class LLMUnavailable(RuntimeError):
    """기본 LLM과 HCX 모두 실패."""


class LLMBadOutput(RuntimeError):
    """JSON이 아니거나 스키마 밖 — 고쳐 읽지 않고 실패로 올린다."""


class LLMTruncated(RuntimeError):
    """출력 한도에서 잘림. 한도를 늘려 한 번 다시 부른다 (빈 출력 · 잘린 JSON)."""


class LLMRequestError(RuntimeError):
    """기본 LLM이 요청을 거절함(400 등) — 요청을 잘못 만든 것이라 HCX로 넘기지 않는다."""


@dataclass
class LLMResult:
    data: dict[str, Any]
    model: str
    notices: list[str] = field(default_factory=list)


def _primary() -> tuple[str, str, str]:
    s = get_settings()
    base = os.environ.get("ASKFLOW_LLM_BASE_URL") or s.gemma_base_url
    key = os.environ.get("ASKFLOW_LLM_API_KEY") or s.gemma_api_key
    model = os.environ.get("ASKFLOW_LLM_MODEL") or DEFAULT_MODEL
    return base.rstrip("/"), key, model


def _effort(effort: str) -> str:
    """모델마다 맞는 생각 정도가 달라(Gemma는 끄는 편이 낫고 빠름) 환경 변수로 덮어쓴다."""
    return os.environ.get("ASKFLOW_LLM_EFFORT") or effort


def _thinking(effort: str) -> dict[str, Any]:
    if effort == "off":
        return {"enable_thinking": False, "reasoning_effort": "off"}
    return {"enable_thinking": True, "reasoning_effort": effort}


async def _call_primary(
    messages: list[dict[str, str]],
    schema: dict,
    effort: str,
    max_tokens: int,
    repetition_penalty: float | None = None,
) -> tuple[str, str]:
    base, key, model = _primary()
    if not base:
        raise httpx.ConnectError("기본 LLM 주소 없음")
    body = {
        "model": model,
        "messages": messages,
        "temperature": 0,
        "max_tokens": max_tokens,
        "chat_template_kwargs": _thinking(_effort(effort)),
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "out", "schema": schema},
        },
    }
    if repetition_penalty:
        body["repetition_penalty"] = repetition_penalty
    headers = {"Authorization": f"Bearer {key}"} if key else {}
    last: Exception | None = None
    for attempt in range(RETRIES + 1):
        if attempt:
            await asyncio.sleep(RETRY_WAIT * attempt)
        try:
            r = await http_client().post(
                f"{base}/chat/completions", json=body, headers=headers, timeout=TIMEOUT
            )
        except httpx.TransportError as e:
            last = e
            continue
        if r.status_code >= 500 or r.status_code == 429:
            last = httpx.HTTPStatusError(str(r.status_code), request=r.request, response=r)
            continue
        if r.is_error:
            raise LLMRequestError(f"{r.status_code}: {r.text[:300]}")
        choice = r.json()["choices"][0]
        if choice.get("finish_reason") == "length":
            raise LLMTruncated(f"출력 한도 {max_tokens}에서 잘림")
        return choice["message"]["content"] or "", model
    raise last or RuntimeError("기본 LLM 실패")


async def _call_hcx(messages: list[dict[str, str]], schema: dict, max_tokens: int) -> str:
    result = await HcxClient().chat(
        HCX_MODEL,
        messages,
        thinking={"effort": "none"},
        maxCompletionTokens=max_tokens,
        temperature=0,
        responseFormat={"type": "json", "schema": schema},
    )
    return result.content


def _claude_nodes() -> set[str]:
    return {
        x.strip() for x in os.environ.get("ASKFLOW_CLAUDE_NODES", "plan").split(",") if x.strip()
    }


def _claude_ready() -> bool:
    """키와 패키지가 모두 있어야 Claude 를 부른다.

    없으면 설정 문제라 주의 문구 없이 Qwen 으로 쓴다.
    """
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False
    if importlib.util.find_spec("anthropic") is None:
        logger.warning("anthropic 패키지가 없음 — Claude 노드를 Qwen 으로")
        return False
    return True


async def _call_claude(system: str, user: str, schema: dict, effort: str, max_tokens: int) -> str:
    import anthropic

    model = os.environ.get("ASKFLOW_CLAUDE_MODEL") or CLAUDE_MODEL
    client = anthropic.AsyncAnthropic()
    r = await client.messages.create(
        model=model,
        max_tokens=max(max_tokens, 16000),
        system=[
            {
                "type": "text",
                "text": system + CLAUDE_JSON_RULE + json.dumps(schema, ensure_ascii=False),
                "cache_control": {"type": "ephemeral", "ttl": "1h"},
            }
        ],
        output_config={"effort": "low" if effort in ("off", "low") else effort},
        messages=[{"role": "user", "content": user}],
    )
    u = r.usage
    logger.info(
        "Claude 토큰: 입력 %s · 캐시 읽음 %s · 캐시 씀 %s · 출력 %s",
        u.input_tokens,
        getattr(u, "cache_read_input_tokens", None),
        getattr(u, "cache_creation_input_tokens", None),
        u.output_tokens,
    )
    if r.stop_reason in ("max_tokens", "refusal"):
        raise LLMBadOutput(f"Claude 출력 멈춤: {r.stop_reason}")
    text = "".join(b.text for b in r.content if b.type == "text").strip()
    if text.startswith("```"):
        text = text.split("\n", 1)[-1].rsplit("```", 1)[0]
    return text


def parse_json(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError) as e:
        raise LLMBadOutput(f"JSON이 아님: {str(text)[:200]}") from e
    if not isinstance(data, dict):
        raise LLMBadOutput("JSON 객체가 아님")
    return data


async def chat_json(
    system: str,
    user: str,
    schema: dict,
    *,
    effort: str = "low",
    max_tokens: int = 4000,
    node: str | None = None,
) -> LLMResult:
    if node and node in _claude_nodes() and _claude_ready():
        model = os.environ.get("ASKFLOW_CLAUDE_MODEL") or CLAUDE_MODEL
        try:
            text = await _call_claude(system, user, schema, effort, max_tokens)
            return LLMResult(parse_json(text), model)
        except Exception as e:  # noqa: BLE001
            fallback = await chat_json(system, user, schema, effort=effort, max_tokens=max_tokens)
            fallback.notices.append(FALLBACK_NOTICE)
            fallback.model = f"{fallback.model} (Claude 실패: {type(e).__name__})"
            return fallback
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    try:
        try:
            text, model = await _call_primary(messages, schema, effort, max_tokens)
        except LLMTruncated:
            text, model = await _call_primary(
                messages, schema, effort, min(max_tokens * 2, MAX_TOKENS_CAP)
            )
        try:
            return LLMResult(parse_json(text), model)
        except LLMBadOutput:
            text, model = await _call_primary(
                messages, schema, effort, max_tokens, repetition_penalty=REPEAT_PENALTY
            )
            return LLMResult(parse_json(text), model)
    except (httpx.TransportError, httpx.HTTPStatusError, KeyError, IndexError, ValueError) as e:
        primary_error = e
    try:
        text = await _call_hcx(messages, schema, max_tokens)
    except (HcxError, KeyError, TypeError) as e:
        raise LLMUnavailable(f"기본 LLM: {primary_error} / HCX: {e}") from e
    return LLMResult(parse_json(text), HCX_MODEL, [FALLBACK_NOTICE])
