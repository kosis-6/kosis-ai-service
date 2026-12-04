from __future__ import annotations

import logging
import re
from importlib import import_module

from starlette.concurrency import run_in_threadpool

from app.agent import plan
from app.services import qa
from app.services.calculation.comparisons import indicator_comparison, indicator_ratio
from app.services.statistics import indicators as indicators
from app.services.table_binding import dynamic_indicator

logger = logging.getLogger(__name__)


MAX_TARGETS = 3


INTERSECT_TOP = 5


KINDS = ("value", "trend", "compare", "rank", "composition")


REGION_FILTER = re.compile(
    r"(시|군|구|도|지역|곳|도시|시도|시군구)\S*\s*(는|은|가|이|를)?\s*(어디|알려|$)|어디"
)


SEX_WORD = re.compile(r"남녀|남자|여자|남성|여성|[()\s]|의(?=\s|$)")


def same_but_sex(question: str, targets: list[dict]) -> bool:
    """한 통계를 남녀로만 나눈 두 지표인가 ('기대수명의 남녀 차이')"""
    names = {SEX_WORD.sub("", indicator_comparison._span(t)) for t in targets}
    return len(targets) == 2 and len(names) == 1 and bool(qa.SEX_SPLIT.search(question))


async def _both_sexes(question: str, parsed: dict, found: dict, targets: list[dict], trace: dict):
    """남녀를 한 표의 남 · 여 칸으로 견준다. 지표 둘로 나눠 빼면 무엇에서 무엇을 뺐는지 이름으로
    알 수 없다"""
    seen: set = set()
    cands = [c for t in targets for c in t.get("candidates") or []]
    cands = [c for c in cands if not (c.get("tbl_id") in seen or seen.add(c.get("tbl_id")))]
    target = {"span": question, "question": question, "conditions": {}, "candidates": cands}
    sub: dict = {"dynamic": []}
    try:
        res = await dynamic_indicator._compute_target(question, parsed, found, target, sub)
    except Exception:
        logger.exception("남녀 비교 계산 실패")
        res = None
    trace.setdefault("dynamic", []).extend(sub.get("dynamic") or [])
    if not indicator_comparison._ok(res) or not res["result"].get("parts_op"):
        return None
    trace["multi"]["by_sex"] = True
    res.setdefault("trace", {})
    return res


