"""사전 지표에 반영된 조건과 남은 분류 표현을 찾는다."""

from __future__ import annotations

import re
from typing import Any

from app.services.statistics import indicators
from app.services.table_binding import binding, dict_binding


def _split_dims(tbl_id: str, result: dict, source: dict) -> dict[int, set[str]]:
    """구성 답이 항목으로 나눠 보인 표의 분류 번호.

    그 분류 전체를 가리키는 조건('연령대별')은 사전 답이 담은 것이다 ('연령대별 인구 구성비'를
    유소년 · 생산연령 · 고령 구성으로 냈으면 '연령대'는 쓰지 않은 칸이 아니다).
    """
    if not result.get("parts"):
        return {}
    from app.services.statistics import lookup
    from app.services.table_binding import dynamic_indicator as di

    if col := source.get("parts_dim"):
        no = lookup._dim_no(col)
        labels = {p.get("label") for p in result["parts"]}
        if groups := source.get("parts"):
            shown = {c for label, codes in groups.items() if label in labels for c in codes}
        else:
            codes = next((d.codes for d in di.schema(tbl_id)[0] if d.no == no), {})
            total = source.get("parts_total")
            shown = {c for c, name in codes.items() if name in labels and c != total}
        return {no: shown}

    dims, region_dim, _ = di.schema(tbl_id)
    if result.get("by") == "sex":
        found = (d for d in dims if d.no != region_dim and d.sex_codes())
    elif result.get("by") == "age":
        found = (d for d in dims if d.no not in (0, region_dim) and d.is_age() and d.total())
    else:
        return {}
    return {d.no: set() for d in [next(found, None)] if d is not None}


def _indicator_words(sp: dict, parsed: dict) -> list[str]:
    names = [sp.get("name"), *(sp.get("aliases") or [])]
    names = [dict_binding._norm(w) for w in names if w and len(dict_binding._norm(w)) >= 2]
    read = [dict_binding._norm(w) for w in (parsed.get("indicator"), parsed.get("term")) if w]
    return names + [w for w in read if len(w) >= 2 and not any(n in w and n != w for n in names)]


def _in_indicator(value: str, words: list[str]) -> bool:
    v = dict_binding._norm(value)
    if len(v) >= 3 and v.endswith("들"):
        v = v[:-1]
    return len(v) >= 2 and any(v in w or w in v for w in words)


def _ignored(
    b: binding.Binding,
    tbl_id: str,
    decided: dict[int, set[str]],
    words: list[str],
    split: dict[int, set[str]] | None = None,
) -> list[str]:
    from app.services.table_binding import dynamic_indicator as di

    names = {d.no: d.name for d in di.schema(tbl_id)[0]}
    split = split or {}
    out = []
    for x in b.bound:
        if x.dim is None or x.dim == 0:
            continue
        if x.by in ("forced", "total", "default", "region", "period"):
            continue
        if x.by == "dim" and x.dim in split:
            continue
        if x.codes and set(x.codes) <= split.get(x.dim, set()):
            continue
        if x.dim in decided:
            if x.by != "dim" and set(x.codes or []) <= decided[x.dim]:
                continue
            out.append(f"{x.cond} '{x.value}' → {names.get(x.dim, x.dim)} (사전이 정한 칸과 다름)")
            continue
        if _in_indicator(x.value, words):
            continue
        if x.by == "dim" or not dict_binding.HANDLED_DIM.search(names.get(x.dim, "")):
            out.append(
                f"{x.cond} '{x.value}' → {names.get(x.dim, x.dim)} (지표 사전이 쓰지 않는 칸)"
            )
    return out


def _unbound_reasons(
    b: binding.Binding,
    parsed: dict,
    words: list[str],
    split: dict[int, set[str]] | None = None,
    decided: dict[int, set[str]] | None = None,
) -> list[str]:
    out = []
    for u in b.unbound:
        if u.dim is not None and u.dim in (split or {}):
            continue
        if not u.value and u.dim in (decided or {}):
            continue
        if u.cond in dict_binding.PERIOD_CONDS:
            continue
        if u.cond == "topic" and parsed.get("grounded") is not False:
            continue
        if u.value and _in_indicator(u.value, words):
            continue
        out.append(f"{u.cond} '{u.value}': {u.why}" if u.value else f"{u.cond}: {u.why}")
    return out


