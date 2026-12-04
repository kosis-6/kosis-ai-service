"""개발셋 정답 기준에 따라 응답의 기간, 지역, 출처를 검사한다."""

import re

from scripts.evaluation import devset_numbers

YEAR = re.compile(r"(?<!\d)(19[5-9]\d|20[0-9]\d)(?!\d)")


WIDE_SCOPE = re.compile(r"\d+개\s*(시도|구)|시군구|시군|전국 시군구")


def _norm_region(text: str) -> str:
    text = re.sub(r"(특별자치시|특별자치도|특별시|광역시)", "", text)
    return re.sub(r"[\s>]", "", text)


def golden_regions(cond: str) -> list[str] | None:
    first = cond.split(",")[0].strip()
    if WIDE_SCOPE.search(first):
        return None
    parts = re.split(r"\s*(?:·|vs|\+)\s*", first)
    names = []
    for p in parts:
        tokens = p.split()
        if tokens:
            names.append(devset_numbers.short_name(tokens[-1]))
    return names


def golden_years(cond: str) -> tuple[int, int] | None:
    years = [int(y) for y in YEAR.findall(cond)]
    return (min(years), max(years)) if years else None


LEAD_YEAR = re.compile(r"(?<!\d)(19[5-9]\d|20[0-9]\d)(?=\s*년)")


LEAD_SPAN = re.compile(r"(?<!\d)(19[5-9]\d|20[0-9]\d)\s*[~∼-]\s*(19[5-9]\d|20[0-9]\d)\s*년")


def lead(res: dict) -> str:
    return (res.get("answer") or "").split("\n\n")[0]


def response_regions(res: dict) -> str:
    parsed = res.get("parsed") or {}
    regions = parsed.get("regions") or []
    if isinstance(regions, str):
        regions = [regions]
    applied = [a.get("value", "") for a in res.get("applied") or [] if a.get("name") == "지역"]
    names = [*regions, *applied, lead(res)]
    if not regions and parsed.get("level") in ("전국", "", None):
        names.append("전국")
    return " ".join(
        _norm_region(str(r)) + _norm_region(devset_numbers.short_name(str(r))) for r in names
    )


def response_year_set(res: dict) -> set[int]:
    text = lead(res)
    years = {int(y) for pair in LEAD_SPAN.findall(text) for y in pair}
    years |= {int(y) for y in LEAD_YEAR.findall(text)}
    if years:
        return years
    span = response_years(res)
    return set(span) if span else set()


def response_years(res: dict) -> tuple[int, int] | None:
    text = lead(res)
    years = [int(y) for pair in LEAD_SPAN.findall(text) for y in pair]
    years += [int(y) for y in LEAD_YEAR.findall(text)]
    if not years:
        for a in res.get("applied") or []:
            if a.get("name") == "기간":
                years += [int(y) for y in YEAR.findall(str(a.get("value", "")))]
    if not years:
        parsed = res.get("parsed") or {}
        found = [parsed.get(k) for k in ("year", "start_year", "end_year")]
        years = [int(y) for y in found if isinstance(y, int | str) and str(y).isdigit()]
    return (min(years), max(years)) if years else None


def check_conditions(cond: str, res: dict) -> list[str]:
    wrong = []
    regions = golden_regions(cond)
    if regions:
        got = response_regions(res)
        missed = [r for r in regions if _norm_region(r) not in got]
        if missed:
            wrong.append(f"지역 {'·'.join(missed)} 없음")
    want, got_years = golden_years(cond), response_years(res)
    said = response_year_set(res)
    if want and said and not (want[0] in said and want[1] in said):
        span = lambda p: str(p[0]) if p[0] == p[1] else f"{p[0]}~{p[1]}"  # noqa: E731
        wrong.append(f"기간 {span(got_years)} (정답 {span(want)})")
    elif want and not said:
        wrong.append("기간 기록 없음")
    sex = (res.get("parsed") or {}).get("sex")
    if re.search(r",\s*계\s*$", cond) and sex not in (None, "", "계", "전체"):
        wrong.append(f"성별 {sex} (정답 계)")
    elif (want_sex := golden_sex(cond)) and sex != want_sex:
        wrong.append(f"성별 {sex or '없음'} (정답 {want_sex})")
    return wrong


SEX_WORDS = {"남": re.compile(r"남자|남성|남편"), "여": re.compile(r"여자|여성|아내")}


def golden_sex(cond: str) -> str | None:
    found = [s for s, pattern in SEX_WORDS.items() if pattern.search(cond)]
    return found[0] if len(found) == 1 else None


def golden_tables(cell: str) -> tuple[list[str], list[str]]:
    main, allow = [], []
    for line in cell.splitlines():
        ids = devset_numbers.TABLE_ID.findall(line)
        (allow if line.strip().startswith("허용") else main).extend(ids)
    return main, allow


def check_sources(cell: str, res: dict) -> tuple[list[str], list[str]]:
    sources = res.get("sources") or []
    missing = []
    if not sources:
        return ["출처 없음"], ["표 없음"]
    for s in sources:
        name = s.get("name") or ""
        if not re.search(r"[가-힣]{2,}", name):
            missing.append("통계표명")
        if not re.search(r"국가데이터처|통계청|행정안전부|법무부|[가-힣]+(부|처|청|원)\b", name):
            missing.append("작성기관")
        if not (s.get("basis") or "").strip():
            missing.append("기준 시점")
        if "kosis.kr" not in (s.get("url") or ""):
            missing.append("링크")
    main, allow = golden_tables(cell)
    got = {s.get("tbl_id") or "" for s in sources}
    got |= {
        m.group(0) for s in sources for m in devset_numbers.TABLE_ID.finditer(s.get("url") or "")
    }
    matched = got & set(main + allow)
    table_issue = []
    if len(matched) < max(1, len(main)):
        table_issue.append(f"쓴 표 {', '.join(sorted(got - {''})) or '없음'}")
    return sorted(set(missing)), table_issue
