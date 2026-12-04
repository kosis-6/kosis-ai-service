"""검색 결과에서 조회 대상과 표 후보를 계산 단계에 전달한다."""

from __future__ import annotations

from typing import Any

from app.services.llm import search_llm
from app.services.retrieval import search, search_answer, table_guide
from app.services.retrieval import slots as slot_parser


def review_split(
    result: dict[str, Any], status: str | None, multi_result: dict[str, Any], plan: dict[str, Any]
) -> bool:
    """질문 전체에 맞는 표는 없지만 지표마다 나눠 계산할 수 있는지 본다.

    비율이나 차이를 바로 주는 표가 없어도 분자와 분모는 표가 있을 수 있다. 범위 밖 낱말로 거른
    질문과 두 조건을 함께 센 대상(intersect)은 나누지 않는다.

    Args:
        result: 검색 결과.
        status: 검색 상태.
        multi_result: 지표마다의 검색 결과.
        plan: 계산 계획.

    Returns:
        지표마다 나눠 계산할 수 있으면 True.
    """
    if status != "out_of_scope" or multi_result.get("mode") != "multi":
        return False
    pick = result.get("llm_pick") or {}
    if not pick.get("raw") or pick.get("off_domain"):
        return False
    if (pick["raw"] or {}).get("match") != "none":
        return False
    return (plan.get("combine") or {}).get("op") in table_guide.SPLIT_OPS


def plan_outside(
    plan: dict[str, Any], result: dict[str, Any], status: str | None
) -> tuple[list[str], list[str]]:
    """계획기가 범위 밖으로 본 지표를 남길 것과 버릴 것으로 가른다.

    계획기는 카탈로그 설명만 보고, 표 찾기 검토(llm_pick)는 찾은 표를 보고 범위를 정한다. 계획이
    지표를 모두 범위 밖으로 봤는데 검토가 주제에 맞는 표를 골랐으면 검토를 따른다. 범위 안 지표가
    하나라도 있으면 검토가 고른 표는 그 지표의 표일 수 있어 계획을 그대로 둔다.

    Returns:
        남길 지표와 버린 지표.
    """
    outside = [str(o) for o in plan.get("out_of_scope") or []]
    inds = plan.get("indicators") or []
    if not outside or status not in table_guide.COMPUTABLE:
        return outside, []
    if not inds or any(i.get("scope") != "out" for i in inds):
        return outside, []
    pick = result.get("llm_pick") or {}
    picked = (result.get("table") or {}).get("tbl_id")
    if not picked or pick.get("pick") != picked:
        return outside, []
    if (pick.get("raw") or {}).get("match") not in table_guide.REVIEW_COVERS:
        return outside, []
    return [], outside


def build_handoff(
    result: dict[str, Any], response: dict[str, Any], tables: list[dict[str, Any]]
) -> dict[str, Any]:
    slots = result.get("slots") or {}
    question = slots.get("question") or ""
    status = response.get("status")
    by_id = {t["tbl_id"]: t for t in tables}
    families: dict[str, list[dict[str, Any]]] = {}
    for t in tables:
        families.setdefault(t["family_id"], []).append(t)
    multi_result = result.get("multi") or {}
    plan = multi_result.get("plan") or {}
    understanding = _understanding(slots)

    targets: list[dict[str, Any]] = []
    whole: list[dict[str, Any]] = []
    if status in table_guide.COMPUTABLE and (result.get("table") or {}).get("tbl_id") in by_id:
        picked_id = result["table"]["tbl_id"]
        if multi_result.get("mode") == "multi":
            targets = [
                _indicator_target(ind, understanding, by_id, families, picked_id)
                for ind in multi_result.get("indicators") or []
            ]
            whole = _whole_candidates(result, by_id, families, slots, picked_id)
        else:
            targets = [_single_target(result, understanding, by_id, families, slots)]
    split = not targets and review_split(result, status, multi_result, plan)
    if split:
        targets = [
            _indicator_target(ind, understanding, by_id, families, "")
            for ind in multi_result.get("indicators") or []
        ]
        split = any(t["candidates"] for t in targets)
        if not split:
            targets = []

    combine = plan.get("combine") or {}
    pick = result.get("llm_pick") or {}
    outside, overruled = plan_outside(plan, result, status)
    return {
        "version": table_guide.HANDOFF_VERSION,
        "question": question,
        "status": "partial_match" if split else status,
        **({"review_split": pick.get("raw", {}).get("reason")} if split else {}),
        "understanding": understanding,
        "targets": targets,
        "whole": whole,
        "plan": {k: plan.get(k) for k in ("shared", "indicators", "combine", "given") if k in plan},
        "combine": {
            "op": combine.get("op") or "none",
            "note": combine.get("note"),
            "num": combine.get("num") or None,
            "den": combine.get("den") or None,
            "out_of_scope": outside,
            **({"scope_overruled": overruled} if overruled else {}),
            **{
                k: combine.get(k)
                for k in ("pair", "over", "within", "axis", "scale", "by_change")
                if combine.get(k) not in (None, "", False)
            },
        },
        "clarify": response.get("clarify"),
        "llm": _llm_used(multi_result, pick),
        "ambiguity": None,
    }


