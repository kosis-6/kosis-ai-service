import type { Analysis, Applied, Chart, Source } from "../api/types";
import { svgSrc } from "./Answer";
import { DOWN, LINE_COLORS, NO_DATA, UP, changeRows, changeUnit, chartViews, mapBounds, mapName, mapScale, pairRows, shortRegion } from "./chartFormat";
import type { MapShape } from "./maps";
import { safeUrl } from "./format";
import type { Figure, InsightAnalysis, InsightBlock, Report, ReportLine, ReportResult } from "./reports";
import reportCssUrl from "./report.css?url&no-inline";

const escape = (value: unknown) => String(value ?? "").replace(/[&<>"']/g, (c) => (
  { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]!
));
const number = (v: unknown): v is number => typeof v === "number" && Number.isFinite(v);
const value = (v: unknown) => v == null || (typeof v === "number" && !Number.isFinite(v))
  ? "자료 없음" : typeof v === "number" ? v.toLocaleString("ko-KR", { maximumFractionDigits: 20 }) : String(v);

// 화면 차트(Chart.tsx)와 같은 색: 선 · 막대 하나는 SERIES, 여러 선 · 구성비 조각은 LINE_COLORS
const SERIES = "#245941";
const colors = LINE_COLORS;
// 화면 차트와 같은 바탕 · 격자 (12/08 세진). 바탕은 SVG 안에 그려 'PDF로 저장'에서 배경 그래픽을 꺼도 남는다
const PANEL = "#f7faf5";
const PANEL_LINE = "#e1e9df";
const GRID = "#e1e9df";
// 둥근 모서리 판 (막대 rect 와 섞이지 않게 path 로)
const panel = (w: number, h: number, r = 10) =>
  `<path class="chart-panel" d="M${r + 0.5} 0.5H${w - r - 0.5}A${r} ${r} 0 0 1 ${w - 0.5} ${r + 0.5}V${h - r - 0.5}A${r} ${r} 0 0 1 ${w - r - 0.5} ${h - 0.5}H${r + 0.5}A${r} ${r} 0 0 1 0.5 ${h - r - 0.5}V${r + 0.5}A${r} ${r} 0 0 1 ${r + 0.5} 0.5Z" fill="${PANEL}" stroke="${PANEL_LINE}"/>`;

/** lo ~ hi 를 바깥에서 덮는 보기 좋은 눈금 (1 · 2 · 2.5 · 5 × 10^k 간격). 축은 첫 · 끝 눈금까지 그린다 */
export function niceTicks(lo: number, hi: number, count = 5): number[] {
  if (!(hi > lo)) return [lo];
  const raw = (hi - lo) / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const step = [1, 2, 2.5, 5, 10].map((m) => m * mag).find((m) => m >= raw) ?? 10 * mag;
  const out: number[] = [];
  const end = Math.ceil(hi / step - 1e-9) * step;
  for (let t = Math.floor(lo / step + 1e-9) * step; t <= end + step * 1e-9; t += step) out.push(Number(t.toPrecision(12)));
  return out;
}

/** 세로 격자선 (가로 막대 · 증감 · 남녀 막대): 값 n 의 x 위치마다 선 + 아래 눈금 */
function vGrid(ticks: number[], x: (n: number) => number, top: number, bottom: number, label = (n: number) => value(n)): string {
  return ticks.map((t) => `<line x1="${x(t)}" y1="${top}" x2="${x(t)}" y2="${bottom}" stroke="${GRID}"/><text x="${x(t)}" y="${bottom + 14}" text-anchor="middle" font-size="11">${escape(label(t))}</text>`).join("");
}

/** 가로 격자선 (추이 · 산점도 세로축): 값 n 의 y 위치마다 선 + 왼쪽 눈금 */
function hGrid(ticks: number[], y: (n: number) => number, left: number, right: number): string {
  return ticks.map((t) => `<line x1="${left}" y1="${y(t)}" x2="${right}" y2="${y(t)}" stroke="${GRID}"/><text x="${left - 8}" y="${y(t) + 4}" text-anchor="end" font-size="11">${escape(value(t))}</text>`).join("");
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
    return `<div class="report-cell"><h4>${escape(name)}</h4><p>${escape(`${chart.rows[lastPt.i].label}년 ${value(lastPt.v)} ${chart.unit}`)}</p><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 220 78" role="img" aria-label="${escape(name)}">${panel(220, 78)}<polyline points="${line}" fill="none" stroke="#245941" stroke-width="2"/></svg></div>`;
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
  let marks = panel(780, 360)
    + hGrid(niceTicks(y0, y1).filter((t) => t >= y0 && t <= y1), y, 90, 710)
    + vGrid(niceTicks(x0, x1).filter((t) => t >= x0 && t <= x1), x, 40, 300);
  marks += `<line x1="90" y1="300" x2="710" y2="300" stroke="#c2c2c2"/><line x1="90" y1="40" x2="90" y2="300" stroke="#c2c2c2"/>`;
  pts.forEach((p) => {
    const title = escape(`${p.label}: ${xName} ${value(p.x)}${xUnit} · ${yName} ${value(p.y)}${yUnit}`);
    marks += `<circle cx="${x(p.x)}" cy="${y(p.y)}" r="4" fill="${SERIES}"><title>${title}</title></circle>`;
    if (pts.length <= 20) marks += `<text x="${x(p.x) + 7}" y="${y(p.y) + 4}">${escape(shortRegion(p.label))}</text>`;
  });
  marks += `<text x="400" y="348" text-anchor="middle">${escape(`${xName}${xUnit ? ` (${xUnit})` : ""}`)} →</text><text x="20" y="30">↑ ${escape(`${yName}${yUnit ? ` (${yUnit})` : ""}`)}</text>`;
  return `<figure><h3>${escape(chart.title)}</h3><p>점 하나가 지역 하나 · 가로: ${escape(xName)} · 세로: ${escape(yName)}</p><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 780 360" role="img" aria-label="${escape(chart.title)}" font-family="sans-serif" font-size="12">${marks}</svg>${chart.note ? `<p>${escape(chart.note)}</p>` : ""}</figure>`;
}

