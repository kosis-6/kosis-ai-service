"""인사이트 보고서 (통합판 exp/integrated-1206): 주제 → 인사이트(근거) → 정리

  1. 칸 모으기 · 인사이트 후보 계산 (코드, services/insights) — 숫자와 문장은 여기서만
  2. 주제 · 고르기 · 정리 (Sonnet, 못 쓰면 Qwen) — 숫자 없이 후보 id 만 고르고 잇는다
  3. 검사 (코드): 숫자 · 금지 표현 · 없는 id. 걸리면 이유를 붙여 한 번 다시, 그래도면 코드 정리

의견 · 원인 · 전망은 쓰지 않는다. 주제가 판단 · 주장(claim)일 때만 뒷받침 · 반대 인사이트를 나눈다.
"""

from __future__ import annotations

import json
import logging
import os
import re
from typing import Any

from app.askflow import llm
from app.prompts import insight_report as prompt
from app.services import insights

logger = logging.getLogger(__name__)

MODEL = os.environ.get("ASKFLOW_CLAUDE_MODEL") or llm.CLAUDE_MODEL
MAX_TOKENS = 3000
MAX_CANDIDATES = 40  # LLM 에 보여 줄 후보 수 (점수 순)
PICK_MIN, PICK_MAX = 3, 6
NUMBER = re.compile(r"\d[\d,]*(?:\.\d+)?")
BANNED = (
    "때문",
    "원인",
    "영향",
    "예상",
    "전망",
    "될 것",
    "필요",
    "대비해",
    "마련",
    "해야",
    "크게",
    "급격",
    "상당",
    "심각",
)
LIMITS = [
    "이 보고서는 대화에서 조회한 통계 값끼리의 비교만 정리하며, 값이 달라진 원인은 판단하지"
    " 않습니다.",
    "인사이트 문장의 숫자는 조회 결과로 코드가 계산했습니다. 서로 다른 통계표의 값은 작성 기관 ·"
    " 기준이 다를 수 있습니다.",
]


def _texts(out: dict) -> list[str]:
    w = out.get("wrapup") or {}
    lines = [out.get("topic") or "", out.get("intro") or ""]
    lines += [p.get("why") or "" for p in out.get("picked") or []]
    for key in ("summary", "supports", "against"):
        lines += [x.get("text") or "" for x in w.get(key) or []]
    return lines + [str(m) for m in w.get("missing") or []]


def check(out: dict, cands: dict[str, dict], allowed: str) -> list[str]:
    """LLM 출력의 문제 (없으면 빈 목록). allowed: 숫자를 써도 되는 글 (주제 · 질문)"""
    problems = []
    picked = [p.get("id") for p in out.get("picked") or []]
    if not picked:
        problems.append("picked 가 비었습니다. 후보에서 3~6개를 고르세요.")
    if bad := [i for i in picked if i not in cands]:
        problems.append(f"candidates 에 없는 id {bad} 를 골랐습니다.")
    w = out.get("wrapup") or {}
    for key in ("summary", "supports", "against"):
        for x in w.get(key) or []:
            if stray := [r for r in x.get("refs") or [] if r not in picked]:
                problems.append(f"{key} 의 refs {stray} 는 picked 에 없습니다.")
    if out.get("topic_kind") != "claim" and (w.get("supports") or w.get("against")):
        problems.append("topic_kind 가 question 이면 supports · against 는 빈 목록입니다.")
    for text in _texts(out):
        nums = [n for n in NUMBER.findall(text) if n not in allowed]
        if nums:
            problems.append(
                f"숫자 {nums} 를 썼습니다 ('{text[:40]}'). 숫자는 후보 문장에만 있습니다."
            )
        if words := [b for b in BANNED if b in text]:
            problems.append(f"쓰지 않는 표현 {words} ('{text[:40]}').")
    return problems


def _fallback(topic: str | None, cands: list[dict]) -> dict:
    """LLM 을 못 쓰거나 두 번 다 검사에 걸림: 점수 순 후보로 코드가 정리한다"""
    picked = cands[:PICK_MAX]
    return {
        "topic": topic or "대화에서 조회한 통계 정리",
        "topic_kind": "question",
        "intro": "대화에서 조회한 통계에서 코드가 계산한 비교 결과를 정리했습니다.",
        "picked": [{"id": c["id"], "why": ""} for c in picked],
        "wrapup": {"summary": [], "supports": [], "against": [], "missing": []},
    }


