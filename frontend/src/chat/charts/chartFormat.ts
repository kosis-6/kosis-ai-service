import type { Chart, ChartRow, ChartView } from "../../api/types";
import type { MapShape } from "../maps";

const full = new Intl.NumberFormat("ko-KR", { maximumFractionDigits: 3 });
const compact = new Intl.NumberFormat("ko-KR", { notation: "compact", maximumFractionDigits: 1 });

export function formatValue(value: number | null | undefined): string {
  return value == null ? "–" : full.format(value);
}

export function axisTick(value: number, axisMax: number): string {
  return Math.abs(axisMax) >= 10_000 ? compact.format(value) : full.format(value);
}

export function shortUnit(unit: string | null | undefined): string {
  return unit && unit.length <= 2 ? unit : "";
}

export function withUnit(value: number | null | undefined, unit: string | null | undefined): string {
  return value == null ? "–" : `${full.format(value)}${shortUnit(unit)}`;
}

export function rowLabel(chart: Pick<Chart, "category">, row: Pick<ChartRow, "label">): string {
  return chart.category === "연도" ? `${row.label}년` : row.label;
}

export function labelWidth(rows: Pick<ChartRow, "label">[]): number {
  const longest = Math.max(0, ...rows.map((r) => r.label.length));
  return Math.min(168, Math.max(48, longest * 13 + 8));
}

export function maxAbs(rows: Pick<ChartRow, "value">[]): number {
  return Math.max(0, ...rows.map((r) => Math.abs(r.value ?? 0)));
}

export const PART_COLORS = [
  { fill: "#2a78d6", text: "#ffffff" },
  { fill: "#eb6834", text: "#ffffff" },
  { fill: "#1baf7a", text: "#ffffff" },
  { fill: "#eda100", text: "#0b0b0b" },
  { fill: "#e87ba4", text: "#ffffff" },
  { fill: "#008300", text: "#ffffff" },
];

export const LINE_COLORS = PART_COLORS.map((c) => c.fill);

export function seriesRows(chart: Pick<Chart, "rows" | "series">): Record<string, number | null>[] {
  const names = chart.series ?? [];
  return chart.rows.map((r) => {
    const row: Record<string, number | null> = { year: Number(r.label) };
    names.forEach((_, i) => {
      row[`s${i}`] = r.values?.[i] ?? null;
    });
    return row;
  });
}

export function seriesMax(chart: Pick<Chart, "rows">): number {
  return Math.max(0, ...chart.rows.flatMap((r) => (r.values ?? []).map((v) => Math.abs(v ?? 0))));
}

/** 남녀를 나란히 놓거나(묶음) 쌓거나(누적) 마주 놓는(피라미드) 막대의 행. total: 남녀 합 (더할 수 없는 값이면 null) */
export type PairRow = { label: string; s0: number | null; s1: number | null; total: number | null };

export function pairRows(chart: Pick<Chart, "rows">): PairRow[] {
  return chart.rows.map((r) => ({
    label: r.label,
    s0: r.values?.[0] ?? null,
    s1: r.values?.[1] ?? null,
    total: r.value ?? null,
  }));
}

/** 피라미드의 행: 나이가 많은 쪽이 위, 첫 값(남자)은 왼쪽으로 뻗게 음수로 */
export function pyramidRows(chart: Pick<Chart, "rows">): PairRow[] {
  return pairRows(chart)
    .map((r) => ({ ...r, s0: r.s0 == null ? null : -r.s0 }))
    .reverse();
}

/** 피라미드 가로축 한 칸: 가장 긴 막대를 담는 깔끔한 수 (한쪽에 두 칸) */
export function pyramidStep(max: number): number {
  if (!(max > 0)) return 1;
  const half = max / 2;
  const base = 10 ** Math.floor(Math.log10(half));
  return ([1, 1.2, 1.5, 2, 2.5, 3, 4, 5, 6, 8, 10].find((n) => n * base >= half) ?? 10) * base;
}

export function fitsLabel(share: number): boolean {
  return share >= 9;
}