function changeSvg(chart: Chart): string {
  const rows = changeRows(chart);
  const unit = changeUnit(chart.unit);
  const all = rows.map((r) => r.value).filter(number);
  if (!all.length) return "";
  const width = 780, left = 150, right = 730;
  const height = Math.max(140, rows.length * 32 + 65);
  const ticks = niceTicks(Math.min(0, ...all), Math.max(0, ...all));
  const lo = ticks[0], hi = ticks[ticks.length - 1], span = hi - lo || 1;
  const x = (n: number) => left + (n - lo) / span * (right - left - 80);
  let marks = panel(width, height) + vGrid(ticks, x, 15, height - 35);
  marks += `<line x1="${x(0)}" y1="15" x2="${x(0)}" y2="${height - 35}" stroke="#777"/>`;
  rows.forEach((r, i) => {
    const n = r.value, y = 25 + i * 32;
    marks += `<text x="140" y="${y + 15}" text-anchor="end">${escape(chart.series?.length ? r.label : `${r.label}년`)}</text>`;
    if (number(n)) marks += `<rect x="${Math.min(x(0), x(n))}" y="${y}" width="${Math.abs(x(n) - x(0))}" height="20" fill="${n < 0 ? DOWN : UP}"/><text x="${Math.max(x(n), x(0)) + 8}" y="${y + 15}">${escape(`${n > 0 ? "+" : ""}${value(n)}`)}</text>`;
  });
  const basis = chart.series?.length ? "처음 대비 마지막 해" : "앞 해 대비";
  return `<figure><h3>${escape(chart.title)}</h3><p>단위: ${escape(unit)} · ${basis} 증감 · 늘어남은 빨강, 줄어듦은 파랑</p><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escape(chart.title)}" font-family="sans-serif" font-size="12">${marks}</svg></figure>`;
}

