"""질문의 전출지와 전입지를 이동 통계 조건으로 보정한다."""

import re

from app.services.qa.patterns import (
    MOVE_OTHER_TOPIC,
    MOVE_REASON,
    MOVE_REASON_SCOPE,
    MOVE_TO,
    MOVE_WORD,
    PCT_ASK,
    RANK_ASK,
)
from app.services.statistics import indicators


def _movement_routes(question):
    """질문의 '○○에서 △△로' 이동 경로들 (말한 차례대로, 같은 경로는 한 번)."""
    if not MOVE_WORD.search(question) or MOVE_OTHER_TOPIC.search(question):
        return []
    mentions = indicators.region_mentions(question)
    routes = []
    for (_, end, origin), (start, dest_end, destination) in zip(
        mentions, mentions[1:], strict=False
    ):
        route = [origin, destination]
        if (
            question[end:start].strip() == "에서"
            and MOVE_TO.match(question, dest_end)
            and route not in routes
        ):
            routes.append(route)
    return routes


FROM_END = re.compile(r"\s*에서\s*(?:\S+\s*){0,3}?(?:전출|이사|이주|떠나|떠난|빠져|옮겨|나간|간\s)")


TO_END = re.compile(r"\s*(?:으로|로)\s*(?:\S+\s*){0,3}?(?:전입|이사|이주|옮겨|온\s|들어)")


OTHER_END = re.compile(r"어디(?:로|에서|서)|어느\s*(?:시도|지역|곳)")


def _movement_one_end(question):
    """전출지나 전입지 하나만 말하고 다른 쪽을 순위로 묻는 질문을 읽는다.

    Returns:
        [전출지, None]이나 [None, 전입지]. 그런 질문이 아니면 None.
    """
    if not MOVE_WORD.search(question) or MOVE_OTHER_TOPIC.search(question):
        return None
    mentions = indicators.region_mentions(question)
    if len(mentions) != 1:
        return None
    rest = question[mentions[0][1] :]
    if not (RANK_ASK.search(question) or OTHER_END.search(question)):
        return None
    if FROM_END.match(rest):
        return [mentions[0][2], None]
    if TO_END.match(rest):
        return [None, mentions[0][2]]
    return None


def correct_migration(question, parsed, fix):
    if (
        (routes := _movement_routes(question))
        and not parsed.get("indicators")
        and not parsed.get("cross")
        and parsed.get("type") in ("value", "compare", "trend")
    ):
        route = routes[0]
        parsed["movement_route"] = route
        fix("indicator", "이동자 수", "전출지와 전입지를 함께 물음")
        places = list(dict.fromkeys(place for r in routes for place in r))
        fix("regions", places, "질문의 전출지와 전입지")
        if len(routes) > 1 and parsed.get("type") != "trend":
            parsed["movement_routes"] = routes
            fix("type", "compare", "이동 경로 여럿을 견줌")
        elif parsed.get("type") != "trend":
            fix("type", "value", "한 이동 경로의 값")
        parsed["grounded"] = True
        parsed.pop("unsupported", None)
        if MOVE_REASON_SCOPE.search(question):
            reasons = {indicators._norm(word) for word in MOVE_REASON.findall(question)}
            parsed["movement_reason"] = next(iter(reasons)) if len(reasons) == 1 else ""
        if PCT_ASK.search(question):
            parsed["movement_ratio"] = True
    elif (
        (one_end := _movement_one_end(question))
        and not parsed.get("indicators")
        and not parsed.get("cross")
        and parsed.get("type") in ("value", "compare", "rank")
    ):
        parsed["movement_route"] = one_end
        fix("indicator", "이동자 수", "한쪽 끝을 정한 이동의 다른 쪽 순위")
        if parsed.get("type") != "rank":
            fix("type", "rank", "한쪽 끝을 정한 이동의 다른 쪽 순위")
        fix("regions", [r for r in one_end if r], "질문의 전출지 · 전입지")
        if parsed.get("level") != "시도":
            fix("level", "시도", "전출지 · 전입지별 이동은 시도 단위")
        parsed["grounded"] = True
        parsed.pop("unsupported", None)
