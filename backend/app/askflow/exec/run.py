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


def available(f: Frame) -> dict[str, list[int]]:
    """Frame 에 실제로 있는 시점을 period.resolve 가 읽는 모양으로 (연 4자리 = A, 6자리 = M)"""
    ps = sorted({k.period for k in f.cells if k.period})
    return {"A": [p for p in ps if p <= 9999], "M": [p for p in ps if p > 9999]}


def resolve_args(args: dict, env: dict[str, Frame], first: Frame | None, today: date) -> dict:
    out: dict[str, Any] = {}
    for key, v in args.items():
        if key in TIME_ARGS and isinstance(v, dict) and first is not None:
            got = P.resolve(v, available(first), today)
            out[key] = (
                (got.periods[0] if key == "from" else got.periods[-1]) if got.periods else None
            )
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
    values: dict[str, Frame], steps: list[dict], today: date | None = None
) -> tuple[dict[str, Frame], list[dict]]:
    """values(값 id → Frame) 위에 steps 를 실행. (모든 결과, 단계 기록) 을 돌려준다."""
    today = today or date.today()
    env = dict(values)
    log = []
    for s in steps:
        sid, op = s["id"], s["op"]
        ins = [env[i] for i in s.get("in") or [] if i in env]
        fn = IMPL.get(op)
        resolved_args = {}
        if fn is None or len(ins) != len(s.get("in") or []):
            env[sid] = Frame({}, missing=[f"{sid}: 연산 '{op}' 또는 입력이 없음"])
        else:
            resolved_args = resolve_args(s.get("args") or {}, env, ins[0] if ins else None, today)
            try:
                env[sid] = fn(ins, resolved_args)
            except (KeyError, ValueError, TypeError, ZeroDivisionError) as e:
                env[sid] = Frame({}, missing=[f"{sid}: {op} 계산 실패 ({type(e).__name__}: {e})"])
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
