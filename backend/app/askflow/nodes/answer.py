"""답 쓰기 노드: 그래프가 끝나는 모든 길이 여기로 모인다 (12/05).

상태 5가지 (12/04 /ask 응답): answered · clarify · table_guide · refused · failed.
상태는 코드가 정한다.
- answered · failed: LLM이 facts 만 보고 문장을 쓴다. 숫자 대조 검사(코드): 답의 숫자가
  facts 에 없으면 이유를 붙여 한 번만 다시 쓰게 하고, 그래도 다르면 facts 로 만든 정형 문장
  (판정 노드가 아님 — 세진 12/05)
- clarify: 갈래 나누기 · 계획이 쓴 되묻기 그대로 (LLM 다시 안 부름)
- table_guide · refused: 정형 문장
"""

import asyncio
import os
from typing import Any

from app.askflow import prompts, stat_viz, tables
from app.askflow.llm import chat_json
from app.askflow.nodes import answer_guard as guard
from app.askflow.state import AskState

SCHEMA = {
    "type": "object",
    "properties": {
        "answer": {"type": "string"},
        "summary": {"type": "string"},
        "basis": {"type": "array", "items": {"type": "string"}},
        "notes": {"type": "array", "items": {"type": "string"}},
        "chart": {"type": ["object", "null"]},
    },
    "required": ["answer", "summary", "basis", "notes", "chart"],
}
REFUSE = {
    "refuse_causal": "원인 · 이유 · 전망처럼 통계 값만으로 답할 수 없는 질문입니다.",
    "refuse_not_stats": "통계와 관련된 질문에 답할 수 있습니다.",
    "refuse_out_of_scope": "이 서비스가 가진 통계에서 질문에 맞는 자료를 찾지 못했습니다.",
}
MAX_ROWS = 15  # LLM에 보여 줄 결과 칸 수 (결과마다)


def status_of(state: AskState) -> str:
    route = (state.get("route") or {}).get("route")
    if route in REFUSE:
        return "refused"
    if route == "clarify":
        return "clarify"
    pick = state.get("pick") or {}
    if route == "table_guide":
        return "table_guide"
    if "pick" in state and not pick.get("tbl_id"):
        return "refused"
    plan = state.get("plan") or {}
    if plan and state.get("plan_errors"):
        return "failed"
    if plan.get("status") == "clarify":
        return "clarify"
    facts = state.get("facts") or {}
    has = any(
        c.get("value") is not None or (c.get("text") and c.get("text") != "못 냄")
        for s in facts.get("shown") or []
        for c in s.get("cells") or []
    )
    return "answered" if has else "failed"


def facts_text(state: AskState) -> str:
    facts = state.get("facts") or {}
    plan = state.get("plan") or {}
    full = state["route"].get("question_full")
    said = state.get("question")
    out = [f"질문: {full}"]
    if said and said != full:  # 되묻기 뒤: 사용자가 이번에 실제로 한 말도 함께
        out.append(f"(사용자가 이번에 한 말: {said})")
    out.append(f"다시 쓴 질문: {plan.get('restated')}")
    out.append("\n[결과]")
    for s in facts.get("shown") or []:
        cells = s.get("cells") or []
        rows = "; ".join(_cell(c) for c in cells[:MAX_ROWS])
        more = f" … 외 {len(cells) - MAX_ROWS}칸" if len(cells) > MAX_ROWS else ""
        span = _span_text((s.get("meta") or {}).get("compare"))
        out.append(f"- [결과 이름 {s['from']}] {s.get('label') or s['from']}{span}: {rows}{more}")
    methods = [s["meta"] for s in facts.get("shown") or [] if (s.get("meta") or {}).get("test")]
    if methods:  # 검정 · 예측 (12/06 실험): 기법 · 가설 · 주의를 답에 밝히도록
        out.append("\n[통계 기법]")
        for m in methods:
            line = f"- {m.get('title')}"
            if m.get("h0"):
                line += f": 귀무가설 '{m['h0']}', 유의수준 {m.get('alpha')}"
            if m.get("how"):
                line += f" — {m['how']}"
            out.append(line)
            out += [f"  · 참고: {c}" for c in m.get("notes") or []]
            out += [f"  · 주의: {c}" for c in m.get("caveats") or []]
    out.append("\n[출처]")
    for vid, v in (facts.get("values") or {}).items():
        out.append(f"- {vid}: {' / '.join(v.get('source') or [])}")
    steps = _steps(plan, facts)
    if steps:
        out.append("\n[계산 단계]\n" + "\n".join(steps))
    for title, key in (("바꾼 조건", "changed"), ("빠진 것", "missing")):
        if facts.get(key):
            out.append(f"\n[{title}]\n" + "\n".join(f"- {x}" for x in facts[key]))
    if plan.get("assumptions"):
        out.append("\n[가정]")
        for a in plan["assumptions"]:
            if isinstance(a, dict):
                out.append(f"- {a.get('what')}: {a.get('chosen')} ({a.get('why')})")
    if plan.get("metrics"):
        out.append("\n[지표 정의]")
        out += [
            f"- {m.get('name')} = {m.get('formula')}"
            for m in plan["metrics"]
            if isinstance(m, dict)
        ]
    return "\n".join(out)


