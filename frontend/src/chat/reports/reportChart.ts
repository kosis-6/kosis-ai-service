import type { Chart } from "../../api/types";
import {
  DOWN,
  LINE_COLORS,
  NO_DATA,
  PART_COLORS,
  UP,
  axisTick,
  changeRows,
  changeUnit,
  chartViews,
  fitsLabel,
  mapLayout,
  pairRows,
  shortRegion,
  showsAll,
} from "../charts/chartFormat";
import type { MapShape } from "../maps";

export type Maps = Partial<Record<MapShape["level"], MapShape>>;

export const escape = (value: unknown) => String(value ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]!
));
export const number = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
export const value = (v: unknown) => v == null || (typeof v === "number" && !Number.isFinite(v))
  ? "자료 없음" : typeof v === "number" ? v.toLocaleString("ko-KR", { maximumFractionDigits: 20 }) : String(v);

const SERIES = "#245941";
const colors = LINE_COLORS;
const PANEL = "#f7faf5";
const GRID = "#e1e9df";

/** 그림 영역의 바탕 판 (12/08 세진: 보고서 그래프도 화면처럼 바탕과 격자).
 *  rect 가 아니라 path — 막대(rect) 수로 그래프를 읽는 곳과 섞이지 않게 */
function panel(x: number, y: number, w: number, h: number, r = 8): string {
  const [iw, ih] = [w - 2 * r, h - 2 * r];
  return `<path class="chart-panel" d="M${x + r} ${y}h${iw}a${r} ${r} 0 0 1 ${r} ${r}v${ih}a${r} ${r} 0 0 1 ${-r} ${r}h${-iw}a${r} ${r} 0 0 1 ${-r} ${-r}v${-ih}a${r} ${r} 0 0 1 ${r} ${-r}z" fill="${PANEL}"/>`;
}

/** 값이 가로로 가는 그래프의 세로 격자: lo~hi 안의 눈금마다 선, 아래에 눈금 글 (막대 위치는 그대로) */
function vGrid(lo: number, hi: number, x: (n: number) => number, top: number, bottom: number, labels = true): string {
  const most = Math.max(Math.abs(lo), Math.abs(hi));
  return axisTicks([lo, hi], false)
    .filter((t) => t >= lo - 1e-9 && t <= hi + 1e-9)
    .map((t) => `<line x1="${x(t)}" y1="${top}" x2="${x(t)}" y2="${bottom}" stroke="${GRID}"/>${labels ? `<text x="${x(t)}" y="${bottom + 14}" text-anchor="middle" fill="#5c6b62">${escape(axisTick(t, most))}</text>` : ""}`)
    .join("");
}

function gridSvg(chart: Chart): string {
  const cells = (chart.series ?? []).map((name, j) => {
    const pts = chart.rows
      .map((r, i) => ({ i, v: r.values?.[j] }))
      .filter((p): p is { i: number; v: number } => number(p.v));
    if (!pts.length) return "";
    const lo = Math.min(...pts.map((p) => p.v)), hi = Math.max(...pts.map((p) => p.v)), span = hi - lo || 1;
    const x = (i: number) => 8 + (i / Math.max(1, chart.rows.length - 1)) * 204;
    const y = (v: number) => 70 - ((v - lo) / span) * 56;
    const line = pts.map((p) => `${x(p.i)},${y(p.v)}`).join(" ");
    const lastPt = pts[pts.length - 1];
    return `<div class="report-cell"><h4>${escape(name)}</h4><p>${escape(`${chart.rows[lastPt.i].label}년 ${value(lastPt.v)} ${chart.unit}`)}</p><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 220 78" role="img" aria-label="${escape(name)}">${panel(2, 2, 216, 74, 6)}<polyline points="${line}" fill="none" stroke="#245941" stroke-width="2"/></svg></div>`;
  }).join("");
  return `<figure><h3>${escape(chart.title)}</h3><p>단위: ${escape(chart.unit)} · 지역이 많아 지역마다 따로 그렸습니다. 세로축은 지역마다 다릅니다</p><div class="report-grid">${cells}</div></figure>`;
}