/** 남녀 막대: 나란히(묶음) · 쌓아서(누적) · 마주 놓아(인구 피라미드) */
function pairSvg(chart: Chart): string {
  const view = chart.view ?? chartViews(chart)[0];
  const pyramid = view === "pyramid", stacked = view === "stack";
  const names = chart.series ?? [];
  const rows = pyramid ? pairRows(chart).reverse() : pairRows(chart);
  const all = rows.flatMap((r) => [r.s0, r.s1]).filter(number);
  if (!all.length) return "";
  const left = 150, right = 640;
  const pitch = pyramid ? 20 : stacked ? 28 : 40;
  const height = rows.length * pitch + 75;
  const gridTicks = niceTicks(0, Math.max(0, ...(stacked ? rows.map((r) => r.total ?? 0) : all)) || 1);
  const most = gridTicks[gridTicks.length - 1];
  const zero = pyramid ? (left + 85 + right) / 2 : left;
  const width = (n: number) => Math.abs(n) / (most || 1) * (pyramid ? (right - left - 85) / 2 : right - left);
  const rect = (x: number, y: number, n: number, h: number, i: number, label: string) =>
    `<rect x="${x}" y="${y}" width="${width(n)}" height="${h}" fill="${colors[i]}"><title>${escape(`${label} ${names[i] ?? ""}: ${value(n)} ${chart.unit}`)}</title></rect>`;
  const text = (x: number, y: number, n: number, end = false) => `<text x="${x}" y="${y}"${end ? ' text-anchor="end"' : ""}>${escape(value(n))}</text>`;
  const gridBottom = height - 30;
  let marks = panel(780, height)
    + vGrid(gridTicks, (n) => zero + width(n), 30, gridBottom)
    + (pyramid ? vGrid(gridTicks.filter((t) => t > 0), (n) => zero - width(n), 30, gridBottom) : "");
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

const REF = "#b4532a";
const refValues = (chart: Chart) => (chart.refs ?? []).map((r) => r.value).filter(number);
const refNote = (chart: Chart) => chart.refs?.length
  ? `<p>${escape(`기준선: ${chart.refs.map((r) => `${r.label} ${unitFirst(chart.unit) ? `${chart.unit} ${value(r.value)}` : `${value(r.value)}${chart.unit}`}`).join(" · ")}`)}</p>` : "";

/** 보고서가 미리 불러 둔 지도 경계 (지도 보기 차트가 있을 때만) */
export type ReportMaps = Partial<Record<MapShape["level"], MapShape>>;

/** 보고서에서 지도 보기로 그릴 차트의 지도 단계 (미리보기가 이 경계만 불러 둔다) */
export function mapLevels(report: Report): MapShape["level"][] {
  const charts: Chart[] = [
    ...report.items.flatMap((i) => i.snapshot?.charts?.length ? i.snapshot.charts : i.snapshot?.chart ? [i.snapshot.chart] : []),
    ...(report.content?.items ?? []).flatMap((it) => it.chart ? [it.chart] : []),
  ];
  return [...new Set(charts.flatMap((c) => c.view === "map" && c.map ? [c.map.level] : []))];
}

/** 지도 보기: 화면 지도(Chart.tsx MapView)와 같은 색 단계 · 범례를 정적 SVG 로 (12/08) */
function mapSvg(chart: Chart, shape: MapShape): string {
  const map = chart.map!;
  const values = new Map(map.rows.map((r) => [mapName(r.label), r.value]));
  const known = map.rows.map((r) => r.value).filter(number);
  if (!known.length) return "";
  const scale = mapScale(known, chart.unit);
  // 시군구가 모두 한 시도 안이면 그 시도만 그린다 (화면과 같게)
  const sido = new Set([...values.keys()].map((n) => n.split(" ")[0]));
  const regions = shape.level === "시군구" && sido.size === 1
    ? shape.regions.filter((r) => r.name.split(" ")[0] === [...sido][0]) : shape.regions;
  let viewBox = shape.viewBox;
  if (regions.length !== shape.regions.length) {
    const [x0, y0, x1, y1] = mapBounds(regions.map((r) => r.d));
    const pad = Math.max(x1 - x0, y1 - y0) * 0.04;
    viewBox = `${x0 - pad} ${y0 - pad} ${x1 - x0 + 2 * pad} ${y1 - y0 + 2 * pad}`;
  }
  const stroke = regions.length === shape.regions.length ? 0.6 : 0.6 * (Number(viewBox.split(" ")[2]) / 568);
  const paths = regions.map((r) => {
    const v = values.get(r.name);
    return `<path d="${escape(r.d)}" fill="${scale.color(v)}" fill-rule="evenodd" stroke="#ffffff" stroke-width="${stroke}"><title>${escape(`${r.name}: ${v == null ? "자료 없음" : withUnit(v, chart.unit ?? "")}`)}</title></path>`;
  }).join("");
  const missing = regions.some((r) => !values.has(r.name));
  const legend = [...scale.legend, ...(missing ? [{ color: NO_DATA, label: "자료 없음" }] : [])]
    .map((l) => `<li><svg class="map-key" viewBox="0 0 12 12" aria-hidden="true"><rect width="12" height="12" rx="3" fill="${l.color}"/></svg>${escape(l.label)}</li>`).join("");
  return `<figure class="report-map"><h3>${escape(chart.title)}</h3><p>단위: ${escape(chart.unit)}</p><svg xmlns="http://www.w3.org/2000/svg" viewBox="${viewBox}" role="img" aria-label="${escape(chart.title)} 지도" class="map-svg">${paths}</svg><ul class="map-legend">${legend}</ul><p class="map-source">${escape(shape.source)}</p></figure>`;
}

/** 보고서 미리보기가 채팅 화면 차트를 그려 떠 둔 것 (12/10: 보고서 그림이 화면과 달라 범례가 겹치던 것) */
export type ReportShots = Map<Chart, string>;

/** 화면 차트로 그려 떠 둘 차트 — 지도 · 표 보기는 빼고 (지도는 mapSvg, 표는 그리지 않음) */
export function shotCharts(report: Report): Chart[] {
  const charts: Chart[] = [
    ...report.items.flatMap((i) => i.snapshot?.charts?.length ? i.snapshot.charts : i.snapshot?.chart ? [i.snapshot.chart] : []),
    ...(report.content?.items ?? []).flatMap((it) => it.chart ? [it.chart] : []),
  ];
  // 구성비(parts)는 화면에서 style 로 칠한 상자라 보고서에서는 지금 그림(SVG)으로
  return [...new Set(charts)].filter((c) => c.rows?.length && c.type !== "parts" && c.view !== "map" && c.view !== "table");
}

/** 화면 밖에 그린 채팅 차트의 HTML 을 보고서에 넣을 모양으로. 보고서 문서는 style 속성이 막히므로(CSP)
 *  범례 색 표시(line-key · parts-key, style 로 칠함)는 SVG 색 막대로 바꾸고, 말풍선 자리 · 나머지 style 은 지운다 */
export function stillHtml(html: string): string {
  return html
    .replace(/<div class="recharts-tooltip-wrapper[^"]*"[^>]*>[\s\S]*?<\/div>/g, "")
    .replace(/<span class="(line-key|parts-key)[^"]*" style="[^"]*?background(?:-color)?:\s*([^;"]+)[^"]*"><\/span>/g, (_, kind: string, color: string) => {
      const [w, h, r] = kind === "line-key" ? [16, 3, 1.5] : [10, 10, 2];
      return `<svg class="key-svg ${kind === "line-key" ? "key-line" : "key-box"}" width="${w}" height="${h}" viewBox="0 0 ${w} ${h}" aria-hidden="true"><rect width="${w}" height="${h}" rx="${r}" fill="${escape(color.trim())}"/></svg>`;
    })
    .replace(/\sstyle="[^"]*"/g, "");
}

