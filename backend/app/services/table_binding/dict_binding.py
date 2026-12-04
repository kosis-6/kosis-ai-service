import json
import logging
import re
from typing import Any

from starlette.concurrency import run_in_threadpool

from app.prompts import dict_meaning
from app.services.llm import llm_calls, search_llm
from app.services.review import substitute
from app.services.statistics import indicators
from app.services.table_binding import binding

logger = logging.getLogger(__name__)

KEEP, HAND_OFF = "그대로", "넘김"
POP_ITEMS = {"계": "T2", "남": "T3", "여": "T4"}
HANDLED_DIM = re.compile(r"연령|성별|성\b|행정구역|시도|시군구|지역")
SUB_YEAR = re.compile(r"\d{1,2}\s*월|상반기|하반기|\d\s*분기|분기별|월별")
SEX_CLASS = re.compile(r"^(성별?|남녀|성\s*별)$")
MONTHLY = re.compile(r"월\s*말|월별")
FROM_TO = re.compile(r"\S+에서\s*\S+?(?:으로|로)\s*(?:이사|이동|옮|간|가|온|오|빠져)")
# '다른 시도에서 경기도로 이사 오는 사람'은 특정 경로가 아니라 전입자 수(밖에서 들어온 사람 전체)다
GENERIC_ORIGIN = re.compile(
    r"(?:다른|타|여타|외부|딴)\s*(?:시도|지역|시군구|도시|곳|데)\s*에서|밖에서"
)


def specific_route(question: str) -> bool:
    return bool(FROM_TO.search(question)) and not GENERIC_ORIGIN.search(question)


FILTER_KEY = re.compile(r"c(\d+)_id")
PERIOD_CONDS = ("year", "period")


def _norm(text: str) -> str:
    return re.sub(r"[\s·()\-_]", "", str(text or ""))


def _spec_for(parsed: dict, tbl_id: str, result: dict) -> dict:
    name = parsed.get("indicator") or ""
    survey = result.get("survey") or (parsed.get("asked") or {}).get("survey")
    names = [name, *(n for *_, n in indicators.find_in_text(name))]
    for n in names:
        sp = indicators.spec(n)
        if sp and survey and (alt := indicators.alt_spec(sp, survey, year=result.get("year"))):
            if any(s.get("table") == tbl_id for s in alt["sources"]):
                return alt
        if sp and any(s.get("table") == tbl_id for s in sp.get("sources") or []):
            return sp
    return indicators.spec(name) or {}


def _source(
    result: dict, parsed: dict
) -> tuple[str | None, dict[int, str], dict[int, set[str]], dict]:
    from app.services import qa
    from app.services.statistics import lookup

    src = qa.sources(result)
    tbl_id = src[0]["tbl_id"] if src else None
    if not tbl_id:
        return None, {}, {}, {}, {}
    sp = _spec_for(parsed, tbl_id, result)
    source = next((s for s in sp.get("sources") or [] if s.get("table") == tbl_id), {})
    sex = result.get("sex") or parsed.get("sex") or "계"
    used = lookup._effective(source, sex) or {}
    forced: dict[int, str] = {}
    if used.get("item_id"):
        items = used["item_id"]
        if isinstance(items, str):
            forced[0] = items
    elif tbl_id == indicators.POP_TABLE:
        forced[0] = POP_ITEMS.get(parsed.get("sex") or "계", POP_ITEMS["계"])
    decided: dict[int, set[str]] = {no: {code} for no, code in forced.items()}
    if isinstance(used.get("item_id"), list):
        decided[0] = set(used["item_id"])
    for key, value in (used.get("filters") or {}).items():
        if m := FILTER_KEY.fullmatch(key):
            codes = [value] if isinstance(value, str) else list(value)
            decided[int(m[1])] = set(codes)
            if len(codes) == 1:
                forced[int(m[1])] = codes[0]
    # 남녀로도 나눈 구성(인구 피라미드)은 남 · 여 결과가 같은 분류를 쓴다
    return tbl_id, forced, decided, sp, _split_dims(tbl_id, qa._leaves(result)[0], source)


