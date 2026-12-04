"""남녀·성별 표현을 표의 분류 및 집계 기준으로 바꾼다."""

from __future__ import annotations

import re

from app.services import qa
from app.services.table_binding.dynamic import dynamic_schema
from app.services.table_binding.dynamic.columns import dynamic_labels, dynamic_selection

SEX_TAIL = re.compile(r"^(?P<head>.+?)\s*[_\-]\s*(?P<sex>[^_\-]+)$")


def _sex_split(d: dynamic_schema.Dim, codes: list[str]) -> tuple[str, dict[str, str]] | None:
    """칸들이 한 값의 칸과 그 남녀 칸뿐인지 본다.

    '기대수명'과 '기대수명 - 남', '기대수명 - 여'를 더하면 같은 값을 두 번 센다.

    Returns:
        그 값의 칸과 성별마다의 칸. 그런 칸들이 아니면 None.
    """
    if len(codes) != 3:
        return None
    plain, sexes, heads = [], {}, set()
    for c in codes:
        head, sex = _sex_tail(d.codes[c])
        if sex is None:
            plain.append(c)
        else:
            sexes[sex] = c
            heads.add(head)
    if len(plain) != 1 or len(sexes) != 2 or heads != {dynamic_schema._norm(d.codes[plain[0]])}:
        return None
    return plain[0], sexes


def _sex_tail(label: str) -> tuple[str, str | None]:
    """칸 이름에서 끝의 성별을 나눈다.

    Returns:
        (이름, 성별). 끝이 성별이 아니면 성별은 None.
    """
    m = SEX_TAIL.match(label.strip())
    sex = next(
        (
            s
            for s, names in dynamic_schema.SEX_NAMES.items()
            if m and dynamic_schema._norm(m["sex"]) in names
        ),
        None,
    )
    return (
        (dynamic_schema._norm(m["head"]), sex) if m and sex else (dynamic_schema._norm(label), None)
    )


def _both_sexes_compared(question: str, parsed: dict) -> bool:
    """남녀를 견주는 질문인가 ('여자가 남자보다 몇 년 길어' · '남녀 차이').

    지역 둘을 견주는 질문의 '남녀'는 견줄 대상이 아니다.
    """
    return (
        dynamic_selection._multi_op(question) == "compare"
        and bool(qa.SEX_SPLIT.search(question))
        and len(parsed.get("regions") or []) <= 1
    )


def _sex_split_cells(
    question: str, dims: list[dynamic_schema.Dim], skip: set[int], tbl_nm: str
) -> tuple[int, str, dict[str, str]] | None:
    """질문 낱말이 가리킨 칸들이 한 값과 그 남 · 여 칸이면 (분류, 그 값의 칸, 남 · 여 칸)."""
    if (found := dynamic_labels._category_words(question, dims, skip, tbl_nm)) is None:
        return None
    no, codes, _ = found
    d = next(x for x in dims if x.no == no)
    split = _sex_split(d, list(codes))
    return (no, *split) if split else None


def _as_word(word: str, name: str) -> bool:
    """칸 이름에 낱말이 그대로 있는지 본다.

    '미혼→혼인 변화'에는 '혼인'이 있고, '외국인근로자'에는 '외국인'이 낱말로 있지 않다.
    """
    return word in {
        dynamic_schema._norm(part) for part in re.split(r"[^0-9A-Za-z가-힣]+", name) if part
    }
