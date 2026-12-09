"""기준 묶음: 같은 말이 여러 기준으로 세어지는 통계를 다룬다 (12/06, exp/integrated-1206).

답 흔들림 실험(docs/answer_stability_experiment_2026-12-06.md)에서 정답을 바꾼 흔들림은 대부분
'어떤 기준으로 볼지'가 정해지지 않은 채 조회 담당이 문장을 다시 쓰며 생겼다
(세대 → 가구, 입국자 → 등록외국인, 이혼율 → 조이혼율/일반이혼율).
흔들림 자체(어느 표를 고르나)는 막지 않는다. 대신

1. 용어 고르기 (Jev, 매 질문): 이 말이 기준 묶음(config/basis_groups.toml) 중 무엇을 묻나 → 묶음이면
   어느 기준인가. 'unclear' 이거나 확신이 낮으면 조회하지 않고 사용자에게 되묻는다(선택지마다
   어떻게 다르게 세는지 함께). 고른 기준은 조회 담당에게 '바꾸지 말 것'으로 넘긴다.
2. 셈 기준 안내 (코드): 답 끝에 붙인다. 값이 나온 표의 조사가 어떻게 세는지 + 고른 묶음의 다른
   기준은 어떻게 다르게 세는지. 설명만 하고 다른 기준의 값은 조회하지 않는다 (12/06 결정).

Jev 를 못 쓰면(키 없음 · 실패) 용어 고르기를 건너뛰고(기록에 남김) 셈 기준 안내만 붙인다.
"""

from __future__ import annotations

import asyncio
import logging
import os
import tomllib
from dataclasses import dataclass, field
from datetime import date
from functools import cache
from pathlib import Path
from typing import Any

from app.askflow import jev, tables

logger = logging.getLogger(__name__)

REGISTRY = Path(__file__).resolve().parents[2] / "config" / "basis_groups.toml"
# Jev 확신도가 이보다 낮으면 되묻는다 (Jev 판단 기준 아래 되묻기, 12/06 결정)
MIN_CONFIDENCE = float(os.environ.get("BASIS_MIN_CONFIDENCE", "0.5"))
NONE = "none"
UNCLEAR = "unclear"

# 12/06 세진: '혼인 건수' · '출생아 수' · '사망자 수'가 율 묶음으로 가서 되묻거나 율로 고정됨 →
# 묶음은 설명에 적힌 그 양일 때만, 같은 주제의 다른 양이면 none (율 묶음 desc 에 '건수 아님').
# 기준 보기에 '다른 양(other)'을 더하는 것도 시험했으나 맞는 기준의 확신도를 떨어뜨려
# (세대 0.88→0.57, 외국인 비율 0.92→0.55) 되묻기가 늘어 뺐다 — 묶음 단계에서 걸러지면 충분
GROUP_Q = (
    "A Korean population-statistics chatbot. Some statistics are counted in several different "
    "ways, so the same words can mean different numbers. Does the new message ask for a value of "
    "one of these statistics? Choose the one it asks about. Choose none if it asks about none of "
    "them (other statistics, greetings, or a question that is not about a value). "
    "Each statistic is exactly the quantity its description says: if the message asks for a "
    "different quantity on the same topic (for example the plain number of events or people "
    "when the statistic is a rate), choose none."
)
OPTION_Q = (
    "The new message asks about '{name}'. Which way of counting does the user mean? "
    "Use the user's own words (and the conversation if the message is a reply to a question). "
    "If the words give no hint, choose the usual meaning marked (usual). "
    "Choose unclear only when the words point to a meaning that differs from the usual one "
    "but you cannot tell which."
)

# 인구로 나누는 비율 · 지수에서 분자 · 분모 인구를 어떤 기준으로 셀지 (12/09)
BASE_Q = (
    "Today is {today}. The new message asks for a ratio or index computed from population counts "
    "(for example the share of people aged 65+, an aging index, a dependency ratio, or a sex "
    "ratio). Which way of counting the population does the user mean? Use only the user's own "
    "words (and the conversation if the message is a reply to a question): words such as "
    "'인구총조사', '총조사', '센서스' point to the census; '장래추계', '추계', '전망', or a year "
    "after {year} point to the projection; '주민등록' points to the resident registration. "
    "Years up to {year} are past or present, not future. "
    "If the words give no hint, choose the usual meaning marked (usual)."
)