def _understanding(slots: dict[str, Any]) -> dict[str, Any]:
    cond = slots.get("conditions") or {}
    return {
        "topic": slots.get("topic"),
        "search_query": slots.get("search_query"),
        "target": slots.get("target"),
        "conditions": {
            "region": cond.get("region"),
            "region_level": cond.get("region_level"),
            "year": cond.get("year"),
            "year_end": cond.get("year_end"),
            "sex": cond.get("sex"),
            "items": list(cond.get("items") or []),
            "classes": list(cond.get("classes") or []),
        },
        "age": slots.get("age"),
        "exclude": list(slots.get("exclude") or []),
        "spouse": slots.get("spouse"),
        "projection": bool(slots.get("projection")),
        "time_ref": slots.get("time_ref"),
        "query_type": slots.get("query_type"),
        "dropped": list(slots.get("dropped_conditions") or []),
        "origin": _origin(slots),
    }


def _origin(slots: dict[str, Any]) -> dict[str, str]:
    question = slots.get("question") or ""
    said = search.norm(question)
    cond = slots.get("conditions") or {}
    out: dict[str, str] = {}
    if region := cond.get("region"):
        stems = {search.norm(region), search.norm(table_guide.REGION_SUFFIX.sub("", region))}
        out["region"] = "question" if any(s and s in said for s in stems) else "guess"
    if cond.get("year") is not None:
        if slots.get("time_ref") or table_guide.YEAR_SAID.search(question):
            out["year"] = "question"
        else:
            out["year"] = "default"
    if (sex := cond.get("sex")) in table_guide.SEX_SAID:
        out["sex"] = "question" if table_guide.SEX_SAID[sex].search(question) else "guess"
    return out


def _candidate(
    rank: int,
    t: dict[str, Any],
    family: list[dict[str, Any]],
    by_id: dict[str, dict[str, Any]],
    checks: dict,
    score: float | None,
    slots: dict[str, Any],
    source: str,
    picked: bool,
    review: dict[str, Any] | None,
) -> dict[str, Any]:
    card = search_answer.recommendation(rank, t, family, checks, score, slots)
    return {
        "rank": rank,
        "tbl_id": t["tbl_id"],
        "org_id": t["org_id"],
        "tbl_nm": t["table_name"],
        "family_id": t["family_id"],
        "start_year": t.get("start_year"),
        "end_year": t.get("end_year"),
        "target": t.get("target"),
        "sex": t.get("sex"),
        "score": card["score"],
        "source": source,
        "picked": picked,
        "review": review,
        "checks": dict(checks or {}),
        "editions": [
            {
                "tbl_id": e["tbl_id"],
                "period": e["period"],
                "start_year": by_id.get(e["tbl_id"], {}).get("start_year"),
                "end_year": by_id.get(e["tbl_id"], {}).get("end_year"),
            }
            for e in card["family"]["editions"]
        ],
        "members": [
            {"tbl_id": m["tbl_id"], "target": m["target"], "sex": m["sex"]}
            for m in card["family"]["members"]
        ],
        "notes": card["notes"],
    }


def _review_of(
    result: dict[str, Any], picked: dict[str, Any], by_id: dict[str, dict[str, Any]]
) -> dict[str, Any] | None:
    pick = result.get("llm_pick") or {}
    raw = pick.get("raw") or {}
    chosen = pick.get("pick")
    if not raw or not chosen:
        return None
    if chosen != picked["tbl_id"]:
        other = by_id.get(chosen)
        if other is None or other["family_id"] != picked["family_id"]:
            return None
    return {"match": raw.get("match"), "reason": raw.get("reason"), "llm": pick.get("llm")}