function scatterSvg(chart: Chart): string {
  const [xName, yName] = chart.series ?? ["", ""];
  const [xUnit, yUnit] = chart.units ?? ["", ""];
  const pts = chart.rows.flatMap((r) => {
    const [x, y] = r.values ?? [];
    return number(x) && number(y) ? [{ label: r.label, x, y }] : [];
  });
  if (!pts.length) return "";
  const span = (vs: number[]) => {
    const lo = Math.min(...vs), hi = Math.max(...vs), pad = (hi - lo || Math.abs(hi) || 1) * 0.08;
    return [lo - pad, hi + pad];
  };
  const [x0, x1] = span(pts.map((p) => p.x));
  const [y0, y1] = span(pts.map((p) => p.y));
  const x = (v: number) => 90 + (v - x0) / (x1 - x0) * 620;
  const y = (v: number) => 300 - (v - y0) / (y1 - y0) * 260;
  let marks = panel(90, 40, 620, 260, 6);
  marks += vGrid(x0, x1, x, 40, 300, false);
  const yMost = Math.max(Math.abs(y0), Math.abs(y1));
  const yTicks = axisTicks([y0, y1], false).filter((t) => t > y0 && t < y1);
  marks += yTicks
    .map((t) => `<line x1="90" y1="${y(t)}" x2="710" y2="${y(t)}" stroke="${GRID}"/><text x="84" y="${y(t) + 4}" text-anchor="end">${escape(axisTick(t, yMost))}</text>`).join("");
  marks += `<line x1="90" y1="300" x2="710" y2="300" stroke="#c2c2c2"/><line x1="90" y1="40" x2="90" y2="300" stroke="#c2c2c2"/>`;
  marks += `<text x="90" y="318" text-anchor="middle">${escape(value(Number(x0.toPrecision(3))))}</text><text x="710" y="318" text-anchor="middle">${escape(value(Number(x1.toPrecision(3))))}</text>`;
  // 세로 눈금 글이 있으면 끝값은 겹치므로 뺀다
  if (yTicks.length < 2) marks += `<text x="84" y="304" text-anchor="end">${escape(value(Number(y0.toPrecision(3))))}</text><text x="84" y="44" text-anchor="end">${escape(value(Number(y1.toPrecision(3))))}</text>`;
  pts.forEach((p) => {
    const title = escape(`${p.label}: ${xName} ${value(p.x)}${xUnit} · ${yName} ${value(p.y)}${yUnit}`);
    marks += `<circle cx="${x(p.x)}" cy="${y(p.y)}" r="4" fill="${SERIES}"><title>${title}</title></circle>`;
    if (pts.length <= 20) marks += `<text x="${x(p.x) + 7}" y="${y(p.y) + 4}">${escape(shortRegion(p.label))}</text>`;
  });
  marks += `<text x="400" y="345" text-anchor="middle">${escape(`${xName}${xUnit ? ` (${xUnit})` : ""}`)} →</text><text x="20" y="30">↑ ${escape(`${yName}${yUnit ? ` (${yUnit})` : ""}`)}</text>`;
  return `<figure><h3>${escape(chart.title)}</h3><p>점 하나가 지역 하나 · 가로: ${escape(xName)} · 세로: ${escape(yName)}</p><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 780 360" role="img" aria-label="${escape(chart.title)}" font-family="sans-serif" font-size="12">${marks}</svg>${chart.note ? `<p>${escape(chart.note)}</p>` : ""}</figure>`;
}