export const MAX_OVERLAP = LINE_COLORS.length;

export type Panel = { name: string; points: { year: number; value: number | null }[]; change: number | null };

export function panels(chart: Pick<Chart, "rows" | "series">): Panel[] {
  return (chart.series ?? []).map((name, i) => {
    const points = chart.rows.map((r) => ({ year: Number(r.label), value: r.values?.[i] ?? null }));
    const known = points.filter((p): p is { year: number; value: number } => p.value != null);
    const first = known[0]?.value;
    const last = known[known.length - 1]?.value;
    const change =
      known.length >= 2 && first ? Math.round(((last! - first) / Math.abs(first)) * 1000) / 10 : null;
    return { name, points, change };
  });
}

export function changeText(change: number | null): string {
  if (change == null) return "";
  return `${change > 0 ? "+" : ""}${full.format(change)}%`;
}

// 보기 이름 (보기 버튼 · 안내). 지역이 많은 꺾은선은 '지역별'
export const VIEW_LABELS: Record<ChartView, string> = {
  line: "꺾은선",
  bar: "막대",
  table: "표",
  pie: "원그래프",
  change: "증감",
  scatter: "산점도",
  map: "지도",
  stack: "누적",
  pyramid: "피라미드",
};

/** 그릴 수 있는 보기. 서버가 정한 목록(chart.views)을 따르고, 없으면(예전에 저장한 대화) 종류로 정한다 */
export function chartViews(chart: Pick<Chart, "type" | "views" | "series" | "crowded">): ChartView[] {
  if (chart.views?.length) return chart.views;
  const crowded = chart.crowded ?? (chart.series?.length ?? 0) > MAX_OVERLAP;
  if (chart.type === "line") return crowded ? ["line", "table"] : ["line", "bar", "table"];
  return ["bar", "table"];
}

/** 막대에서 줄인 항목까지 모두 담는 보기인가 (지도 · 묶은 원그래프). '일부만 그렸습니다' 안내가 맞지 않는다 */
export function showsAll(chart: Pick<Chart, "map" | "pie">, view: ChartView | null | undefined): boolean {
  return (view === "map" && Boolean(chart.map)) || (view === "pie" && Boolean(chart.pie));
}

// 지도 · 증감 색 (dataviz 검증: 지도 단계는 한 색의 밝기 순서 · 표면 대비 2:1 이상, 증감 두 색은 3:1 이상)
export const MAP_STEPS = ["#97bc9f", "#6f9d7c", "#4f7f60", "#336448", "#1b4632"];
export const UP_STEPS = ["#f19a9a", "#d93a3b"]; // 늘어남: 연한 → 진한
export const DOWN_STEPS = ["#84b9f3", "#257de0"]; // 줄어듦: 연한 → 진한
export const UP = UP_STEPS[1];
export const DOWN = DOWN_STEPS[1];
export const NO_DATA = "#eef1ec";

/** 증감의 단위: 비율(%)의 차이는 %p */
export function changeUnit(unit: string | null | undefined): string {
  return unit === "%" ? "%p" : unit ?? "";
}

function decimals(n: number): number {
  const text = String(n);
  return text.includes(".") ? text.split(".")[1].length : 0;
}

/** 두 값의 차이를 입력 자릿수로 반올림 (0.1 + 0.2 같은 부동소수 오차를 없앤다) */
export function difference(to: number, from: number): number {
  const places = Math.max(decimals(to), decimals(from));
  return Number((to - from).toFixed(places));
}

export type ChangeRow = { label: string; value: number | null; from: string; to: string };