export function chartSvg(chart: Chart, maps: ReportMaps = {}, shots?: ReportShots): string {
  const rows = chart.rows;
  if (chart.view === "map" && chart.map && maps[chart.map.level]) return mapSvg(chart, maps[chart.map.level]!);
  const shot = shots?.get(chart);
  if (shot && chart.view !== "table") {
    return `<figure><h3>${escape(chart.title)}</h3>${chart.unit ? `<p>단위: ${escape(chart.unit)}</p>` : ""}<div class="chart-shot">${shot}</div>${chart.note ? `<p>${escape(chart.note)}</p>` : ""}${refNote(chart)}</figure>`;
  }
  if (!rows.length || chart.view === "table") return "";
  if (chart.type === "scatter") return scatterSvg(chart);
  if (chart.type === "group" || chart.type === "pyramid") return pairSvg(chart);
  if (chart.view === "change") return changeSvg(chart);
  if (chart.type === "line" && (chart.crowded ?? (chart.series?.length ?? 0) > colors.length)) return gridSvg(chart);
  const width = 780, left = 150, right = 730;
  let marks = "";
  let height = 300;
  if (chart.type === "line") {
    const series = chart.series?.length ? chart.series : [chart.title];
    const get = (i: number, j: number) => chart.series?.length ? rows[i].values?.[j] : rows[i].value;
    const all = rows.flatMap((_, i) => series.map((_, j) => get(i, j))).filter(number);
    if (!all.length) return "";
    all.push(...refValues(chart));
    const ticks = niceTicks(Math.min(0, ...all), Math.max(0, ...all), 4);
    const lo = ticks[0], hi = ticks[ticks.length - 1], span = hi - lo || 1;
    const bar = chart.view === "bar";
    const years = rows.map((r) => Number(r.label));
    const numeric = years.every(Number.isFinite) && Math.max(...years) > Math.min(...years);
    // 막대 보기는 축 안쪽에서 시작 (첫 막대가 눈금 숫자를 가리지 않게)
    const [x0, x1] = bar ? [left + 40, right - 30] : [left, right];
    const x = (i: number) => numeric
      ? x0 + (years[i] - Math.min(...years)) / (Math.max(...years) - Math.min(...years)) * (x1 - x0)
      : x0 + i / Math.max(1, rows.length - 1) * (x1 - x0);
    const y = (n: number) => 220 - (n - lo) / span * 170;
    const spacing = Math.min(...rows.slice(1).map((_, i) => Math.abs(x(i + 1) - x(i))).filter(n => n > 0), 60);
    const barWidth = spacing * .8 / series.length;
    marks += panel(width, height) + hGrid(ticks, y, left, right);
    const tone = (j: number) => chart.series?.length ? colors[j % colors.length] : SERIES;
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
      marks += `<text x="${left + (j % 3) * 190}" y="${265 + Math.floor(j / 3) * 20}" fill="${tone(j)}">${escape(name)}</text>`;
    });
    rows.forEach((r, i) => {
      if (i === 0 || i === rows.length - 1 || rows.length <= 10) marks += `<text x="${x(i)}" y="242" text-anchor="middle">${escape(r.label)}</text>`;
    });
    for (const [i, r] of (chart.refs ?? []).entries()) {
      marks += `<line x1="${left}" y1="${y(r.value)}" x2="${right}" y2="${y(r.value)}" stroke="${REF}" stroke-dasharray="5 4"/><text x="${right}" y="${y(r.value) + (i % 2 ? 14 : -4)}" text-anchor="end" fill="${REF}">${escape(r.label)}</text>`;
    }
  } else {
    height = Math.max(140, rows.length * 32 + 65);
    const all = [...rows.map((r) => r.value).filter(number), ...refValues(chart)];
    // 화면과 같이: 부호가 섞인 막대는 늘어남 빨강 · 줄어듦 파랑
    const signed = all.some((n) => n < 0);
    const ticks = niceTicks(Math.min(0, ...all), Math.max(0, ...all), 4);
    const lo = ticks[0], hi = ticks[ticks.length - 1], span = hi - lo || 1;
    const x = (n: number) => left + (n - lo) / span * (right - left - 80);
    marks += panel(width, height) + vGrid(ticks, x, 15, height - 35);
    marks += `<line x1="${x(0)}" y1="15" x2="${x(0)}" y2="${height - 35}" stroke="#777"/>`;
    rows.forEach((r, i) => {
      const n = r.value, y = 25 + i * 32;
      marks += `<text x="140" y="${y + 15}" text-anchor="end">${escape(r.label)}</text>`;
      if (number(n)) marks += `<rect x="${Math.min(x(0), x(n))}" y="${y}" width="${Math.abs(x(n) - x(0))}" height="20" fill="${chart.type === "parts" ? colors[i % colors.length] : signed ? (n < 0 ? DOWN : UP) : SERIES}"/><text x="${Math.max(x(n), x(0)) + 8}" y="${y + 15}">${escape(value(n))}</text>`;
    });
    for (const [i, r] of (chart.refs ?? []).entries()) {
      marks += `<line x1="${x(r.value)}" y1="15" x2="${x(r.value)}" y2="${height - 35}" stroke="${REF}" stroke-dasharray="5 4"/><text x="${x(r.value) + (i % 2 ? 4 : -4)}" y="${height - 6}" text-anchor="${i % 2 ? "start" : "end"}" fill="${REF}">${escape(r.label)}</text>`;
    }
  }
  const shown = chart.type === "parts" ? " · 보고서에서는 항목별 막대로 표시" : chart.view === "map" ? " · 보고서에서는 지도 대신 지역별 막대로 표시" : "";
  return `<figure><h3>${escape(chart.title)}</h3><p>단위: ${escape(chart.unit)}${shown}</p><svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ${width} ${height}" role="img" aria-label="${escape(chart.title)}" font-family="sans-serif" font-size="12">${marks}</svg>${chart.note ? `<p>${escape(chart.note)}</p>` : ""}${refNote(chart)}</figure>`;
}