function changeSvg(chart: Chart): string {
  const rows = changeRows(chart);
  const unit = changeUnit(chart.unit);
  const all = rows.map((r) => r.value).filter(number);
  if (!all.length) return "";
  const width = 780, left = 150, right = 730;
  const height = Math.max(140, rows.length * 32 + 65);
  const lo = Math.min(0, ...all), hi = Math.max(0, ...all), span = hi - lo || 1;
  const x = (n: number) => left + (n - lo) / span * (right - left - 80);
  let marks = panel(left - 6, 8, right + 24 - left, height - 37);
  marks += vGrid(lo, hi, x, 15, height - 35);
  marks += `<line x1="${x(0)}" y1="15" x2="${x(0)}" y2="${height - 35}" stroke="#777"/>`;
  rows.forEach((r, i) => {
    const n = r.value, y = 25 + i * 32;
    marks += `<text x="140" y="${y + 15}" text-anchor="end">${escape(chart.series?.length ? r.label : `${r.label}년`)}</text>`;
    if (number(n)) marks += `<rect x="${Math.min(x(0), x(n))}" y="${y}" width="${Math.abs(x(n) - x(0))}" height="20" fill="${n < 0 ? DOWN : UP}"/><text x="${Math.max(x(n), x(0)) + 8}" y="${y + 15}">${escape(`${n > 0 ? "+" : ""}${value(n)}`)}</text>`;
  });
  const basis = chart.series?.length ? "처음 대비 마지막 해" : "앞 해 대비";
  return `<figure><h3>${escape(chart.title)}</h3><p>단위: ${escape(unit)} · ${basis} 증감 · 늘어남은 빨강, 줄어듦은 파랑</p><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escape(chart.title)}" font-family="sans-serif" font-size="12">${marks}</svg></figure>`;
}

function pairSvg(chart: Chart): string {
  const view = chart.view ?? chartViews(chart)[0];
  const pyramid = view === "pyramid", stacked = view === "stack";
  const names = chart.series ?? [];
  const rows = pyramid ? pairRows(chart).reverse() : pairRows(chart);
  const all = rows.flatMap((r) => [r.s0, r.s1]).filter(number);
  if (!all.length) return "";
  const left = 150, right = 640;
  const pitch = pyramid ? 20 : stacked ? 28 : 40;
  const height = rows.length * pitch + 70;
  const most = Math.max(0, ...(stacked ? rows.map((r) => r.total ?? 0) : all));
  const zero = pyramid ? (left + 85 + right) / 2 : left;
  const width = (n: number) => Math.abs(n) / (most || 1) * (pyramid ? (right - left - 85) / 2 : right - left);
  const rect = (x: number, y: number, n: number, h: number, i: number, label: string) =>
    `<rect x="${x}" y="${y}" width="${width(n)}" height="${h}" fill="${colors[i]}"><title>${escape(`${label} ${names[i] ?? ""}: ${value(n)} ${chart.unit}`)}</title></rect>`;
  const text = (x: number, y: number, n: number, end = false) => `<text x="${x}" y="${y}"${end ? ' text-anchor="end"' : ""}>${escape(value(n))}</text>`;
  const gridBottom = 34 + rows.length * pitch - 2;
  const most0 = most || 1;
  let marks = panel(left - 6, 26, right + 86 - left, gridBottom - 20);
  marks += pyramid
    ? vGrid(0, most0, (t) => zero + 1 + width(t), 28, gridBottom) + vGrid(0, most0, (t) => zero - 1 - width(t), 28, gridBottom).replace(/<text[^>]*>0<\/text>/, "")
    : vGrid(0, most0, (t) => zero + width(t), 28, gridBottom);
  marks += names.map((name, i) => `<rect x="${left + i * 90}" y="8" width="10" height="10" fill="${colors[i]}"/><text x="${left + 15 + i * 90}" y="17">${escape(name)}</text>`).join("");
  rows.forEach((r, i) => {
    const y = 34 + i * pitch;
    marks += `<text x="140" y="${y + pitch / 2 + 1}" text-anchor="end">${escape(r.label)}</text>`;
    const pair = [r.s0, r.s1];
    if (pyramid) {
      if (number(r.s0)) marks += rect(zero - 1 - width(r.s0), y, r.s0, 16, 0, r.label) + text(zero - 7 - width(r.s0), y + 12, r.s0, true);
      if (number(r.s1)) marks += rect(zero + 1, y, r.s1, 16, 1, r.label) + text(zero + 7 + width(r.s1), y + 12, r.s1);
    } else if (stacked) {
      let x = zero;
      pair.forEach((n, j) => {
        if (!number(n)) return;
        marks += rect(x, y, n, 20, j, r.label);
        x += width(n) + 2;
      });
      if (number(r.total)) marks += text(x + 6, y + 15, r.total);
    } else {
      pair.forEach((n, j) => {
        if (number(n)) marks += rect(zero, y + j * 17, n, 15, j, r.label) + text(zero + width(n) + 8, y + 12 + j * 17, n);
      });
    }
  });
  const basis = stacked ? ` · 막대 끝의 수는 ${names.join("와 ")}를 더한 수` : "";
  return `<figure><h3>${escape(chart.title)}</h3><p>단위: ${escape(chart.unit)}${escape(basis)}</p><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 780 ${height}" role="img" aria-label="${escape(chart.title)}" font-family="sans-serif" font-size="12">${marks}</svg>${chart.note ? `<p>${escape(chart.note)}</p>` : ""}</figure>`;
}