/** 증감 막대의 행. 꺾은선 하나는 해마다 앞 해 대비, 여러 개(지역별)는 지역마다 처음 대비 마지막 해 */
export function changeRows(chart: Pick<Chart, "rows" | "series">): ChangeRow[] {
  if (!chart.series?.length) {
    return chart.rows.slice(1).map((r, i) => {
      const before = chart.rows[i];
      const value = r.value != null && before.value != null ? difference(r.value, before.value) : null;
      return { label: r.label, value, from: before.label, to: r.label };
    });
  }
  return chart.series
    .map((name, j) => {
      const known = chart.rows
        .map((r) => ({ label: r.label, value: r.values?.[j] ?? null }))
        .filter((p): p is { label: string; value: number } => p.value != null);
      const first = known[0];
      const last = known[known.length - 1];
      const value = known.length >= 2 ? difference(last.value, first.value) : null;
      return { label: name, value, from: first?.label ?? "", to: last?.label ?? "" };
    })
    .sort((a, b) => (b.value ?? -Infinity) - (a.value ?? -Infinity));
}

/** 값을 칠할 구간의 경계. 값 수가 비슷하게 나뉘도록 (분위수) 최대 steps개 구간 */
export function quantileBreaks(values: number[], steps: number): number[] {
  const sorted = [...values].sort((a, b) => a - b);
  const distinct = new Set(sorted).size;
  const k = Math.min(steps, distinct);
  const breaks: number[] = [];
  for (let i = 1; i < k; i++) {
    const at = sorted[Math.min(sorted.length - 1, Math.floor((i * sorted.length) / k))];
    if (!breaks.length || at > breaks[breaks.length - 1]) breaks.push(at);
  }
  return breaks;
}

/** breaks로 나눈 구간 번호 (경계값은 위 구간) */
export function binOf(value: number, breaks: number[]): number {
  let i = 0;
  while (i < breaks.length && value >= breaks[i]) i++;
  return i;
}

export type MapScale = {
  color: (value: number | null | undefined) => string;
  legend: { color: string; label: string }[];
  diverging: boolean;
};

/** 지도 색. 값이 모두 0 이상이면 한 색의 진하기(분위수 5구간), 늘고 준 값(음수 포함)이면
 *  줄어듦 파랑 · 늘어남 빨강 두 단계씩 (0이 가운데) */
export function mapScale(values: number[], unit: string): MapScale {
  const fmt = (v: number) => withUnit(v, unit);
  if (values.some((v) => v < 0) && values.some((v) => v > 0)) {
    const down = values.filter((v) => v < 0).map((v) => -v);
    const up = values.filter((v) => v > 0);
    const mid = (xs: number[]) => [...xs].sort((a, b) => a - b)[Math.floor(xs.length / 2)];
    const [d, u] = [mid(down), mid(up)];
    return {
      diverging: true,
      color: (v) =>
        v == null ? NO_DATA : v < 0 ? DOWN_STEPS[-v >= d ? 1 : 0] : v > 0 ? UP_STEPS[v >= u ? 1 : 0] : NO_DATA,
      legend: [
        { color: DOWN_STEPS[1], label: `${fmt(-d)} 이하` },
        { color: DOWN_STEPS[0], label: `${fmt(-d)} ~ 0` },
        { color: UP_STEPS[0], label: `0 ~ ${fmt(u)}` },
        { color: UP_STEPS[1], label: `${fmt(u)} 이상` },
      ],
    };
  }
  const breaks = quantileBreaks(values, MAP_STEPS.length);
  // 구간 수가 적으면 진한 쪽 단계를 고르게 쓴다
  const steps = MAP_STEPS.slice(MAP_STEPS.length - breaks.length - 1);
  const lo = Math.min(...values);
  const hi = Math.max(...values);
  const edges = [lo, ...breaks, hi];
  return {
    diverging: false,
    color: (v) => (v == null ? NO_DATA : steps[binOf(v, breaks)]),
    legend: steps.map((color, i) => ({
      color,
      label: i === steps.length - 1 ? `${fmt(edges[i])} 이상` : `${fmt(edges[i])} ~ ${fmt(edges[i + 1])}`,
    })),
  };
}

// 결과의 지역 이름이 예전 이름이면 지도(2025년 말 경계)의 이름으로
const RENAMED: [RegExp, string][] = [
  [/^강원도(?= |$)/, "강원특별자치도"],
  [/^전라북도(?= |$)/, "전북특별자치도"],
  [/^경상북도 군위군$/, "대구광역시 군위군"],
];

