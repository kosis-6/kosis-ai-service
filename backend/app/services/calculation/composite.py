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
from app.services.calculation import plan_exec
from app.services.calculation.plan_exec import PlanError, Table
from app.services.language import timeref
from app.services.language.josa import josa
from app.services.llm import llm_calls, prefetch, search_llm
from app.services.llm.hcx_client import HcxError
from app.services.observability import flow, progress
from app.services.qa.patterns import KOREAN_NUMBER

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
    r"(?:명|건|가구|%|퍼센트|프로|배)?\s*(?:[을를이가]\s*)?(?:이상|이하|초과|미만|넘|웃도|밑도"
    r"|못\s*미치|안\s*되))\S*\s*"
    r"(?:시도|시군구|지역|곳|도시|구|군|시)(?:들)?(?:은|는|이|가|을|를)?(?=\s|[?.!]|$)"
)

# 값 하나의 기준 ('20%를 넘는' · '100만 명 이상인' · '1명이 안 되는')
CUT = re.compile(
    rf"(?P<n>\d+\.\d+|{KOREAN_NUMBER})\s*(?P<unit>%|퍼센트|프로|명|건|가구|세대|세)?\s*(?:[을를이가]\s*)?"
    r"(?:(?P<ge>이상)|(?P<le>이하)|(?P<gt>초과|넘|웃도)|(?P<lt>미만|밑도|못\s*미치|안\s*되))"
    r"[가-힣]*(?=\s*(?:시도|시군구|지역|곳|도시)(?![가-힣]{2}))"
)


def fixed_plan(question: str, parsed: dict) -> dict | None:
    """사전 지표 하나의 값이 기준을 넘는(밑도는) 지역을 묻는 질문의 계획. 할 일이 정해져 있어 LLM
    없이 세운다. 기준이 둘이거나 다른 조건이 있으면 None (LLM이 계획한다)"""
    from app.services import qa
    from app.services.ask import rephrase
    from app.services.statistics import indicators

    name = str(parsed.get("indicator") or "")
    spec = indicators.spec(name) if name else None
    if spec is None or parsed.get("type") != "rank" or parsed.get("start_year"):
        return None
    if len(parsed.get("indicators") or []) > 1 or not FILTER_SCOPE.search(question):
        return None
    cut = CUT.search(question)
    if cut is None or not rephrase.plain(CUT.sub(" ", question)):
        return None
    unit = "%" if cut["unit"] in ("퍼센트", "프로") else cut["unit"]
    if unit and (unit == "%") != (spec.get("unit") == "%"):
        return None  # '고령인구가 20% 넘는': 수에 비율 기준을 대지 않는다
    value = float(cut["n"]) if "." in cut["n"] else qa.birth_ratio_count(cut["n"])
    key = next(k for k in ("ge", "le", "gt", "lt") if cut[k])
    years = [str(parsed["year"])] if parsed.get("year") else ["latest"]
    steps = [
        {"op": "get", "indicator": 0, "regions": "all", "years": years},
        {"op": "filter", "of": 0, "cond": {key: value}},
    ]
    return {"steps": steps, "answer": {"step": 1, "with": []}}


