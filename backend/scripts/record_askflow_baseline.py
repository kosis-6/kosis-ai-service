"""통합 전후 비교를 위해 같은 질문으로 /ask 응답을 기록한다."""

import argparse
import asyncio
import json
from pathlib import Path

import httpx

from scripts.eval_devset import _memory_sessions

FIXTURE = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "askflow_integration.json"
RESPONSE_FIELDS = (
    "status",
    "answer",
    "question",
    "request_type",
    "applied",
    "notice",
    "clarification",
    "sources",
    "figure",
    "figures",
    "chart",
    "detail",
)


async def capture(revision: str, expected_flow: str | None = None) -> dict:
    from app.core.config import get_settings
    from app.main import app
    from app.services.observability import request_log

    settings = get_settings()
    ask_flow = getattr(settings, "ask_flow", "legacy")
    if expected_flow is not None and ask_flow != expected_flow:
        raise ValueError(f"요청한 /ask 경로는 {expected_flow}, 실제 설정은 {ask_flow}입니다.")
    settings.question_cache = False
    settings.plan_cache = False
    _memory_sessions()

    def discard_log(*args, **kwargs):
        return None

    request_log.log_request = request_log.log_missing = discard_log
    cases = json.loads(FIXTURE.read_text(encoding="utf-8"))["baseline_dialogues"]
    dialogues = []
    transport = httpx.ASGITransport(app=app, raise_app_exceptions=False)
    async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
        for case in cases:
            session = None
            turns = []
            for question in case["turns"]:
                payload = {"question": question}
                if session:
                    payload["session_id"] = session
                response = await client.post("/ask", json=payload)
                body = (
                    response.json()
                    if response.headers.get("content-type", "").startswith("application/json")
                    else {"detail": response.text}
                )
                turns.append(
                    {
                        "input": question,
                        "continued": session is not None,
                        "http_status": response.status_code,
                        **{key: body[key] for key in RESPONSE_FIELDS if key in body},
                    }
                )
                session = body.get("session_id")
                if not response.is_success or not session:
                    break
            dialogues.append({"id": case["id"], "expected": case["expected"], "turns": turns})
    return {
        "revision": revision,
        "settings": {
            "ask_flow": ask_flow,
            "search_llm": settings.search_llm,
            "follow_llm": settings.follow_llm,
            "answer_llm": settings.answer_llm,
            "plan_binding": settings.plan_binding,
        },
        "dialogues": dialogues,
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--revision", required=True, help="기록하는 코드의 커밋 또는 브랜치")
    parser.add_argument(
        "--expect-flow",
        choices=("legacy", "askflow", "integrated"),
        help="실제 /ask 경로가 이 설정과 일치할 때만 기록",
    )
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    try:
        result = asyncio.run(capture(args.revision, args.expect_flow))
    except ValueError as exc:
        parser.error(str(exc))
    args.output.write_text(
        json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
