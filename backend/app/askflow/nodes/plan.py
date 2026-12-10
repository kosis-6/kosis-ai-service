"""계산 계획 노드와 계획 검사 노드.

plan: LLM이 계획 JSON을 쓴다 (값 목록 · 연산 단계 · 출력). 검사에서 걸렸으면 이유를 보고 다시 쓴다.
check: 코드가 계획을 검사한다 (plan/validate.py). 고쳐 쓰지 않고, 걸리면 plan 으로 되돌린다.
"""

import asyncio
import json
import os
import re
from datetime import date
from functools import cache
from typing import Any

from app.askflow import prompts, table_detail, tables
from app.askflow.exec import catalog
from app.askflow.llm import chat_json
from app.askflow.plan import period
from app.askflow.plan.ops import OPS, STATS
from app.askflow.plan.validate import TWO_POINT_OPS, mentioned_years, validate
from app.askflow.state import AskState

MAX_ATTEMPTS = 3  # 처음 1번 + 다시 쓰기 2번
# 고른 표는 자세한 설명(table_detail: 모든 칸 · 단계 · X 칸 · 표 메모).
# 0이면 예전 짧은 설명 (비교 실험용)
DETAIL = os.environ.get("ASKFLOW_TABLE_DETAIL", "1") != "0"
# 다음 후보 표에도 칸 이름(축마다 30개)을 보여 줄지 — 실험 (12/05 세진). 0이면 짧은 설명
FALLBACK_CELLS = os.environ.get("ASKFLOW_PLAN_FALLBACK_CELLS", "0") != "0"


def _describe(tbl_id: str) -> str | None:
    return table_detail.detail(tbl_id) if DETAIL else tables.describe(tbl_id)


# 출력 틀 (vLLM이 이 틀대로만 쓰게 강제한다 — 여기 없는 칸은 모델이 쓸 수 없다.
# 12/05까지 clarify · assumptions · metrics 가 빠져 있어 약 1,000개 계획에서 한 번도 나오지 않았음)
SCHEMA = {
    "type": "object",
    "properties": {
        "restated": {"type": "string"},
        "shape": {"type": "string"},
        "status": {"type": "string", "enum": ["ready", "clarify"]},
        "clarify": {"type": ["object", "null"]},
        "assumptions": {"type": "array"},
        "metrics": {"type": "array"},
        "values": {"type": "array"},
        "steps": {"type": "array"},
        "output": {"type": "object"},
    },
    "required": [
        "restated",
        "shape",
        "status",
        "clarify",
        "assumptions",
        "values",
        "steps",
        "output",
    ],
}


@cache
def system_prompt() -> str:
    """연산 목록 · 시점 꼴은 코드의 표에서 만들어 넣는다 (프롬프트와 코드가 어긋나지 않게)"""
    ops = "\n".join(
        f"- {name}: 입력 {op.n_in[0]}~{op.n_in[1]}개"
        + (f", 필수 인자 {list(op.required)}" if op.required else "")
        + (f", 선택 인자 {list(op.optional)}" if op.optional else "")
        + (f" — {op.note}" if op.note else "")
        for name, op in OPS.items()
    )
    kinds = "\n".join(
        f'- {{"kind": "{k}"'
        + "".join(f', "{f}": 숫자' for f in fields)
        + "".join(f', "{f}": 숫자(선택)' for f in period.OPTIONAL.get(k, ()))
        + "}"
        + (f" — {period.NOTES[k]}" if k in period.NOTES else "")
        for k, fields in period.KINDS.items()
    )
    kinds += '\n- latest 에만 "grain": "year" (연간 값을 꼭 원할 때. 없으면 월별 최신 우선)'
    kinds += (
        "\n- latest · last_n_years · since · all 은 오늘까지의 자료만 센다."
        " 사용자가 장래추계 · 미래 값을 원하면서 연도를 말하지 않았을 때만"
        ' "future": true (예: "장래추계 마지막 해까지")'
    )
    text = prompts.load("plan").replace("{ops}", ops).replace("{periods}", kinds)
    if STATS:  # 통계 검정 · 예측 (12/06 실험)
        text += "\n" + prompts.load("plan_stats")
    return text


