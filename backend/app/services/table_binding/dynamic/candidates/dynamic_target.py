"""검색 후보별 조회를 실행하고 결과를 선정한다."""

from __future__ import annotations

import asyncio

from starlette.concurrency import run_in_threadpool

from app.services.observability import flow
from app.services.review import alternative, substitute
from app.services.statistics import partial_table
from app.services.table_binding import band, cell_pick, dynamic_indicator
from app.services.table_binding.dynamic import dynamic_periods, dynamic_schema
from app.services.table_binding.dynamic.calculations import dynamic_answer
from app.services.table_binding.dynamic.candidates import (
    dynamic_alternatives,
    dynamic_candidate_cells,
    dynamic_choices,
    dynamic_handoff,
)


async def _compute_target(
    question: str,
    parsed: dict,
    found: dict,
    target: dict,
    trace: dict,
    multi: bool = False,
) -> dict | None:
    h = found["handoff"]
    trace.setdefault("dynamic", [])
    if target.get("together"):
        trace["dynamic"].append(
            {
                "skip": "한 통계가 여러 표로 나뉨 (함께 볼 표)",
                "skip_kind": dynamic_handoff.SKIP_TABLE,
            }
        )
        return None
    u = h.get("understanding") or {}
    if multi:
        u = dynamic_handoff._target_understanding(u, target)
    try:
        q, diff = await run_in_threadpool(dynamic_handoff.to_parsed, u, parsed, question=question)
    except Exception:
        dynamic_schema.logger.exception("탐색 해석 바꿔 담기 실패 → 수치 해석으로 계산")
        q, diff = dict(parsed), {}
    trace["handoff"] = {"parsed_from": "search", "mismatch": diff}
    if (guessed := q.get("year")) and dynamic_handoff.drop_guessed_year(question, u, q):
        trace["handoff"]["year_dropped"] = guessed
    try:
        exclude = await run_in_threadpool(
            dynamic_handoff.without_regions, list(u.get("exclude") or [])
        )
    except Exception:
        dynamic_schema.logger.exception("제외 대상의 지역 이름 확인 실패 → 제외 대상 그대로")
        exclude = list(u.get("exclude") or [])
    entries = dynamic_handoff.attempt_list(target, q)
    picked = next((e for e in entries if e["kind"] == "picked"), None)
    picked_exact = bool(picked and (picked.get("review") or {}).get("match") == "exact")
    combine = dynamic_handoff.answered_scope(h)
    sem = asyncio.Semaphore(dynamic_handoff.MAX_FETCH_AT_ONCE)
    budget = dynamic_handoff._cell_llm_budget.get()
    if budget is None:
        budget = [dynamic_handoff.MAX_CELL_LLM]
        dynamic_handoff._cell_llm_budget.set(budget)

    cells = dynamic_candidate_cells.CandidateCells(question, u, sem, budget)

    def context(entry: dict) -> tuple[dict, str | None]:
        conditions = u.get("conditions") or {}
        if swap_items := entry.get("swap_items"):  # 대안 답변: ✘였던 말을 바꾼 조건으로
            items = [swap_items.get(i, i) for i in conditions.get("items") or []]
            conditions = {**conditions, "items": list(dict.fromkeys(items))}
        slots = {
            "conditions": conditions,
            "exclude": exclude,
            "target": u.get("target"),
            "check_target": (entry.get("review") or {}).get("match") != "exact",
            "table_name": entry.get("tbl_nm"),
            "table_words": [entry.get("tbl_nm"), entry.get("target")],
            "topic": u.get("topic"),
        }
        if cover := entry.get("band_cover"):  # 대안 답변: 가장 가까운 구간의 칸 묶음
            slots["band_cover"] = cover
        slots.update(dynamic_schema.table_scope(entry, conditions))
        if found.get("table_chosen") and entry.get("picked"):
            slots["table_chosen"] = True
        return slots, dynamic_handoff.handoff_notice(entry, u, combine, found.get("notice"))

    def wants_llm(res, ask, sub: dict) -> bool:
        rule = next((x for x in reversed(sub["dynamic"]) if not x.get("by")), None)
        return (
            res is None
            and ask is None
            and rule is not None
            and cell_pick.needs_llm(rule.get("skip"))
        )

    async def compute(entry: dict, q_used: dict, sub: dict, llm: bool = True):
        slots, notice = context(entry)
        res, ask = await dynamic_indicator._try(
            entry["tbl_id"], entry.get("org_id"), question, q_used, sub, {}, slots, notice, sem
        )
        if cells.wants_binding(entry, res, ask, sub):
            res, ask = await cells.with_binding(entry, q_used, sub, slots, notice)
        if llm and wants_llm(res, ask, sub):
            res, ask = await cells.with_cell_llm(entry, q_used, sub, slots, notice)
        if sub["dynamic"]:
            sub["dynamic"][0]["kind"] = entry["kind"]
        return res, ask

    said_year = any(q.get(k) for k in ("year", "start_year", "end_year"))
    now_asked = bool(dynamic_periods.NOW_ASKED.search(question)) and not q.get("year")
    recent = (
        None
        if said_year and not now_asked
        else await run_in_threadpool(dynamic_indicator._recent_floor)
    )
    if recent and now_asked:
        recent += dynamic_periods.RECENT_YEARS - dynamic_periods.NOW_YEARS
    if recent and now_asked and not any((e.get("end_year") or 0) >= recent for e in entries):
        recent = None

    banded = bool(band.asked_words([question]) or band.parse_ask(question))

    async def attempt(entry: dict, exact: bool):
        sub: dict = {"dynamic": []}
        tbl_id = entry["tbl_id"]
        why = dynamic_handoff.skip_reason(entry, exact, q, multi)
        if why == dynamic_handoff.NO_CHECKS_SKIP and banded:
            # 질문의 구간 · 정의어('황혼이혼' = 동거기간 20년 이상)를 이 표의 칸으로 만들 수 있으면
            # 표 구조로 맞는 표다: 고른 표가 그 칸을 못 만들 때 이 표로 답한다 (확인한 조건 대신)
            if await run_in_threadpool(dynamic_handoff._band_on_table, tbl_id, question):
                why = None
        if why == dynamic_handoff.NO_CHECKS_SKIP and await run_in_threadpool(
            dynamic_handoff._asked_in_items, tbl_id, question
        ):
            why = None  # 고른 표가 사람 수만 셌거나 옛 조사면 물은 값이 항목인 이 표로 답한다
        if why:
            step = {"tbl_id": tbl_id, "kind": entry["kind"], "skip": why}
            if why != dynamic_handoff.EXACT_SKIP:
                step["skip_kind"] = (
                    dynamic_handoff.SKIP_TABLE
                    if why == dynamic_handoff.NO_CHECKS_SKIP
                    else dynamic_handoff.SKIP_CHECKS
                )
            sub["dynamic"].append(step)
            return None, None, sub
        if recent and entry.get("end_year") and entry["end_year"] < recent:
            said = "지금을 물었는데" if now_asked else "연도를 말하지 않았는데"
            why = f"{said} {entry['end_year']}년까지인 표"
            sub["dynamic"].append(
                {
                    "tbl_id": tbl_id,
                    "kind": entry["kind"],
                    "skip": why,
                    "skip_kind": dynamic_handoff.SKIP_TABLE,
                    dynamic_periods.OLD_SKIP: True,
                }
            )
            return None, None, sub
        if u.get("projection"):
            try:
                projection = await run_in_threadpool(dynamic_indicator.is_projection, tbl_id)
            except Exception:
                projection = True
            if not projection:
                sub["dynamic"].append(
                    {
                        "tbl_id": tbl_id,
                        "skip": "장래 추계를 물었는데 추계 표가 아님",
                        "skip_kind": dynamic_handoff.SKIP_TABLE,
                    }
                )
                return None, None, sub
        res, ask = await compute(entry, q, sub, llm=False)
        return res, ask, sub

    def merge(sub: dict) -> None:
        trace["dynamic"].extend(sub["dynamic"])
        if sub.get("fetched"):
            trace.setdefault("fetched", []).extend(sub["fetched"])

    def is_ok(res) -> bool:
        return bool(res) and res.get("status") == "ok"

    async def run_round(idx: list[int], exact: bool) -> list:
        with partial_table.shared_tables():
            outs = list(await asyncio.gather(*(attempt(entries[i], exact) for i in idx)))
            first_ok = next((k for k, (res, _, _) in enumerate(outs) if is_ok(res)), len(outs))
            for k in range(first_ok):
                res, ask, sub = outs[k]
                if not wants_llm(res, ask, sub):
                    continue
                slots, notice = context(entries[idx[k]])
                res, ask = await cells.with_cell_llm(entries[idx[k]], q, sub, slots, notice)
                outs[k] = (res, ask, sub)
                if is_ok(res):
                    break
            if not any(is_ok(res) for res, _, _ in outs):
                for k, (_res, ask, sub) in enumerate(outs):
                    if ask is None and sub.get("_partial"):
                        slots, notice = context(entries[idx[k]])
                        got = await cells.with_recell(entries[idx[k]], q, sub, slots, notice)
                        if got[0] is not None or got[1] is not None:
                            outs[k] = (got[0], got[1], sub)
                        break
        return outs

    outcomes = await run_round(list(range(len(entries))), picked_exact)
    if picked_exact and not any(is_ok(res) or ask is not None for res, ask, _ in outcomes):
        again = [
            i
            for i, (_, _, sub) in enumerate(outcomes)
            if (sub["dynamic"] or [{}])[0].get("skip") == dynamic_handoff.EXACT_SKIP
        ]
        for i, out in zip(again, await run_round(again, False), strict=True):
            if out[2]["dynamic"]:
                out[2]["dynamic"][0]["retry"] = "고른 표가 계산되지 않아 다시 계산"
            outcomes[i] = out
    for _, _, sub in outcomes:
        merge(sub)
    trace["handoff"]["tried"] = len(entries)
    for entry, (res, _, sub) in zip(entries, outcomes, strict=True):
        hidden = next((s for s in sub["dynamic"] if s.get("flag") == "X"), None)
        if hidden and not is_ok(res):
            trace["handoff"]["used"] = {"tbl_id": entry["tbl_id"], "kind": entry["kind"]}
            trace["handoff"]["suppressed"] = entry["tbl_id"]
            return await run_in_threadpool(
                dynamic_alternatives._suppressed_from, q, entry["tbl_id"], hidden
            )
        if res is not None and res.get("status") == "ok":
            trace["handoff"]["used"] = {"tbl_id": entry["tbl_id"], "kind": entry["kind"]}
            last = sub["dynamic"][-1] if sub["dynamic"] else {}
            by_llm = last.get("by") == "cell_llm"
            forced = (last.get("forced") or {}) if by_llm else {}
            words = (last.get("read_as") or []) if by_llm else []
            if last.get("by") not in ("binding", "cell_llm+binding", dynamic_answer.TOGETHER_BY):
                await dynamic_indicator._remember(parsed, entry["tbl_id"], forced, res, words)
            return res
    for entry, (_, ask, _) in zip(entries, outcomes, strict=True):
        if ask is not None:
            name = entry.get("tbl_nm") or entry["tbl_id"]
            return dynamic_choices.ask_answer(question, q, entry["tbl_id"], name, ask)

    limited = next(
        (r for r, _, _ in outcomes if r and (r.get("result") or {}).get("population_limit")), None
    )
    if limited is not None and (
        multi or dynamic_indicator._population_swap(question, limited) is None
    ):
        return limited

    if multi:
        for entry, (res, _, _) in zip(entries, outcomes, strict=True):
            if res is not None:
                trace["handoff"]["used"] = {"tbl_id": entry["tbl_id"], "kind": entry["kind"]}
                return res
        return None

    # 최근 자료가 아니라서만 건너뛴 표: 다른 표로 답하지 못했으면 그 표의 마지막 해로 답하고
    # 첫 문장에 밝힌다 (반려동물처럼 한 해만 조사한 통계를 '지금' 물은 경우). 최근 표가 있으면
    # 그 표가 먼저 답했으니 여기까지 오지 않는다
    old = [
        i
        for i, (res, ask, sub) in enumerate(outcomes)
        if res is None
        and ask is None
        and any(s.get(dynamic_periods.OLD_SKIP) for s in sub["dynamic"])
    ]
    if old:
        recent = None  # attempt 가 보는 최근 기준을 푼다
        for i, out in zip(old, await run_round(old, False), strict=True):
            res, _, sub = out
            for step in sub["dynamic"]:
                step["retry"] = "최근 표로 답하지 못해 가장 최근 조사로 다시 계산"
            merge(sub)
            outcomes[i] = out
            if is_ok(res):
                entry = entries[i]
                trace["handoff"]["used"] = {"tbl_id": entry["tbl_id"], "kind": entry["kind"]}
                swap = dynamic_alternatives._latest_old_table(
                    entry, now_asked, (q.get("asked") or {}).get("recent")
                )
                flow.add("대안 답변", "ok", f"{entry['tbl_id']} 연도 {swap.before} → {swap.after}")
                return substitute.mark_response(res, swap)

    async def run(entry: dict, q_alt: dict) -> dict | None:
        sub: dict = {"dynamic": []}
        res, _ = await compute(entry, q_alt, sub)
        for step in sub["dynamic"]:
            step["alternative"] = True
        merge(sub)
        return res

    computed = {e["tbl_id"]: res for e, (res, _, _) in zip(entries, outcomes, strict=True)}
    if (
        swapped := await dynamic_alternatives._substituted(
            entries, q, run, trace, computed, question
        )
    ) is not None:
        return swapped
    if limited is not None:
        return limited

    attempts = [
        {"entry": e, "res": res, "skip": (sub["dynamic"] or [{}])[0].get("skip")}
        for e, (res, _, sub) in zip(entries, outcomes, strict=True)
    ]
    try:
        offered = await alternative.offer(
            question, q, attempts, (picked or {}).get("tbl_nm"), run, trace
        )
    except Exception:
        dynamic_schema.logger.exception("대안 만들기 실패 → 표 안내")
        offered = None
    if offered is not None:
        return offered
    for entry, (res, _, _) in zip(entries, outcomes, strict=True):
        if res is not None:
            trace["handoff"]["used"] = {"tbl_id": entry["tbl_id"], "kind": entry["kind"]}
            return res
    return None