async def answer(question: str, parsed: dict, found: dict, trace: dict) -> dict | None:
    h = found["handoff"]
    op = (h.get("combine") or {}).get("op") or "none"
    targets = [t for t in h.get("targets") or [] if (t.get("scope") or "in") == "in"]
    targets = targets[:MAX_TARGETS]
    trace["multi"] = {"op": op, "targets": []}
    if not targets:
        return None
    if (
        op in ("intersect", "rank", "none")
        and len(targets) >= 2
        and indicator_comparison.TOP_REGION_OF.search(question)
    ):
        op = trace["multi"]["op"] = "filter_then_lookup"
    if op == "filter_then_lookup" and not indicator_comparison.PICK_ONE.search(question):
        # 거르는 지표 1위 지역의 값을 내는 계산인데 질문에 '가장 · 제일' 같은 고르는 말이 없다.
        # 계획이 대상의 조건('…가 함께 사는 가구의')을 거르는 지표로 나눈 것이라, 하면 질문한
        # 지역을 버리고 다른 지역 순위로 답한다: 이 계산을 하지 않는다
        trace["multi"]["skip"] = "고르는 말이 없는 filter_then_lookup"
        return None
    if op == "filter_then_lookup" and len(targets) >= 2:
        return await indicator_ratio._filter_then_lookup(question, parsed, found, targets, trace)
    if op == "intersect" and len(targets) >= 2:
        return await indicator_ratio._intersect(question, parsed, found, targets, trace)
    if op in ("diff", "compare", "none") and same_but_sex(question, targets):
        if one := await _both_sexes(question, parsed, found, targets, trace):
            return one
    operand_years = plan.explicit_operand_years(
        question, [indicator_comparison._span(t) for t in targets], op
    )
    if operand_years:
        targets = [{**t, "operand_year": y} for t, y in zip(targets, operand_years, strict=True)]
    if op == "ratio":
        targets = [
            {**t, "unsaid_age": not indicator_comparison.says_age(indicator_comparison._span(t))}
            for t in targets
        ]
        if not operand_years and (joint := indicator_ratio.joint_candidates(h, targets)):
            # 분자 · 분모가 한 표에 다 있으면 그 표에서 원래 질문 그대로 분자 ÷ 분모:
            # 지표마다 다시 쓴 문장("시도별 1인 가구")에는 '비율'이 없고, 질문 전체 1위 표는
            # 지표별 후보에 없을 수 있다 ("전체 가구 중 혼자 사는 집 비율")
            if one := await indicator_ratio._one_table_ratio(question, parsed, found, joint, trace):
                return one
    request = parsed
    if operand_years and not qa.months_asked(question):
        request = {**parsed, "months": None, "months_each": None, "dated_months": None}
    outcomes = await indicator_comparison._all(
        question, request, found, targets, "value" if operand_years else None
    )
    indicator_comparison._record(trace, targets, outcomes)
    ok = [
        (t, r) for t, (r, _) in zip(targets, outcomes, strict=True) if indicator_comparison._ok(r)
    ]
    failed = [
        t for t, (r, _) in zip(targets, outcomes, strict=True) if not indicator_comparison._ok(r)
    ]
    if not ok:
        return None
    notes = []
    if op in indicator_comparison.ALIGN_OPS and (
        year := await run_in_threadpool(indicator_comparison.common_year, question, parsed, ok)
    ):
        if redo := await indicator_comparison._aligned(question, parsed, found, ok, year):
            ok = redo
            notes.append(f"지표마다 가장 최근 자료의 시점이 달라 모두 있는 {year}년으로 맞췄습니다")
        trace["multi"]["aligned"] = {"year": year, "done": bool(redo)}
    gap = None
    if op in ("compare", "diff"):
        if gap := await run_in_threadpool(indicator_comparison._basis_gap, ok):
            notes.append(gap)
    if op in ("diff", "ratio") and len(ok) == 2 and not failed and not gap:
        if combined := await run_in_threadpool(
            indicator_ratio._two, op, question, parsed, ok, trace, h.get("combine")
        ):
            return combined
        if trace["multi"].get("ratio_skip"):
            return None  # 분자가 조건을 잃었다: 같은 값 둘을 나란히 보여 주지 않는다
        notes.append("두 값의 단위나 기준이 달라 직접 계산하지 않고 나란히 보여 드립니다")
    if op == "sum" and not failed and not gap:
        # 더하기 (재계획): 같은 시점 · 같은 단위의 건수만. 사전 경로의 합계와 같은 모양
        # (members 가 있어 답 판정 요약에 "합계 — A, B를 더한 값"으로 보인다)
        rows = [r["result"] for _, r in ok]
        if operand_years and tuple(r.get("year") for r in rows) == operand_years:
            pairs = [[r.get("region"), y] for r, y in zip(rows, operand_years, strict=True)]
            total = qa._sum_pairs(pairs, rows, parsed.get("indicator"))
        else:
            total = qa._sum_indicators(rows) if not operand_years else None
        if total:
            return indicator_comparison._response(
                parsed, total, trace, notes, [indicator_comparison._span(t) for t, _ in ok]
            )
        notes.append("두 값의 단위나 기준이 달라 더하지 않고 나란히 보여 드립니다")
    verdict = None
    if (
        op in ("compare", "which_larger")
        and not gap
        and (line := indicator_comparison._compare_line(ok))
    ):
        notes.append(line)
        # (12/01) compare 도 큰 쪽 · 차이 · 몇 배를 첫 줄에 낸다: 두 값을 나란히만 적고 차이는
        # 끝의 ※ 줄에, 몇 배는 없던 답이 '어느 쪽이 더 많아'에 대한 답으로 읽히지 않았다
        verdict = indicator_comparison._larger(ok)
    out = indicator_comparison._side_by_side(parsed, ok, failed, trace, notes)
    if verdict:
        # 큰 쪽 판정: 결과에 남겨 답 판정이 "비교해야 함"으로 보지 않게 하고, 답 첫 줄로 올린다
        out["result"]["verdict"] = verdict
        out["answer"] = f"{verdict['line']}\n{out['answer']}"
    if gap:
        out["result"]["basis_gap"] = gap
    return out


_MOVED = {
    "TOP_REGION_OF": "app.services.calculation.comparisons.indicator_comparison",
    "_cell_key": "app.services.calculation.comparisons.indicator_comparison",
    "_dictionary_value": "app.services.calculation.comparisons.indicator_ratio",
    "_distinct_cells": "app.services.calculation.comparisons.indicator_comparison",
    "_ok": "app.services.calculation.comparisons.indicator_comparison",
    "_one": "app.services.calculation.comparisons.indicator_comparison",
    "_side_by_side": "app.services.calculation.comparisons.indicator_comparison",
    "_told_apart": "app.services.calculation.comparisons.indicator_comparison",
    "_two": "app.services.calculation.comparisons.indicator_ratio",
    "asks_rate": "app.services.calculation.comparisons.indicator_ratio",
    "each_instead": "app.services.calculation.comparisons.indicator_ratio",
    "event_ratio_note": "app.services.calculation.comparisons.indicator_ratio",
    "joint_candidates": "app.services.calculation.comparisons.indicator_ratio",
    "rate_title": "app.services.calculation.comparisons.indicator_ratio",
    "ratio_names": "app.services.calculation.comparisons.indicator_ratio",
    "says_age": "app.services.calculation.comparisons.indicator_comparison",
    "side_by_side": "app.services.calculation.comparisons.indicator_comparison",
    "target_parsed": "app.services.calculation.comparisons.indicator_comparison",
    "without_unsaid_age": "app.services.calculation.comparisons.indicator_comparison",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
