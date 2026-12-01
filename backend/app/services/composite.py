"""복합 질문: 복합 판별 → 계산 계획(steps, LLM) → plan_exec 실행 → 답.

복합 = 지표 둘 · 시점 둘(상승폭 · 변화폭) · 걸러내기(이상인 지역 · 이면서) · 되가리킴(그 지역의) ·
상위 N% 중 둘 이상. 단순 질문은 지금 경로 그대로다.

get 은 지금 경로(multi_indicator._one: 사전 → qa.answer, 표 → dynamic_indicator)를 지역 전체
순위(type=rank, top 없음)로 불러 지역 × 시점 표를 만든다. 시점 'latest-N' 은 먼저 latest 를 가져와
그 해를 읽은 뒤 N 년 전으로 푼다 (연도는 LLM 이 아니라 자료가 정한다).

답을 못 내면(계획 틀림 · 어느 step 값 없음) None 을 돌려주고 지금 경로의 답이 그대로 나간다."""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from app.agent import plan_steps
from app.prompts import composite as prompt
from app.services import flow, llm_calls, plan_exec, prefetch, progress, search_llm
from app.services.hcx_client import HcxError
from app.services.plan_exec import PlanError, Table

logger = logging.getLogger(__name__)

MODEL = "HCX-007"  # GemmaClient 는 GEMMA_MODEL 로 바꿔 보낸다
MAX_TOKENS = 700
NATION = "전국"
# 지표 질문 글에 통계표 찾기가 붙인 연도("2019~2024년 …"). get 이 시점을 정해 다시 붙인다
RATIO_WORD = re.compile(r"비율|비중|%|집중도|(?<![가-힣])률|율(?![가-힣])")
YEARS_IN_TEXT = re.compile(r"(?:19|20)\d{2}\s*(?:~\s*(?:19|20)\d{2})?\s*년\s*")
RANKED_SCOPE = re.compile(
    r"(상위|하위)\s*(\d+)\s*(?:개\s*)?(?:시군구|시\s*도|지역|곳)\s*(?:의|에서)\s*\S"
)
# 값의 조건을 만족하는 지역을 묻는 말: 비교 표현 바로 뒤에 지역 단위가 온다
# ('사망자 수보다 많은 시도는', '전국보다 높은 시도', '0.8 이상인 시도', '100만 명 넘는 시군구')
FILTER_SCOPE = re.compile(
    r"(?:보다\s*(?:\S{1,8}\s+)?(?:더\s*)?(?:많|높|크|적|낮|작)|\d[\d.,]*\s*(?:만|천|억)?\s*"
    r"(?:명|건|가구|%|퍼센트|배)?\s*(?:이상|이하|초과|미만|넘))\S*\s*"
    r"(?:시도|시군구|지역|곳|도시|구|군|시)(?:들)?(?:은|는|이|가|을|를)?(?=\s|[?.!]|$)"
)
ABSOLUTE_YEAR = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")


# ---------------------------------------------------------------- 복합 판별
@llm_calls.staged("composite_gate")
async def _gate(question: str) -> dict | None:
    result, _ = await search_llm.ask(
        MODEL,
        lambda _: (
            [
                {"role": "system", "content": prompt.GATE_SYSTEM},
                {"role": "user", "content": f"질문: {question}"},
            ],
            {
                "thinking": {"effort": "none"},
                "maxCompletionTokens": 120,
                "temperature": 0,
                "responseFormat": {"type": "json", "schema": prompt.GATE_SCHEMA},
            },
        ),
    )
    try:
        out = json.loads(result.content)
    except (TypeError, ValueError):
        return None
    return out if isinstance(out, dict) else None


async def is_composite(question: str, trace: dict | None = None) -> bool:
    """복합 질문인가 (Gemma 판별). 판별이 실패하면 아님.
    잘못 잡은 것은 계획 뒤 simple_plan 이 지금 경로로 돌려보낸다"""
    try:
        out = await prefetch.take(prefetch.COMPOSITE_GATE, question)
        if out is None:
            out = await _gate(question)
    except Exception as e:
        if busy(e):
            raise
        if trace is not None:
            trace["composite_gate"] = {"error": f"{type(e).__name__}: {e}"[:160]}
        return False
    if trace is not None:
        trace["composite_gate"] = out
    return bool(out and out.get("composite"))