@dataclass
class Pick:
    group: dict[str, Any] | None = None  # 고른 묶음 (없으면 None)
    option: dict[str, Any] | None = None  # 고른 기준
    clarify: bool = False  # 사용자에게 되물을지
    trace: dict[str, Any] = field(default_factory=dict)
    # 인구로 나누는 비율 · 지수(option.population_base)일 때 분자 · 분모 인구의 기준
    # ('인구 수' 묶음의 기준 하나). 사용자 말에 단서가 없으면 그 묶음의 기본(주민등록인구) — 12/09
    base: dict[str, Any] | None = None

    def ask(self) -> dict[str, Any] | None:
        """되물을 말과 선택지 — 선택지마다 어떻게 세는지 (답 쓰기가 문장을 다듬는다)"""
        if not (self.clarify and self.group):
            return None
        return {
            "ask": self.group["ask"],
            "options": [f"{o['label']}: {o['how']}" for o in self.group["options"]],
        }

    def fixed_text(self) -> str | None:
        """조회 담당(Qwen)에게: 고른 기준을 바꾸지 말 것"""
        if not (self.group and self.option) or self.clarify:
            return None
        o = self.option
        text = (
            "## 정한 기준 (사용자 말에서 고름 — 바꾸지 말 것)\n"
            f"{self.group['name']} → {o['label']}: {o['how']}\n"
            f"엔진에 넘기는 문장에 '{o['label']}'를 그대로 넣는다. 다른 기준(예: "
            + ", ".join(x["label"] for x in self.group["options"] if x is not o)
            + ")으로 바꾸거나 빼지 않는다."
        )
        if b := self.base:
            text += (
                f"\n인구 기준 → {b['label']}: {b['how']}\n"
                f"엔진에 넘기는 문장에 '{b['label']} 기준'을 넣는다. "
                f"분자 · 분모의 인구를 이 기준으로 센다. {b['label']} 기준으로 공표된 값이 "
                f"있으면 그 값을, 없으면 {b['label']}로 계산한다. "
                "다른 조사(기준)의 공표 값으로 바꾸지 않는다."
            )
            if b.get("id") != "projection":
                text += " 올해 뒤의 미래 연도 값은 이 기준에 없으니 그때만 장래추계로 본다."
        return text


@cache
def registry() -> dict[str, Any]:
    with REGISTRY.open("rb") as f:
        return tomllib.load(f)


def _group(gid: str) -> dict[str, Any] | None:
    return next((g for g in registry()["groups"] if g["id"] == gid), None)


def _criteria_groups() -> dict[str, str]:
    out = {g["id"]: f"{g['name']} — {g['desc']}" for g in registry()["groups"]}
    out[NONE] = "None of these statistics (or not asking for a value)."
    return out


def _criteria_options(group: dict[str, Any]) -> dict[str, str]:
    out = {
        o["id"]: f"{o['label']}: {o['how']}" + (" (usual)" if o.get("default") else "")
        for o in group["options"]
    }
    out[UNCLEAR] = "The words suggest a meaning other than the usual one, but which one is unclear."
    return out


async def choose(state_text: str) -> Pick:
    """state_text: router.state_text(history, question) — 앞 대화와 지금 말 (되묻기 답도 읽게)"""
    try:
        got, model = await jev.choose(
            state_text, {"basis_group": {"instructions": GROUP_Q, "criteria": _criteria_groups()}}
        )
    except jev.JevUnavailable as e:
        logger.info("Jev 못 씀 → 용어 고르기 건너뜀: %s", e)
        return Pick(trace={"skipped": str(e)[:200]})
    g = got["basis_group"]
    trace: dict[str, Any] = {"model": model, "group": g.choice, "group_confidence": g.confidence}
    group = _group(g.choice)
    if group is None:
        return Pick(trace=trace)
    population_based = any(o.get("population_base") for o in group["options"])
    try:
        got2, base = await asyncio.gather(
            jev.choose(
                state_text,
                {
                    "basis_option": {
                        "instructions": OPTION_Q.format(name=group["name"]),
                        "criteria": _criteria_options(group),
                    }
                },
            ),
            _choose_base(state_text, trace) if population_based else _none(),
        )
        got2 = got2[0]
    except jev.JevUnavailable as e:  # 묶음은 알지만 기준을 못 고름 → 되묻지 않고 안내만
        trace["option_skipped"] = str(e)[:200]
        return Pick(group=group, trace=trace)
    o = got2["basis_option"]
    trace |= {"option": o.choice, "option_confidence": o.confidence}
    option = next((x for x in group["options"] if x["id"] == o.choice), None)
    low = o.confidence is not None and o.confidence < MIN_CONFIDENCE
    # unclear 이거나 확신이 낮으면 되묻는다 (12/06 결정)
    clarify = option is None or low
    if low:
        trace["low_confidence"] = True
    if not (option and option.get("population_base")):
        base = None
    return Pick(group=group, option=option, clarify=clarify, trace=trace, base=base)


