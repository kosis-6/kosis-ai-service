"""LLM 호출 하나로 모음: 판단 노드는 모두 여기로 JSON을 받는다.

- 기본: OpenAI 호환 서버(vLLM의 Qwen4). 주소 · 키는 ASKFLOW_LLM_* 환경 변수, 없으면 GEMMA_* 설정
  (같은 GCP 서버). 모델은 ASKFLOW_LLM_MODEL, 없으면 Qwen4.
- 기본 서버에 닿지 않으면 HCX-007로 넘기고 주의 문구를 돌려준다 (세진 12/04: 몰래 넘기지 않음).
- 둘 다 안 되면 LLMUnavailable. 판단을 건너뛰고 기본값으로 가지 않는다.
- 출력은 JSON 스키마로 받고, JSON이 아니면 실패로 본다 (고쳐 읽지 않음).
- 계획 노드는 Claude Sonnet 5.5 (세진 12/05: 279문항 맞음+대안 Qwen 75.3% → Sonnet 82.1%).
  ASKFLOW_CLAUDE_NODES 로 Claude 쓸 노드를 고른다 (없으면 "plan", 빈 값이면 모두 Qwen).
  ANTHROPIC_API_KEY 나 anthropic 패키지가 없으면 Qwen 으로 간다(설정 문제, 주의 문구 없음).
  Claude 호출이 실패하면 기본 LLM(Qwen)으로 넘기고 주의 문구를 붙인다 (몰래 넘기지 않음).
  Claude 구조화 출력은 속이 열린 객체를 못 받아서 스키마를 지시문에 붙이고
  JSON 하나만 받는다 (고쳐 읽지 않음).
"""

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
from app.services.hcx_client import HcxClient, HcxError

logger = logging.getLogger(__name__)
FALLBACK_NOTICE = "모델 연결에 실패해 답변 품질이 보장되지 않습니다."
# 세진 12/05: 판단 노드는 Qwen4를 쓴다 (Gemma 안 씀). 같은 GCP 서버 · 같은 키, 모델 이름만 다름
DEFAULT_MODEL = "qwen4-35b-a3b"
HCX_MODEL = "HCX-007"
RETRIES = 2
RETRY_WAIT = 2.0  # 초, 다시 부를 때마다 늘어남
TIMEOUT = httpx.Timeout(180.0, connect=5.0)
SEED = int(os.environ.get("ASKFLOW_LLM_SEED", "1210"))  # Qwen 요청마다 고정 (답 흔들림 줄이기)
_clients: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, httpx.AsyncClient]" = (
    weakref.WeakKeyDictionary()
)


def http_client() -> httpx.AsyncClient:
    """이벤트 루프마다 하나인 공용 HTTP 클라이언트 (12/07: 호출마다 연결을 새로 맺던 것).
    연결을 다시 써서 한 질문의 LLM · 임베딩 호출 십여 번마다 드는 연결 시간을 줄인다.
    시간 제한은 호출마다 넘긴다. 루프가 끝나면(테스트 · 시험 스크립트의 asyncio.run) 함께 버린다"""
    loop = asyncio.get_running_loop()
    client = _clients.get(loop)
    if client is None or client.is_closed:
        client = httpx.AsyncClient(
            limits=httpx.Limits(max_connections=64, max_keepalive_connections=16)
        )
        _clients[loop] = client
    return client


REPEAT_PENALTY = 1.05  # JSON이 아닌 출력을 한 번 다시 부를 때만
MAX_TOKENS_CAP = 24000  # 잘린 출력을 다시 부를 때 늘리는 한도 (Qwen 서버 최대 길이 32k)


CLAUDE_MODEL = "claude-sonnet-5-5"
CLAUDE_JSON_RULE = (
    "\n\n## 출력 형식\n아래 JSON 스키마를 따르는 JSON 객체 하나만 출력한다. "
    "코드 블록 · 설명 글 없이 JSON만.\n"
)


class LLMUnavailable(RuntimeError):
    """기본 LLM과 HCX 모두 실패"""


class LLMBadOutput(RuntimeError):
    """JSON이 아니거나 스키마 밖 — 고쳐 읽지 않고 실패로 올린다"""