def busy(e: BaseException) -> bool:
    """HCX 호출 제한. 복합인지 · 어떻게 계산할지 모르는 채로 지금 경로의 답(복합이 아닌 다른 모양의
    답)을 내지 않고 그대로 올려 '잠시 후 다시'로 답한다 (api/routes/ask.py 가 429 로 바꾼다)"""
    return isinstance(e, HcxError) and e.is_rate_limit


def begin(question: str) -> None:
    """질문 이해(HCX)와 함께 복합 판별을 미리 시작한다 (prefetch). '상위 N개 지역의'처럼
    판별 없이 복합으로 가는 질문은 부르지 않는다 (ask_session._composite)"""
    if not RANKED_SCOPE.search(question):
        prefetch.begin(prefetch.COMPOSITE_GATE, question, lambda: _gate(question))


def simple_plan(steps: list[dict]) -> bool:
    """get 말고 연산이 하나뿐이고 앞 step 의 지역을 되가리키지 않으면 지금 경로가 하는 일이다.
    조건 거르기(filter)는 지금 경로에 없어 하나뿐이어도 단순하지 않다"""
    others = [s for s in steps if s.get("op") != "get"]
    back = any(isinstance(s.get("regions"), dict) for s in steps)
    filters = any(s.get("op") == "filter" for s in steps)
    return len(others) <= 1 and not back and not filters


# ---------------------------------------------------------------- 계획 (LLM)
def user_text(question: str, spans: list[str], problems: list[str] | None = None) -> str:
    lines = [f"질문: {question}", "지표 목록:"]
    lines += [f"  {i}: {s}" for i, s in enumerate(spans)]
    if problems:
        lines.append("앞서 낸 계획의 틀린 점 (고쳐서 다시 낸다): " + " · ".join(problems))
    return "\n".join(lines)


@llm_calls.staged("composite_plan")
async def _plan(text: str) -> dict | None:
    result, _ = await search_llm.ask(
        MODEL,
        lambda _: (
            [{"role": "system", "content": prompt.SYSTEM}, {"role": "user", "content": text}],
            {
                "thinking": {"effort": "none"},
                "maxCompletionTokens": MAX_TOKENS,
                "temperature": 0,
                "responseFormat": {"type": "json", "schema": prompt.SCHEMA},
            },
        ),
    )
    try:
        out = json.loads(result.content)
    except (TypeError, ValueError):
        return None
    return out if isinstance(out, dict) else None


async def plan(question: str, spans: list[str], record: dict) -> dict | None:
    """계획 1회 + 틀리면 1회 다시. 쓸 수 있는 {"steps", "answer"} 또는 None"""
    problems: list[str] = []
    for _ in range(2):
        raw = await _plan(user_text(question, spans, problems or None))
        record.setdefault("raw", []).append(raw)
        if raw is None:
            problems = ["JSON 이 아님"]
            continue
        steps, problems = plan_steps.normalize(raw.get("steps"), len(spans), raw.get("answer"))
        if steps is not None:
            fixed = plan_steps.ground_comparison(question, steps, spans)
            fixed = fixed or plan_steps.ground_combine(question, steps)
            fixed = [*fixed, *plan_steps.ground_change(question, steps, spans)]
            if fixed:
                record.setdefault("fixed", []).extend(fixed)
        if steps is not None:
            years = {
                str(year)
                for step in steps
                for year in [*(step.get("years") or []), step.get("from"), step.get("to")]
                if isinstance(year, (str, int)) and ABSOLUTE_YEAR.fullmatch(str(year))
            }
            if not (extra := years - set(ABSOLUTE_YEAR.findall(question))):
                return {"steps": steps, "answer": raw.get("answer") or {}}
            problems = [f"질문에 없는 연도: {', '.join(sorted(extra))}. latest-N을 사용하세요."]
        record.setdefault("problems", []).append(problems)
    return None