async def _none() -> None:
    return None


async def _choose_base(state_text: str, trace: dict[str, Any]) -> dict[str, Any] | None:
    """인구로 나누는 비율 · 지수의 인구 기준: '인구 수' 묶음의 기준 가운데 사용자 말이 가리키는 것.

    단서가 없거나 모르겠으면(unclear · 낮은 확신 · Jev 못 씀) 그 묶음의 기본(주민등록인구)으로 둔다.
    되묻지 않는다 — 비율을 물은 사용자에게 인구 기준까지 되물으면 되묻기만 늘기 때문이다.
    시스템의 인구 기본과 같은 기준으로 세어, '서울 인구'와 '서울 고령인구 비율'이 같은 인구에서
    나오게 하려는 것이다 (12/09 세진: 비율이 인구총조사 공표 지수로 가던 것).
    """
    group = _group("population")
    if group is None:
        return None
    default = next((o for o in group["options"] if o.get("default")), None)
    try:
        got, _ = await jev.choose(
            state_text,
            {
                "basis_base": {
                    "instructions": BASE_Q.format(
                        today=date.today().isoformat(), year=date.today().year
                    ),
                    "criteria": _criteria_options(group),
                }
            },
        )
    except jev.JevUnavailable as e:
        trace["base_skipped"] = str(e)[:200]
        return default
    c = got["basis_base"]
    trace |= {"base": c.choice, "base_confidence": c.confidence}
    picked = next((o for o in group["options"] if o["id"] == c.choice), None)
    low = c.confidence is not None and c.confidence < MIN_CONFIDENCE
    return default if picked is None or low else picked


# ── 셈 기준 안내 ───────────────────────────────────────────────────────


def tables_used(engine_states: dict[str, Any]) -> list[str]:
    """엔진이 값을 읽은 표 (칸 고르기 결과, 없으면 계획의 표). 순서 유지 · 중복 없음"""
    out: list[str] = []
    for st in engine_states.values():
        found = ((st or {}).get("cells") or {}).get("found") or {}
        ids = [f.get("table") for f in found.values() if isinstance(f, dict)]
        if not ids:
            ids = [v.get("table") for v in ((st or {}).get("plan") or {}).get("values") or []]
        out += [t for t in ids if t and t not in out]
    return out


def _batchim(word: str) -> int | None:
    """마지막 한글 글자의 받침 (괄호 안은 건너뜀). 0 = 없음, 8 = ㄹ, None = 한글 없음"""
    for ch in reversed(word.split("(")[0].strip()):
        if "가" <= ch <= "힣":
            return (ord(ch) - 0xAC00) % 28
    return None


def _eun(word: str) -> str:
    return word + ("는" if _batchim(word) == 0 else "은")


def _ro(word: str) -> str:
    b = _batchim(word)
    return word + ("로" if b in (0, 8, None) else "으로")


async def surveys_used(engine_states: dict[str, Any]) -> tuple[list[str], list[str]]:
    """→ (값을 읽은 표, 그 표들의 조사 이름 — 조사 이름을 아는 것만, 순서 유지)"""
    used = tables_used(engine_states)
    metas = await asyncio.gather(*(asyncio.to_thread(tables.meta, t) for t in used))
    seen: list[str] = []
    for m in metas:
        s = (m or {}).get("survey")
        if s and s not in seen:
            seen.append(s)
    return used, seen


