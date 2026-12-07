"""TypeSafe Jev 호출 (세진 12/05: 이어 묻기 갈래 고르기를 Jev 로).

Jev 는 글을 쓰지 않는 결정 모델이다. 상태(글) 하나에 Choice 질문 여러 개를 던지면 질문마다
고른 선택지 · 확률 · 확신도를 돌려준다. 다시 쓰기는 하지 못하므로 그 일은 llm.chat_json 이 한다.

- 키: 환경 변수 TYPESAFE_API_KEY (없으면 JevUnavailable — 부른 쪽이 LLM 판단으로 간다)
- 모델: JEV_MODEL (기본 jev-latest)
- 실패는 고쳐 읽지 않고 JevUnavailable 로 올린다.
"""

import os
from dataclasses import dataclass
from typing import Any

import httpx

URL = "https://api.typesafe.ai/v1/systemone"
DEFAULT_MODEL = "jev-latest"
TIMEOUT = httpx.Timeout(15.0, connect=5.0)


class JevUnavailable(RuntimeError):
    """키가 없거나 호출 · 응답 모양이 틀림"""


@dataclass
class Choice:
    choice: str
    confidence: float | None
    probabilities: dict[str, float]


async def choose(state: str, questions: dict[str, dict[str, Any]]) -> tuple[dict[str, Choice], str]:
    """questions: {질문 id: {"instructions": 글, "criteria": {선택지: 설명}}}

    → ({질문 id: Choice}, 모델 이름)
    """
    key = os.environ.get("TYPESAFE_API_KEY")
    if not key:
        raise JevUnavailable("TYPESAFE_API_KEY 없음")
    body = {
        "state": state,
        "model": os.environ.get("JEV_MODEL") or DEFAULT_MODEL,
        "questions": {qid: {"type": "choice", **q} for qid, q in questions.items()},
    }
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT) as client:
            r = await client.post(URL, json=body, headers={"Authorization": f"Bearer {key}"})
        r.raise_for_status()
        data = r.json()
        answers = data["answers"]
        out = {}
        for qid, q in questions.items():
            a = answers[qid]
            if a.get("choice") not in q["criteria"]:
                raise JevUnavailable(f"{qid}: 선택지 밖 답 {a.get('choice')!r}")
            out[qid] = Choice(a["choice"], a.get("confidence"), a.get("probabilities") or {})
        return out, str(data.get("model") or body["model"])
    except JevUnavailable:
        raise
    except (httpx.HTTPError, KeyError, TypeError, ValueError) as e:
        raise JevUnavailable(f"{type(e).__name__}: {e}"[:200]) from e