function sourceList(sources: Source[]): string {
  return sources.map((s) => {
    const link = s.url && safeUrl(s.url);
    return `<li>${escape(s.name)} · ${escape(s.basis)}${link ? ` · <a href="${escape(link)}" rel="noopener noreferrer">통계표 보기</a>` : ""}</li>`;
  }).join("");
}

// 문서 머리글: 어느 서비스가 만든 보고서인지 (인쇄 · PDF에도 남는다)
const MASTHEAD = `<header class="masthead"><p><strong>LIKE SNAKE</strong>인구 통계 안내</p><p>KOSIS 국가통계포털 자료 기준</p></header>`;

/** '100명당' · '천명당'처럼 숫자로 시작하거나 '…당'으로 끝나는 단위는 값 앞에 (서버 units.show 와 같은 규칙) */
export const unitFirst = (unit = "") => /^\d/.test(unit) || unit.endsWith("당");
const withUnit = (v: number | null | undefined, unit = "") =>
  number(v) ? (unitFirst(unit) ? `${unit} ${value(v)}` : `${value(v)}${unit}`) : "자료 없음";

/** 핵심 수치 줄에 쓸 한 값: 값이 하나면 그 값, 추이는 마지막 해, 순위는 1위, 구성비는 가장 큰 조각 */
function headline(fig: Figure | null | undefined, valueText: string | null | undefined): string {
  const rows = fig?.rows ?? [];
  const unit = fig?.unit ?? "";
  // 추이는 어느 해 값인지 함께 ('2021~2025년 …'의 값이 14,010명이면 몇 년 값인지 알 수 없었다)
  if (fig?.kind === "series" && rows.length) return `${rows[rows.length - 1].label} ${withUnit(rows[rows.length - 1].value, unit)}`;
  if (valueText) return valueText;
  if (!rows.length) return withUnit(fig?.value, unit);
  if (fig?.kind === "ranking") return `1위 ${rows[0].label} ${withUnit(rows[0].value, unit)}`;
  if (fig?.kind === "parts") {
    const top = rows.reduce((a, b) => ((b.value ?? -Infinity) > (a.value ?? -Infinity) ? b : a));
    return `${top.label} ${withUnit(top.value, "%")}`;
  }
  return `${rows.length}개 지역`;
}

