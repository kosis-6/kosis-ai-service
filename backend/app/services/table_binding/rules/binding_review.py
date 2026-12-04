"""연결된 칸을 비교하고 재검토 입력을 구성한다."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from app.core.stats_db import StatsNotLoadedError, StatsTableMissing
from app.services.statistics import lookup
from app.services.table_binding import binding
from app.services.table_binding import dynamic_indicator as di
from app.services.table_binding.rules import binding_items


def ask_of(b: binding.Binding, unsaid: bool = False) -> di.Ask | None:
    """못 이은 조건이 모두 '칸 고르기'면 첫 분류를 되묻는다.

    이은 칸은 고정해 두고, 답을 받은 뒤 다시 계산한다.

    맞는 칸이 없는 조건이 하나라도 있으면 되묻지 않는다 (골라도 답이 안 나오므로 답변 불가 쪽).
    unsaid=False면 질문이 가리킨 분류만 되묻는다. 합계 칸이 없는 분류는 recell이 먼저 본다.
    """
    if not b.unbound or any(not u.options or not (u.said or unsaid) for u in b.unbound):
        return None
    u = b.unbound[0]
    forced = {
        x.dim: x.codes[0]
        for x in b.bound
        if x.dim is not None and x.dim != u.dim and len(x.codes) == 1
    }
    return di.Ask(u.dim, u.dim_name, list(u.options), forced)


SAME, DIFFER = "같음", "다름"


NOT_COMPARED = "견주지 않음 (비율 · 구성비)"


CHECK_BLOCKED = "칸 같음 · 계산 검사에서 막힘"


ONLY_BINDING, ONLY_CURRENT, BOTH_FAIL = "잇기만 성공", "지금 계산만 성공", "둘 다 실패"


def current_picks(plan: di.Plan | None) -> dict[int, list[str]]:
    if plan is None:
        return {}
    out = {no: [code] for no, code in plan.pick.items()}
    if plan.multi:
        no, codes, _ = plan.multi
        out[no] = list(codes)
    if plan.split_sex and plan.sex_dim is not None:
        out[plan.sex_dim.no] = [plan.sex_dim.sex_codes()[s] for s in ("남", "여")]
    return out


def compare(b: binding.Binding, plan: di.Plan | None, ok: bool) -> dict[str, Any]:
    bound = b.status == binding.BOUND
    if not ok and (plan is None or not bound):
        return {"vs_current": ONLY_BINDING if bound else BOTH_FAIL}
    if not bound:
        return {"vs_current": ONLY_CURRENT}
    cur, mine = current_picks(plan), b.picks()
    dims = {d.no: d for d in di.schema(b.tbl_id)[0]}
    diff = [
        {"dim": dims[x.dim].name, "current": ["연령 조건 없음"], "binding": [x.value]}
        for x in b.bound
        if x.note == binding.MISSED_AGE and x.dim in dims
    ]
    for no in sorted(set(cur) | set(mine)):
        if no not in cur or no not in mine or set(cur[no]) == set(mine[no]):
            continue
        d = dims.get(no)
        names = d.codes if d else {}
        diff.append(
            {
                "dim": d.name if d else no,
                "current": [names.get(c, c) for c in cur[no]],
                "binding": [names.get(c, c) for c in mine[no]],
            }
        )
    if diff:
        return {"vs_current": DIFFER, "diff": diff}
    return {"vs_current": SAME if ok else CHECK_BLOCKED}


def shadow(
    tbl_id: str,
    question: str,
    parsed: dict,
    slots: dict | None,
    plan,
    ok: bool,
    forced: dict[int, str] | None = None,
) -> dict[str, Any] | None:
    try:
        b = binding.bind(tbl_id, question, parsed, slots, forced)
        if parsed.get("type") == "composition" or di.PCT_ASK.search(question):
            return {**b.to_dict(), "vs_current": NOT_COMPARED}
        return {**b.to_dict(), **compare(b, plan, ok)}
    except di.StatsTableMissing:
        return None
    except Exception:
        binding.logger.exception("잇기 기록 실패: %s", tbl_id)
        return {"error": "잇기 실패"}


RANK_SKIP = re.compile(r"기타|미상")


QUIET = ("total", "default", "couple")


RANK_ASK = re.compile(r"\d+\s*위|순위|제일|가장")


@dataclass
class Retry:
    forced: dict[int, str]
    multi: tuple[int, list[str], str] | None
    parsed: dict
    quiet: dict[int, str] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "forced": self.forced,
            "multi": list(self.multi) if self.multi else None,
            "quiet": self.quiet,
        }


def _subject_part(tbl_id: str, d: di.Dim, codes: list[str], question: str) -> str | None:
    """항목에서 표가 세는 대상 칸과 다른 칸 둘이 걸렸고 질문이 두 칸을 더하라고 하지 않았으면
    다른 칸 ('농사짓거나 어업 하는 남자가 외국 여자랑' → '외국인 아내'). 규칙 칸 고르기
    (dynamic_indicator.build)와 같은 판단이다: '-거나'가 두 칸을 잇지 않으면 합이 아니다"""
    if d.no != 0 or len(codes) != 2:
        return None
    if di.ADD_WORDS.search(question) or di._or_links(question, d, codes):
        return None
    try:
        part = di._subject_part(d, codes, lookup._table(tbl_id).get("tbl_nm") or "")
        if part is None:
            return None
        # 다른 칸이 대상 칸 안의 값인지 자료로 확인한다 (다른 분류는 모두 계 칸으로)
        dims, region_dim, _ = di.schema(tbl_id)
        fixed = {}
        for o in dims:
            if o.no in (d.no, region_dim):
                continue
            if (total := o.total()) is None:
                return None
            fixed[o.col] = total
        whole = next(c for c in codes if c != part)
        src = {"table": tbl_id, "item_id": whole, "filters": fixed}
        return part if di.part_within_whole(src, "item_id", [part], whole) is None else None
    except (StatsTableMissing, StatsNotLoadedError):
        return None  # 표 정보 · 자료를 읽지 못하면 좁히지 않는다 (지금처럼 합 · 비교)


def retry_plan(
    b: binding.Binding, question: str, parsed: dict, ratio_ok: bool = False
) -> Retry | None:
    if b.status != binding.BOUND:
        return None
    ratio = parsed.get("type") == "composition" or bool(di.PCT_ASK.search(question))
    if ratio and not ratio_ok:
        return None
    dims = {d.no: d for d in di.schema(b.tbl_id)[0]}
    forced: dict[int, str] = {}
    quiet: dict[int, str] = {}
    multi = None
    q = dict(parsed)
    for x in b.bound:
        if x.by == "table" and x.cond == "sex":
            q["sex"] = None
        if x.by in ("table", "value", "forced") and x.cond == "age":
            q["ages"] = None
        if x.note == binding.MISSED_AGE and (span := binding_items._age_span(x.value)):
            q["ages"] = [list(span)]
        if x.dim is None or x.by in ("age_range", "region", "split"):
            continue
        if x.by == "dim":
            d = dims[x.dim]
            rank = (
                parsed.get("type") == "rank"
                or bool(di.TOP_N.search(question))
                or bool(RANK_ASK.search(question))
            )
            codes = [c for c in di._leaf_codes(d) if not (rank and RANK_SKIP.search(d.codes[c]))]
            # '국적별 이혼 통계'처럼 분류를 통째로 물은 말은 비교가 아니라 목록이다. 비교 말이
            # 없는데 compare 로 두면 가장 큰 칸과 가장 작은 칸을 견준 답이 나갔다 (11/30 S-40)
            compare = di._multi_op(question) == "compare"
            group = (x.dim, codes, "rank" if rank else "compare" if compare else "list")
        elif len(x.codes) > 1:
            if (part := _subject_part(b.tbl_id, dims[x.dim], x.codes, question)) is not None:
                if forced.get(x.dim, part) != part:
                    return None
                forced[x.dim] = part
                continue
            group = (x.dim, list(x.codes), di._multi_op(question) or "sum")
        else:
            if forced.get(x.dim, x.codes[0]) != x.codes[0]:
                return None
            forced[x.dim] = x.codes[0]
            if x.by in QUIET:
                quiet[x.dim] = x.by
            continue
        if multi is not None and multi[0] != group[0]:
            return None
        multi = group
    if multi is not None:
        if ratio:
            return None
        forced.pop(multi[0], None)
        quiet.pop(multi[0], None)
    return Retry(forced, multi, q, quiet)