export function axisTicks(values: number[], zero: boolean): number[] {
  const lo = Math.min(...values, ...(zero ? [0] : [])), hi = Math.max(...values, ...(zero ? [0] : []));
  const span = hi - lo || Math.abs(hi) || 1;
  const base = 10 ** Math.floor(Math.log10(span / 4));
  const step = ([1, 2, 2.5, 5, 10].find((n) => n * base >= span / 4) ?? 10) * base;
  const from = Math.floor(lo / step), to = Math.max(from + 1, Math.ceil(hi / step));
  return Array.from({ length: to - from + 1 }, (_, i) => Number(((from + i) * step).toPrecision(12)));
}

type Key = { color: string; name: string; value?: string };

function legend(keys: Key[], source = ""): string {
  const items = keys.map((k) => `<li><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10" aria-hidden="true"><rect width="10" height="10" rx="2" fill="${k.color}"/></svg>${escape(k.name)}${k.value ? `<b>${escape(k.value)}</b>` : ""}</li>`).join("");
  return `<ul class="legend">${items}</ul>${source ? `<p class="map-source">${escape(source)}</p>` : ""}`;
}

type Frame = { width?: number; height: number; unit?: string; before?: string; beside?: string };

function figure(chart: Chart, marks: string, { width = 780, height, unit, before = "", beside }: Frame): string {
  const svg = `<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escape(chart.title)}" font-family="sans-serif" font-size="12">${marks}</svg>`;
  const body = beside == null ? `${before}${svg}` : `<div class="split${chart.view === "map" ? " map" : ""}">${svg}<div>${beside}</div></div>`;
  return `<figure><h3>${escape(chart.title)}</h3><p>단위: ${escape(unit ?? chart.unit)}</p>${body}${chart.note && !showsAll(chart, chart.view) ? `<p>${escape(chart.note)}</p>` : ""}</figure>`;
}

const REF = "#b4532a";
const chartRefs = (chart: Chart) => (chart.refs ?? []).filter((r) => number(r.value));
export const unitFirst = (unit = "") => /^\d/.test(unit) || unit.endsWith("당");

function refNote(chart: Chart, refs: ReturnType<typeof chartRefs>): string {
  if (!refs.length) return "";
  const names = refs.map((r) => {
    const shown = unitFirst(chart.unit) ? `${chart.unit} ${value(r.value)}` : `${value(r.value)}${chart.unit}`;
    return `${r.label} ${shown}`;
  });
  return `<p>${escape(`기준선: ${names.join(" · ")}`)}</p>`;
}