/** 결과 하나의 수치 표: 추이 · 비교 · 순위 · 구성비는 전체 행, 비율은 분자 · 분모, 값 하나는 그 값 */
function figureTable(fig: Figure | null | undefined, valueText: string | null | undefined): string {
  if (!fig) return "";
  const unit = fig.unit ? ` (${fig.unit})` : "";
  const rows = fig.rows ?? [];
  let head: string[];
  let body: unknown[][];
  if (rows.length && fig.kind === "series") [head, body] = [["연도", `값${unit}`], rows.map((r) => [r.label, r.value])];
  else if (rows.length && fig.kind === "ranking") [head, body] = [["순위", "지역", `값${unit}`], rows.map((r) => [r.rank, r.label, r.value])];
  else if (rows.length && fig.kind === "parts") [head, body] = [["항목", "비중 (%)", "원래 값"], rows.map((r) => [r.label, r.value, r.count])];
  else if (rows.length) [head, body] = [["지역", `값${unit}`], rows.map((r) => [r.label, r.value])];
  else if (fig.operands?.length) {
    head = ["항목", "값"];
    body = [...fig.operands.map((o) => [o.label, withUnit(o.value, o.unit)]), [fig.label ?? "결과", valueText ?? withUnit(fig.value, fig.unit)]];
  } else [head, body] = [["항목", "값"], [[fig.label ?? "", valueText ?? withUnit(fig.value, fig.unit)]]];
  // 숫자 열은 오른쪽 정렬: 첫 열(연도 · 지역 · 항목 · 순위)과 순위표의 지역 열만 글자
  const numeric = (i: number) => i > 0 && (fig.kind !== "ranking" || i === head.length - 1);
  const td = (v: unknown, i: number) => `<td${numeric(i) ? ' class="num"' : ""}>${escape(value(v))}</td>`;
  const th = head.map((h, i) => `<th${numeric(i) ? ' class="num"' : ""}>${escape(h)}</th>`).join("");
  const tr = body.map((r) => `<tr>${r.map(td).join("")}</tr>`).join("");
  return `<table><thead><tr>${th}</tr></thead><tbody>${tr}</tbody></table>`;
}

const SOURCE_NOTE: Record<string, string> = { inherited: "앞 질문에서 이어받음", default: "기본값" };

function conditionList(applied: Applied[]): string {
  const items = applied.map((c) => `<li><span>${escape(c.name)}</span>${escape(c.value)}${SOURCE_NOTE[c.source] ? `<em>${SOURCE_NOTE[c.source]}</em>` : ""}</li>`).join("");
  return items ? `<ul class="conditions" aria-label="적용한 조건">${items}</ul>` : "";
}

/** 대화창 [보고서]: 이 대화에서 고른 답들로 서버가 만든 보고서.
 *  머리글 → 제목 → 핵심 수치 → 요약 → 분석(있을 때) → 결과별 내용(조건 · 표 · 차트 · 출처) → 유의할 점 */
/** 검정 · 예측 결과 (새 흐름): 화면과 같은 그림 · p값 · 주의. 그림은 img 로 (스크립트로 돌지 않게) */
function analysisBlock(items: Analysis[] | null | undefined): string {
  return (items ?? []).map((a) => {
    const p = a.p == null ? "" : ` · ${a.p < 0.001 ? "p < 0.001" : `p = ${a.p.toFixed(3)}`}${a.alpha != null ? ` (유의수준 ${a.alpha})` : ""}`;
    const head = `<p>${a.label ? `<span class="analysis-label">${escape(a.label)}</span> ` : ""}<strong>${escape(a.title ?? "")}</strong>${a.h0 ? escape(` · 귀무가설: ${a.h0}`) : ""}${escape(p)}</p>`;
    const how = a.how ? `<p>${escape(a.how)}</p>` : "";
    const svg = a.svg ? `<img class="analysis-svg" style="width:100%;height:auto" alt="${escape(a.title ?? "분석 그림")}" src="${escape(svgSrc(a.svg))}">` : "";
    const cav = a.caveats?.length ? `<ul class="notes">${a.caveats.map((c) => `<li>${escape(c)}</li>`).join("")}</ul>` : "";
    return `<figure class="analysis">${head}${how}${svg}${cav}</figure>`;
  }).join("");
}

/** 인사이트 보고서 (통합판 답): 사용자가 원한 모양의 블록(문단 · 목록 · 인사이트) → 근거 자료 → 유의할 점.
 *  인사이트는 뜻(LLM, 숫자 없음) 아래 숫자 근거(서버 코드가 계산한 문장) */
// 예측 값은 실제 관측값이 아님을 제목 옆에 밝힌다 (12/07 세진 결정)
const FORECAST_MARK = "실제 값 아님 — 지난 추세로 예측";

/** 인사이트 보고서의 '예측 · 검정 결과' 절: 제목 · 표(항목 | 값 | 뜻) · 그림 · 주의 */
function insightAnalysis(items: InsightAnalysis[] | undefined): string {
  return (items ?? []).map((a) => {
    const mark = a.kind === "forecast" ? ` <span class="forecast-mark">${escape(FORECAST_MARK)}</span>` : "";
    const label = a.label ? `<span class="analysis-label">${escape(a.label)}</span> ` : "";
    const head = `<h3>${label}${escape(a.title ?? "")}${mark}</h3>${a.question ? `<p class="meta">${escape(a.question)}</p>` : ""}`;
    const rows = (a.rows ?? []).map((r) =>
      // 값 칸에 글(귀무가설 · 예측 방법)도 오므로 왼쪽 정렬
      `<tr><td>${escape(r[0] ?? "")}</td><td>${escape(r[1] ?? "")}</td><td>${escape(r[2] ?? "")}</td></tr>`).join("");
    const table = rows ? `<table><thead><tr><th>항목</th><th>값</th><th>뜻</th></tr></thead><tbody>${rows}</tbody></table>` : "";
    const svg = a.svg ? `<img class="analysis-svg" style="width:100%;height:auto" alt="${escape(a.title ?? "분석 그림")}" src="${escape(svgSrc(a.svg))}">` : "";
    const cav = a.caveats?.length ? `<ul class="notes">${a.caveats.map((x) => `<li>${escape(x)}</li>`).join("")}</ul>` : "";
    return `<section class="result analysis">${head}${table}${svg}${cav}</section>`;
  }).join("");
}