class LLMTruncated(RuntimeError):
    """출력 한도에서 잘림 — 한도를 늘려 한 번 다시 (12/05 점검: 빈 출력 · 잘린 JSON)"""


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
        "seed": SEED,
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
        if r.status_code >= 500 or r.status_code == 429:  # 서버 사정 → 잠시 뒤 다시
            last = httpx.HTTPStatusError(str(r.status_code), request=r.request, response=r)
            continue
        if r.is_error:  # 400 등 요청 오류는 우리 쪽 실수 → HCX로 넘겨 가리지 않는다
            raise LLMRequestError(f"{r.status_code}: {r.text[:300]}")
        choice = r.json()["choices"][0]
        if choice.get("finish_reason") == "length":  # 생각 · 출력이 한도에서 잘림 (빈 출력 포함)
            tail = (choice["message"].get("content") or "")[-150:]  # 어디서 끝없이 쓰는지 (12/10)
            raise LLMTruncated(f"출력 한도 {max_tokens}에서 잘림 | 끝: {tail!r}")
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


def _via_cli() -> bool:
    """시험 서버 전용: PC 의 Claude Code 중계 서버(claude_cli_bridge)로 부른다 (12/07 세진, 미커밋)"""
    return os.environ.get("ASKFLOW_CLAUDE_VIA") == "cli"


async def _call_claude_cli(system: str, user: str, schema: dict, effort: str) -> str:
    url = os.environ.get("ASKFLOW_CLAUDE_CLI_URL", "").rstrip("/")
    token = os.environ.get("ASKFLOW_CLAUDE_CLI_TOKEN", "")
    body = {
        "system": system,
        "user": user,
        "schema": schema,
        "model": os.environ.get("ASKFLOW_CLAUDE_CLI_MODEL") or "sonnet",
        "effort": "low" if effort in ("off", "low") else effort,
    }
    async with httpx.AsyncClient(timeout=httpx.Timeout(600.0, connect=5.0)) as client:
        r = await client.post(url + "/", json=body, headers={"X-Bridge-Token": token})
    if r.status_code != 200:
        raise RuntimeError(f"중계 서버 {r.status_code}: {r.text[:300]}")
    got = r.json()
    logger.info("Claude Code 중계: %s", got.get("model"))
    return str(got.get("text") or "")


def _claude_ready() -> bool:
    """키와 패키지가 모두 있어야 Claude 를 부른다. 없으면 설정 문제라 주의 문구 없이 Qwen (12/05)"""
    if _via_cli():
        return bool(
            os.environ.get("ASKFLOW_CLAUDE_CLI_URL") and os.environ.get("ASKFLOW_CLAUDE_CLI_TOKEN")
        )
    if not os.environ.get("ANTHROPIC_API_KEY"):
        return False
    if importlib.util.find_spec("anthropic") is None:
        logger.warning("anthropic 패키지가 없음 — Claude 노드를 Qwen 으로")
        return False
    return True


async def _call_claude(system: str, user: str, schema: dict, effort: str, max_tokens: int) -> str:
    if _via_cli():
        return await _call_claude_cli(system, user, schema, effort)
    import anthropic  # 비교 실험에서만 필요

    model = os.environ.get("ASKFLOW_CLAUDE_MODEL") or CLAUDE_MODEL
    client = anthropic.AsyncAnthropic()  # ANTHROPIC_API_KEY
    r = await client.messages.create(
        model=model,
        max_tokens=max(max_tokens, 16000),
        # 지시문 · 스키마는 부를 때마다 같다 → 캐시 (12/06 세진: 크레딧). 5분 안에 다시 읽으면
        # 그 부분은 입력값의 약 1/20 로 계산된다. 바뀌는 근거는 user 에만 둔다
        system=[
            {
                "type": "text",
                "text": system + CLAUDE_JSON_RULE + json.dumps(schema, ensure_ascii=False),
                "cache_control": {"type": "ephemeral"},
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
    if text.startswith("```"):  # 코드 블록 겉 껍데기만 벗긴다 (속 JSON은 고치지 않음)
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
        except Exception as e:  # noqa: BLE001 — 연결 · 거절 · 잘림 · JSON 아님 모두 기본 LLM으로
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
                # 12/10: 잘린 출력은 답이 비고 한도를 생각(추론)에 다 쓴 것이었다 (표 설명이 큰 칸
                # 고르기).
                # 한도를 올려도 생각만 길어지므로 다시 부를 때는 생각을 끈다
                messages,
                schema,
                "off",
                min(max_tokens * 2, MAX_TOKENS_CAP),
            )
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