function trendSvg(chart: Chart): string {
  const rows = chart.rows;
  const named = Boolean(chart.series?.length);
  const series = named ? chart.series! : [chart.title];
  const get = (i: number, j: number) => named ? rows[i].values?.[j] : rows[i].value;
  const all = rows.flatMap((_, i) => series.map((_, j) => get(i, j))).filter(number);
  if (!all.length) return "";
  const refs = chartRefs(chart);
  all.push(...refs.map((r) => r.value));
  const bar = chart.view === "bar";
  const left = 66, right = 756, top = 26, bottom = 226;
  const ticks = axisTicks(all, bar);
  const lo = ticks[0], hi = ticks[ticks.length - 1];
  const years = rows.map((r) => Number(r.label));
  const numeric = years.every(Number.isFinite) && Math.max(...years) > Math.min(...years);
  const inset = bar ? 40 : 16;
  const x = (i: number) => left + inset + (right - left - inset * 2) * (numeric
    ? (years[i] - Math.min(...years)) / (Math.max(...years) - Math.min(...years))
    : i / Math.max(1, rows.length - 1));
  const y = (n: number) => bottom - (n - lo) / (hi - lo) * (bottom - top);
  const most = Math.max(...all.map(Math.abs));
  let marks = panel(left, top - 10, right - left, bottom - top + 10);
  marks += ticks.map((t) => `<line x1="${left}" y1="${y(t)}" x2="${right}" y2="${y(t)}" stroke="#e1e9df"/><text x="${left - 8}" y="${y(t) + 4}" text-anchor="end">${escape(axisTick(t, most))}</text>`).join("");
  const spacing = Math.min(...rows.slice(1).map((_, i) => Math.abs(x(i + 1) - x(i))).filter((n) => n > 0), 60);
  const barWidth = Math.min(28, spacing * .8 / series.length);
  const tone = (j: number) => named ? colors[j % colors.length] : SERIES;
  series.forEach((name, j) => {
    let segment: string[] = [];
    const flush = () => { if (segment.length) marks += `<polyline points="${segment.join(" ")}" fill="none" stroke="${tone(j)}" stroke-width="2"/>`; segment = []; };
    rows.forEach((r, i) => {
      const n = get(i, j);
      if (!number(n)) { flush(); return; }
      const title = escape(`${name} ${r.label}: ${value(n)} ${chart.unit}`);
      if (bar) {
        const bx = x(i) + (j - series.length / 2) * barWidth;
        marks += `<rect x="${bx}" y="${Math.min(y(0), y(n))}" width="${barWidth}" height="${Math.abs(y(0) - y(n))}" fill="${tone(j)}"><title>${title}</title></rect>`;
        return;
      }
      segment.push(`${x(i)},${y(n)}`);
      marks += `<circle cx="${x(i)}" cy="${y(n)}" r="3" fill="${tone(j)}"><title>${title}</title></circle>`;
    });
    flush();
  });
  if (!named) {
    const known = rows.flatMap((r, i) => number(r.value) ? [{ i, v: r.value }] : []);
    for (const p of new Set([known[0], known[known.length - 1]])) {
      const side = bar || p !== known[0] ? "middle" : "start";
      marks += `<text x="${x(p.i) - (side === "start" ? 2 : 0)}" y="${y(p.v) - (p.v < 0 && bar ? -16 : 9)}" text-anchor="${side}" fill="#173b2e">${escape(value(p.v))}</text>`;
    }
  }
  const every = Math.ceil(rows.length / 12);
  rows.forEach((r, i) => {
    const end = i === rows.length - 1;
    if (end || (i % every === 0 && rows.length - 1 - i >= every)) marks += `<text x="${x(i)}" y="${bottom + 20}" text-anchor="middle">${escape(r.label)}</text>`;
  });
  for (const [i, r] of refs.entries()) {
    marks += `<line x1="${left}" y1="${y(r.value)}" x2="${right}" y2="${y(r.value)}" stroke="${REF}" stroke-dasharray="5 4"/><text x="${right}" y="${y(r.value) + (i % 2 ? 14 : -4)}" text-anchor="end" fill="${REF}">${escape(r.label)}</text>`;
  }
  const before = named ? legend(series.map((name, j) => ({ color: tone(j), name }))) : "";
  return figure(chart, marks, { height: bottom + 30, before }) + refNote(chart, refs);
}