async def plan(state: AskState) -> dict[str, Any]:
    question = state["route"]["question_full"]
    pick = state["pick"]
    detail = await asyncio.to_thread(_describe, pick["tbl_id"])  # DB 읽기는 루프 밖에서
    parts = [f"질문: {question}", f"\n[고른 표] {pick['tbl_id']}\n{detail}"]
    if pick.get("fallback"):
        if DETAIL:  # 표 두 개가 필요할 때 쓸 수 있게 다음 후보도 설명을 붙인다
            describe = table_detail.compact if FALLBACK_CELLS else tables.brief
            briefs = await asyncio.gather(
                *(asyncio.to_thread(describe, t) for t in pick["fallback"])
            )
            parts += [
                f"\n[다음 후보 표] {t} — {b or '(표 정보 없음)'}"
                for t, b in zip(pick["fallback"], briefs, strict=True)
            ]
        else:
            parts.append("\n[다음 후보 표] " + ", ".join(pick["fallback"]))
    prev = (state.get("context") or {}).get("prev_conditions")
    if prev:  # 이어 묻기 턴: 앞 턴이 정한 조건 (12/07 세진 결정 — 바꾸라고 하지 않은 것은 그대로)
        parts.append(
            "\n[앞 턴에서 정한 조건 — 사용자가 이번 말에서 바꾸라고 하지 않은"
            " 연령 정의 · 성별 · 분류 · 기간 꼴 · 지표 정의는 그대로 쓴다."
            " 바꾸라고 한 것만 바꾼다]\n" + json.dumps(prev, ensure_ascii=False)
        )
    if (state.get("reflection") or {}).get("text"):  # 자기 점검 뒤 다시 (12/06 실험)
        parts.append("\n" + state["reflection"]["text"])
    if state.get("plan_errors"):
        parts.append(
            "\n[앞 계획이 검사에 걸림 — 아래를 고쳐 다시 쓰기]\n"
            + json.dumps(state.get("plan"), ensure_ascii=False)
            + "\n"
            + "\n".join(f"- {e}" for e in state["plan_errors"])
        )
    res = await chat_json(
        system_prompt(), "\n".join(parts), SCHEMA, effort="low", max_tokens=8000, node="plan"
    )
    attempts = state.get("plan_attempts", 0) + 1
    clar = res.data.get("clarify") if isinstance(res.data, dict) else None
    if (
        res.data.get("status") == "clarify"
        and isinstance(clar, dict)
        and clar.get("kind") == FUTURE
    ):
        # 미래 값: 안내 · 보기는 코드가 표(실제 값 표 · 장래추계 표 · 수록 기간)를 보고 채운다
        got = await asyncio.to_thread(future_choice, pick, question, date.today())
        if got:
            res.data["clarify"] = {**clar, **got}
    return {
        "plan": res.data,
        "plan_attempts": attempts,
        "notices": [*state.get("notices", []), *res.notices],
        "trace": [
            *state.get("trace", []),
            {"node": "plan", "model": res.model, "attempt": attempts, "out": res.data},
        ],
    }


def check(state: AskState) -> dict[str, Any]:
    pick = state.get("pick") or {}
    allowed = {pick.get("tbl_id"), *(pick.get("fallback") or [])} - {None}
    errors = validate(
        state["plan"], state["route"]["question_full"], date.today(), tables=allowed or None
    )
    if not errors:
        errors = same_point_errors(state["plan"], date.today())
    if not errors:
        errors = unread_year_errors(state["plan"], state["route"]["question_full"], date.today())
    blocked = list(state.get("blocked_projection") or [])
    if not errors:
        question = state["route"]["question_full"]
        errors = projection_errors(state["plan"], question, date.today())
        new = projection_tables(state["plan"], question, date.today())
        blocked += [t for t in new if t not in blocked]
    if not errors:
        errors = forecast_base_errors(state["plan"])
    if not errors and state.get("plan_attempts", 0) <= 1:
        # 12/09: 첫 계획에서만 한 번 묻는다 — 다시 쓴 계획이 여전히 다른 표면 한 표에 모두
        # 없다고 본 것이라 통과 (같은 표에 없을 수도 있다 — 세진)
        errors = mixed_table_errors(state["plan"])
    out: dict[str, Any] = {
        "plan_errors": errors,
        "trace": [*state.get("trace", []), {"node": "check", "errors": errors}],
    }
    if blocked:
        out["blocked_projection"] = blocked
    # 다시 쓰기를 다 써도 추계 표만 남으면: 실제 값 표를 못 찾은 것 — 추계로 볼지 되묻는다
    if errors and blocked and state.get("plan_attempts", 0) >= MAX_ATTEMPTS:
        if got := projection_choice(blocked):
            out["plan"] = {**state["plan"], "status": "clarify", "clarify": got}
            out["plan_errors"] = []
    return out


