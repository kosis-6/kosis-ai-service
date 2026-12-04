import re

from app.services.presentation import figure
from app.services.reporting import report_compare

MIN_SAME = 3
PAREN = re.compile(r"\([^)]*\)")
QUALIFIER = re.compile(
    r"\d+\s*(?:~\s*\d+\s*)?세\s*(?:이상|이하|미만|초과)?|\d+대|여성|남성|여자|남자"
)


def _topic(fig: dict) -> str:
    name = QUALIFIER.sub("", PAREN.sub("", fig.get("indicator") or ""))
    return report_compare._norm(name)


def update(state: dict | None, res: dict, after: dict, user_id: int | None) -> None:
    """after["report_agent"] 에 본 지표를 쌓고, 조건이 맞으면 res["report_offer"] 를 붙인다."""
    figs = figure.figures(res)
    if user_id is None or not res.get("reportable") or not figs:
        return
    before = (state or {}).get("report_agent") or {}
    mine = {**before, **(after.get("report_agent") or {})}
    seen = [
        *(mine.get("seen") or []),
        *({"topic": _topic(f), "region": (f.get("conditions") or {}).get("region")} for f in figs),
    ]
    mine["seen"] = seen[-20:]
    fig = max(figs, key=lambda f: sum(s["topic"] == _topic(f) for s in seen))
    same = [s for s in seen if s["topic"] == _topic(fig)]
    if len(same) >= MIN_SAME and not mine.get("offered") and not mine.get("declined"):
        regions = {s["region"] for s in same}
        region = next(iter(regions)) if len(regions) == 1 else None
        name = fig.get("indicator") or "같은 주제"
        res["report_offer"] = {
            "topic": f"{region} {name}" if region else name,
            "count": len(same),
        }
        mine["offered"] = True
        mine["offer_turn"] = after.get("turn_no")
        mine["offer_topic"] = res["report_offer"]["topic"]
    after["report_agent"] = mine