function partsSvg(chart: Chart): string {
  const rows = ((chart.view === "pie" && chart.pie) || chart.rows).flatMap((r, i) => number(r.value) && r.value > 0
    ? [{ ...r, value: r.value, tone: PART_COLORS[i % PART_COLORS.length] }] : []);
  const total = rows.reduce((sum, r) => sum + r.value, 0);
  if (!total) return "";
  const keys = rows.map((r) => ({
    color: r.tone.fill,
    name: r.label,
    value: `${value(r.value)}${chart.unit}${r.count == null ? "" : ` · ${value(r.count)}${chart.count_unit ?? ""}`}`,
  }));
  const inside = (x: number, y: number, r: (typeof rows)[number]) => fitsLabel(r.value)
    ? `<text x="${x}" y="${y}" text-anchor="middle" font-weight="600" fill="${r.tone.text}">${escape(`${value(r.value)}${chart.unit}`)}</text>` : "";
  let at = 0;
  if (chart.view !== "pie") {
    const marks = rows.map((r) => {
      const width = r.value / total * 780, x = at;
      at += width;
      return `<rect x="${x}" y="0" width="${Math.max(0, width - 2)}" height="44" fill="${r.tone.fill}"><title>${escape(r.label)}</title></rect>${inside(x + width / 2 - 1, 27, r)}`;
    }).join("");
    return figure(chart, marks, { height: 44 }).replace("</svg>", `</svg>${legend(keys)}`);
  }
  const radius = 84, round = 2 * Math.PI * radius;
  const marks = rows.map((r) => {
    const share = r.value / total, length = Math.max(0.5, share * round - (rows.length > 1 ? 2 : 0));
    const middle = (at + share / 2) * 2 * Math.PI;
    const slice = `<circle cx="120" cy="120" r="${radius}" fill="none" stroke="${r.tone.fill}" stroke-width="52" stroke-dasharray="${length} ${round - length}" transform="rotate(${at * 360 - 90} 120 120)"><title>${escape(r.label)}</title></circle>`;
    at += share;
    return slice + inside(120 + radius * Math.sin(middle), 124 - radius * Math.cos(middle), r);
  }).join("");
  return figure(chart, marks, { width: 240, height: 240, beside: legend(keys) });
}

type Name = { name: string; at: { x: number; y: number; area: number } };

function placeNames(names: Name[], size: number): { name: string; x: number; y: number }[] {
  const placed: { name: string; x: number; y: number; half: number }[] = [];
  const steps = [[0, 0], [0, 1.2], [0, -1.2], [1.8, 0], [-1.8, 0], [0, 2.4], [0, -2.4], [2.4, 2.4], [-2.4, 2.4]];
  for (const { name, at } of [...names].sort((a, b) => a.at.area - b.at.area)) {
    const half = name.length * size / 2;
    const spot = steps.map(([dx, dy]) => ({ x: at.x + dx * size, y: at.y + dy * size }))
      .find((p) => placed.every((q) => Math.abs(p.x - q.x) >= half + q.half || Math.abs(p.y - q.y) >= size * 1.1));
    if (spot) placed.push({ name, ...spot, half });
  }
  return placed;
}

const LABELED = 31;

