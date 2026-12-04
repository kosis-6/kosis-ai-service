import re
from dataclasses import dataclass, field
from importlib import import_module
from typing import Any

from scripts.evaluation import devset_conditions, devset_numbers

ANSWER, CLARIFY, REFUSE = "답변", "되묻기", "답변 불가"


# 대안 답변: 조건 하나를 가까운 것으로 바꿔 값을 줌 (docs/clarify_refusal_spec_2026-11-27.md)
ALTERNATIVE = "대안 답변"


# 응답이 대안 답변임을 알리는 필드. 이름은 명세에서 아직 미정이라 후보를 모두 본다.
# 필드가 없으면 첫 문단에서 바꾼 조건을 밝혔는지(CHANGE_TOLD)로 판정한다.
ALTERNATIVE_FIELDS = ("changed_condition", "alternative_answer")


CHANGE_TOLD = re.compile(
    r"없어|없으므로|없어서|없습니다|대신|가장\s*가까운|(?:으로|로)\s*답(?:합니다|변)"
    r"|까지만\s*(?:집계|있)|따로\s*(?:집계|볼\s*수)|함께\s*집계|각각"
)


CLARIFY_STATUSES = {"unclear", "ambiguous_region", "missing_region", "missing_year"}


REFUSAL_GROUPS = {
    "out_of_range": "없는 연도",
    "region_not_in_year": "그해에 없던 지역",
    "no_region_level": "없는 지역 단위",
    "band_mismatch": "맞는 구간 없음",
    "missing_data": "값이 비어 있음",
    "no_joint_table": "함께 집계한 통계 없음",
    "partial_match": "조건을 모두 만족하는 표 없음",
    "out_of_scope": "범위 밖 주제",
    "causal_question": "원인·예측·평가 질문",
    "prediction_question": "원인·예측·평가 질문",
    "not_statistics": "통계 질문이 아님",
    "chat": "통계 질문이 아님",
    "not_collected_item": "집계되지 않는 값",  # 파생값(평균의 평균 · 코호트 출산율 등). 11/24 추가
}


REFUSAL_TYPES = REFUSAL_GROUPS | {
    "unknown_indicator": "범위 밖 주제",
    "not_supported_question": "범위 밖 주제",
}


OLD_REFUSAL_NAMES = {"원인·예측 질문": "원인·예측·평가 질문"}


def golden_refusal_type(label: str) -> str:
    m = re.search(r"\(([a-z_]+)\)\s*$", label or "")
    if m and m[1] in REFUSAL_GROUPS:
        return REFUSAL_GROUPS[m[1]]
    name = (label or "").strip()
    return OLD_REFUSAL_NAMES.get(name, name)


SEARCH_REFUSALS = ("out_of_scope", "not_statistics")


def action_of(res: dict) -> str:
    status = res.get("status")
    result = res.get("result") or {}
    if status == "ok" and any(res.get(k) or result.get(k) for k in ALTERNATIVE_FIELDS):
        return ALTERNATIVE
    if res.get("clarification") or status in CLARIFY_STATUSES:
        return CLARIFY
    tables = res.get("tables") or {}
    if status == "tables" and tables.get("clarify"):
        return CLARIFY
    if status == "ok":
        return ANSWER
    suggestion = result.get("suggestion") or {}
    if (
        status == "out_of_range"
        and suggestion.get("status") == "ok"
        and not result.get("sub_future")
    ):
        return ANSWER
    return REFUSE


def action_error(expected: str, actual: str) -> str:
    if expected == actual:
        return ""
    if expected == CLARIFY:
        return "되묻기 누락"
    if actual == CLARIFY:
        return "불필요한 되묻기"
    if expected == ALTERNATIVE:
        return "바꾼 조건 안 밝힘" if actual == ANSWER else "대안 답변 누락"
    if actual == ALTERNATIVE:
        return "불필요한 대안 답변"
    return "그 외"


