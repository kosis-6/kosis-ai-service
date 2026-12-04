import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any

import httpx

from app.core.config import get_settings
from app.services.llm import llm_calls
from app.services.llm.hcx_client import ChatResult, HcxClient, HcxError
from app.services.memory_cache import MISSING, MemoryCache

logger = logging.getLogger(__name__)

RETRY_WAITS = (1.0, 3.0, 6.0)
DEFAULT_MAX_TOKENS = 1024
CONNECT_TIMEOUT = 5.0
GEMMA_DOWN_SECONDS = 60.0
_down_until = 0.0
_health = MemoryCache("gemma_connection", maxsize=1, ttl=15)
_health_lock = asyncio.Lock()

Request = Callable[[str], tuple[list[dict[str, Any]], dict[str, Any]]]


def provider() -> str:
    settings = get_settings()
    if settings.search_llm == "auto":
        return "gemma" if settings.gemma_base_url.strip() else "hcx"
    return settings.search_llm


def is_gemma() -> bool:
    return provider() == "gemma"


def falling_back() -> bool:
    return get_settings().search_llm == "auto" and is_gemma() and time.monotonic() < _down_until


def _mark_down() -> None:
    """Gemma 에 닿지 않았다: GEMMA_DOWN_SECONDS 동안 어느 호출도 Gemma 를 기다리지 않는다"""
    global _down_until
    if get_settings().search_llm == "auto":
        _down_until = time.monotonic() + GEMMA_DOWN_SECONDS


async def connection() -> str:
    if not is_gemma():
        return "not_used"
    async with _health_lock:
        if (cached := _health.get("models")) is not MISSING:
            return cached
        gemma = GemmaClient()
        result = "unavailable"
        if gemma.base_url:
            headers = {"Authorization": f"Bearer {gemma.api_key}"} if gemma.api_key else {}
            try:
                async with httpx.AsyncClient(timeout=2) as client:
                    response = await client.get(f"{gemma.base_url}/models", headers=headers)
                response.raise_for_status()
                models = response.json()["data"]
                if any(
                    isinstance(model, dict) and model.get("id") == gemma.model for model in models
                ):
                    result = "ready"
            except (httpx.HTTPError, httpx.InvalidURL, ValueError, TypeError, KeyError):
                pass
        _health.set("models", result)
        return result


def json_options(schema: dict[str, Any], max_tokens: int) -> dict[str, Any]:
    """JSON 한 덩이로 답하게 하는 공통 옵션 (생각 끔 · 온도 0)"""
    return {
        "thinking": {"effort": "none"},
        "maxCompletionTokens": max_tokens,
        "temperature": 0,
        "responseFormat": {"type": "json", "schema": schema},
    }