function mapSvg(chart: Chart, shape: MapShape): string {
  const map = mapLayout(chart, shape);
  if (!map) return "";
  const [x0, y0, width, height] = map.viewBox;
  const size = width / 34;
  const shapes = map.regions.map((r) => `<path d="${escape(r.d)}" fill="${map.color(r)}" fill-rule="evenodd" stroke="#ffffff" stroke-width="${map.stroke}"><title>${escape(`${r.name}: ${value(map.values.get(r.name))} ${chart.unit}`)}</title></path>`).join("");
  const names = map.regions.length > LABELED ? "" : placeNames(map.regions.map((r) => ({ name: shortRegion(r.name), at: map.center(r) })), size)
    .map((l) => `<text x="${l.x}" y="${l.y + size * .35}" text-anchor="middle" font-size="${size}" font-weight="600" fill="#173b2e" stroke="#ffffff" stroke-width="${size * .22}" stroke-linejoin="round" paint-order="stroke">${escape(l.name)}</text>`).join("");
  const keys = [
    ...map.legend.map((l) => ({ color: l.color, name: l.label })),
    ...(map.missing ? [{ color: NO_DATA, name: "자료 없음" }] : []),
  ];
  const svg = figure(chart, shapes + names, { width, height, beside: legend(keys, shape.source) });
  return svg.replace(`viewBox="0 0 ${width} ${height}"`, `viewBox="${x0} ${y0} ${width} ${height}"`);
}

function barSvg(chart: Chart): string {
  const rows = chart.rows;
  const all = rows.map((r) => r.value).filter(number);
  if (!all.length) return "";
  const refs = chartRefs(chart);
  all.push(...refs.map((r) => r.value));
  const short = (label: string) => label.length > 20 ? `${label.slice(0, 19)}…` : label;
  const left = Math.min(260, Math.max(90, ...rows.map((r) => short(r.label).length * 12 + 18))), right = 730;
  const rowsBottom = 10 + rows.length * 32;
  const height = rows.length * 32 + (refs.length ? 65 : 24) + 18;
  const signed = all.some((n) => n < 0);
  const lo = Math.min(0, ...all), hi = Math.max(0, ...all), span = hi - lo || 1;
  const x = (n: number) => left + (n - lo) / span * (right - left - 80);
  let marks = panel(left - 6, 4, 766 - left, rowsBottom);
  marks += vGrid(lo, hi, x, 6, rowsBottom);
  marks += `<line x1="${x(0)}" y1="6" x2="${x(0)}" y2="${rowsBottom}" stroke="#c2c2c2"/>`;
  rows.forEach((r, i) => {
    const n = r.value, y = 14 + i * 32;
    marks += `<text x="${left - 10}" y="${y + 15}" text-anchor="end">${escape(short(r.label))}</text>`;
    if (number(n)) marks += `<rect x="${Math.min(x(0), x(n))}" y="${y}" width="${Math.abs(x(n) - x(0))}" height="20" fill="${signed ? (n < 0 ? DOWN : UP) : SERIES}"/>`;
    marks += `<text x="${Math.max(x(number(n) ? n : 0), x(0)) + 8}" y="${y + 15}" fill="#173b2e">${escape(value(n))}</text>`;
  });
  for (const [i, r] of refs.entries()) {
    marks += `<line x1="${x(r.value)}" y1="15" x2="${x(r.value)}" y2="${height - 35}" stroke="${REF}" stroke-dasharray="5 4"/><text x="${x(r.value) + (i % 2 ? 4 : -4)}" y="${height - 20}" text-anchor="${i % 2 ? "start" : "end"}" fill="${REF}">${escape(r.label)}</text>`;
  }
  return figure(chart, marks, { height }) + refNote(chart, refs);
}

export function chartSvg(chart: Chart, maps: Maps = {}): string {
  if (!chart.rows.length || chart.view === "table") return "";
  if (chart.type === "scatter") return scatterSvg(chart);
  if (chart.type === "group" || chart.type === "pyramid") return pairSvg(chart);
  if (chart.view === "change") return changeSvg(chart);
  if (chart.type === "parts" || chart.view === "pie") return partsSvg(chart);
  if (chart.type === "line") {
    const crowded = chart.crowded ?? (chart.series?.length ?? 0) > colors.length;
    return crowded ? gridSvg(chart) : trendSvg(chart);
  }
  const shape = chart.view === "map" && chart.map ? maps[chart.map.level] : undefined;
  return (shape && mapSvg(chart, shape)) || barSvg(chart);
}