def other_cells(question: str, tbl_id: str, forced: dict[int, str], sp: dict) -> list[str]:
    """질문이 사전이 정한 칸과 같은 분류의 다른 칸을 가리키면 그 이름을 찾는다.

    사전이 칸을 정한 분류는 질문의 말과 잇지 않으므로(binding.bind) 여기서 견준다. '혼인 귀화자'는
    귀화자 전체 칸과 다르다. 칸 이름을 다 말하지 않았으면 지표 이름에 없는 말로 본다.
    """
    from app.services.statistics import lookup
    from app.services.table_binding import dynamic_indicator as di

    dims, region_dim, _ = di.schema(tbl_id)
    names = [dict_binding._norm(w) for w in [sp.get("name"), *(sp.get("aliases") or [])] if w]
    used = [lookup._table(tbl_id).get("tbl_nm"), *(d.codes.get(forced.get(d.no)) for d in dims)]
    used = names + [dict_binding._norm(w) for w in used if w]
    said = di.table_words(question)
    words = [dict_binding._norm(di.JOSA_TAIL.sub("", t)) for t in question.split()]
    words = [w for w in words if len(w) >= 2 and w not in di.GENERIC_WORDS and not w.isdigit()]
    words = [w for w in words if not any(w in u for u in used)]
    out: list[str] = []
    for d in dims:
        if d.no not in forced or d.no == region_dim or d.sex_codes() or d.is_age():
            continue
        hits = di._text_hits(question, [d], set()).get(d.no, [])
        codes = [c for c in hits if di._norm(d.codes[c]) in said]
        for w in words if not codes else []:
            found = [c for c, n in d.codes.items() if any(w in part for part in n.split())]
            codes += found if len(found) <= di.MAX_WORD_CELLS else []
        if forced[d.no] not in codes:
            out += [
                d.codes[c]
                for c in codes
                if not any(dict_binding._norm(d.codes[c]) in n for n in names)
            ]
    return list(dict.fromkeys(out))


_vocab: set[str] = set()


_vocab_for: list | None = None


async def vocabulary() -> set[str] | None:
    """통계표 칸 낱말 (없으면 None: 칸에 없는 말 검사만 건너뛴다)."""
    from app.services.retrieval import search

    try:
        return _cell_vocabulary(await search.load_tables())
    except Exception:
        dict_binding.logger.warning(
            "통계표 칸 낱말을 읽지 못해 칸에 없는 말 검사를 건너뜀", exc_info=True
        )
        return None


def _cell_vocabulary(tables: list[dict[str, Any]]) -> set[str]:
    """모든 통계표의 분류 값과 항목 이름, 그 낱말을 모은다.

    '단일-고양이'는 '단일고양이', '단일', '고양이'로 들어간다.
    """
    global _vocab, _vocab_for
    if _vocab_for is not tables:
        from app.services.retrieval import search

        words: set[str] = set()
        for t in tables:
            names = [v for c in t.get("classifications") or [] for v in c.get("values") or []]
            names += [item.get("name") or "" for item in t.get("items") or []]
            for name in names:
                words |= search.value_keys(name)
        words.discard("")
        _vocab, _vocab_for = words, tables
    return _vocab


NATION_PEOPLE = re.compile(r"([가-힣]{2,})인")


NAME_JOSA = re.compile(r"(?:이랑|랑|하고|도|은|는|이|가|을|를|의|과|와|만)(?=[\s?.!,]|$)")


def _without_names(text: str) -> str:
    """지표 이름과 그 조사를 뺀 글 ('출생아 수도 같이'에서 '수도'가 남지 않게)."""
    where = [i for i, char in enumerate(text) if not char.isspace()]
    chars = list(text)
    for start, end, _ in indicators.find_in_text(text) or []:
        last = where[end - 1] + 1
        if josa := NAME_JOSA.match(text, last):
            last = josa.end()
        chars[where[start] : last] = " " * (last - where[start])
    return "".join(chars)


def unreflected_words(question: str, tbl_id: str, words: list[str], vocab: set[str]) -> list[str]:
    """질문 낱말 중 어느 통계표에서 분류 값으로 쓰이는데(조건이 될 말) 답한 표의 칸에는 없는 말.

    조건 뽑기가 그 말을 놓쳐도 사전 답이 그 조건을 버렸는지 안다 ('1인가구 중 고양이 키우는 가구
    수'의 고양이: 반려동물 표의 칸, 가구원수별 가구 표에는 없음). 지역 · 연령 · 성별 · 숫자 · 합계 ·
    지표 이름의 말은 다른 검사가 맡는다.
    """
    from app.services import qa
    from app.services.language import agegroup
    from app.services.qa import measures
    from app.services.retrieval import search
    from app.services.table_binding import dynamic_indicator as di

    cells = {dict_binding._norm(n) for d in di.schema(tbl_id)[0] for n in d.codes.values()}
    sexes = {w for names in di.SEX_NAMES.values() for w in names}
    named = [*words, *(dict_binding._norm(n) for *_, n in indicators.find_in_text(question) or [])]
    out: list[str] = []
    asked = qa.SUM_WORDS.sub(" ", qa.NATIONWIDE.sub(" ", question))
    asked = re.sub(r"[()\[\]]", " ", _without_names(asked))
    for token in asked.split():
        if indicators.find_regions(token) or agegroup.span(token) or re.search(r"\d", token):
            continue
        if qa.PCT_ASK.search(token) or qa.CHANGE_ASK.search(token):
            continue
        if measures.MEASURE_RELATION.search(token) or token.startswith(tuple(qa.REGION_GROUPS)):
            continue
        forms = search.variants(search.norm(token))
        if nation := NATION_PEOPLE.fullmatch(di.JOSA_TAIL.sub("", search.norm(token))):
            forms = [*forms, nation[1]]
        for said in forms:
            v = di.SAME_WORDS.get(said, said)
            generic = v in di.TOTAL_NAMES or v in di.GENERIC_WORDS or v in sexes
            if (len(v) < 2 and v == said) or generic or _in_indicator(v, named):
                continue
            if v in vocab and not any(v in c or (len(c) >= 2 and c in v) for c in cells):
                out.append(v)
                break
    return list(dict.fromkeys(out))