# ---------------------------------------------------------------- get (지금 경로로 값 가져오기)
class Getter:
    def __init__(self, question: str, parsed: dict, found: dict, targets: list[dict], trace: dict):
        self.question, self.parsed, self.found, self.targets = question, parsed, found, targets
        self.trace = trace
        self.latest: dict[int, int] = {}
        self.sources: list[dict] = []
        self.calls = 0
        self.with_nation = False

    def _name(self, ind: int) -> str:
        """표 · 답에 쓰는 지표 이름. 꾸러미에 지표 이름(span)이 없으면 질문 전체가 이름이 되므로
        (지표 하나짜리 꾸러미) 질문 이해의 지표 이름을 쓴다"""
        t = self.targets[ind]
        if t.get("span"):
            return str(t["span"])
        if len(self.targets) == 1 and self.parsed.get("indicator"):
            return str(self.parsed["indicator"])
        return _span(t)

    def _level(self) -> str:
        if self.parsed.get("level"):
            return self.parsed["level"]
        if "시군구" in self.question or self.parsed.get("sido"):
            return "시군구"
        return "시도"

    async def _rank(self, ind: int, year: int | None, sex: str | None = None) -> dict:
        from app.services import multi_indicator

        target = self.targets[ind]
        p = {
            **self.parsed,
            "regions": [],
            "top": None,
            "target": None,
            "year": year,
            "start_year": None,
            "end_year": None,
            "level": self._level(),
            "ascending": False,
            "asked": {**(self.parsed.get("asked") or {}), "latest": year is None},
        }
        if sex:
            # get step 이 남 · 여를 따로 가져온다 (남녀 격차): 질문 전체의 '남녀'로 켜진 남녀 나눠
            # 보이기(split_sex)는 끄고 한 성별 값만 받는다
            p["sex"], p["split_sex"] = sex, False
        # 지표마다 통계표 찾기가 만든 그 지표만의 질문 글(target.question)을 쓴다. 질문 전체를 주면
        # 다른 지표의 조건(저체중아 …)까지 칸에 잇어 비율의 분자 · 분모가 둘이 된다
        base = YEARS_IN_TEXT.sub("", target.get("question") or self.question).strip()
        span = _span(target)
        if RATIO_WORD.search(span) and not RATIO_WORD.search(base):
            # 지표 이름이 비율(비중 · 집중도 · 률)인데 지표 질문 글에 그 말이 없으면 건수로 계산된다
            base = f"{base} 비율"
        asked = base or self.question
        if year is not None:
            # 표 경로는 질문 글에서 연도를 읽으므로 연도를 앞에 붙이고 target 조건에도 둔다
            asked = f"{year}년 {base}"
        target = {
            **target,
            "question": asked,
            "conditions": {
                **{k: v for k, v in (target.get("conditions") or {}).items() if k != "year_end"},
                "year": year,
                **({"sex": sex} if sex else {}),
            },
            # 질문 전체의 연령("80세 이상 사망자")이 다른 지표("출생아 수")에 붙지 않게
            "unsaid_age": not multi_indicator.says_age(span),
        }
        self.calls += 1
        res, sub = await multi_indicator._one(asked, p, self.found, target, "rank")
        self.trace.setdefault("dynamic", []).extend(sub.get("dynamic") or [])
        if not multi_indicator._ok(res) or not (res["result"].get("ranking")):
            why = (res or {}).get("reason") or ((res or {}).get("result") or {}).get("reason") or ""
            raise PlanError(
                (res or {}).get("status") or "missing_data", None, f"{_span(target)}: {why}"
            )
        r = res["result"]
        self.sources.append({k: r.get(k) for k in ("source", "basis", "tbl_id", "url") if r.get(k)})
        return r

    async def _nation(self, ind: int, year: Any, sex: str | None = None) -> float | None:
        """같은 지표 · 연도의 전국 값 (순위 답에 전국 값이 없을 때)"""
        from app.services import multi_indicator

        target = self.targets[ind]
        p = {
            **self.parsed,
            "regions": ["전국"],
            "year": int(year) if str(year).isdigit() else None,
            "start_year": None,
            "end_year": None,
            "top": None,
            "target": None,
            # 순위와 같은 시점: 연도가 있으면 그해 (최신 달 값으로 바꾸지 않는다)
            "asked": {**(self.parsed.get("asked") or {}), "latest": not str(year).isdigit()},
            **({"sex": sex, "split_sex": False} if sex else {}),
        }
        asked = f"{year}년 전국 {_span(target)}" if str(year).isdigit() else f"전국 {_span(target)}"
        target = {**target, "question": asked, "conditions": {"year": p["year"]}}
        self.calls += 1
        res, _ = await multi_indicator._one(asked, p, self.found, target, "value")
        r = ((res or {}).get("result") or {}) if multi_indicator._ok(res) else {}
        if r.get("changed_condition") or (
            p["year"] is not None and r.get("year") not in (None, p["year"])
        ):
            # 다른 해 값으로 바꾼 대안 답변: 그해 지역 값과 견줄 전국 값이 아니다
            return None
        value = r.get("value")
        return value if isinstance(value, (int, float)) else None

    async def _year(self, ind: int, expr: str) -> int | None:
        if expr == "latest":
            return None
        if expr.startswith("latest-"):
            if ind not in self.latest:
                r = await self._rank(ind, None)
                self.latest[ind] = int(r["year"])
            return self.latest[ind] - int(expr.split("-", 1)[1])
        return int(expr)

    async def __call__(
        self, ind: int, regions: Any, years: list[str], sex: str | None = None
    ) -> Table:
        rows: dict[str, dict[str, float | None]] = {}
        unit, name = None, self._name(ind)
        if sex in ("남", "여"):
            name = f"{name} ({sex})"
        for expr in years:
            year = await self._year(ind, expr)
            r = await self._rank(ind, year, sex)
            period = str(r.get("year") or expr)
            if year is None and str(r.get("year", "")).isdigit():
                self.latest[ind] = int(r["year"])
            unit = unit or r.get("unit")
            for x in r.get("ranking") or []:
                rows.setdefault(x["region"], {})[period] = x.get("value")
            nation = r.get("national")
            if nation is None and self.with_nation:
                nation = await self._nation(ind, r.get("year"), sex)
            if nation is not None:
                rows.setdefault(NATION, {})[period] = nation
        if isinstance(regions, list):
            rows = {k: v for k, v in rows.items() if k in regions}
        return Table(rows, indicator=name, unit=unit, label=name)