def _split_dims(tbl_id: str, result: dict, source: dict) -> dict[int, set[str]]:
    """구성 답이 항목으로 나눠 보인 표의 분류 번호. 그 분류 전체를 가리키는 조건('연령대별')은
    사전 답이 담은 것이다 ('연령대별 인구 구성비'를 유소년 · 생산연령 · 고령 구성으로 냈으면
    '연령대'는 쓰지 않은 칸이 아니다)"""
    if not result.get("parts"):
        return {}
    from app.services.statistics import lookup
    from app.services.table_binding import dynamic_indicator as di

    if col := source.get("parts_dim"):
        # 구성 답이 보인 항목(첫째 · 둘째 …)의 코드: 그 항목 하나를 짚은 말도 사전 답이 담은 것이다.
        # 답에 실제로 실린 항목만이다: 빼기로 한 항목('미상' · '기타') · 값이 없는 항목 · 상위
        # N개 밖의 항목은 답에 없으니 그것을 짚은 말은 담지 않은 것이다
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
    # 인구 구성(indicators.composition)은 by로 성별 또는 연령대를 나눈다. 표에서 그 분류를 찾는
    # 기준은 binding.bind와 같다
    if result.get("by") == "sex":
        found = (d for d in dims if d.no != region_dim and d.sex_codes())
    elif result.get("by") == "age":
        found = (d for d in dims if d.no not in (0, region_dim) and d.is_age() and d.total())
    else:
        return {}
    return {d.no: set() for d in [next(found, None)] if d is not None}


def _indicator_words(sp: dict, parsed: dict) -> list[str]:
    names = [sp.get("name"), *(sp.get("aliases") or [])]
    names = [_norm(w) for w in names if w and len(_norm(w)) >= 2]
    read = [_norm(w) for w in (parsed.get("indicator"), parsed.get("term")) if w]
    # 지표 이름에 다른 말이 붙은 이름('쌍태아 이상 출생아 수')의 그 말은 지표 이름이 아니라 조건이다
    return names + [w for w in read if len(w) >= 2 and not any(n in w and n != w for n in names)]


def _in_indicator(value: str, words: list[str]) -> bool:
    v = _norm(value)
    if len(v) >= 3 and v.endswith("들"):
        v = v[:-1]  # 복수 '들'은 지표 낱말에 없다 ('아이들' → 노령화지수 별칭 '노인 대 아이')
    return len(v) >= 2 and any(v in w or w in v for w in words)