def change_told(res: dict) -> bool:
    """첫 문단에서 무엇을 바꿨는지 밝혔는가 (대안 답변 규칙 1)"""
    return bool(CHANGE_TOLD.search(devset_conditions.lead(res)))


def golden_condition(cell: str) -> str:
    """정답 조건에서 '바꾼 조건:' 줄을 뺀다 (그 줄의 원래 연도 · 지역을 정답으로 읽지 않게)"""
    return "\n".join(line for line in cell.splitlines() if not line.strip().startswith("바꾼 조건"))


def claim_sentences(answer: str) -> list[str]:
    return [
        s.strip() for s in re.split(r"(?<=[.!?。])\s+|\n", answer) if devset_numbers.CLAIM.search(s)
    ]


@dataclass
class Grade:
    id: str
    set_name: str
    expected: str
    actual: str
    action_error: str = ""
    number: str = ""
    condition: str = ""
    source: str = ""
    refusal: str = ""
    hallucination: int = 0
    correct: str = "X"
    reason: str = ""
    details: dict[str, Any] = field(default_factory=dict)


SETS = {"D": "개발셋", "T": "테스트셋", "N": "신규 테스트셋", "M": "멀티턴 골든셋"}


def grade(row: dict[str, str], first: dict, final: dict | None = None) -> Grade:
    final = final or first
    expected = row["기대 행동"]
    actual = action_of(first)
    if expected == ALTERNATIVE and actual == ANSWER and change_told(first):
        actual = ALTERNATIVE  # 전용 필드가 생기기 전까지는 문장으로 판정
    g = Grade(
        id=row["문항 ID"],
        set_name=SETS.get(row["문항 ID"][:1], ""),
        expected=expected,
        actual=actual,
        action_error=action_error(expected, actual),
    )
    g.details["status"] = final.get("status")
    g.hallucination = len(halluc := devset_numbers.hallucinated_numbers(final, row.get("질문", "")))
    g.details["환각 숫자"] = halluc
    g.details["환각 문장 후보"] = claims = claim_sentences(final.get("answer") or "")

    if expected == REFUSE:
        return _grade_refusal(g, row, final)

    answered = action_of(final) in (ANSWER, ALTERNATIVE)
    text = final.get("answer") or ""
    exp = devset_numbers.expected_numbers(row["질문 종류"], row["정답 수치"])
    if expected == ALTERNATIVE and not row["질문 종류"]:
        exp = devset_numbers.alternative_numbers(row["정답 수치"])
    if row["질문 종류"] == "비교" and devset_numbers.only_ratio_asked(row.get("질문", "")):
        exp = [e for e in exp if e.label != "차이"]
    nums = devset_numbers.numbers(text)
    found = {e.label: devset_numbers.find_number(e, nums, text) for e in exp}
    for alt in devset_numbers.allowed_answers(row["정답 수치"]):
        alt_exp = devset_numbers.expected_numbers(row["질문 종류"], alt)
        if expected == ALTERNATIVE and not row["질문 종류"]:
            alt_exp = devset_numbers.alternative_numbers(alt)
        alt_found = {e.label: devset_numbers.find_number(e, nums, text) for e in alt_exp}
        if alt_exp and all(alt_found.values()) and not all(found.values()):
            exp, found = alt_exp, alt_found
            g.details["허용 정답"] = alt
    if row["질문 종류"] == "순위":
        found["순서"] = devset_numbers.ranks_in_order(
            devset_numbers.rank_names(row["정답 수치"]), text
        )
    computed: list[float] = []
    devset_numbers._leaf_numbers(final.get("result"), computed)
    in_result = all(
        any(abs(abs(e.num.value) - abs(c)) <= max(e.num.tol, 1e-9) + 1e-9 for c in computed)
        or any(abs(abs(e.num.value) - abs(c) * 100) <= e.num.tol for c in computed)
        for e in exp
    )
    g.details["맞아야 하는 숫자"] = {e.label: e.num.raw for e in exp}
    g.details["찾은 숫자"] = found
    g.number = "O" if answered and exp and all(found.values()) else "X"

    cond = golden_condition(row["정답 조건"])
    if (alt := g.details.get("허용 정답")) and devset_conditions.golden_years(alt):
        lo, hi = devset_conditions.golden_years(alt)
        cond = devset_conditions.YEAR.sub("", cond) + (f", {lo}" if lo == hi else f", {lo}~{hi}")
    cond_wrong = devset_conditions.check_conditions(cond, final) if answered else ["답하지 않음"]
    g.details["조건 차이"] = cond_wrong
    g.condition = "X" if cond_wrong else "O"

    missing, table_issue = (
        devset_conditions.check_sources(row["정답 표"], final) if answered else (["출처 없음"], [])
    )
    g.details["빠진 출처"] = missing
    g.details["표 차이"] = table_issue
    if table_issue and g.number == "O" and g.condition == "O":
        g.details["표 차이"] = [f"{t} (숫자가 맞아 인정)" for t in table_issue]
        table_issue = []
    g.source = "X" if missing or table_issue else "O"

    ok = not g.action_error and g.number == "O" and g.condition == "O" and g.source == "O"
    g.correct = "O" if ok else "X"
    if not ok:
        g.reason = devset_numbers._first_wrong(
            g, answered, table_issue, cond_wrong, in_result, claims
        )
    if expected == ALTERNATIVE:
        g.details["바꾼 조건 밝힘"] = told = change_told(final)
        if ok and not told:
            g.correct, g.reason = "X", "요약 (바꾼 조건 안 밝힘)"
    return g


