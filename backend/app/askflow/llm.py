"""LLM 호출 하나로 모음: 판단 노드는 모두 여기로 JSON을 받는다.

- 기본: OpenAI 호환 서버(vLLM의 Qwen4). 주소 · 키는 ASKFLOW_LLM_* 환경 변수, 없으면 GEMMA_* 설정
  (같은 GCP 서버). 모델은 ASKFLOW_LLM_MODEL, 없으면 Qwen4.
- 기본 서버에 닿지 않으면 HCX-007로 넘기고 주의 문구를 돌려준다 (세진 12/04: 몰래 넘기지 않음).
- 둘 다 안 되면 LLMUnavailable. 판단을 건너뛰고 기본값으로 가지 않는다.
- 출력은 JSON 스키마로 받고, JSON이 아니면 실패로 본다 (고쳐 읽지 않음).
"""

import asyncio
import json
import os
from dataclasses import dataclass, field
from typing import Any

import httpx

from app.core.config import get_settings
from app.services.hcx_client import HcxClient, HcxError

FALLBACK_NOTICE = "모델 연결에 실패해 답변 품질이 보장되지 않습니다."
# 세진 12/05: 판단 노드는 Qwen4를 쓴다 (Gemma 안 씀). 같은 GCP 서버 · 같은 키, 모델 이름만 다름
DEFAULT_MODEL = "qwen4-35b-a3b"
HCX_MODEL = "HCX-007"
RETRIES = 2
RETRY_WAIT = 2.0  # 초, 다시 부를 때마다 늘어남
TIMEOUT = httpx.Timeout(180.0, connect=5.0)
REPEAT_PENALTY = 1.05  # JSON이 아닌 출력을 한 번 다시 부를 때만


class LLMUnavailable(RuntimeError):
    """기본 LLM과 HCX 모두 실패"""


class LLMBadOutput(RuntimeError):
    """JSON이 아니거나 스키마 밖 — 고쳐 읽지 않고 실패로 올린다"""


class LLMRequestError(RuntimeError):
    """기본 LLM이 요청을 거절함(400 등) — 요청을 잘못 만든 것이라 HCX로 넘기지 않는다"""


@dataclass
class LLMResult:
    data: dict[str, Any]
    model: str
    notices: list[str] = field(default_factory=list)  # 답에 붙일 주의 문구


def _primary() -> tuple[str, str, str]:
    s = get_settings()
    base = os.environ.get("ASKFLOW_LLM_BASE_URL") or s.gemma_base_url
    key = os.environ.get("ASKFLOW_LLM_API_KEY") or s.gemma_api_key
    model = os.environ.get("ASKFLOW_LLM_MODEL") or DEFAULT_MODEL
    return base.rstrip("/"), key, model


def _effort(effort: str) -> str:
    """모델마다 맞는 생각 정도가 다르다 (Gemma는 생각을 끄는 편이 낫고 빠름) — 환경 변수로 덮어씀"""
    return os.environ.get("ASKFLOW_LLM_EFFORT") or effort


def _thinking(effort: str) -> dict[str, Any]:
    # Qwen4: reasoning_effort(off · low · high · xhigh). Gemma 템플릿은 enable_thinking 만 본다.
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
            async with httpx.AsyncClient(timeout=TIMEOUT) as client:
                r = await client.post(f"{base}/chat/completions", json=body, headers=headers)
        except httpx.TransportError as e:
            last = e
            continue
        if r.status_code >= 500 or r.status_code == 429:  # 서버 사정 → 잠시 뒤 다시
            last = httpx.HTTPStatusError(str(r.status_code), request=r.request, response=r)
            continue
        if r.is_error:  # 400 등 요청 오류는 우리 쪽 실수 → HCX로 넘겨 가리지 않는다
            raise LLMRequestError(f"{r.status_code}: {r.text[:300]}")
        return r.json()["choices"][0]["message"]["content"] or "", model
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


def parse_json(text: str) -> dict[str, Any]:
    try:
        data = json.loads(text)
    except (json.JSONDecodeError, TypeError) as e:
        raise LLMBadOutput(f"JSON이 아님: {str(text)[:200]}") from e
    if not isinstance(data, dict):
        raise LLMBadOutput("JSON 객체가 아님")
    return data


async def chat_json(
    system: str, user: str, schema: dict, *, effort: str = "low", max_tokens: int = 4000
) -> LLMResult:
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    try:
        text, model = await _call_primary(messages, schema, effort, max_tokens)
        try:
            return LLMResult(parse_json(text), model)
        except LLMBadOutput:
            # 같은 글자를 되풀이하다 출력 한도에서 끊긴 경우(12/05 실측) → 되풀이 벌점을 조금 주고
            # 한 번만 다시. 그래도 JSON이 아니면 실패로 올린다 (고쳐 읽지 않음, HCX로 넘기지 않음)
            text, model = await _call_primary(
                messages, schema, effort, max_tokens, repetition_penalty=REPEAT_PENALTY
            )
            return LLMResult(parse_json(text), model)
    except (httpx.TransportError, httpx.HTTPStatusError, KeyError, IndexError, ValueError) as e:
        primary_error = e  # 닿지 않음 · 서버 오류 · 응답 모양 이상 → HCX로
    try:
        text = await _call_hcx(messages, schema, max_tokens)
    except (HcxError, KeyError, TypeError) as e:  # hcx_client 는 응답 모양이 다르면 KeyError
        raise LLMUnavailable(f"기본 LLM: {primary_error} / HCX: {e}") from e
    return LLMResult(parse_json(text), HCX_MODEL, [FALLBACK_NOTICE])