async def _ask(system: str, user: str) -> tuple[dict, str]:
    if llm._claude_ready():  # noqa: SLF001
        try:
            text = await llm._call_claude(system, user, prompt.SCHEMA, "low", MAX_TOKENS)  # noqa: SLF001
            return llm.parse_json(text), MODEL
        except Exception as e:  # noqa: BLE001 — 연결 · 거절 · JSON 아님 모두 Qwen 으로
            logger.warning("인사이트 보고서 Sonnet 실패 → Qwen: %s", e)
    res = await llm.chat_json(system, user, prompt.SCHEMA, max_tokens=MAX_TOKENS)
    return res.data, f"{res.model} (Sonnet 못 씀)"


def _data_tables(lookups: list[dict]) -> list[dict]:
    """보고서 끝의 근거 자료: 조회마다 질문 · 결과 이름 · 칸"""
    out = []
    for lk in lookups:
        for r in lk.get("results") or []:
            out.append(
                {
                    "lookup": lk.get("id"),
                    "question": lk.get("restated") or lk.get("input"),
                    "label": r.get("label"),
                    "unit": r.get("unit"),
                    "cells": [
                        {"ref": c.get("ref"), "where": c.get("where"), "text": c.get("text")}
                        for c in r.get("cells") or []
                    ],
                    "more": r.get("more") or 0,
                }
            )
    return out


async def write(
    lookups: list[dict[str, Any]],
    questions: list[str],
    topic: str | None = None,
) -> dict[str, Any]:
    """보고서 content. lookups: 통합판 query_statistics 관찰(엔진 result 모양 + id · 칸 ref)

    topic: 사용자가 말한 주제 (없으면 LLM 이 제안)
    """
    facts = insights.facts_of(lookups)
    all_cands = insights.candidates(facts)
    if not all_cands:
        raise ValueError("비교할 수 있는 결과가 없어 인사이트를 만들지 못했습니다")
    shown = all_cands[:MAX_CANDIDATES]
    by_id = {c["id"]: c for c in shown}
    allowed = " ".join([topic or "", *questions])
    user = json.dumps(
        {
            "topic_given": topic,
            "questions": questions,
            "candidates": [
                {"id": c["id"], "kind": c["kind"], "statement": c["statement"]} for c in shown
            ],
        },
        ensure_ascii=False,
    )
    messages_user = user
    out, how, warnings = None, "fallback", []
    for attempt in range(2):
        try:
            got, how = await _ask(prompt.SYSTEM, messages_user)
        except Exception as e:  # noqa: BLE001
            logger.warning("인사이트 보고서 LLM 실패: %s", e)
            warnings.append("자동 정리를 만들지 못해 계산된 비교 결과를 점수 순으로 실었습니다.")
            break
        problems = check(got, by_id, allowed)
        if not problems:
            out = got
            break
        logger.info("인사이트 보고서 검사 %d회차: %s", attempt + 1, problems)
        messages_user = (
            user
            + "\n\n## 앞의 출력\n"
            + json.dumps(got, ensure_ascii=False)
            + "\n\n"
            + prompt.RETRY.format(problems="\n".join(f"- {p}" for p in problems))
        )
    else:
        warnings.append(
            "자동 정리가 검사를 통과하지 못해 계산된 비교 결과를 점수 순으로 실었습니다."
        )
    if out is None:
        out, how = _fallback(topic, shown), "fallback"
    if topic:  # 사용자가 말한 주제는 그대로
        out["topic"] = topic
    picked = [p for p in out["picked"] if p.get("id") in by_id][:PICK_MAX]
    w = out.get("wrapup") or {}
    claim = out.get("topic_kind") == "claim"
    sources = list(dict.fromkeys(s for lk in lookups for s in lk.get("sources") or []))
    return {
        "kind": "insight",
        "topic": out["topic"],
        "topic_from": "user" if topic else "suggested",
        "topic_kind": "claim" if claim else "question",
        "intro": out.get("intro") or "",
        "insights": [
            {
                "id": p["id"],
                "kind": by_id[p["id"]]["kind"],
                "statement": by_id[p["id"]]["statement"],
                "why": p.get("why") or "",
                "refs": by_id[p["id"]]["refs"],
            }
            for p in picked
        ],
        "wrapup": {
            "summary": w.get("summary") or [],
            "supports": (w.get("supports") or []) if claim else [],
            "against": (w.get("against") or []) if claim else [],
            "missing": w.get("missing") or [],
        },
        "questions": questions,
        "data": _data_tables(lookups),
        "sources": sources,
        "limits": LIMITS,
        "candidates_total": len(all_cands),
        "generated_by": how,
        "warnings": warnings,
    }