def _grade_refusal(g: Grade, row: dict[str, str], res: dict) -> Grade:
    status = res.get("status")
    tables = res.get("tables") or {}
    if status == "tables" and tables.get("status") in SEARCH_REFUSALS:
        status = tables["status"]
        g.details["거절 근거"] = tables.get("reason") or "(기록 없음)"
    g.details["안내 틀 ID"] = status
    want = golden_refusal_type(row.get("답변 불가 유형", ""))
    got = REFUSAL_TYPES.get(status or "", "")
    g.details["불가 유형"] = got or f"(정하지 못함: {status})"
    result = res.get("result") or {}
    alternative = bool(
        result.get("available_years")
        or result.get("suggestion")
        or result.get("alternative")
        or tables.get("recommendations")
        or re.search(r"대신|볼 수 있|확인할 수 있|해 주세요", res.get("answer") or "")
    )
    if g.action_error:
        g.refusal, g.reason = "", f"행동 ({g.action_error})"
    elif got != want:
        g.refusal, g.reason = "유형 오류", "행동 (불가 유형 오류)"
    elif not alternative:
        g.refusal, g.reason = "대안 없음", "요약 (대안 없음)"
    else:
        g.refusal = "O"
    g.correct = "O" if g.refusal == "O" else "X"
    return g


_MOVED = {
    "Expect": "scripts.evaluation.devset_numbers",
    "check_conditions": "scripts.evaluation.devset_conditions",
    "expected_numbers": "scripts.evaluation.devset_numbers",
    "find_number": "scripts.evaluation.devset_numbers",
    "golden_sex": "scripts.evaluation.devset_conditions",
    "golden_years": "scripts.evaluation.devset_conditions",
    "hallucinated_numbers": "scripts.evaluation.devset_numbers",
    "numbers": "scripts.evaluation.devset_numbers",
    "only_ratio_asked": "scripts.evaluation.devset_numbers",
    "ranks_in_order": "scripts.evaluation.devset_numbers",
    "same_number": "scripts.evaluation.devset_numbers",
}


def __getattr__(name):
    if path := _MOVED.get(name):
        return getattr(import_module(path), name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