# ---------------------------------------------------------------- 복합 판별
@llm_calls.staged("composite_gate")
async def _gate(question: str) -> dict | None:
    result, _ = await search_llm.ask_json(
        MODEL, prompt.GATE_SYSTEM, f"질문: {question}", prompt.GATE_SCHEMA, 120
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
    if not RANKED_SCOPE.search(question) and not CUT.search(question):
        prefetch.begin(prefetch.COMPOSITE_GATE, question, lambda: _gate(question))


def simple_plan(steps: list[dict]) -> bool:
    """get 말고 연산이 하나뿐이고 앞 step 의 지역을 되가리키지 않으면 지금 경로가 하는 일이다.
    조건 거르기(filter)는 지금 경로에 없어 하나뿐이어도 단순하지 않다"""
    others = [s for s in steps if s.get("op") != "get"]
    back = any(isinstance(s.get("regions"), dict) for s in steps)
    # 걸러내기('전국보다 높은 시도') · 서로 다른 두 지표 합치기('주민에 등록외국인까지 더하면')는
    # 연산이 하나여도 지금 경로가 못 한다
    # 같은 지표끼리 합치기(부울경 합 · 3년치 합)는 지금 경로가 한다
    ind = {i: s.get("indicator") for i, s in enumerate(steps) if s.get("op") == "get"}

    def own(s: dict) -> bool:
        if s.get("op") == "rank" and (s.get("top_pct") is not None or s.get("assumed")):
            return False  # 상위 N% 는 지금 경로가 못 하고, '많은 편'(3곳)은 정한 기준을 밝혀야 한다
        if s.get("op") in ("rank", "change"):
            return True
        if s.get("op") == "aggregate" and s.get("how") == "sum":
            return True  # 지역 합 · 여러 해 합 하나는 지금 경로가 지역 · 해마다 값과 함께 답한다
        return s.get("op") == "combine" and ind.get(s.get("a"), -1) == ind.get(s.get("b"), -2)

    return len(others) <= 1 and all(own(s) for s in others) and not back


# ---------------------------------------------------------------- 계획 (LLM)
def user_text(question: str, spans: list[str], problems: list[str] | None = None) -> str:
    lines = [f"질문: {question}", "지표 목록:"]
    lines += [f"  {i}: {s}" for i, s in enumerate(spans)]
    if problems:
        lines.append("앞서 낸 계획의 틀린 점 (고쳐서 다시 낸다): " + " · ".join(problems))
    return "\n".join(lines)


@llm_calls.staged("composite_plan")
async def _plan(text: str) -> dict | None:
    result, _ = await search_llm.ask_json(MODEL, prompt.SYSTEM, text, prompt.SCHEMA, MAX_TOKENS)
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
                for year in [*_years(step.get("years")), step.get("from"), step.get("to")]
                if isinstance(year, (str, int)) and timeref.BARE_YEAR.fullmatch(str(year))
            }
            if not (extra := years - set(timeref.BARE_YEAR.findall(question))):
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
        self.need_nation = False
        self.pinned: list[str] = []
        # 계획에 parent(시군구 → 속한 시도)가 있으면 '전체 지역' get 은 시군구 단위다: 질문 이해가
        # '광역시도'를 보고 단위를 시도로 적어도 ("시군구 5곳이 속한 광역시도의 …")
        self.districts = False
        self.time_notes: list[str] = []  # get 이 받은 자료 시점 안내 (판정이 시점을 알게)

    def _name(self, ind: int) -> str:
        """표 · 답에 쓰는 지표 이름. 꾸러미에 지표 이름(span)이 없으면 질문 전체가 이름이 되므로
        (지표 하나짜리 꾸러미) 질문 이해의 지표 이름을 쓴다"""
        t = self.targets[ind]
        if t.get("span"):
            return str(t["span"])
        if len(self.targets) == 1 and self.parsed.get("indicator"):
            return str(self.parsed["indicator"])
        return _span(t)

    def _level(self, regions: Any = None) -> str:
        """가져올 지역 단위. 앞 step 이 남긴 지역(parent 가 낸 시도들)이 모두 시도면 그 get 은
        시도 단위다: 질문 전체가 시군구를 말해도 ("그 시군구들이 속한 시도의 …")"""
        if isinstance(regions, list) and regions and all(_is_sido(r) for r in regions):
            return "시도"
        if self.districts and regions == "all":
            return "시군구"
        if self.parsed.get("level"):
            return self.parsed["level"]
        if "시군구" in self.question or self.parsed.get("sido"):
            return "시군구"
        return "시도"

    async def _rank(
        self, ind: int, year: int | None, sex: str | None = None, level: str | None = None
    ) -> dict:
        from app.services.calculation import multi_indicator

        target = self.targets[ind]
        p = {
            **self.parsed,
            "regions": [],
            "top": None,
            "target": None,
            "year": year,
            "start_year": None,
            "end_year": None,
            "level": level or self._level(),
            "ascending": False,
            # 질문 전체의 변화량 순위(두 해 차이로 매김)는 change step 이 한다: get 은 그 해의 값만
            "rank_by": None,
            "change_from": None,
            # 질문 전체의 '지역들의 평균'(region_mean)은 aggregate step 이 한다: get 은 지역마다 값
            "region_mean": False,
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
        self._keep_time_notes(r)
        return r

    def _keep_time_notes(self, r: dict) -> None:
        """'가장 최근 연간 자료인 2025년 기준으로 답했습니다' 같은 시점 안내를 복합 답에 옮긴다.
        없으면 판정이 "올해(월별) 값이 아니라 지난해 값"이라고 건다"""
        from app.services.review import answer_judge

        for n in r.get("notes") or []:
            n = str(n)
            if any(k in n for k in answer_judge.DATA_TIME_NOTE) and n not in self.time_notes:
                self.time_notes.append(n)

    async def _values(self, ind: int, years: list[str], sex: str | None, name: str) -> Table:
        """질문이 정한 지역만 값으로 가져온다 (시군구 하나를 시도 순위에서 찾지 않게)"""
        from app.services.calculation import multi_indicator

        target = self.targets[ind]
        rows: dict[str, dict[str, float | None]] = {}
        unit = None
        cells: dict[str, str] | None = None
        for expr in years:
            year = await self._year(ind, expr) if expr != "latest" else None
            for region in self.pinned:
                p = {
                    **self.parsed,
                    "regions": [region],
                    "top": None,
                    "target": None,
                    "year": year,
                    "start_year": None,
                    "end_year": None,
                    "rank_by": None,
                    "change_from": None,
                    "region_mean": False,
                    "asked": {**(self.parsed.get("asked") or {}), "latest": year is None},
                    **({"sex": sex, "split_sex": False} if sex else {}),
                }
                self.calls += 1
                res, sub = await multi_indicator._one(_span(target), p, self.found, target, "value")
                self.trace.setdefault("dynamic", []).extend(sub.get("dynamic") or [])
                r = (res or {}).get("result") or {}
                if not multi_indicator._ok(res) or not isinstance(r.get("value"), (int, float)):
                    why = (res or {}).get("reason") or r.get("reason") or ""
                    raise PlanError("missing_data", None, f"{_span(target)} {region}: {why}")
                src = {k: r.get(k) for k in ("source", "basis", "tbl_id", "url") if r.get(k)}
                self.sources.append(src)
                self._keep_time_notes(r)
                unit = unit or r.get("unit")
                period = str(r.get("year") or expr)
                rows.setdefault(str(r.get("region") or region), {})[period] = r["value"]
                cells = cells or _cells_used(sub)
        table = Table(rows, indicator=name, unit=unit, label=name)
        if cells:
            table.meta["cells"] = cells  # 더하기 단계가 같은 표의 계 · 하위 칸인지 본다
        return table

    async def _nation(self, ind: int, year: Any, sex: str | None = None) -> float | None:
        """'전국보다 높은 시도' 걸러내기의 기준값 (같은 지표 · 연도의 전국 값). 사전 순위 답에는
        전국 값이 없어 따로 가져온다"""
        from app.services.calculation import multi_indicator

        target = self.targets[ind]
        p = {
            **self.parsed,
            "regions": ["전국"],
            "year": int(year) if str(year).isdigit() else None,
            "start_year": None,
            "end_year": None,
            "top": None,
            "target": None,
            "rank_by": None,
            "change_from": None,
            "region_mean": False,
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
        no_data: list[str] = []
        unit, name = None, self._name(ind)
        if sex in ("남", "여"):
            name = f"{name} ({sex})"
        if self.pinned and regions == self.pinned:
            return await self._values(ind, years, sex, name)
        level = self._level(regions)
        for expr in years:
            year = await self._year(ind, expr)
            r = await self._rank(ind, year, sex, level)
            period = str(r.get("year") or expr)
            if year is None and str(r.get("year", "")).isdigit():
                self.latest[ind] = int(r["year"])
            unit = unit or r.get("unit")
            for x in r.get("ranking") or []:
                rows.setdefault(x["region"], {})[period] = x.get("value")
            no_data += [x for x in r.get("missing_regions") or [] if x not in no_data]
            nation = r.get("national")
            if nation is None and self.need_nation:
                nation = await self._nation(ind, r.get("year"), sex)
            if nation is not None:
                rows.setdefault(NATION, {})[period] = nation
        if isinstance(regions, list):
            rows = {k: v for k, v in rows.items() if k in regions}
        t = Table(rows, indicator=name, unit=unit, label=name)
        if absent := [x for x in no_data if x not in rows]:
            # 값이 없어 순위에 줄이 없는 지역: 전체 지역을 모을 때 빼고 모았다고 밝힌다 (aggregate)
            t.meta["no_data"] = absent
        return t


def _span(target: dict) -> str:
    return target.get("span") or target.get("question") or "그 지표"


def _cells_used(sub: dict) -> dict[str, str] | None:
    """표 칸으로 값을 낸 계산 단계의 표 · 칸 ('성별 계'). 사전 지표로 답했으면 None"""
    step = next(
        (
            s
            for s in reversed(sub.get("dynamic") or [])
            if s.get("status") == "ok" and s.get("cells") and s.get("tbl_id")
        ),
        None,
    )
    return {"tbl_id": step["tbl_id"], "cells": step["cells"]} if step else None


# ---------------------------------------------------------------- 답 모양
COND_WORDS = {
    "ge": "{v} 이상", "gt": "{v} 초과", "le": "{v} 이하", "lt": "{v} 미만",
    "above": "{v}보다 높은", "below": "{v}보다 낮은",
    "top_pct": "상위 {v}%", "bottom_pct": "하위 {v}%",
}  # fmt: skip


def _cond_text(cond: dict, unit: str | None, base: tuple | None = None, every: bool = False) -> str:
    from app.services import qa

    key, val = next(iter(cond.items()))
    if key in ("ge", "gt", "le", "lt"):
        val = qa._val(float(val), unit or "")  # 답의 값과 같은 꼴 (단위 · 자릿수)
    elif key in ("above", "below") and base and base[1] is not None:
        val = f"{base[0]}({_num(base[1], unit)})"
    text = COND_WORDS.get(key, "{v}").format(v=val)
    return f"매년 {text}" if every else text


def _assumed(steps: list[dict], tables: list[Table]) -> list[str]:
    """'많은 편 · 적은 축'처럼 기준 숫자가 없어 계획이 정한 기준을 밝히는 문장"""
    out = []
    for step, t in zip(steps, tables, strict=False):
        if step.get("op") != "rank" or not step.get("assumed"):
            continue
        side = "적은" if step.get("ascending") else "많은"
        total = t.meta.get("total_regions")
        among = f"{total}곳 중 " if total else ""
        out.append(f"질문에 정해진 기준이 없어 {among}값이 {side} {len(t.rows)}곳으로 보았습니다")
    return out


def _is_sido(name: str) -> bool:
    from app.services.statistics import indicators

    return name == NATION or indicators.resolve_region(name).get("kind") == "시도"


def up_region(name: str) -> str | None:
    """지역이 속한 시도 이름 (시도면 그대로, 모르면 None). plan_exec 의 parent 연산이 쓴다"""
    from app.services.statistics import indicators

    r = indicators.resolve_region(name)
    if r.get("status") != "ok":
        return None
    return r.get("region_name") if r.get("kind") == "시도" else r.get("sido_name")


def _listed(steps: list[dict], k: Any) -> dict | None:
    """답 step 이 앞 step 이 고른 지역들의 값(get regions from_step)이면 무엇으로 고른 지역인지.
    순위로 보이면 판정이 "값을 물었는데 순위로 답함"으로 건다"""
    if not isinstance(k, int) or not (0 <= k < len(steps)):
        k = len(steps) - 1
    s = steps[k]
    regs = s.get("regions")
    if s.get("op") != "get" or not isinstance(regs, dict):
        return None
    src = steps[regs["from_step"]]
    if src.get("op") == "parent" and isinstance(src.get("of"), int):
        what = str(steps[src["of"]].get("why") or "앞에서 고른 지역")
        return {"by": f"{josa(what, '이가')} 속한 시도"}
    return {"by": str(src.get("why") or "앞에서 고른 지역")}


def _parents(tables: list[Table]) -> list[str]:
    """parent 연산이 묶은 시군구 → 시도 ('속한 시도: 경기도(화성시 · 평택시)')"""
    out = []
    for t in tables:
        if members := t.meta.get("parent"):
            each = ", ".join(f"{s}({' · '.join(m[:5])})" for s, m in members.items())
            out.append(f"속한 시도: {each}")
    return out


def _times(tables: list[Table]) -> list[str]:
    """시점 맞추기 안내 (plan_exec 의 meta aligned · mixed)"""
    out = []
    for t in tables:
        if a := t.meta.get("aligned"):
            each = ", ".join(f"{k} {v}년" for k, v in a["latest"].items())
            out.append(
                f"두 자료가 함께 있는 가장 최근 해인 {a['year']}년 값으로 맞춰 계산했습니다 "
                f"(가장 최근 자료: {each})"
            )
        if m := t.meta.get("mixed"):
            each = ", ".join(f"{josa(k, '은는')} {v}년" for k, v in m.items())
            out.append(f"두 자료에 함께 있는 해가 없어 {each} 값으로 계산했습니다")
    return out


def _years(years) -> list[str]:
    """계획의 years (구간 "2016~2020" 은 그 사이 해로). 틀린 구간은 검증이 따로 잡는다"""
    try:
        return plan_exec.expand_years(list(years or []))
    except ValueError:
        return list(years or [])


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
    if table.meta.get("every") and len(ps := table.periods()) > 1:
        # 매년 조건: 한 해 값만 보이면 판정이 "한 해만 봤다"고 건다. 기간과 해마다 값을 보인다
        base["year"], base["as_of"] = None, f"{ps[0]}~{ps[-1]}년"
        base["notes"].append(
            "해마다 값: "
            + "; ".join(
                f"{r} " + ", ".join(f"{p}년 {_num(table.rows[r].get(p), table.unit)}" for p in ps)
                for r in regions[:10]
            )
        )
    if (cond := table.meta.get("cond")) is not None:
        # 조건 걸러내기 결과 (filter): 순위가 아니다 (순위로 실으면 판정이 "걸러야 하는데 상위
        # N곳 순위로 답함"으로 거절하고, 0곳이면 "순위를 매길 자료가 없습니다"가 된다).
        # 문장은 뒤에 LLM 이 맡을 것이라 표시(filtered)와 조건 · 개수만 싣는다
        regions = sorted(regions, key=lambda r: (table.single(r) is None, -(table.single(r) or 0)))
        return {
            **base,
            "filtered": {
                "cond": _cond_text(
                    cond, table.unit, table.meta.get("base"), bool(table.meta.get("every"))
                ),
                "count": len(regions),
                "total": table.meta.get("total_regions") or len(regions),
            },
            "ranking": [{"rank": None, "region": r, "value": table.single(r)} for r in regions],
            "order": "높은 순",
            "level": level,
            "total_regions": table.meta.get("total_regions") or len(regions),
        }
    if (pair := table.meta.get("scalar")) is not None:
        # 값 하나끼리 계산 ('상위 3곳 평균 − 최하위'): 두 값을 함께 밝힌다
        unit = pair.get("unit")
        base["notes"].append(
            " · ".join(f"{name} {_num(v, unit)}" for name, v in (pair["a"], pair["b"]))
        )
    if (agg := table.meta.get("agg")) and agg.get("over") == "regions" and not agg.get("single"):
        members = agg.get("members") or []
        base["notes"].append(f"{plan_exec.AGG_KO[agg['how']]}을 낸 지역: {', '.join(members)}")
        if skipped := agg.get("skipped"):
            # 전체 지역을 모을 때 그해 값이 없는 지역(출범 전 등)은 빼고 모았다는 것을 밝힌다
            base["notes"].append(f"자료가 없어 빼고 계산한 지역: {', '.join(skipped)}")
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
        if not regs or t.meta.get("parent"):
            continue  # parent 는 값이 없다: 묶인 시군구는 _parents 가 밝힌다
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
def dictionary_handoff(name: str) -> dict:
    """사전 지표 하나만 쓰는 계획의 꾸러미 (통계표를 찾지 않는다)"""
    target = {"span": name, "dict": name, "question": name, "scope": "in"}
    return {"handoff": {"status": "ok", "targets": [target]}}


async def answer(
    question: str, parsed: dict, found: dict, trace: dict, fixed: dict | None = None
) -> dict | None:
    """복합 질문의 답. 계획을 못 세우거나 값을 못 내면 None (지금 경로의 답이 그대로 나간다).
    fixed: LLM 없이 세운 계획 (fixed_plan)"""
    from app.services import qa

    progress.now(progress.COMPUTE)

    h = (found or {}).get("handoff") or {}
    targets = [t for t in h.get("targets") or [] if (t.get("scope") or "in") == "in"]
    if not targets or h.get("status") not in ("ok", "partial_match"):
        return None
    if len(targets) == 1 and not targets[0].get("span"):
        # 지표 하나짜리 꾸러미는 지표 이름(span) 없이 질문 전체가 지표 글이 된다. 그대로 get 하면
        # '최근 5년 … 상위 3곳'을 지표로 찾아 사전 지표(총인구)를 못 쓰고 엉뚱한 표를 뒤진다.
        # 질문 이해의 지표가 사전에 있으면 그 이름으로 가져온다
        from app.services.statistics import indicators

        name = str(parsed.get("indicator") or "")
        if name and indicators.spec(name) is not None:
            targets = [{**targets[0], "span": name, "dict": name, "question": name}]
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
        p = fixed or await plan(question, spans, record)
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
    getter.districts = any(s["op"] == "parent" for s in p["steps"])
    asked_regions = [r for r in parsed.get("regions") or [] if r]
    if asked_regions and not any(s["op"] in ("rank", "filter", "pick") for s in p["steps"]):
        # 질문이 지역을 정했고(춘천시) 계획에 지역을 고르는 연산이 없으면, 계획이 get 을
        # '전체 지역'으로 두어도 그 지역만 가져온다 (시도 순위로 답하지 않게)
        for s in p["steps"]:
            if s["op"] == "get" and s.get("regions", "all") == "all":
                s["regions"] = list(asked_regions)
        getter.pinned = list(asked_regions)
    getter.need_nation = any(
        s.get("op") == "filter"
        and (cond := s.get("cond") or {})
        and next(iter(cond)) in ("above", "below")
        # 기준이 앞 step 의 값({"from_step": k})이면 전국 값은 필요 없다
        and not isinstance(cond[next(iter(cond))], dict)
        and (not isinstance(cond[next(iter(cond))], str) or cond[next(iter(cond))] == NATION)
        for s in p["steps"]
    )
    try:
        out, all_ = await plan_exec.run({"indicators": targets, **p}, getter, trace, up=up_region)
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
    level = getter._level(out.regions())
    result = _result(out, getter, level)
    result["notes"] += _parents(all_)
    if listed := _listed(p["steps"], (p.get("answer") or {}).get("step")):
        result["listed"] = {**listed, "count": len(out.regions())}
    leads = _lead(all_, p["steps"], (p.get("answer") or {}).get("with") or [])
    kept_notes = []
    for t in all_:
        if kept := t.meta.get("total_only"):
            # 더하려던 칸이 다른 쪽의 계 칸에 이미 들어 있어 계 값만 썼다 (plan_exec.combine)
            note = (
                f"'{kept['part']}'은(는) '{kept['dim']} {kept['total']}'에 이미 들어 있어 "
                f"더하지 않고 '{kept['total']}' 값으로 답했습니다."
            )
            if note not in kept_notes:
                kept_notes.append(note)
    leads[:0] = kept_notes
    if out.meta.get("from_to"):
        # 변화 표는 전 · 후 값까지: "서울 41.36% → 45.83% (+4.47%p)"
        leads.append(
            "지역별 전 → 후: " + ", ".join(f"{r} {_cell(out, r)}" for r in out.regions()[:10])
        )
    if assumed := _assumed(p["steps"], all_):
        result["assumed"] = assumed
    time_notes = getter.time_notes
    if times := _times(all_):
        # 두 자료의 최신 해가 달라 같은 해로 맞췄거나(또는 못 맞춰 각 해를 밝힘): "최신 2025년
        # 기준" 안내는 맞지 않는다
        result["times"] = times
        time_notes = times
    elif "~" in str(result.get("as_of") or "") and time_notes:
        # 여러 해 답(5년 합 · 매년)에 "2025년 기준으로 답했습니다"를 그대로 두면 판정이
        # "한 해만 봤다"고 건다. 기간을 밝힌다
        last = str(result["as_of"]).rstrip("년").split("~")[-1]
        time_notes = [f"{result['as_of']} 값으로 답했습니다 (가장 최근 자료인 {last}년까지)"]
    if unranked := result.get("unranked"):
        leads.append(f"값이 없어 순위에서 뺀 곳: {', '.join(unranked)}")
    result["notes"] = [
        *assumed,
        *result["notes"],
        *leads,
        *time_notes,
        "질문을 계산 순서로 나눠 차례로 계산했습니다",
    ]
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