/** 담은 답마다 화면에 낸 그래프 (12/08: 인사이트 보고서에 그래프가 빠져 있었다).
 *  답 하나에 그래프가 여럿이면(charts) 모두, 아니면 chart 하나. 표 보기로 고른 것은 그리지 않는다 */
function insightCharts(report: Report, maps: ReportMaps, shots?: ReportShots): string {
  return report.items.map((item) => {
    const snap = item.snapshot ?? {};
    const list = snap.charts?.length ? snap.charts : snap.chart ? [snap.chart] : [];
    const figs = list.map((ch) => chartSvg(ch, maps, shots)).join("");
    return figs ? `<section class="result">${snap.question ? `<h3>${escape(snap.question)}</h3>` : ""}${figs}</section>` : "";
  }).join("");
}

function insightBody(report: Report, at: Date, maps: ReportMaps = {}, shots?: ReportShots): string {
  const c = report.content ?? {};
  const charts = insightCharts(report, maps, shots);
  const tests = insightAnalysis((c as unknown as { analysis?: InsightAnalysis[] }).analysis);
  // 12/07 전 보고서(blocks 없음)는 인사이트 문장만 차례로
  const blocks: InsightBlock[] = c.blocks ?? (c.insights ?? []).map((x, i) => ({ type: "insight", n: i + 1, id: x.id, statement: x.statement }));
  const byId = new Map(blocks.filter((b) => b.type === "insight").map((b) => [b.id, b.n]));
  const cite = (refs: string[] = []) => {
    const n = refs.map((r) => byId.get(r)).filter((x): x is number => x != null);
    return n.length ? ` <span class="cite">(인사이트 ${n.join(", ")})</span>` : "";
  };
  const body = blocks.map((b) => {
    if (b.type === "heading") return `<h2>${escape(b.text ?? "")}</h2>`;
    if (b.type === "text") return `<p class="lead">${escape(b.text ?? "")}${cite(b.refs)}</p>`;
    if (b.type === "list") return `<ul class="lines">${(b.items ?? []).map((x) => `<li>${escape(x.text)}${cite(x.refs)}</li>`).join("")}</ul>`;
    // 인사이트: 뜻(LLM, 숫자 없음)이 제목, 그 아래 숫자 근거(코드가 계산한 문장)
    const head = b.headline || b.statement || "";
    const proof = b.headline && b.statement ? `<p class="evidence">근거 · ${escape(b.statement)}</p>` : "";
    return `<section class="insight-card"><h3><span class="insight-no">인사이트 ${b.n ?? ""}</span> ${escape(head)}</h3>${proof}</section>`;
  }).join("");
  const missing = (c.missing ?? []).length ? `<h2>더 보면 좋을 자료</h2><ul class="lines">${(c.missing ?? []).map((m) => `<li>${escape(m)}</li>`).join("")}</ul>` : "";
  const data = (c.data ?? []).map((d) => {
    const rows = d.cells.map((x) => `<tr><td>${escape(x.where ?? "")}</td><td class="num">${escape(x.text ?? "")}</td></tr>`).join("");
    const more = d.more ? `<p>그 밖에 ${d.more}개 값은 생략했습니다.</p>` : "";
    return `<section class="result"><h3>${escape(d.label ?? "")}</h3><table><thead><tr><th>칸</th><th class="num">값</th></tr></thead><tbody>${rows}</tbody></table>${more}</section>`;
  }).join("");
  const sources = (c.sources ?? []).map((s) => `<li>${escape(s)}</li>`).join("");
  const notes = [c.notice, ...(c.limits ?? []), ...(c.warnings ?? [])].filter((n): n is string => !!n).map((n) => `<li>${escape(n)}</li>`).join("");
  const when = at.toLocaleString("ko-KR", { timeZone: "Asia/Seoul", dateStyle: "long", timeStyle: "short" });
  return `${MASTHEAD}<h1>${escape(c.title || c.topic || report.title)}</h1><p class="meta">${escape(when)} 작성 (한국 시간)</p>${body}${charts ? `<h2>그래프</h2>${charts}` : ""}${missing}${tests ? `<h2>예측 · 검정 결과</h2>${tests}` : ""}<h2>근거 자료</h2>${data}${sources ? `<ul class="sources">${sources}</ul>` : ""}${notes ? `<h2>유의할 점</h2><ul class="notes">${notes}</ul>` : ""}<footer>대화에서 고른 답의 조회 결과로 작성했습니다. 인사이트의 숫자 근거는 조회 값으로 코드가 계산해 그대로 넣었고, 보고서를 만들며 자료를 다시 조회하거나 의견 · 원인 · 전망을 덧붙이지 않았습니다.</footer>`;
}

