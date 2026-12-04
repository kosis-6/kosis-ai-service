"""조건을 통계 조회에 사용할 지표별 질문으로 구성한다."""

from __future__ import annotations

from app.services import qa
from app.services.ask import conditions as ask_conditions
from app.services.ask.answers import turn_answer
from app.services.ask.followups import turn_inheritance, turn_measure_changes
from app.services.ask.turns import turn_request_kinds
from app.services.statistics import indicators


def measure_questions(conditions: dict) -> list[tuple[str, str]]:
    """여러 지표의 답 → [(지표, 그 지표만 묻는 문장)]. 표에서 계산한 지표가 하나라도 있을 때만
    (사전 지표만이면 qa.compute 가 지표마다 계산한다).
    조건을 남기지 않은 지표는 답 전체의 조건으로 묻는다"""
    measures = conditions.get("measure_conditions") or {}
    names = conditions.get("indicators") or list(measures)
    if len(names) < 2 or not any(m.get("dynamic_spec") for m in measures.values()):
        return []
    clean = {"term": None, "indicators": None, "measure_conditions": None, "dynamic_spec": None}
    asks = []
    for name in names:
        measure = {**measures.get(name, conditions), **clean, "indicator": name}
        recent = (measure.get("asked") or {}).get("recent")
        if measure.get("type") == "trend" and recent and not measure.get("end_year"):
            # 자료의 마지막 해를 기준으로 각 표에서 기간을 정한다. 앞 답의 연도는 쓰지 않는다.
            text = turn_inheritance.inherited_question({**measure, "year": None})
            asks.append((name, f"최근 {recent}년 {text} 추이"))
        elif measure.get("type") == "rank":
            asks.append((name, rank_question(measure)))
        elif measure.get("type") == "composition":
            asks.append((name, f"{turn_inheritance.inherited_question(measure)} 구성비"))
        else:
            asks.append((name, turn_inheritance.inherited_question(measure)))
    return asks


def rank_question(m: dict) -> str:
    """순위로 물은 지표를 그 지표만 다시 묻는 말 ('2024년 시도별 출생아 수 상위 3곳').
    지역 목록이 아니라 단위 · 범위 · 순서가 질문의 모양이다"""
    scope = m.get("within") or m.get("sido") or ""
    order = "하위" if m.get("ascending") else "상위"
    tail = "낮은 순으로 순위" if m.get("ascending") else "순위"
    if top := m.get("top"):
        tail = f"{order} {top}곳"
    what = turn_measure_changes._with_demographics(m.get("term") or m.get("indicator") or "", m)
    level = f"{m.get('level') or '시도'}별"
    return " ".join(p for p in (ask_conditions.period_text(m), scope, level, what, tail) if p)


def lost_measures(conditions: dict) -> list[str]:
    """지표마다 남긴 표 계산 중 qa.compute 가 함께 다시 하지 못하는 지표. 칸 여러 개를 더한 계산
    (parts_op)이나 바뀐 조건에 맞지 않는 계산은 사전 지표도 아니면 그 지표만 빠진 답이 된다"""
    return [
        name
        for name, m in (conditions.get("measure_conditions") or {}).items()
        if m.get("dynamic_spec")
        and not qa._dynamic_fits(m)
        and not indicators.spec(m.get("indicator") or "")
    ]


async def _measures_apart(question: str, asks: list, state: dict, user_id: int | None) -> dict:
    """지표마다 바뀐 조건으로 다시 찾아 계산한다. 한 문장으로 다시 찾으면 지표를 다시 나눠야
    하는데 그 나눔이 늘 같지 않다"""
    searched = " 그리고 ".join(asked for _, asked in asks)
    res, _, _ = await turn_answer._separate_measures(searched, asks, state, user_id)
    res.update(question=question, search_question=searched)
    return res


def _change(changes: dict) -> dict:
    """이어 묻기 규칙이 잡은 조건 변경 (차트 · 모호함 없음)"""
    return {
        "request_type": turn_request_kinds.CHANGE,
        "changes": changes,
        "chart": None,
        "unclear": None,
    }