def _span(target: dict) -> str:
    return target.get("span") or target.get("question") or "그 지표"


# ---------------------------------------------------------------- 답 모양
COND_WORDS = {
    "ge": "{v} 이상", "gt": "{v} 초과", "le": "{v} 이하", "lt": "{v} 미만",
    "above": "{v}보다 높은", "below": "{v}보다 낮은",
    "top_pct": "상위 {v}%", "bottom_pct": "하위 {v}%",
}  # fmt: skip


def _cond_text(cond: dict, unit: str | None) -> str:
    from app.services import qa

    key, val = next(iter(cond.items()))
    if key in ("ge", "gt", "le", "lt"):
        val = qa._val(float(val), unit or "")  # 답의 값과 같은 꼴 (단위 · 자릿수)
    return COND_WORDS.get(key, "{v}").format(v=val)


def _result(table: Table, getter: Getter, level: str) -> dict:
    period = table.periods()[-1] if table.periods() else (table.meta.get("period") or "latest")
    src = getter.sources[0] if getter.sources else {}
    extra = [s for s in getter.sources[1:] if s.get("tbl_id") != src.get("tbl_id")]
    base: dict[str, Any] = {
        "status": "ok",
        "indicator": table.label or table.indicator or "",
        "unit": table.unit or "",
        "year": int(period) if period.isdigit() else None,
        # 기존 답 문장은 as_of 또는 year 로 시점을 적는다 ("2020→2025" 같은 구간은 as_of 로)
        "as_of": None if period.isdigit() else period.replace("→", "년→") + "년",
        "kind": "composite",
        "notes": [],
        **src,
    }
    seen = set()
    base["extra_sources"] = [
        s for s in extra if s.get("tbl_id") not in seen and not seen.add(s.get("tbl_id"))
    ]
    regions = table.regions()
    if (cond := table.meta.get("cond")) is not None:
        # 조건 걸러내기 결과 (filter): 순위가 아니다 (순위로 실으면 판정이 "걸러야 하는데 상위
        # N곳 순위로 답함"으로 거절하고, 0곳이면 "순위를 매길 자료가 없습니다"가 된다).
        # 문장은 뒤에 LLM 이 맡을 것이라 표시(filtered)와 조건 · 개수만 싣는다
        regions = sorted(regions, key=lambda r: (table.single(r) is None, -(table.single(r) or 0)))
        return {
            **base,
            "filtered": {
                "cond": _cond_text(cond, table.unit),
                "count": len(regions),
                "total": table.meta.get("total_regions") or len(regions),
            },
            "ranking": [{"rank": None, "region": r, "value": table.single(r)} for r in regions],
            "order": "높은 순",
            "level": level,
            "total_regions": table.meta.get("total_regions") or len(regions),
        }
    if len(regions) == 1 and table.order is None:
        r = regions[0]
        return {**base, "region": r, "value": table.single(r)}
    if table.order is None:
        # 순위 step 이 아닌 결과(여러 지역의 변화 · 비율)는 값이 큰 순으로 보여 준다
        regions = sorted(regions, key=lambda r: (table.single(r) is None, -(table.single(r) or 0)))
    # 값이 없는 지역(두 지표의 차이에서 한쪽이 없음)은 순위를 매길 수 없다: 순위에 넣지 않고 따로
    unranked = [r for r in regions if table.single(r) is None]
    items = _ranked(
        [r for r in regions if r not in unranked], table, bool(table.meta.get("ascending"))
    )
    out = {
        **base,
        "ranking": items,
        "order": "낮은 순" if table.meta.get("ascending") else "높은 순",
        "level": level,
        "total_regions": table.meta.get("total_regions") or len(items),
    }
    if unranked:
        out["unranked"] = unranked
    return out