export function bundleBody(report: Report, at: Date, maps: ReportMaps = {}, shots?: ReportShots): string {
  if (report.content?.kind === "insight") return insightBody(report, at, maps, shots);
  const c = report.content ?? {};
  const items = c.items ?? [];
  const snaps = new Map(report.items.map((i) => [i.turn_id, i.snapshot ?? {}]));
  const lines = (xs: ReportLine[] = []) => xs.map((l) => `<li>${escape(l.text)}</li>`).join("");
  const figures = items.map((it) => {
    const fig = it.figure ?? snaps.get(it.turn_id)?.figure;
    return `<div><dt>${escape(fig?.label || it.label || it.question || "")}</dt><dd>${escape(headline(fig, it.value_text))}</dd></div>`;
  }).join("");
  // 지표 여럿을 함께 물은 답은 결과(수치)가 여럿이어도 답 하나: 질문 · 조건 · 차트 · 출처는 한 번만
  const answers: ReportResult[][] = [];
  for (const it of items) {
    const last = answers[answers.length - 1];
    if (last && last[0].turn_id === it.turn_id) last.push(it);
    else answers.push([it]);
  }
  const results = answers.map((group) => {
    const it = group[0];
    const tables = group.map((g) => {
      const fig = g.figure ?? snaps.get(g.turn_id)?.figure;
      const caption = group.length > 1 ? `<h4>${escape(fig?.label || g.label || "")}</h4>` : "";
      return caption + figureTable(fig, g.value_text);
    }).join("");
    return `<section class="result"><h3>${escape(it.question || it.label || "")}</h3>${conditionList(snaps.get(it.turn_id)?.applied ?? [])}${tables}${it.chart ? chartSvg(it.chart, maps, shots) : ""}${analysisBlock(snaps.get(it.turn_id)?.analysis)}${it.sources?.length ? `<ul class="sources">${sourceList(it.sources)}</ul>` : ""}</section>`;
  }).join("");
  const notes = [...(c.limits ?? []), ...(c.warnings ?? [])].map((n) => `<li>${escape(n)}</li>`).join("");
  const when = at.toLocaleString("ko-KR", { timeZone: "Asia/Seoul", dateStyle: "long", timeStyle: "short" });
  return `${MASTHEAD}<h1>${escape(report.title)}</h1><p class="meta">결과 ${items.length}개 · ${escape(when)} 작성 (한국 시간)</p>${report.purpose ? `<p class="purpose">${escape(report.purpose)}</p>` : ""}${figures ? `<dl class="figures">${figures}</dl>` : ""}<h2>요약</h2><ul class="lines">${lines(c.summary)}</ul>${c.analysis?.length ? `<h2>분석</h2><ul class="lines">${lines(c.analysis)}</ul>` : ""}<h2>결과별 내용</h2>${results}${notes ? `<h2>유의할 점</h2><ul class="notes">${notes}</ul>` : ""}<footer>대화에서 고른 답의 계산 결과로 작성했습니다. 문장 속 숫자는 계산 결과를 그대로 넣었고, 보고서를 만들며 자료를 다시 조회하거나 새로운 숫자를 생성하지 않았습니다.</footer>`;
}

// 보고서 글꼴: 서비스와 같은 Noto Sans KR (제목 굵기 700까지)
const FONTS = "https://fonts.googleapis.com/css2?family=Noto+Sans+KR:wght@400;600;700&display=swap";

/** 인쇄 창의 'PDF로 저장' 파일 이름이 되는 문서 제목 */
export function pdfName(report: Report, at = new Date()): string {
  return `${report.title} ${at.toLocaleDateString("sv-SE", { timeZone: "Asia/Seoul" })}`;
}

/** 앱 안 미리보기(iframe srcdoc)이자 인쇄 · PDF로 저장하는 문서.
 *  페이지 보안 정책(CSP)이 문서 안 스타일 · 스크립트를 막아 스타일은 파일로 불러오고, 스크립트는 두지 않는다.
 *  출처 링크는 미리보기 안이 아니라 새 탭에서 연다 */
export function reportDocument(report: Report, at = new Date(), cssUrl: string = reportCssUrl, maps: ReportMaps = {}, shots?: ReportShots): string {
  const head = `<base target="_blank"><link rel="stylesheet" href="${escape(FONTS)}"><link rel="stylesheet" href="${escape(cssUrl)}">`;
  return `<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${escape(pdfName(report, at))}</title>${head}</head><body>${bundleBody(report, at, maps, shots)}</body></html>`;
}