async def ask_json(
    model: str,
    system: str | Callable[[str], str],
    user: str,
    schema: dict[str, Any],
    max_tokens: int,
) -> tuple[ChatResult, str]:
    """시스템 · 사용자 메시지 하나씩으로 JSON 답을 받는 ask. system 은 글이거나,
    쓸 LLM 이름("gemma" · "hcx")을 받아 글을 돌려주는 함수 (LLM 마다 프롬프트가 다를 때)"""

    def request(llm: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        text = system(llm) if callable(system) else system
        messages = [{"role": "system", "content": text}, {"role": "user", "content": user}]
        return messages, json_options(schema, max_tokens)

    return await ask(model, request)


async def ask(model: str, request: Request) -> tuple[ChatResult, str]:
    global _down_until
    if is_gemma():
        auto = get_settings().search_llm == "auto"
        if not (auto and time.monotonic() < _down_until):
            messages, options = request("gemma")
            client = GemmaClient(retry_waits=()) if auto else GemmaClient()
            try:
                return await client.chat(model, messages, **options), "gemma"
            except HcxError as e:
                if not auto:
                    raise
                _down_until = time.monotonic() + GEMMA_DOWN_SECONDS
                logger.warning(
                    "Gemma 응답 없음 → HCX-007 로 넘어감 (%d초 동안 Gemma 를 건너뜀): %s",
                    GEMMA_DOWN_SECONDS, e,
                )  # fmt: skip
    messages, options = request("hcx")
    return await HcxClient().chat(model, messages, **options), "hcx"


async def report_chat(
    model: str, messages: list[dict[str, Any]], **options: Any
) -> tuple[ChatResult, str]:
    """보고서 에이전트 · 보고서 문장 LLM (REPORT_LLM). auto 는 Gemma 를 먼저 부르고, 닿지 않거나
    오류면 HCX-007 로 넘어간다. Gemma 자체가 안 될 때(_gemma_down)만 GEMMA_DOWN_SECONDS 동안
    다른 호출도 Gemma 를 건너뛴다. 쓴 LLM 이름도 돌려준다"""
    global _down_until
    settings = get_settings()
    mode = settings.report_llm
    if mode == "auto" and not settings.gemma_base_url.strip():
        mode = "hcx"
    if mode == "gemma":
        return await GemmaClient(retry_waits=()).chat(model, messages, **options), "gemma"
    if mode == "auto" and time.monotonic() >= _down_until:
        # 보고서 생성 제한(report_timeout) 안에 HCX 로 넘어갈 시간을 남긴다
        timeout = min(settings.gemma_timeout, settings.report_timeout / 3)
        try:
            gemma = GemmaClient(timeout=timeout, retry_waits=())
            return await gemma.chat(model, messages, **options), "gemma"
        except HcxError as e:
            down = _gemma_down(e)
            if down:  # 이 요청만의 오류(400 등)는 다른 질문의 Gemma 사용을 막지 않는다
                _down_until = time.monotonic() + GEMMA_DOWN_SECONDS
            logger.warning(
                "보고서 LLM: Gemma 실패 → HCX-007 로 넘어감%s: %s",
                f" ({GEMMA_DOWN_SECONDS:.0f}초 동안 Gemma 를 건너뜀)" if down else "", e,
            )  # fmt: skip
    return await HcxClient().chat(model, messages, **options), "hcx"


def _gemma_down(e: HcxError) -> bool:
    """Gemma 자체가 안 되는 오류인가 (닿지 않음 · 시간 초과 · 429 · 5xx)"""
    return e.code == "gemma_unreachable" or e.is_rate_limit or (e.http_status or 0) >= 500


def _text(content: Any) -> Any:
    if isinstance(content, list):
        return "".join(p.get("text", "") for p in content if isinstance(p, dict))
    return content


def to_openai_body(model: str, messages: list[dict[str, Any]], **options: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": model,
        "messages": [{"role": m["role"], "content": _text(m["content"])} for m in messages],
        "max_tokens": options.get("maxCompletionTokens")
        or options.get("maxTokens")
        or DEFAULT_MAX_TOKENS,
        "temperature": options.get("temperature", 0.1),
        "top_p": options.get("topP") or 0.8,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    response_format = options.get("responseFormat")
    if response_format and response_format.get("schema"):
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": "out", "schema": response_format["schema"]},
        }
    elif response_format:
        body["response_format"] = {"type": "json_object"}
    return body


class GemmaClient:
    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout: float | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
        retry_waits: tuple[float, ...] = RETRY_WAITS,
    ) -> None:
        settings = get_settings()
        self.api_key = api_key if api_key is not None else settings.gemma_api_key
        self.base_url = (base_url or settings.gemma_base_url).rstrip("/")
        self.model = model or settings.gemma_model
        self.timeout = timeout or settings.gemma_timeout
        self.transport = transport
        self.retry_waits = retry_waits

    async def chat(self, model: str, messages: list[dict[str, Any]], **options: Any) -> ChatResult:
        if not self.base_url:
            raise HcxError("gemma_not_configured", "GEMMA_BASE_URL 이 없습니다")
        body = to_openai_body(self.model, messages, **options)
        start, attempts, waited = time.perf_counter(), 0, 0.0

        def log(usage: dict | None = None, error: Exception | None = None) -> None:
            llm_calls.record(
                llm="gemma",
                model=self.model,
                ms=(time.perf_counter() - start) * 1000,
                options=options,
                attempts=attempts,
                waited_ms=waited * 1000,
                usage=usage,
                error=error,
            )

        if falling_back():
            # 방금 다른 호출이 Gemma 에 닿지 못했다. 답 판정 · 함께 볼 표 · 다시 세우기처럼 Gemma 를
            # 바로 부르는 곳도 연결 시간 초과(CONNECT_TIMEOUT)를 다시 기다리지 않는다
            error = HcxError("gemma_unreachable", "최근 연결 실패 → 잠시 건너뜀")
            log(error=error)
            raise error
        for wait in (*self.retry_waits, None):
            attempts += 1
            try:
                result = await self._chat_once(body)
            except HcxError as e:
                if not _retryable(e) or wait is None:
                    log(error=e)
                    raise
            except httpx.TransportError as e:
                if wait is None:
                    _mark_down()  # 부른 곳이 ask 든 아니든 다음 호출이 기다리지 않게
                    error = HcxError("gemma_unreachable", f"{type(e).__name__}: {e}")
                    log(error=error)
                    raise error from e
            else:
                log(usage=result.usage)
                return result
            waited += wait
            await asyncio.sleep(wait)

    async def _chat_once(self, body: dict[str, Any]) -> ChatResult:
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        timeout = httpx.Timeout(self.timeout, connect=CONNECT_TIMEOUT)
        async with httpx.AsyncClient(timeout=timeout, transport=self.transport) as client:
            response = await client.post(
                f"{self.base_url}/chat/completions", headers=headers, json=body
            )
        if response.is_error:
            raise HcxError(
                f"gemma_{response.status_code}", response.text[:300], response.status_code
            )
        try:
            data = response.json()
            choice = data["choices"][0]
        except (ValueError, KeyError, IndexError, TypeError) as e:
            raise HcxError("gemma_bad_response", response.text[:300], response.status_code) from e
        usage = data.get("usage") or {}
        return ChatResult(
            content=(choice.get("message") or {}).get("content") or "",
            finish_reason=choice.get("finish_reason"),
            usage={
                "promptTokens": usage.get("prompt_tokens"),
                "completionTokens": usage.get("completion_tokens"),
                "totalTokens": usage.get("total_tokens"),
            },
        )


def _retryable(e: HcxError) -> bool:
    return e.http_status == 429 or (e.http_status or 0) >= 500