def _ignored(
    b: "binding.Binding",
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
            continue  # 구성 답이 나눠 보인 항목 가운데 하나를 짚은 말
        if x.dim in decided:
            if x.by != "dim" and set(x.codes or []) <= decided[x.dim]:
                continue
            out.append(f"{x.cond} '{x.value}' → {names.get(x.dim, x.dim)} (사전이 정한 칸과 다름)")
            continue
        if _in_indicator(x.value, words):
            continue
        if x.by == "dim" or not HANDLED_DIM.search(names.get(x.dim, "")):
            out.append(
                f"{x.cond} '{x.value}' → {names.get(x.dim, x.dim)} (지표 사전이 쓰지 않는 칸)"
            )
    return out


def _unbound_reasons(
    b: "binding.Binding",
    parsed: dict,
    words: list[str],
    split: dict[int, set[str]] | None = None,
    decided: dict[int, set[str]] | None = None,
) -> list[str]:
    out = []
    for u in b.unbound:
        if u.dim is not None and u.dim in (split or {}):
            continue  # 구성 답이 그 분류를 나눠 보였다
        if not u.value and u.dim in (decided or {}):
            continue  # 합계 칸은 없지만 사전이 더할 칸들을 정했다 ('외국인과의 혼인 건수')
        if u.cond in PERIOD_CONDS:
            continue
        if u.cond == "topic" and parsed.get("grounded") is not False:
            continue
        if u.value and _in_indicator(u.value, words):
            continue
        out.append(f"{u.cond} '{u.value}': {u.why}" if u.value else f"{u.cond}: {u.why}")
    return out


def other_cells(question: str, tbl_id: str, forced: dict[int, str], sp: dict) -> list[str]:
    """질문이 사전이 정한 칸이 아니라 같은 분류의 다른 칸을 가리키면 그 칸 이름.
    사전이 칸을 정한 분류는 질문의 말과 잇지 않으므로(binding.bind) 여기서 견준다
    ('혼인 귀화자' → 귀화자 전체 칸, '기타 외국인' → 외국인주민 합계 칸).
    칸 이름을 다 말하지 않았으면 지표 이름에 없는 말로 본다 ('혼인으로 귀화한 사람')"""
    from app.services.statistics import lookup
    from app.services.table_binding import dynamic_indicator as di

    dims, region_dim, _ = di.schema(tbl_id)
    names = [_norm(w) for w in [sp.get("name"), *(sp.get("aliases") or [])] if w]
    used = [lookup._table(tbl_id).get("tbl_nm"), *(d.codes.get(forced.get(d.no)) for d in dims)]
    used = names + [_norm(w) for w in used if w]
    said = di.table_words(question)
    words = [_norm(di.JOSA_TAIL.sub("", t)) for t in question.split()]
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
            out += [d.codes[c] for c in codes if not any(_norm(d.codes[c]) in n for n in names)]
    return list(dict.fromkeys(out))


_vocab: set[str] = set()
_vocab_for: list | None = None


async def vocabulary() -> set[str] | None:
    """통계표 칸 낱말 (없으면 None: 칸에 없는 말 검사만 건너뛴다)"""
    from app.services.retrieval import search

    try:
        return _cell_vocabulary(await search.load_tables())
    except Exception:
        logger.warning("통계표 칸 낱말을 읽지 못해 칸에 없는 말 검사를 건너뜀", exc_info=True)
        return None


def _cell_vocabulary(tables: list[dict[str, Any]]) -> set[str]:
    """모든 통계표의 분류 값 · 항목 이름과 그 낱말 ('단일-고양이' → 단일고양이 · 단일 · 고양이)"""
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


NATION_PEOPLE = re.compile(r"([가-힣]{2,})인")  # '중국인' → 국적 칸 '중국'
NAME_JOSA = re.compile(r"(?:이랑|랑|하고|도|은|는|이|가|을|를|의|과|와|만)(?=[\s?.!,]|$)")


def _without_names(text: str) -> str:
    """지표 이름과 그 조사를 뺀 글 ('출생아 수도 같이'에서 '수도'가 남지 않게)"""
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
    조건 뽑기가 그 말을 놓쳐도 사전 답이 그 조건을 버렸는지 안다
    ('1인가구 중 고양이 키우는 가구 수'의 고양이: 반려동물 표의 칸, 가구원수별 가구 표에는 없음).
    지역 · 연령 · 성별 · 숫자 · 합계 · 지표 이름의 말은 다른 검사가 맡는다"""
    from app.services import qa
    from app.services.language import agegroup
    from app.services.qa import measures
    from app.services.retrieval import search
    from app.services.table_binding import dynamic_indicator as di

    cells = {_norm(n) for d in di.schema(tbl_id)[0] for n in d.codes.values()}
    sexes = {w for names in di.SEX_NAMES.values() for w in names}
    # 질문에 함께 나온 다른 지표의 말도 지표 이름이다 ('출생아 수랑 1인 가구 수'의 가구)
    named = [*words, *(_norm(n) for *_, n in indicators.find_in_text(question) or [])]
    out: list[str] = []
    # (12/01) 전국을 가리키는 말 · 더하라는 말은 조건이 아니다: 질문 이해가 지역 · 계산으로
    # 이미 읽었다 ('한국 인구 중' · '전부 몇'). 다른 표에 '한국'(국적) · '전부' 칸이 있어 걸리던 것
    asked = qa.SUM_WORDS.sub(" ", qa.NATIONWIDE.sub(" ", question))
    asked = re.sub(r"[()\[\]]", " ", _without_names(asked))
    for token in asked.split():
        if indicators.find_regions(token) or agegroup.span(token) or re.search(r"\d", token):
            continue
        if qa.PCT_ASK.search(token) or qa.CHANGE_ASK.search(token):
            continue  # 값의 종류(비율) · 변화를 묻는 말은 조건이 아니다
        if measures.MEASURE_RELATION.search(token) or token.startswith(tuple(qa.REGION_GROUPS)):
            # (12/01) 두 값의 관계를 묻는 말('차이' · '비교' · '몇 배')은 계산이고, 권역 이름
            # ('수도권')은 지역이다. '연령차이' 같은 칸 이름의 낱말로 걸려 맞는 사전 답을 넘기던 것
            continue
        forms = search.variants(search.norm(token))
        if nation := NATION_PEOPLE.fullmatch(di.JOSA_TAIL.sub("", search.norm(token))):
            forms = [*forms, nation[1]]
        for said in forms:
            v = di.SAME_WORDS.get(said, said)  # 일상어 → 표의 말 ('강아지' → '개')
            generic = v in di.TOTAL_NAMES or v in di.GENERIC_WORDS or v in sexes
            if (len(v) < 2 and v == said) or generic or _in_indicator(v, named):
                continue
            if v in vocab and not any(v in c or (len(c) >= 2 and c in v) for c in cells):
                out.append(v)
                break
    return list(dict.fromkeys(out))


async def _conditions(question: str) -> dict[str, Any]:
    from app.services.retrieval import search, table_guide
    from app.services.retrieval import slots as slot_parser

    found = await slot_parser.extract(question, {})
    search.ground_conditions(found)
    return table_guide._understanding(found)


COMPOSITION_SAID = re.compile(
    r"(?<![가-힣])(?:인구\s*)?(?:구성비?|분포|구조)(?:를|을|는|은)?(?![가-힣])"
)


# 나눈 항목 가운데 1등을 묻는 말 ('가장 많은 연령대는')
TOP_OF = re.compile(
    r"(?:가장|제일)\s*(?:많|적|높|낮|큰|크|작)[가-힣]*\s+([가-힣]{2,}?)(?:은|는|이|가)?(?=[\s?.!]|$)"
)


def _is_region(item: str) -> bool:
    from app.services import qa

    if item in qa.REGION_GROUPS:
        return True
    found = indicators.find_regions(item)
    return "".join(found) == _norm(item) and found != ["전체"]


def judge(
    question: str, parsed: dict, result: dict, u: dict, vocab: set[str] | None = None
) -> dict[str, Any] | None:
    from app.services import qa

    tbl_id, forced, decided, sp, split = _source(result, parsed)
    if not tbl_id:
        return None
    cond = dict(u.get("conditions") or {})
    cond["classes"] = [c for c in cond.get("classes") or [] if not SEX_CLASS.match(c)]
    # 지역은 질문 이해가 지역 칸으로 본다: 항목으로 나뉜 지역 이름을 표의 항목 칸에서 찾지 않는다
    cond["items"] = [i for i in cond.get("items") or [] if not _is_region(i)]
    age_changed = (result.get("changed_condition") or {}).get("name") == "연령"
    if age_changed:
        parsed = substitute.applied_conditions(parsed, result)
        cond["items"] = [
            item for item in cond.get("items") or [] if not substitute.is_age_item(item)
        ]
    if survey := sp.get("survey"):
        question = qa.without_survey(question)
        cond["classes"] = [c for c in cond["classes"] if qa.survey_said(c) != survey]
    if parsed.get("level") == "시" and result.get("ranking") is not None:
        cond["classes"] = [c for c in cond["classes"] if _norm(c) not in {"도시", "도시별"}]
    slots = {
        "conditions": cond,
        "target": u.get("target"),
        "topic": u.get("topic"),
        "table_name": result.get("source") or "",
        "table_words": [result.get("source") or "", u.get("target")],
    }
    b = binding.bind(tbl_id, question, {**parsed, "sex": None}, slots, forced)
    words = _indicator_words(sp, parsed)
    reasons = _unbound_reasons(b, parsed, words, split, decided) + _ignored(
        b, tbl_id, decided, words, split
    )
    # 나눠 보인 구성이면 '연령별' · '구성비'는 답이 담은 말이다
    leaves = qa._leaves(result)
    said = question
    if all(r.get("by") == "age" for r in leaves):
        said = qa.patterns.BY_AGE.sub(" ", said)
    if all(r.get("parts") for r in leaves):
        said = COMPOSITION_SAID.sub(" ", said)
    if (which := TOP_OF.search(question)) and not any(
        r.get(k) for r in leaves for k in ("ranking", "parts", "series", "values")
    ):
        reasons.append(f"어느 {which[1]}인지 물었는데 사전 값 하나")
    if others := other_cells(question, tbl_id, forced, sp):
        reasons.append(f"질문의 '{', '.join(others)}' 칸이 아니라 다른 칸으로 낸 사전 값")
    if vocab and (missed := unreflected_words(said, tbl_id, words, vocab)):
        reasons.append(f"질문의 '{', '.join(missed)}'이 사전 지표 표의 칸에 없음")
    requested = None
    if age_changed:
        topic = indicators.canonical_name(u.get("topic") or "")
        current = indicators.canonical_name(parsed.get("indicator") or "")
        if topic and topic != current and _norm(topic) in _norm(question):
            requested = topic
            reasons.append(f"질문 지표 '{topic}' 불일치 (사전 지표 '{current}')")
    if SUB_YEAR.search(question) and any(
        not (r.get("as_of") or MONTHLY.search(r.get("basis") or "")) for r in qa._leaves(result)
    ):
        reasons.append("월 · 분기 단위를 물었는데 연간 값")
    if specific_route(question):
        reasons.append("'○○에서 ○○로' 옮긴 사람 (전출지 → 전입지)")
    out = b.to_dict()
    out.update(
        tbl_id=tbl_id,
        reasons=reasons,
        decision=HAND_OFF if reasons else KEEP,
        forced={str(k): v for k, v in forced.items()},
        decided={str(k): sorted(v) for k, v in decided.items()},
        grounded=parsed.get("grounded"),
        understanding={k: u.get(k) for k in ("topic", "target", "conditions")},
    )
    if others:
        out["other_cell"] = True
    if requested:
        out["requested_indicator"] = requested
    return out


@llm_calls.staged("dict_meaning")
async def _meaning_llm(text: str) -> dict[str, Any] | None:
    result = await search_llm.GemmaClient(retry_waits=()).chat(
        "HCX-007",
        [
            {"role": "system", "content": dict_meaning.SYSTEM},
            {"role": "user", "content": text},
        ],
        thinking={"effort": "none"},
        maxCompletionTokens=120,
        temperature=0,
        responseFormat={"type": "json", "schema": dict_meaning.SCHEMA},
    )
    try:
        out = json.loads(result.content)
    except (TypeError, ValueError):
        return None
    return out if isinstance(out, dict) else None


async def same_meaning(
    question: str, understanding: dict[str, Any], spec: dict[str, Any] | None
) -> dict[str, Any] | None:
    """사전 지름길의 뜻 대조: 질문이 묻는 대상과 사전 지표가 같은 통계인가 (Gemma 1회).
    문지기는 조건(지역 · 연도 · 성별 · 구분)만 보므로 '귀화 허가 건수 ↔ 귀화자 수'처럼 뜻이 다른
    지표는 여기서 가른다. 판단을 못 받으면 None (유지)"""
    if not spec:
        return None
    text = dict_meaning.user_text(
        question,
        str(understanding.get("topic") or ""),
        understanding.get("target"),
        spec.get("name") or "",
        spec.get("definition") or spec.get("desc") or "",
    )
    try:
        out = await _meaning_llm(text)
    except Exception as e:
        logger.warning("사전 뜻 대조 실패: %s: %s", type(e).__name__, e)
        return None
    if out is None or "same" not in out:
        return None
    return {"same": bool(out["same"]), "why": str(out.get("why") or "")[:160]}


async def shadow_each(question: str, parsed: dict, result: dict) -> dict[str, Any] | None:
    """지표 여럿을 지표마다 계산한 사전 답(split_by indicator): 물은 대상마다 그 대상의 조건을 그
    지표의 표에 견준다. 질문 전체를 첫 표 하나에 견주면 다른 지표 이름('1인 가구')이 출생아 수 표의
    칸으로 읽혀 계산한 값을 버렸다 (11/29 보고서 개발셋 R11 · R19).
    무엇을 몇 개 물었는지는 질문 분해(services/qa/asked.py)가 정한다"""
    from app.services import qa
    from app.services.qa import asked

    p = await asked.plan(question, call=False)
    want = asked.targets(p, parsed)
    inside = [t for t in want if t["scope"] != "out"]
    pairs, missing = asked.match(result.get("split") or [], inside)
    parts, reasons = [], []
    for part, target in pairs:
        name = str(part.get("indicator") or part.get("subject") or "")
        own = qa.measure_question(question, (target or {}).get("span") or name)
        rec = await shadow(own, {**parsed, "indicator": name, "indicators": None}, part)
        if rec is None:
            continue
        rec["target"] = {"name": name, "question": own, "matched": target is not None}
        parts.append(rec)
        if rec.get("error"):
            continue
        if rec.get("decision") == HAND_OFF:
            reasons += [f"{name}: {r}" for r in rec.get("reasons") or []]
    return {
        "each": parts,
        "asked": want,
        "plan": bool(p),
        # 물었는데 사전 답에 없는 대상 · 범위 밖 대상 (다음 단계에서 대상마다 따로 계산한다)
        "missing": [t["span"] for t in missing],
        "out_of_scope": [t["span"] for t in want if t["scope"] == "out"],
        "reasons": reasons,
        "decision": HAND_OFF if reasons else KEEP,
        "other_cell": any(p.get("other_cell") for p in parts),
        "understanding": (parts[0].get("understanding") if parts else None) or {},
    }


async def shadow(question: str, parsed: dict, result: dict) -> dict[str, Any] | None:
    if result.get("status") != "ok" or not question:
        return None
    try:
        u = await _conditions(question)
        return await run_in_threadpool(judge, question, parsed, result, u, await vocabulary())
    except Exception as e:
        logger.exception("지표 사전 잇기 기록 실패")
        return {"error": f"{type(e).__name__}: {e}"}
