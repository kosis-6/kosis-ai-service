"""resolve_region 도구 (통합 실험, exp/integrated-1206).

지역을 정하는 판단은 대화 계층 LLM 이, 이름 풀기는 코드가 한다. LLM 이 지역 이름을 직접 쓰지 않게
사용자 말 그대로를 받아 지금의 공식 이름 하나 · 후보 여러 개 · 묶음 · 없음으로 돌려준다.
자료: mart.regions (지역 · 연혁 · 상위 지역), slots.SIDO (시도 줄임말 · 옛 이름).

region_check(text, ok): 엔진에 넘기는 문장의 지역 이름이 공식 이름인지 본다 (지역 대조).
"""

from __future__ import annotations

import re
from functools import lru_cache
from typing import Any

from app.services.retrieval.slots import SIDO

CURRENT_FROM = 2025  # 이 해 이후까지 쓰이는 지역을 지금 지역으로 본다
OLD_NAMES = {"강원도": ("강원특별자치도", 2023), "전라북도": ("전북특별자치도", 2024)}
BUNDLES = {
    "충청도": ["충청북도", "충청남도"],
    "전라도": ["전북특별자치도", "전라남도"],
    "경상도": ["경상북도", "경상남도"],
    "수도권": ["서울특별시", "인천광역시", "경기도"],
    "영남": ["부산광역시", "대구광역시", "울산광역시", "경상북도", "경상남도"],
    "호남": ["광주광역시", "전북특별자치도", "전라남도"],
    "충청권": ["대전광역시", "세종특별자치시", "충청북도", "충청남도"],
}
VAGUE = ("우리 동네", "우리동네", "여기", "이 동네", "내가 사는", "우리 지역", "우리 집")
NAMED_SUFFIX = re.compile(r"(특별자치시|특별자치도|특별시|광역시|시|군|구|도)$")


@lru_cache(maxsize=1)
def _regions() -> list[dict[str, Any]]:
    from app.core.stats_db import rows

    got = rows(
        "select region_name, kind, sido_name, path, valid_from, valid_to from mart.regions"
        " where kind in ('전국', '시도', '시군구', '일반구')"
    )
    return [dict(r) for r in got]


def _current(r: dict[str, Any]) -> bool:
    return r.get("valid_to") is None or r["valid_to"] >= CURRENT_FROM


def _sido_of(word: str) -> str | None:
    word = word.strip()
    for name, aliases in SIDO.items():
        if word == name or word in aliases or word == f"{aliases[0]}시":
            return name
    return None


def _stem(name: str) -> str:
    stem = NAMED_SUFFIX.sub("", name)
    return stem if len(stem) >= 2 else name


def _official(r: dict[str, Any]) -> str:
    if r["kind"] in ("전국", "시도"):
        return r["region_name"]
    return (r.get("path") or r["region_name"]).replace(" > ", " ")


def _match_local(word: str, sido: str | None) -> list[dict[str, Any]]:
    word = word.replace(" ", "")
    hits = [
        r
        for r in _regions()
        if r["kind"] in ("시군구", "일반구")
        and (r["region_name"] == word or _stem(r["region_name"]) == word)
        and (sido is None or r.get("sido_name") == sido or (r.get("path") or "").startswith(sido))
    ]
    current = [r for r in hits if _current(r)]
    return current or hits


def resolve(text: str) -> dict[str, Any]:
    """사용자 말의 지역 하나를 공식 이름으로. 쉼표로 여러 지역을 한 번에 넘길 수 있다."""
    parts = [p.strip() for p in re.split(r"[,·/]|\s와\s|\s과\s|랑\s|하고\s", text) if p.strip()]
    if len(parts) > 1:
        return {"input": text, "each": [resolve(p) for p in parts]}
    said = text.strip()
    if not said or any(v in said for v in VAGUE):
        return {
            "input": said,
            "status": "none",
            "why": "어느 지역인지 말에 없음 — 지역을 되물을 것",
        }
    if said in ("전국", "우리나라", "한국", "대한민국"):
        return {"input": said, "status": "one", "official": "전국"}
    if said in BUNDLES:
        return {
            "input": said,
            "status": "bundle",
            "candidates": BUNDLES[said],
            "why": "여러 시도를 묶은 말 — 하나인지 모두인지 되물을 것 (합치지 않음)",
        }
    words = said.split()
    sido = _sido_of(words[0])
    if sido and len(words) == 1:
        out: dict[str, Any] = {"input": said, "status": "one", "official": sido}
        if said in OLD_NAMES:
            new, year = OLD_NAMES[said]
            out["changed"] = f"{said} → {new} ({year}년 이름 바뀜)"
        return out
    local = "".join(words[1:]) if sido else "".join(words)
    hits = _match_local(local, sido)
    if not hits and sido is None and len(words) > 1:  # '창원 마산합포구'처럼 시 + 구
        last = _match_local(words[-1], None)
        hits = [r for r in last if _stem(words[0]) in (r.get("path") or "")]
        if not hits and len({_official(r) for r in last}) == 1:  # 일반구 경로에 시 이름이 없음
            hits = last
    if not hits:
        return {"input": said, "status": "none", "why": "지역 목록에 없는 이름"}
    names = list(dict.fromkeys(_official(r) for r in hits))
    if len(names) == 1:
        r = hits[0]
        out = {"input": said, "status": "one", "official": names[0]}
        old = [h for h in hits if not _current(h)]
        if old and old == hits:
            out["changed"] = f"{said}: {r.get('valid_to')}년까지 있던 지역"
        if r.get("valid_from") and r["valid_from"] > 2010:
            out["note"] = f"{r['valid_from']}년부터 지금 소속 ({names[0]})"
        if sido and words[0] in OLD_NAMES:
            new, year = OLD_NAMES[words[0]]
            out["changed"] = f"{words[0]} → {new} ({year}년 이름 바뀜)"
        return out
    return {
        "input": said,
        "status": "many",
        "candidates": names[:12],
        "why": "같은 이름의 지역이 여러 곳 — 후보로 되물을 것",
    }


def official_names(result: dict[str, Any]) -> set[str]:
    if "each" in result:
        return set().union(*(official_names(r) for r in result["each"]))
    names = {result["official"]} if result.get("status") == "one" else set()
    for n in list(names):
        names |= set(n.split())  # '전북특별자치도 전주시' → 각 부분도 공식
    return names


def region_check(text: str, ok: set[str]) -> list[str]:
    """엔진에 넘기는 문장의 지역 이름 대조. 옛 이름 · 여러 곳에 있는 이름은 막는다.

    ok: 이 대화에서 resolve_region 이 준 공식 이름. 그 이름을 쓴 곳은 통과.
    """
    problems = []
    for old, (new, _) in OLD_NAMES.items():
        if old in text and new not in text:
            problems.append(f"'{old}'는 옛 이름 — resolve_region 이 준 공식 이름 '{new}'로 쓸 것")
    words = re.findall(r"[가-힣]+(?:시|군|구)", text)
    for w in words:
        if w in ok or any(w in o for o in ok):
            continue
        hits = _match_local(w, None)
        names = {_official(r) for r in hits}
        if len(names) > 1 and not any(_sido_of(x) for x in text.split() if x != w):
            problems.append(f"'{w}'는 여러 곳에 있는 이름 — resolve_region 으로 확정할 것")
    return problems
