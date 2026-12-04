"""후보 여럿에서 분류 조건을 확인하고 필요하면 되묻는다."""

from __future__ import annotations

from typing import Any

from app.services.retrieval import search
from app.services.retrieval.candidates import search_ranking, search_support


def _condition_fit(f: dict[str, Any]) -> tuple[int, int, float]:
    checks = f.get("checks") or {}
    failed = sum(1 for v in checks.values() if v is False)
    passed = sum(1 for v in checks.values() if v is True)
    return -failed, passed, f["score"]


def _family_brief(f: dict[str, Any]) -> dict[str, Any]:
    return {
        "family_id": f["table"]["family_id"],
        "family_name": f["table"]["family_name"],
        "score": round(f["score"], 3),
        "checks": f["checks"],
        **search._brief(f["table"]),
    }


def confirmed_guesses(
    t: dict[str, Any], slots: dict[str, Any], checks: dict[str, bool]
) -> dict[str, bool]:
    out: dict[str, bool] = {}
    for word in slots.get("dropped_conditions") or []:
        for field, kind in (("items", "item"), ("classes", "class")):
            key = f"{kind}:{word}"
            if key in checks or key in out:
                break
            probe = {**slots, "conditions": {**slots["conditions"], "items": [], "classes": []}}
            probe["conditions"][field] = [word]
            if search_support.check(t, probe).get(key):
                out[key] = True
                break
    return out


def resolve(
    tables: list[dict[str, Any]],
    slots: dict[str, Any],
    family_id: str,
    allow_clarify: bool = True,
) -> dict[str, Any]:
    result = {"status": None, "reason": None, "slots": slots, "table": None, "candidates": []}
    return finish(result, tables, family_id, None, allow_clarify)


def clarify_axes(
    family: list[dict[str, Any]], slots: dict[str, Any], missing: list[str]
) -> list[dict[str, Any]]:
    if "target" not in missing:
        return []
    axes = search_ranking.family_axes(family)
    asked = [{"axis": "target", "options": axes["target"]}]
    if "sex" in missing:
        asked.append({"axis": "sex", "options": ["전체" if v == "계" else v for v in axes["sex"]]})
    no_year = slots["conditions"]["year"] is None and not slots.get("edition")
    if "edition" in axes and no_year:
        asked.append({"axis": "edition", "options": axes["edition"]})
    return asked


def clarify_combos(
    family: list[dict[str, Any]], slots: dict[str, Any], asked: list[dict[str, Any]]
) -> list[dict[str, str]]:
    """표가 실제로 있는 선택지 조합.

    축마다 따로 고르면 없는 표(혼인 귀화자 × 2015~2024년)를 고를 수 있어, 화면이 이 조합 안에서만
    고르게 한다.
    """
    rows = [r for r in family if r["edition"] == slots.get("edition")] or family
    axes = [a["axis"] for a in asked]
    combos = [{x: "전체" if x == "sex" and r[x] == "계" else r[x] for x in axes} for r in rows]
    return list({tuple(c.values()): c for c in combos}.values())


def finish(
    result: dict[str, Any],
    tables: list[dict[str, Any]],
    family_id: str,
    score: float | None,
    allow_clarify: bool,
) -> dict[str, Any]:
    slots = result["slots"]
    family = [t for t in tables if t["family_id"] == family_id]
    table, missing, notes = search_ranking.choose(family, slots)
    info = {
        "family_id": family_id,
        "family_name": table["family_name"],
        "survey_name": table["survey_name"],
        "organization": table["organization"],
        "axes": search_ranking.family_axes(family),
    }
    asked = clarify_axes(family, slots, missing) if allow_clarify else []
    if asked:
        return {
            **result,
            "status": "clarify",
            "score": score,
            "family": info,
            "clarify_axes": asked,
            "clarify_combos": clarify_combos(family, slots, asked),
            "missing_axes": missing,
            "reason": "패밀리 안에서 표를 고를 조건이 부족합니다",
        }
    checks = search_support.check(table, slots)
    failed = [k for k, ok in checks.items() if not ok]
    checks.update(confirmed_guesses(table, slots, checks))
    result.update(
        {
            "status": "partial_match" if failed or notes else "ok",
            "score": score,
            "reason": "; ".join([*notes, *(f"조건 불충족: {k}" for k in failed)]) or None,
            "notes": notes,
            "failed": failed,
            "table": {**search._brief(table), "period": table["period"], "checks": checks},
            "family": info,
            "missing_axes": missing,
            "other_editions": [
                search._brief(t)
                for t in sorted(family, key=lambda t: -t["end_year"])
                if t["tbl_id"] != table["tbl_id"]
                and t["target"] == table["target"]
                and t["sex"] == table["sex"]
            ],
        }
    )
    return result
