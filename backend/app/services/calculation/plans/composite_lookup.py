"""복합 계산 계획의 각 조회 단계에서 통계값을 가져온다."""

from __future__ import annotations

from typing import Any

from app.services.calculation import composite
from app.services.calculation.plan_exec import PlanError, Table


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
        if isinstance(regions, list) and regions and all(composite._is_sido(r) for r in regions):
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
        base = composite.YEARS_IN_TEXT.sub("", target.get("question") or self.question).strip()
        span = _span(target)
        if composite.RATIO_WORD.search(span) and not composite.RATIO_WORD.search(base):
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
        """실제로 쓴 자료의 시점 안내를 복합 답에 옮긴다."""
        from app.services.presentation import result_description

        for n in r.get("notes") or []:
            n = str(n)
            if any(k in n for k in result_description.DATA_TIME_NOTE) and n not in self.time_notes:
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
                rows.setdefault(composite.NATION, {})[period] = nation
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