export function mapName(label: string): string {
  return RENAMED.reduce((name, [from, to]) => name.replace(from, to), label);
}

const SIDO_SHORT: Record<string, string> = {
  서울특별시: "서울", 부산광역시: "부산", 대구광역시: "대구", 인천광역시: "인천", 광주광역시: "광주",
  대전광역시: "대전", 울산광역시: "울산", 세종특별자치시: "세종", 경기도: "경기", 충청북도: "충북",
  충청남도: "충남", 전라남도: "전남", 경상북도: "경북", 경상남도: "경남", 제주특별자치도: "제주",
  강원특별자치도: "강원", 전북특별자치도: "전북", 강원도: "강원", 전라북도: "전북",
};

/** 점 · 지도 이름표에 쓰는 짧은 지역 이름 ('서울특별시' → '서울', '경기도 수원시' → '수원시') */
export function shortRegion(label: string): string {
  const [head, ...rest] = label.split(" ");
  return rest.length ? rest.join(" ") : SIDO_SHORT[head] ?? head;
}

/** 경로에서 꼭짓점 범위 [왼쪽, 위, 오른쪽, 아래] */
function bounds(paths: string[]): [number, number, number, number] {
  let [x0, y0, x1, y1] = [Infinity, Infinity, -Infinity, -Infinity];
  for (const d of paths) {
    const nums = d.match(/-?\d+(?:\.\d+)?/g) ?? [];
    for (let i = 0; i + 1 < nums.length; i += 2) {
      const x = Number(nums[i]);
      const y = Number(nums[i + 1]);
      [x0, y0, x1, y1] = [Math.min(x0, x), Math.min(y0, y), Math.max(x1, x), Math.max(y1, y)];
    }
  }
  return [x0, y0, x1, y1];
}

/** 지도에 그릴 지역 · 범위 · 색 (화면과 보고서가 함께 쓴다). 지도로 그릴 값이 없으면 null */
export function mapLayout(chart: Pick<Chart, "map" | "unit">, shape: MapShape) {
  if (!chart.map) return null;
  const values = new Map(chart.map.rows.map((r) => [mapName(r.label), r.value]));
  const scale = mapScale(chart.map.rows.map((r) => r.value).filter((v): v is number => v != null), chart.unit);
  // 시군구가 모두 한 시도 안이면 그 시도만 그린다 ('서울 구별' 지도를 전국 지도로 그리면 보이지 않는다)
  const sido = new Set([...values.keys()].map((n) => n.split(" ")[0]));
  const regions =
    shape.level === "시군구" && sido.size === 1
      ? shape.regions.filter((r) => r.name.split(" ")[0] === [...sido][0])
      : shape.regions;
  let viewBox = shape.viewBox.split(" ").map(Number);
  let stroke = 0.6;
  if (regions.length !== shape.regions.length) {
    const [x0, y0, x1, y1] = bounds(regions.map((r) => r.d));
    const pad = Math.max(x1 - x0, y1 - y0) * 0.04;
    viewBox = [x0 - pad, y0 - pad, x1 - x0 + 2 * pad, y1 - y0 + 2 * pad];
    stroke = 0.6 * (viewBox[2] / 568);
  }
  return {
    regions,
    values,
    viewBox: viewBox as [number, number, number, number],
    stroke,
    legend: scale.legend,
    missing: regions.some((r) => !values.has(r.name)),
    color: (r: { name: string }) => scale.color(values.get(r.name)),
    // 이름을 적을 자리: 섬을 뺀 가장 큰 덩어리의 가운데
    center: (r: { d: string }) => {
      const size = (b: number[]) => (b[2] - b[0]) * (b[3] - b[1]);
      const parts = r.d.split(/(?=M)/).filter((d) => d.trim()).map((d) => bounds([d]));
      const [x0, y0, x1, y1] = parts.reduce((a, b) => (size(b) > size(a) ? b : a));
      return { x: (x0 + x1) / 2, y: (y0 + y1) / 2, area: (x1 - x0) * (y1 - y0) };
    },
  };
}
