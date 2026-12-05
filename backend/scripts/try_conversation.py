"""대화 계층 실험: 한 대화를 순서대로 묻고 턴마다 답 · 도구 호출 · 시간을 찍는다.

python -m scripts.try_conversation "안녕" "고령인구가 뭐야?" "서울은?"
python -m scripts.try_conversation --engine workflow "..."   # 기존 경로로 같은 대화
"""

import argparse
import asyncio
import json
import time


async def main(utterances: list[str], engine: str) -> None:
    from app.agent import conversation
    from app.services.ask import ask_session

    sid = None
    for text in utterances:
        start = time.perf_counter()
        if engine == "agent":
            res = await conversation.handle(sid, text)
        else:
            res = await ask_session.handle(sid, text, listed=False)
        sid = res.get("session_id") or sid
        ms = round((time.perf_counter() - start) * 1000)
        trace = res.get("trace") or {}
        print(f"\n=== 사용자: {text}  ({ms / 1000:.1f}s, status={res.get('status')})")
        for step in trace.get("agent") or []:
            print("  · ", json.dumps(step, ensure_ascii=False)[:300])
        print(res.get("answer"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("utterances", nargs="+")
    parser.add_argument("--engine", choices=["agent", "workflow"], default="agent")
    args = parser.parse_args()
    asyncio.run(main(args.utterances, args.engine))