OP_KO = {
    "add": "더하기", "subtract": "빼기", "diff": "차이", "divide": "나누기", "multiply": "곱하기",
    "ratio": "비율", "multiple": "배수", "scale": "상수 곱", "change": "증감",
    "pct_change": "증감률", "pp_change": "%p 변화", "cagr": "연평균 증감률", "sum": "합",
    "mean": "평균", "median": "중앙값", "rank": "순위", "top_n": "상위", "bottom_n": "하위",
    "top_pct": "상위 %", "argmax": "가장 큰 곳", "argmin": "가장 작은 곳", "filter": "조건 거르기",
    "trend_summary": "추이 요약", "direction": "방향", "yes_no": "예/아니오",
}  # fmt: skip


def _steps(plan: dict, facts: dict) -> list[str]:
    """계산 단계: 무엇을 무엇으로 어떻게 (계획의 steps + 실행에서 못 낸 것)"""
    done = {s.get("id"): s for s in facts.get("steps") or []}
    out = []
    for s in plan.get("steps") or []:
        if not isinstance(s, dict):
            continue
        op = s.get("op")
        args = {k: v for k, v in (s.get("args") or {}).items() if v not in (None, [], {})}
        line = f"- {s.get('id')} = {OP_KO.get(op, op)}({', '.join(s.get('in') or [])})"
        if args:
            line += f" {args}"
        if (done.get(s.get("id")) or {}).get("missing"):
            line += f" ⚠ {done[s['id']]['missing'][:2]}"
        out.append(line)
    return out


def _span_text(spans: list | None) -> str:
    """증감 결과가 비교한 두 시점 — '전년 대비'인지 몇 해 사이인지 답 쓰기가 알 수 있게"""
    if not spans:
        return ""
    parts = []
    for p0, p1 in spans[:3]:
        a, b = _when(p0), _when(p1)
        gap = (p1 - p0) if p1 <= 9999 else None
        parts.append(f"{a} → {b}" + (f", {gap}년 사이" if gap else ""))
    return " (비교한 두 시점: " + " / ".join(parts) + ")"


def _cell(c: dict) -> str:
    where = " · ".join(
        str(x) for x in (c.get("region"), _when(c.get("period")), c.get("label")) if x
    )
    return f"{where} = {c.get('text')}" if where else str(c.get("text"))


def _when(p: int | None) -> str | None:
    if not p:
        return None
    return f"{p // 100}년 {p % 100}월" if p > 9999 else f"{p}년"


def template(state: AskState, status: str) -> str:
    """LLM 없이 facts 로 만든 정형 문장 (숫자 대조에 두 번 걸렸을 때 · 정형 상태)"""
    facts = state.get("facts") or {}
    lines = []
    for s in facts.get("shown") or []:
        cells = [c for c in s.get("cells") or [] if c.get("text") != "못 냄"]
        if cells:
            lines.append(
                f"{s.get('label') or s['from']}: " + ", ".join(_cell(c) for c in cells[:5])
            )
    if not lines:
        why = "; ".join((facts.get("missing") or [])[:3]) or "맞는 자료를 찾지 못했습니다"
        return f"요청하신 값을 낼 수 없었습니다 ({why})."
    extra = [f"참고: {x}" for x in (facts.get("changed") or [])[:3]]
    return " ".join(lines + extra)


async def answer(state: AskState) -> dict[str, Any]:
    status = status_of(state)
    out: dict[str, Any] = {"status": status, "basis": [], "notes": [], "chart": None}
    if status == "refused":
        route = (state.get("route") or {}).get("route") or "refuse_out_of_scope"
        out["text"] = REFUSE.get(route, REFUSE["refuse_out_of_scope"])
    elif status == "clarify":
        c = (state.get("plan") or {}).get("clarify") or {}
        r = state.get("route") or {}
        out["text"] = c.get("ask") or r.get("ask") or "조금 더 알려 주시겠어요?"
        out["clarify"] = c or {"kind": "route", "ask": r.get("ask"), "missing": r.get("missing")}
    elif status == "table_guide":
        out["text"], out["tables"] = await _guide(state)
    else:
        out.update(await _write(state, status))
        # 표 안내는 항상 (세진 12/05): 답했든 못 냈든 고른 표 · 다음 후보 표 목록을 함께 낸다
        _, out["tables"] = await _guide(state)
        # 검정 · 예측 결과 그림 (12/06 실험): 데이터로만 그린 SVG — 화면 · 보고서가 그대로 넣는다
        if found := stat_viz.analyses((state.get("facts") or {}).get("shown") or []):
            out["analysis"] = found
    return {"answer": out, "trace": [*state.get("trace", []), {"node": "answer", "status": status}]}