def _whole_candidates(
    result: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    families: dict[str, list[dict[str, Any]]],
    slots: dict[str, Any],
    picked_id: str,
) -> list[dict[str, Any]]:
    """질문 전체 검색의 상위 표(탐색이 고른 표 먼저, 그 뒤 다른 묶음)를 후보 모양으로."""
    chosen = by_id[picked_id]
    out = [
        _candidate(
            1,
            chosen,
            families.get(chosen["family_id"], [chosen]),
            by_id,
            result["table"].get("checks") or {},
            result.get("score"),
            slots,
            "whole",
            True,
            _review_of(result, chosen, by_id),
        )
    ]
    seen = {chosen["family_id"]}
    for c in (result.get("multi") or {}).get("whole") or []:
        t = by_id.get(c["tbl_id"])
        if t is None or t["family_id"] in seen:
            continue
        seen.add(t["family_id"])
        checks = c.get("checks")
        if checks is None:
            checks = search.check(t, slots) if slots.get("conditions") else {}
        out.append(
            _candidate(
                len(out) + 1, t, families.get(t["family_id"], [t]), by_id, checks,
                c.get("score"), slots, "whole", False, None,
            )
        )  # fmt: skip
        if len(out) >= table_guide.MAX_CANDIDATES:
            break
    return out


def _single_target(
    result: dict[str, Any],
    understanding: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    families: dict[str, list[dict[str, Any]]],
    slots: dict[str, Any],
) -> dict[str, Any]:
    chosen = by_id[result["table"]["tbl_id"]]
    out = [
        _candidate(
            1,
            chosen,
            families.get(chosen["family_id"], [chosen]),
            by_id,
            result["table"].get("checks") or {},
            result.get("score"),
            slots,
            "whole",
            True,
            _review_of(result, chosen, by_id),
        )
    ]
    rest = (result.get("multi") or {}).get("whole") or result.get("other_families") or []
    seen = {chosen["family_id"]}
    for c in rest:
        t = by_id.get(c["tbl_id"])
        if t is None or t["family_id"] in seen:
            continue
        seen.add(t["family_id"])
        checks = c.get("checks")
        if checks is None:
            checks = search.check(t, slots) if slots.get("conditions") else {}
        out.append(
            _candidate(
                len(out) + 1,
                t,
                families.get(t["family_id"], [t]),
                by_id,
                checks,
                c.get("score"),
                slots,
                "whole",
                False,
                None,
            )
        )
        if len(out) >= table_guide.MAX_CANDIDATES:
            break
    return {
        "span": None,
        "merged_spans": [],
        "scope": "in",
        "role": None,
        "conditions": understanding["conditions"],
        "question": slots.get("question") or "",
        "candidates": out,
        "together": list(result.get("together") or []),
    }


def _indicator_target(
    ind: dict[str, Any],
    understanding: dict[str, Any],
    by_id: dict[str, dict[str, Any]],
    families: dict[str, list[dict[str, Any]]],
    picked_id: str,
) -> dict[str, Any]:
    question = ind.get("question") or ""
    slots = slot_parser.empty_slots(question)
    out = []
    for c in ind.get("candidates") or []:
        t = by_id.get(c["tbl_id"])
        if t is None:
            continue
        out.append(
            _candidate(
                len(out) + 1,
                t,
                families.get(t["family_id"], [t]),
                by_id,
                c.get("checks") or {},
                c.get("score"),
                slots,
                "indicator",
                t["tbl_id"] == picked_id,
                None,
            )
        )
        if len(out) >= table_guide.MAX_CANDIDATES:
            break
    return {
        "span": ind.get("span"),
        "search": ind.get("search"),
        "merged_spans": list(ind.get("merged_spans") or []),
        "scope": ind.get("scope") or "in",
        "role": ind.get("role"),
        "dict": ind.get("dict"),
        "conditions": _plan_conditions(ind.get("conditions") or {}, understanding["conditions"]),
        "question": question,
        "candidates": out,
        "together": [],
    }


def _plan_conditions(cond: dict[str, Any], whole: dict[str, Any]) -> dict[str, Any]:
    year, year_end = cond.get("year_from"), cond.get("year_to")
    if year is None and year_end is not None:
        year, year_end = year_end, None
    return {
        "region": whole.get("region"),
        "region_level": cond.get("region_level"),
        "year": year,
        "year_end": year_end if year_end != year else None,
        "sex": cond.get("sex") if cond.get("sex") in ("남", "여") else None,
        "items": [],
        "classes": [],
        "age_text": cond.get("age"),
    }


def _llm_used(multi_result: dict[str, Any], pick: dict[str, Any]) -> dict[str, str | None]:
    configured = "hcx" if search_llm.falling_back() else search_llm.provider()
    plan = multi_result.get("plan") or {}
    together = pick.get("together") or {}
    return {
        "slots": configured,
        "plan": configured if multi_result and not plan.get("error") else None,
        "review": pick.get("llm") if pick.get("raw") else None,
        "together": "gemma" if together and not together.get("error") else None,
    }