def same_point_errors(plan: dict, today: date) -> list[str]:
    """두 시점 비교의 두 값이 그 표에서 같은 시점으로 풀리는지 (12/06 세진 결정 · 8003 실측:
    '최신'과 '작년'이 둘 다 2025 로 풀려 증감 0). 시점 계산은 코드(period.resolve)가,
    고치기는 계획 LLM 이 한다 — 여기서는 이유만 돌려준다."""
    by_id = {v.get("id"): v for v in plan.get("values") or [] if isinstance(v, dict)}
    errors = []
    for i, s in enumerate(plan.get("steps") or []):
        if not isinstance(s, dict) or s.get("op") not in TWO_POINT_OPS:
            continue
        ins = [by_id.get(x) for x in s.get("in") or []]
        if len(ins) != 2 or not all(v and v.get("table") for v in ins):
            continue
        got = []
        for v in ins:
            spec = v.get("period")
            if not isinstance(spec, dict):
                break
            try:
                r = period.resolve(spec, catalog.periods(v["table"]), today)
            except ValueError:
                break
            got.append(tuple(r.periods))
        if len(got) == 2 and got[0] == got[1] and len(got[0]) == 1:
            errors.append(
                f"steps[{i}] {s['op']}: 두 입력 {s['in']}이 표에서 같은 시점 {got[0][0]}으로 풀려"
                " 증감이 늘 0 — '작년보다 · 전년 대비'처럼 최신과 그 앞 시점을 비교하려면 값 하나를"
                " last_n_years n=2 로 읽어 입력 하나로 처음 → 끝을 비교할 것"
            )
    return errors


# 사용자가 추계 · 미래 값을 원한다는 말 (이 말이 없고 미래 연도도 없으면 실제 값 질문)
# ('2015년 이후'처럼 과거 범위에도 쓰는 '이후'는 넣지 않는다. 'N년 후 · 뒤'만)
WANTS_PROJECTION = re.compile(
    r"추계|장래|전망|예상|예측|앞으로|미래|될까|될 것|되겠|\d+\s*년\s*(후|뒤)"
)


FUTURE = "future_choice"