async def _guide(state: AskState) -> tuple[str, list[dict]]:
    pick = state.get("pick") or {}
    ids = [t for t in [pick.get("tbl_id"), *(pick.get("fallback") or [])] if t][:6]
    briefs = await asyncio.gather(*(asyncio.to_thread(tables.brief, t) for t in ids))
    rows = [{"tbl_id": t, "brief": b} for t, b in zip(ids, briefs, strict=True) if b]
    if not rows:
        return "질문에 맞는 통계표를 찾지 못했습니다.", []
    meta = await asyncio.to_thread(tables.meta, rows[0]["tbl_id"])
    name = (meta or {}).get("name") or rows[0]["brief"].splitlines()[0]
    return f"가장 가까운 통계표는 「{name}」입니다. 다른 후보도 함께 보여 드립니다.", rows


def _chart_problem(chart: Any, state: AskState) -> str | None:
    """계약 검사: chart.from 은 [결과]의 결과 이름(id)이어야 한다 (라벨로 짐작해 맞추지 않음)"""
    if not isinstance(chart, dict) or chart.get("type") not in ("bar", "line"):
        return None
    want = chart.get("from")
    names = [want] if isinstance(want, str) else want if isinstance(want, list) else []
    refs = chart.get("refs")
    names += [r for r in refs if isinstance(r, str)] if isinstance(refs, list) else []
    known = {s["from"] for s in (state.get("facts") or {}).get("shown") or []}
    if bad := [n for n in names if n not in known]:
        return (
            f"chart.from · refs {bad} 은 결과 이름이 아님"
            f" — [결과 이름 …]의 이름 {sorted(known)} 중에서"
        )
    return None


async def _write(state: AskState, status: str) -> dict[str, Any]:
    """LLM은 숫자를 가린 사실을 보고 자리표시자로 쓴다 (지연님 PR #327 1번).

    자리표시자 밖 숫자 · 없는 자리표시자 · 방향 뒤집힘(2번)에 걸리면 한 번 다시,
    그래도 걸리면 정형 문장.
    """
    text_in = facts_text(state)
    masked, slots = guard.mask(text_in)
    table = guard.slot_table(slots)
    base = f"{masked}\n\n[자리표시자 값] (조사를 고를 때만 참고 — 답에는 자리표시자만)\n{table}"
    want = guard.expected_direction(state)
    constants = guard.plan_constants(state.get("plan") or {}) | guard.fact_years(text_in)
    feedback = ""
    problems: list[str] = []
    for attempt in range(2):  # 처음 + 검사에 걸리면 한 번 더 (세진 12/05)
        res = await chat_json(prompts.load("answer"), base + feedback, SCHEMA, effort="low")
        d = res.data
        parts = {
            "text": d.get("answer") or "",
            "summary": d.get("summary") or "",
            "basis": [str(x) for x in d.get("basis") or []],
            "notes": [str(x) for x in d.get("notes") or []],
        }
        chart = d.get("chart") if isinstance(d.get("chart"), dict) else None
        if chart and isinstance(chart.get("title"), str):  # 차트 제목도 같은 자리표시자 규칙
            parts["title"] = chart["title"]
        parts = {
            k: (
                [guard.remask(x, slots) for x in v]
                if isinstance(v, list)
                else guard.remask(v, slots)
            )
            for k, v in parts.items()
        }
        joined = " ".join(
            [
                parts["text"],
                parts["summary"],
                *parts["basis"],
                *parts["notes"],
                parts.get("title", ""),
            ]
        )
        problems = guard.slot_problems(joined, slots, constants)
        filled = {
            k: ([guard.fill(x, slots) for x in v] if isinstance(v, list) else guard.fill(v, slots))
            for k, v in parts.items()
        }
        if dir_problem := guard.direction_problem(f"{filled['text']} {filled['summary']}", want):
            problems.append(dir_problem)
        if lang_problem := guard.foreign_problem(
            " ".join([filled["text"], filled["summary"]]), text_in
        ):
            problems.append(lang_problem)
        if chart_problem := _chart_problem(chart, state):
            problems.append(chart_problem)
        if not problems:
            title = filled.pop("title", None)
            return {
                **filled,
                "chart": {**chart, "title": title} if chart and title else chart,
                "number_check": "ok" if attempt == 0 else "retried",
            }
        feedback = "\n\n[앞 답의 문제 — 고쳐서 다시]\n" + "\n".join(f"- {p}" for p in problems)
    if os.environ.get("ASKFLOW_SHOW_DRAFT", "1") != "0":
        # 시험 기간(세진 12/05): 정형 문장 대신 마지막 LLM 답을 보여 주고, 걸린 이유를 주의로 밝힌다
        title = filled.pop("title", None)
        bad_chart = _chart_problem(chart, state) is not None
        why = "; ".join(p.split(" — ")[0] for p in problems)[:200]
        return {
            **filled,
            "notes": [*filled["notes"], f"※ 답 검사(시험 표시): {why}"],
            "chart": None
            if bad_chart
            else ({**chart, "title": title} if chart and title else chart),
            "number_check": f"draft ({'; '.join(problems)})",
        }
    return {
        "text": template(state, status),
        "summary": "",
        "basis": [],
        "notes": [],
        "chart": None,
        "number_check": f"template ({'; '.join(problems)})",
    }
