import re
from typing import Any

from app.services.ask import conditions as ask_conditions
from app.services.retrieval import slots

COMPARED_TYPES = ("value", "trend", "compare")
SENTENCE_END = re.compile(r"(?<=[.다])\s+")


def _leaves(result: dict[str, Any]) -> list[dict[str, Any]]:
    if not result.get("split"):
        return [result]
    return [leaf for part in result["split"] for leaf in _leaves(part)]


def _years(text: str) -> str:
    return text if text.endswith("년") else f"{text}년"


def _period_gap(parsed: dict[str, Any], leaves: list[dict[str, Any]]) -> tuple[str, str] | None:
    """물은 기간과 실제로 계산한 기간이 다르면 (물은 기간, 계산한 기간)."""
    series = [leaf["series"] for leaf in leaves if leaf.get("series")]
    if series:
        start = min(s[0]["year"] for s in series)
        end = max(s[-1]["year"] for s in series)
        want_start, want_end = parsed.get("start_year"), parsed.get("end_year")
        if not want_start and not want_end:
            return None
        if (want_start and start > want_start) or (want_end and end < want_end):
            asked = f"{want_start or start}~{want_end or end}"
            got = f"{start}~{end}" if start != end else f"{start}"
            return _years(asked), _years(got)
        return None
    want = parsed.get("year") or parsed.get("end_year")
    years = {leaf.get("year") for leaf in leaves if leaf.get("year")}
    if want and len(years) == 1 and (got := years.pop()) != want:
        return _years(str(want)), _years(str(got))
    return None


def _region_gap(parsed: dict[str, Any], leaves: list[dict[str, Any]]) -> tuple[str, str] | None:
    """물은 지역 가운데 답에 없는 곳이 있으면 (빠진 지역, 답한 지역)."""
    named = [
        row.get("region")
        for leaf in leaves
        for row in (leaf, *(v for v in leaf.get("values") or [] if isinstance(v, dict)))
    ]
    got = list(dict.fromkeys(r for r in named if r))
    asked = [r for r in parsed.get("regions") or [] if r]
    if not got or not asked:
        return None
    missing = [a for a in asked if not any(ask_conditions._same_region(a, g) for g in got)]
    if not missing:
        return None
    return ", ".join(missing), ", ".join(got)


def gaps(
    res: dict[str, Any], question: str, sources: dict[str, str], notice: str | None = None
) -> list[str]:
    """질문에서 사용자가 직접 말한 기간 · 지역과 실제로 계산한 기간 · 지역이 다르면 알리는 문장.

    사용자가 말한 조건(sources가 user)만 본다. 기간은 질문에 연도를 숫자로 적었을 때만 본다
    ('최근 5년'처럼 상대 기간은 자료 끝에 맞춘 것이라 다르다고 하지 않는다). 다른 단계가 이미
    알린 값(안내나 답의 '…답했습니다' 문장에 계산한 값이 있음)은 다시 알리지 않는다.

    Args:
        res: 답. status와 result가 ok일 때만 본다.
        question: 사용자 질문.
        sources: 조건마다 출처 (user · default · inherited).
        notice: 이미 붙은 안내 문장.

    Returns:
        안내 문장 목록. 다른 것이 없으면 빈 목록.
    """
    result = res.get("result") or {}
    parsed = res.get("parsed") or {}
    if res.get("status") != "ok" or result.get("status") != "ok":
        return []
    if parsed.get("type") not in COMPARED_TYPES:
        return []
    leaves = _leaves(result)
    answered = (x for x in SENTENCE_END.split(res.get("answer") or "") if "답했" in x)
    told = " ".join([notice or "", *answered])
    lines = []
    if sources.get("period") == "user" and slots.YEAR.search(question):
        if (gap := _period_gap(parsed, leaves)) and gap[1] not in told:
            lines.append(
                f"질문하신 기간은 {gap[0]}이지만, 자료가 있는 {gap[1]} 기준으로 답했습니다."
            )
    if sources.get("regions") == "user":
        if (gap := _region_gap(parsed, leaves)) and gap[1] not in told:
            lines.append(f"질문하신 {gap[0]} 자료는 찾지 못해 {gap[1]} 값으로 답했습니다.")
    return lines