async def note(pick: Pick, engine_states: dict[str, Any]) -> tuple[str | None, dict[str, Any]]:
    """답 끝에 붙일 셈 기준 안내 (없으면 None) + 기록.

    기록의 mismatch: 정한 기준의 조사(option.survey)와 값이 나온 조사가 다름 — 엔진이 다른 조사의
    표를 골랐다. 막지 않고(흔들림은 규정하지 않음, 12/06) 답 · 안내에서 값이 나온 조사대로 밝힌다.
    """
    used, seen = await surveys_used(engine_states)
    surveys = registry().get("surveys") or {}
    chosen = pick.group and pick.option and not pick.clarify
    want = (pick.option or {}).get("survey") if chosen else None
    mismatch = bool(want and seen and want not in seen)
    lines = []
    # 묶음은 알지만 기준을 정하지 않고 엔진에 맡긴 턴(되묻기 미룸): 값이 나온 조사로 어느 기준인지
    # 알아내 '값은 이 기준'으로 밝히고 다른 기준을 주석으로 단다 (12/07: 먼저 답, 다른 기준은 주석)
    if pick.group and not chosen and seen:
        inferred = next(
            (o for o in pick.group["options"] if o.get("survey") and o["survey"] in seen), None
        )
        if inferred:
            pick = Pick(group=pick.group, option=inferred, trace=pick.trace)
            chosen, want = True, inferred["survey"]
    if chosen and mismatch:
        got = ", ".join(surveys[s]["label"] if s in surveys else s for s in seen)
        lines.append(
            f"{_ro(pick.option['label'])} 찾았지만 값은 {got}에서 나왔습니다. "
            f"위 값은 {pick.option['label']} 기준이 아닙니다."
        )
    elif chosen:
        lines.append(
            f"{_eun(pick.group['name'])} {_ro(pick.option['label'])} 보았습니다 — "
            f"{pick.option['how']}."
        )
    base_survey = (pick.base or {}).get("survey") if chosen else None
    if base_survey and seen:
        b = pick.base
        # 다른 인구 기준의 표도 섞였으면 (분자 · 분모를 다른 조사에서 읽음) 그대로 밝힌다
        pop = _group("population") or {}
        others = [
            o["survey"]
            for o in pop.get("options") or []
            if o.get("survey") in seen and o["survey"] != base_survey
        ]
        if base_survey in seen and others:
            got = ", ".join(surveys[s]["label"] if s in surveys else s for s in others)
            lines.append(
                f"인구를 {_ro(b['label'])} 세려 했지만 일부 값은 {got}에서 나왔습니다. "
                "기준이 다른 인구가 섞인 값입니다."
            )
            mismatch = True
        elif base_survey in seen:
            lines.append(f"인구는 {_ro(b['label'])} 셌습니다 — {b['how']}.")
        else:
            got = ", ".join(surveys[s]["label"] if s in surveys else s for s in seen)
            lines.append(
                f"인구를 {_ro(b['label'])} 세려 했지만 값은 {got}에서 나왔습니다. "
                f"위 값은 {b['label']} 기준이 아닙니다."
            )
            mismatch = True
    for s in seen:  # 고른 기준의 설명과 겹치는 조사 설명은 빼고
        if s in surveys and s not in (want, base_survey):
            lines.append(f"{surveys[s]['label']}: {surveys[s]['how']}.")
    # 장래추계는 실제 집계 값이 아님을 밝히고, 과거 집계 값을 볼 방법을 안내한다.
    proj = [x for x in seen if "추계" in x]
    if proj:
        for x in proj:
            if x not in surveys:
                lines.append(f"{x}: 가정을 두고 추정한 값입니다. 실제로 센 값이 아닙니다.")
        lines.append(
            "지금까지의 실제 값은 지난 연도로 물어보시면 "
            "실제로 집계 · 조사한 통계표로 볼 수 있습니다."
        )
    if chosen:
        others = [o for o in pick.group["options"] if o is not pick.option]
        if others:
            lines.append(
                "다른 기준으로 세면 값이 다릅니다 — "
                + " / ".join(f"{o['label']}: {o['how']}" for o in others)
                + "."
            )
    elif any(s in surveys for s in seen):
        lines.append("같은 내용도 어느 통계로 세느냐에 따라 값이 다를 수 있습니다.")
    record = {"tables": used, "surveys": seen, "mismatch": mismatch}
    if pick.base:
        record["base"] = pick.base["id"]
    if not lines:
        return None, record
    return "※ 셈 기준\n" + "\n".join(f"- {x}" for x in lines), record