def _span(tbl_id: str) -> tuple[int, int] | None:
    have = catalog.periods(tbl_id)
    years = have.get("A") or tuple(sorted({p // 100 for p in have.get("M") or ()}))
    return (min(years), max(years)) if years else None


def future_choice(pick: dict, question: str, today: date) -> dict | None:
    """미래 값을 물었을 때 (12/07 세진): '아무도 알 수 없다' + 볼 수 있는 방법을 보기로.
    실제 값 표 · 장래추계 표는 고른 표와 다음 후보에서 찾는다 (표 이름 · 수록 기간은 DB 에서)."""
    ids = [t for t in [pick.get("tbl_id"), *(pick.get("fallback") or [])] if t]
    proj = next((t for t in ids if is_projection_table(t)), None)
    obs = next((t for t in ids if not is_projection_table(t)), None)
    years = sorted(y for y in mentioned_years(question) if y > today.year)
    target = f"{years[-1]}년" if years else "앞으로"
    options = []
    if obs and (span := _span(obs)):
        name = (tables.meta(obs) or {}).get("name") or obs
        options.append(f"지금까지의 실제 값 보기 — {name} ({span[0]}~{span[1]}년)")
    if proj:
        span = _span(proj)
        name = (tables.meta(proj) or {}).get("name") or proj
        until = f", {span[1]}년까지" if span else ""
        options.append(f"공식 장래추계 값 보기 — {name} (통계청이 가정을 두고 낸 공식 추계{until})")
    if STATS:
        options.append("지난 추세로 예상값 계산하기 — 예측일 뿐 공식 자료는 아님")
    if not options:
        return None
    if proj:
        have = "이 내용은 통계청이 낸 공식 장래추계 자료가 있습니다."
    elif STATS:
        have = (
            "이 내용은 공식 장래추계 자료가 없습니다. 대신 지난 추세로 예상값을 계산할 수 있지만,"
            " 예측일 뿐 공식 자료는 아닙니다."
        )
    else:
        have = "이 내용은 공식 장래추계 자료가 없습니다."
    ask = f"{target}의 값은 아직 아무도 알 수 없습니다. {have} 어떻게 볼까요?"
    return {"ask": ask, "options": options}


def is_projection_table(tbl_id: str | None) -> bool:
    """장래인구추계 같은 추계 표 (조사 이름 · 표 이름으로 본다)"""
    m = tables.meta(tbl_id) if tbl_id else None
    return bool(m) and ("추계" in (m.get("survey") or "") or "장래" in (m.get("name") or ""))


def projection_errors(plan: dict, question: str, today: date) -> list[str]:
    """추계 표는 실제 값 질문에 쓰지 않는다 (12/06 답 흔들림 실험: '우리나라 기대수명'에
    장래추계 표의 올해 추계값을 실제 값처럼 답함). 고르기는 계획 LLM — 여기서는 이유만 돌려준다.
    사용자가 추계 · 전망을 말했거나 미래 연도를 말했으면 추계 표를 써도 된다."""
    return [
        f"values[{i}].table '{v['table']}'는 장래추계(가정으로 추정한 값) 표 — 사용자는 "
        "추계 · 미래 값을 묻지 않았으니 실제로 집계 · 조사한 값의 표(주민등록 · 인구총조사 · "
        "인구동향 · 생명표 등)로 계획할 것. 고른 표 · [다음 후보 표] 중 그런 표가 있으면 그 표로 "
        "다시 계획하고, 맞는 표가 없으면 그 값의 table 을 비워 둘 것 (되묻지 않는다 — 칸 고르기가 "
        "다른 후보 표 · 다시 검색으로 실제 값 표를 찾고, 끝까지 없으면 코드가 추계로 볼지 묻는다). "
        "실제 값 표에는 추계 표의 공표 비율 · 구성비 칸이 없을 수 있으니, 비율 · 구성비는 분자 · 분모 "
        "값(인원 수 등, prefer any)으로 나눠 적고 ratio 연산으로 계산할 것"
        for i, v in _projection_values(plan, question, today)
    ]


def _projection_values(plan: dict, question: str, today: date) -> list[tuple[int, dict]]:
    """실제 값 질문인데 추계 표를 쓴 값들 (번호, 값)"""
    if plan.get("status") != "ready" or wants_projection(question, today):
        return []
    return [
        (i, v)
        for i, v in enumerate(plan.get("values") or [])
        if isinstance(v, dict) and is_projection_table(v.get("table"))
    ]


def wants_projection(question: str, today: date) -> bool:
    """사용자가 추계 · 전망을 말했거나 미래 연도를 말했나 (아니면 실제 값 질문)"""
    return bool(WANTS_PROJECTION.search(question)) or any(
        y > today.year for y in mentioned_years(question)
    )


def projection_tables(plan: dict, question: str, today: date) -> list[str]:
    """검사가 막은 추계 표 (끝까지 실제 값 표를 못 찾으면 이 표로 볼지 되묻는 데 씀)"""
    return list(dict.fromkeys(v["table"] for _, v in _projection_values(plan, question, today)))


PROJECTION_CHOICE = "projection_choice"


def projection_choice(blocked: list[str]) -> dict | None:
    """실제 값 표를 끝까지 못 찾았을 때 (12/07 세진): 막았던 장래추계 표로 볼지 되묻는다.
    보기는 코드가 DB 의 표 이름 · 수록 기간으로 채운다 (LLM 이 표 · 연도를 지어내지 않게)."""
    if not blocked:
        return None
    tbl = blocked[0]
    name = (tables.meta(tbl) or {}).get("name") or tbl
    span = _span(tbl)
    years = f", {span[0]}~{span[1]}년" if span else ""
    return {
        "kind": PROJECTION_CHOICE,
        "ask": (
            "실제로 집계 · 조사한 자료에서는 이 값을 찾지 못했습니다. 통계청 장래추계 표"
            f"({name}{years})에는 있습니다 — 장래추계는 가정을 두고 추정한 값입니다."
            " 장래추계 값으로 볼까요?"
        ),
        "options": [f"장래추계 값으로 보기 — {name}"],
        "table": tbl,
    }


def offer_projection(state: AskState, has_value: bool) -> dict[str, Any]:
    """계산까지 했는데 값이 없고, 앞에서 추계 표를 막았으면 추계로 볼지 되묻는 계획으로 바꾼다"""
    blocked = state.get("blocked_projection") or []
    if has_value or not blocked or not (got := projection_choice(blocked)):
        return {}
    return {"plan": {**(state.get("plan") or {}), "status": "clarify", "clarify": got}}


def mixed_table_errors(plan: dict) -> list[str]:
    """같은 지표(measure · unit_kind 같음)를 지역 · 시점 · 나눔만 달리 읽는 값들이 서로 다른 표를
    쓰는지
    (12/09 GCP: '서울 · 대구 고령인구 비율 비교'에서 서울은 주민등록 표, 대구는 읍면동 인구 표).
    고치기는 계획 LLM 이 한다 — 한 표에 모두 있으면 맞추고, 없으면 그대로 두고 assumptions 에
    밝힌다"""
    if not isinstance(plan, dict) or plan.get("status") != "ready":
        return []
    groups: dict[tuple, list[dict]] = {}
    for v in plan.get("values") or []:
        if not isinstance(v, dict) or not v.get("table") or not v.get("measure"):
            continue
        key = (re.sub(r"\s+", "", str(v["measure"])), v.get("unit_kind"), bool(v.get("projection")))
        groups.setdefault(key, []).append(v)
    errors = []
    for (measure, _, _), vs in groups.items():
        used = list(dict.fromkeys(v["table"] for v in vs))
        if len(vs) < 2 or len(used) < 2:
            continue
        where = ", ".join(f"{v.get('id')}→{v['table']}" for v in vs)
        errors.append(
            f"같은 지표 '{measure}'를 지역 · 시점만 달리 읽는 값들이 서로 다른 표를 씀 ({where}). "
            "고른 표 · 다음 후보 표 중 한 표에 그 지역 · 시점이 모두 있으면"
            " 그 표 하나로 values[].table 을 맞춘다. 한 표에 모두 없으면 표를 그대로 두고,"
            " 어느 값이 어느 표인지와 두 표의 기준 차이를"
            " assumptions 에 적는다"
        )
    return errors


def forecast_base_errors(plan: dict) -> list[str]:
    """추세 예측(forecast)의 바탕 값은 지난 실제 값 표에서 (12/07 세진 · 8003 실측: '대구 2040년
    인구를 지난 추세로 예측'이 장래추계 표의 1970~2026년을 바탕으로 예측 — 2023년 이후 추계값이
    추세에 섞임). 사용자가 예측을 말해서 projection_errors 는 넘어가는 자리. 표 고르기는 계획 LLM"""
    if plan.get("status") != "ready":
        return []
    values = plan.get("values") or []
    by_id = {v.get("id"): (i, v) for i, v in enumerate(values) if isinstance(v, dict)}
    errors = []
    for s in plan.get("steps") or []:
        if not isinstance(s, dict) or s.get("op") != "forecast":
            continue
        for ref in s.get("in") or []:
            i, v = by_id.get(ref, (None, None))
            if v and is_projection_table(v.get("table")):
                errors.append(
                    f"values[{i}].table '{v['table']}'는 장래추계(가정으로 추정한 값) 표 — "
                    "추세 예측의 바탕은 지난 실제 값(주민등록 · 인구총조사 · 인구동향 등 "
                    "실제로 집계 · 조사한 값)이어야 한다. 추계 표의 지난 해 칸도 쓰지 않는다. "
                    "고른 표 · [다음 후보 표] 중 실제 값 표가 있으면 그 표로 다시 계획하고, "
                    "없으면 그 값의 table 을 비워 둘 것 (칸 고르기가 다른 후보 표 · "
                    "다시 검색으로 실제 값 표를 찾는다)"
                )
    return errors


def unread_year_errors(plan: dict, question: str, today: date) -> list[str]:
    """질문이 말한 해가 읽을 시점에 없는데 그 표의 월별 자료에는 있으면 이유를 돌려준다 (12/07:
    '2026년까지 포함해서' → 연간 2021~2025 만 읽고 '자료 부족'. 표에는 2026년 1~11월 월별이 있음).
    시점 계산은 코드, 어떻게 더할지는 계획 LLM."""
    asked = mentioned_years(question)
    errors = []
    for v in plan.get("values") or []:
        if not isinstance(v, dict) or not v.get("table"):
            continue
        have = catalog.periods(v["table"])
        specs = v.get("period") if isinstance(v.get("period"), list) else [v.get("period")]
        read: set[int] = set()
        for spec in specs:
            if not isinstance(spec, dict):
                continue
            try:
                got = period.resolve(spec, have, today)
            except ValueError:
                continue
            read |= {p if p <= 9999 else p // 100 for p in got.periods}
        months = sorted(have.get("M") or ())
        for y in sorted(asked):
            in_month = [m for m in months if m // 100 == y]
            if read and y not in read and in_month:
                last = f"{in_month[-1] // 100}년 {in_month[-1] % 100}월"
                errors.append(
                    f"values '{v.get('id')}': 질문이 말한 {y}년이 읽을 시점에 없음"
                    f" — 그 표에는 {y}년 월별 자료(최신 {last})가 있으니 period 를 목록으로"
                    ' [지금 꼴, {"kind": "latest", "grain": "month"}] 처럼 최신 달을 더할 것'
                )
    return errors


def next_after_check(state: AskState) -> str:
    if not state["plan_errors"]:
        # 되묻는 계획은 계산하지 않고 끝 (되묻기 답이 오면 갈래 나누기가 이어 받음)
        return "end" if (state.get("plan") or {}).get("status") == "clarify" else "ok"
    return "retry" if state.get("plan_attempts", 0) < MAX_ATTEMPTS else "fail"
