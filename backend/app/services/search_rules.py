from contextlib import contextmanager
from contextvars import ContextVar

RULES = (
    "survey_population",
    "subset_modifiers",
    "recency",
    "cycle",
    "ground_conditions",
    "check_special",
    "dictionary",
    "synonym_expansion",
    "defined_axes",
    "duration_words",
    "our_place",
)

_off: ContextVar[frozenset[str]] = ContextVar("search_rules_off", default=frozenset())


def on(rule: str) -> bool:
    return rule not in _off.get()


@contextmanager
def disabled(rules=RULES):
    """with disabled(): ... 안에서만 규칙을 끈다 (다른 요청 · 옛 경로에는 영향 없음)."""
    token = _off.set(frozenset(rules))
    try:
        yield
    finally:
        _off.reset(token)
