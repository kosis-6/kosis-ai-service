"""통합판 화면 경로로 질문 몇 개 → 답의 report_data 로 인사이트 보고서 (DB 보고서 행은 만들지 않음)

python scripts/insight_e2e.py "질문1" "질문2" … [--request "원하는 보고서"] [--revise "고칠 말"]…

--revise 는 여러 번 줄 수 있다: 만든 보고서를 그 말대로 차례로 고친다 (채팅으로 고치기와 같은 길)
"""

import asyncio
import sys

from app.agent import integrated_screen
from app.services.ask import ask_session
from app.services.reporting import reports


def _pop(args: list[str], flag: str) -> tuple[list[str], list[str]]:
    got = []
    while flag in args:
        i = args.index(flag)
        got.append(args[i + 1])
        args = args[:i] + args[i + 2 :]
    return args, got


async def main() -> None:
    args, request = _pop(sys.argv[1:], "--request")
    args, revisions = _pop(args, "--revise")
    sid, items = None, []
    for q in args:
        res = await integrated_screen.handle(sid, q, None)
        sid = res["session_id"]
        print(f"Q: {q}\n  status={res['status']} reportable={res['reportable']}")
        if res.get("report_data"):
            items.append({"snapshot": {"question": q, "report_data": res["report_data"]}})
    report = {"purpose": request[0] if request else None, "items": items}
    content = await reports._insight_content(report)  # noqa: SLF001
    print("\n=== 보고서", content["generated_by"], content["warnings"])
    print(ask_session._insight_report_text(content))  # noqa: SLF001
    for say in revisions:
        report = {**report, "status": "ready", "content": content}
        content = await reports._insight_content(report, say)  # noqa: SLF001
        print(f"\n=== 고치기: {say}", content["generated_by"], content["warnings"])
        print(ask_session._insight_report_text(content))  # noqa: SLF001


asyncio.run(main())
