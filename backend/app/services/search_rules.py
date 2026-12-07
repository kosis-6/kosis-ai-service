"""검색 점수의 글자 규칙 끄개 (12/04 재설계 검증).

검색 순위에 글자 모양으로 뜻을 판단해 가산 · 감점하는 규칙들이 있다 (docs/기존검색코드_검증).
기본값은 모두 켬 — 옛 경로(/ask)는 그대로 돈다. 재설계 검색 노드(askflow)는 모두 끄고 쓴다.
규칙마다 따로 켜고 끌 수 있어, 규칙 하나하나가 실제로 도움이 되는지 잴 수 있다.
"""

from contextlib import contextmanager
from contextvars import ContextVar

RULES = (
    "survey_population",  # 특정 조사 2개를 낱말 없으면 내림 (−0.10)
    "subset_modifiers",  # 초혼 · 재혼 · 쌍태아 · 발생기준 · 북한 낱말 없으면 내림 (−0.03)
    "recency",  # 과거를 묻지 않으면 최신 표 올림 · 오래된 표 내림
    "cycle",  # 월 · 분기 · 반기 낱말이면 그 주기 표 올림
    "ground_conditions",  # LLM이 준 분류 · 항목을 정규식으로 지움
    "check_special",  # 검사 특례: 이동 표 지역 단위 · 여성 전용 표 · 미성년자녀
    "dictionary",  # 검사 실패를 사전 동의어로 통과시킴
    "synonym_expansion",  # 검색어에 일상어 사전 동의어를 펼쳐 붙임 (synonyms.keyword_text)
    "defined_axes",  # 사전 파일(band_words) 정의어의 축 이름을 덧붙임
    "duration_words",  # 결혼 기간 · 혼인 지속 기간 문장이면 검색어를 덧붙임
    "our_place",  # '우리 지역' 말이면 시도 표 되묻기 강제
)

_off: ContextVar[frozenset[str]] = ContextVar("search_rules_off", default=frozenset())


def on(rule: str) -> bool:
    return rule not in _off.get()


@contextmanager
def disabled(rules=RULES):
    """with disabled(): ... 안에서만 규칙을 끈다 (다른 요청 · 옛 경로에는 영향 없음)"""
    token = _off.set(frozenset(rules))
    try:
        yield
    finally:
        _off.reset(token)