def _ranked(regions: list[str], table: Table, ascending: bool) -> list[dict]:
    """순위 목록. 값이 같은 지역은 같은 순위(공동)로: 격차 2.71세 두 곳이 1 · 2위로 갈리지 않게"""
    items = []
    for r in regions:
        v = table.single(r)
        better = [
            x for x in regions if (w := table.single(x)) is not None and v is not None
            and ((w < v) if ascending else (w > v))
        ]  # fmt: skip
        items.append({"rank": len(better) + 1, "region": r, "value": v})
    return items


def _lead(all_tables: list[Table], steps: list[dict], with_: list[int]) -> list[str]:
    out = []
    for k in with_:
        if not (0 <= k < len(all_tables)):
            continue
        t, s = all_tables[k], steps[k]
        regs = t.regions()
        if not regs:
            continue
        what = plan_exec.describe_step(s, t)
        shown = ", ".join(f"{r}({_cell(t, r)})" for r in regs[:10])
        out.append(f"{what}: {shown}")
    return out


def _num(v: float | None, unit: str | None) -> str:
    if v is None:
        return "-"
    text = f"{v:,.0f}" if float(v).is_integer() else f"{v:,.2f}"
    return f"{text}{unit or ''}"


def _cell(t: Table, region: str) -> str:
    """지역 값 한 칸. 변화 표면 '전 → 후 (+변화)'까지"""
    v = t.single(region)
    if (ft := t.meta.get("from_to", {}).get(region)) and v is not None:
        a, b = ft
        u = t.meta.get("from_to_unit")
        return f"{_num(a, u)} → {_num(b, u)} ({'+' if v > 0 else ''}{_num(v, t.unit)})"
    return _num(v, t.unit)


