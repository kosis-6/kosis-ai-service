"""계획의 연산 단계(steps)를 차례로 실행한다.

- 연산 이름 → 실행 함수는 IMPL 한 곳에서. 계획 연산 목록(plan/ops.OPS)과 이름이 같아야 한다
  (시험이 둘을 맞춰 봄).
- 인자 풀기: from · to · base 의 시점 꼴 → 그 값에 실제로 있는 시점(period.resolve, 코드가 계산),
  조건 · 가중치의 id → 앞에서 만든 값(결정 C5).
- 한 단계가 실패해도 멈추지 않고 그 단계를 '못 냄'으로 기록한다 (결정 C6 · E3: 낼 수 있는 만큼).
"""

from datetime import date
from typing import Any

from app.askflow.exec import ops_arith, ops_infer, ops_judge, ops_rank, ops_stat, ops_trend
from app.askflow.exec.frame import Frame
from app.askflow.plan import period as P
from app.askflow.plan.ops import STATS

IMPL = {**ops_arith.OPS, **ops_stat.OPS, **ops_rank.OPS, **ops_trend.OPS, **ops_judge.OPS}
if STATS:  # 통계 검정 · 예측 (12/06 실험)
    IMPL.update(ops_infer.OPS)
TIME_ARGS = ("from", "to", "base")
# 사용자가 해 · 달을 직접 정한 시점 꼴 ("1995년"). 상대 시점("10년 전" · 작년 · 최신)은
# 원래 대략이라 가까운 시점으로 바뀌어도 막지 않는다
EXACT_KINDS = frozenset({"year", "month", "quarter"})
# 시점끼리 견주는 연산 (입력 하나여도 두 시점 이상을 비교함) — 시점이 바뀐 값이면 하지 않는다
COMPARE_OPS = frozenset(
    {
        "change",
        "pct_change",
        "pp_change",
        "cagr",
        "diff",
        "subtract",
        "multiple",
        "trend_summary",
        "direction",
        "slope",
        "index",
        "yoy_change",
        "crossover",
        "streak",
        "compare_pairs_direction",
        "correlation",
    }
)


def available(f: Frame) -> dict[str, list[int]]:
    """Frame 에 실제로 있는 시점을 period.resolve 가 읽는 모양으로 (연 4자리 = A, 6자리 = M)"""
    ps = sorted({k.period for k in f.cells if k.period})
    return {"A": [p for p in ps if p <= 9999], "M": [p for p in ps if p > 9999]}


def resolve_args(
    args: dict,
    env: dict[str, Frame],
    first: Frame | None,
    today: date,
    moved: list[str] | None = None,
) -> dict:
    """moved: 사용자가 정한 시점(from · to · base)이 값에 없어 가까운 시점으로 바뀌면
    그 설명을 담는다."""
    out: dict[str, Any] = {}
    for key, v in args.items():
        if key in TIME_ARGS and isinstance(v, dict) and first is not None:
            got = P.resolve(v, available(first), today)
            out[key] = (
                (got.periods[0] if key == "from" else got.periods[-1]) if got.periods else None
            )
            if got.changed and v.get("kind") in EXACT_KINDS and moved is not None:
                moved.append(got.changed)
        elif key == "conditions":
            out[key] = [_ref_cond(c, env) for c in v or []]
        elif key == "condition":
            out[key] = _ref_cond(v, env)
        elif key == "weights" and isinstance(v, str):
            out[key] = env.get(v)
        else:
            out[key] = v
    return out


def _ref_cond(c: Any, env: dict[str, Frame]) -> Any:
    if isinstance(c, dict) and len(c) == 1:
        ((op, ref),) = c.items()
        if isinstance(ref, str) and ref in env:
            return {op: env[ref]}
    return c


def run_steps(
    values: dict[str, Frame],
    steps: list[dict],
    today: date | None = None,
    moved: dict[str, str] | None = None,
) -> tuple[dict[str, Frame], list[dict]]:
    """values(값 id → Frame) 위에 steps 를 실행. (모든 결과, 단계 기록) 을 돌려준다.

    moved: 사용자가 정한 시점이 표에 없어 가까운 시점으로 바꿔 읽은 값 id → 설명
    (12/09 세진: 방법 C).
    그 값(과 그 값에서 나온 결과)으로는 다른 값과 비교 · 계산하지 않고 '못 냄'으로 남긴다.
    물은 것과 다른 시점끼리 낸 증감 · 비율을 물은 시점의 답처럼 보이지 않게 하려는 것이다
    (홀드아웃 T-073: 1995년 대신 읽은 2000년 값으로 1995→2025 증가율을 냄). 바뀐 값 하나를
    보여 주거나 더하는 것(입력 하나)은 그대로 하고, 설명은 결과에 이어 붙인다
    (compute 가 이름표에 밝힘).
    """
    today = today or date.today()
    env = dict(values)
    tainted = dict(moved or {})
    log = []
    for s in steps:
        sid, op = s["id"], s["op"]
        ins = [env[i] for i in s.get("in") or [] if i in env]
        fn = IMPL.get(op)
        resolved_args = {}
        reasons = [tainted[i] for i in s.get("in") or [] if i in tainted]
        if fn is None or len(ins) != len(s.get("in") or []):
            env[sid] = Frame({}, missing=[f"{sid}: 연산 '{op}' 또는 입력이 없음"])
        else:
            arg_moved: list[str] = []
            resolved_args = resolve_args(
                s.get("args") or {}, env, ins[0] if ins else None, today, arg_moved
            )
            # 입력이 모두 같은 시점으로 바뀌었으면(분자 · 분모 둘 다 2005로) 그 시점의 값끼리라
            # 계산한다.
            # (B4: 시점 하나는 가까운 시점으로 답하고 밝힘). 바뀐 값과 아닌 값을 섞거나 시점끼리
            # 견주는 연산이면 하지 않는다.
            mixed = len(reasons) < len(ins) or len(set(reasons)) > 1
            if (reasons and (op in COMPARE_OPS or mixed)) or (arg_moved and op in COMPARE_OPS):
                why = " · ".join(dict.fromkeys([*reasons, *arg_moved]))
                env[sid] = Frame(
                    {},
                    missing=[
                        f"{sid}: 물은 시점의 값이 없어 {op} 계산을 하지 않음 ({why}) — "
                        "다른 시점 값으로 비교하면 물은 비교가 아님"
                    ],
                )
            else:
                try:
                    env[sid] = fn(ins, resolved_args)
                except (KeyError, ValueError, TypeError, ZeroDivisionError) as e:
                    env[sid] = Frame(
                        {}, missing=[f"{sid}: {op} 계산 실패 ({type(e).__name__}: {e})"]
                    )
            if reasons or arg_moved:
                tainted[sid] = " · ".join(dict.fromkeys([*reasons, *arg_moved]))
        log.append(
            {
                "id": sid,
                "op": op,
                "in": s.get("in"),
                "args": s.get("args") or {},
                "resolved_args": resolved_args,
                "cells": len(env[sid].cells),
                "has_value": any(value is not None for value in env[sid].cells.values()),
                "missing": env[sid].missing[-3:],
            }
        )
    return env, log