# ---------------------------------------------------------------- 들어가는 곳
async def answer(question: str, parsed: dict, found: dict, trace: dict) -> dict | None:
    """복합 질문의 답. 계획을 못 세우거나 값을 못 내면 None (지금 경로의 답이 그대로 나간다)"""
    from app.services import qa

    progress.now(progress.COMPUTE)

    h = (found or {}).get("handoff") or {}
    targets = [t for t in h.get("targets") or [] if (t.get("scope") or "in") == "in"]
    if not targets or h.get("status") not in ("ok", "partial_match"):
        return None
    spans = [_span(t) for t in targets]
    measures = [i for i in (h.get("plan") or {}).get("indicators") or [] if i.get("scope") != "out"]
    if len(targets) == 1 and not targets[0].get("span") and len(measures) == 1:
        # 지표 하나인 검색 꾸러미에는 지표 구절이 없어 질문 전체가 지표 이름이 된다. 그러면 계획이
        # '…인구 증가율…'을 이미 비율인 지표로 읽어 변화 계산(change)을 빼먹는다: 검색 계획이 읽은
        # 측정 구절('인구')을 준다
        said = measures[0].get("span") or ""
        if said and said in question:
            # 값을 가져오는 쪽(Getter)도 같은 측정으로: 계획과 다른 지표 값을 가져오지 않게
            spans, targets = [said], [{**targets[0], "span": said, "dict": measures[0].get("dict")}]
    record: dict[str, Any] = {"spans": spans}
    trace["composite"] = record
    try:
        p = await plan(question, spans, record)
    except Exception as e:  # LLM 실패
        if busy(e):
            raise
        record["error"] = f"{type(e).__name__}: {e}"[:200]
        flow.add("복합 계획", "실패", record["error"])
        return None
    if p is None:
        flow.add("복합 계획", "계획 없음", " · ".join((record.get("problems") or [[]])[-1])[:200])
        return None
    record["steps"] = p["steps"]
    if simple_plan(p["steps"]):
        flow.add("복합 계획", "단순", "연산이 하나뿐 → 지금 경로")
        return None
    flow.add("복합 계획", "steps", " → ".join(s["op"] for s in p["steps"]))
    if bases := plan_steps.change_bases(question, p["steps"], spans):
        from app.agent.plan import dict_name

        # 변화 말은 change 가 계산한다: 값은 변화 전 측정으로 가져온다 ('인구 증가율' → '인구')
        spans, targets = list(spans), list(targets)
        for i, base in bases.items():
            old, asked = spans[i], targets[i].get("question") or question
            asked = asked.replace(old, base)
            spans[i] = base
            targets[i] = {**targets[i], "span": base, "dict": dict_name(base), "question": asked}
            record.setdefault("fixed", []).append(f"get 측정 '{old}' → '{base}'")
    getter = Getter(question, parsed, found, targets, trace)
    # 전국과 견주는 거르기('전국보다 높은 시도')는 전국 값이 있어야 한다. 순위 답에는 없다
    getter.with_nation = any(
        s["op"] == "filter"
        and any((s.get("cond") or {}).get(key) == NATION for key in ("above", "below"))
        for s in p["steps"]
    )
    try:
        out, all_ = await plan_exec.run({"indicators": targets, **p}, getter, trace)
    except PlanError as e:
        record["failed"] = {"step": e.step, "code": e.code, "why": e.why}
        flow.add("복합 계산", e.code, f"step {e.step}: {e.why}"[:200])
        return None
    except Exception as e:
        if busy(e):
            raise
        logger.exception("복합 계산 실패")
        return None
    record["gets"] = getter.calls
    if scope := RANKED_SCOPE.search(question):
        steps = p["steps"]
        candidates = [
            set(t.regions())
            for step, t in zip(steps, all_, strict=True)
            if step["op"] == "rank"
            and step.get("top") == int(scope[2])
            and bool(step.get("ascending")) == (scope[1] == "하위")
        ]
        if not any(set(out.regions()) == regions for regions in candidates):
            flow.add("복합 계산", "실패", "계산 결과의 지역과 요청한 순위의 지역이 다름")
            return None
    level = getter._level()
    result = _result(out, getter, level)
    leads = _lead(all_, p["steps"], (p.get("answer") or {}).get("with") or [])
    if out.meta.get("from_to"):
        # 변화 표는 전 · 후 값까지: "서울 41.36% → 45.83% (+4.47%p)"
        leads.append(
            "지역별 전 → 후: " + ", ".join(f"{r} {_cell(out, r)}" for r in out.regions()[:10])
        )
    if unranked := result.get("unranked"):
        leads.append(f"값이 없어 순위에서 뺀 곳: {', '.join(unranked)}")
    result["notes"] = [*leads, "질문을 계산 순서로 나눠 차례로 계산했습니다"]
    # 답 판정이 "걸러내기 · 변화량이 빠졌다"고 틀리게 걸지 않도록 계산 순서를 결과에 남긴다
    result["steps_text"] = plan_exec.describe_steps(p["steps"], all_)
    if result.get("year") and not qa._says_year(question):
        # 단순 답처럼 연도를 말하지 않은 질문은 가장 최근 자료로 답했다고 밝힌다: 이 안내가 없으면
        # 판정이 답의 연도를 올해와 견주어 '기간이 다름'으로 막는다
        qa._add_latest_note(parsed, result)
    flow.add("복합 계산", "ok", f"get {getter.calls}회 · step {len(p['steps'])}")
    text = f"{qa.summary(result)}\n\n{qa.render(result)}".strip()
    return {
        "status": "ok",
        "answer": text,
        "parsed": {**parsed, "indicators": spans, "composite": True, "grounded": True},
        "result": result,
        "sources": qa.sources(result),
        "trace": trace,
    }
