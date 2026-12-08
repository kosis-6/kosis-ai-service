import type { Analysis, Applied, Chart, Source } from "../../api/types";
import { safeUrl } from "../answer/format";
import { svgSrc } from "../answer/Answer";
import { chartSvg, escape, number, unitFirst, value, type Maps } from "./reportChart";
import type { Figure, InsightAnalysis, InsightBlock, Report, ReportLine, ReportResult } from "./reports";
import reportCssUrl from "./report.css?url&no-inline";

function sourceList(sources: Source[]): string {
  return sources.map((s) => {
    const link = s.url && safeUrl(s.url);
    return `<li>${escape(s.name)} · ${escape(s.basis)}${link ? ` · <a href="${escape(link)}" rel="noopener noreferrer">통계표 보기</a>` : ""}</li>`;
  }).join("");
}

const MASTHEAD = `<header class="masthead"><p><strong>LIKE SNAKE</strong>인구 통계 안내</p><p>KOSIS 국가통계포털 자료 기준</p></header>`;

const withUnit = (v: number | null | undefined, unit = "") =>
  number(v) ? (unitFirst(unit) ? `${unit} ${value(v)}` : `${value(v)}${unit}`) : "자료 없음";

function headline(fig: Figure | null | undefined, valueText: string | null | undefined): string {
  const rows = fig?.rows ?? [];
  const unit = fig?.unit ?? "";
  if (fig?.kind === "series" && rows.length) return `${rows[rows.length - 1].label} ${withUnit(rows[rows.length - 1].value, unit)}`;
  if (valueText) return valueText;
  if (!rows.length) return withUnit(fig?.value, unit);
  if (fig?.kind === "ranking") return `1위 ${rows[0].label} ${withUnit(rows[0].value, unit)}`;
  if (fig?.kind === "parts") {
    const top = rows.reduce((a, b) => ((b.value ?? -Infinity) > (a.value ?? -Infinity) ? b : a));
    return `${top.label} ${withUnit(top.value, "%")}`;
  }
  const top = rows.reduce((a, b) => ((b.value ?? -Infinity) > (a.value ?? -Infinity) ? b : a));
  return `1위 ${top.label} ${withUnit(top.value, unit)}`;
}

function figureTable(fig: Figure | null | undefined, valueText: string | null | undefined): string {
  if (!fig) return "";
  const unit = fig.unit ? ` (${fig.unit})` : "";
  const rows = fig.rows ?? [];
  const axis = fig.axis ?? "지역";
  let head: string[];
  let body: unknown[][];
  if (rows.length && fig.kind === "series") [head, body] = [["연도", `값${unit}`], rows.map((r) => [r.label, r.value])];
  else if (rows.length && fig.kind === "ranking") [head, body] = [["순위", axis, `값${unit}`], rows.map((r) => [r.rank, r.label, r.value])];
  else if (rows.length && fig.kind === "parts") [head, body] = [["항목", "비중 (%)", "원래 값"], rows.map((r) => [r.label, r.value, r.count])];
  else if (rows.length) [head, body] = [[axis, `값${unit}`], rows.map((r) => [r.label, r.value])];
  else if (fig.operands?.length) {
    head = ["항목", "값"];
    body = [...fig.operands.map((o) => [o.label, withUnit(o.value, o.unit)]), [fig.label ?? "결과", valueText ?? withUnit(fig.value, fig.unit)]];
  } else [head, body] = [["항목", "값"], [[fig.label ?? "", valueText ?? withUnit(fig.value, fig.unit)]]];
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

const PARAGRAPH = 4;

function overviewText(lines: ReportLine[] = []): string {
  const paragraphs: string[] = [];
  for (let i = 0; i < lines.length; i += PARAGRAPH) {
    paragraphs.push(`<p>${lines.slice(i, i + PARAGRAPH).map((l) => escape(l.text)).join(" ")}</p>`);
  }
  return paragraphs.length ? `<h2>전체 요약</h2><div class="overview">${paragraphs.join("")}</div>` : "";
}

/** 답마다 담을 때 저장한 그래프 (통합판 답은 그래프가 여럿일 수 있음) */
function snapCharts(report: Report): { question: string; charts: Chart[] }[] {
  return report.items.map((i) => {
    const snap = i.snapshot ?? {};
    return { question: snap.question ?? "", charts: snap.charts?.length ? snap.charts : snap.chart ? [snap.chart] : [] };
  }).filter((x) => x.charts.length);
}

export function mapLevels(report: Report): ("시도" | "시군구")[] {
  // 인사이트 보고서는 담긴 답의 그래프를 그린다 (insightCharts) — 그 지도도 미리 불러온다
  const shown = report.content?.kind === "insight" ? snapCharts(report).flatMap((x) => x.charts) : [];
  const charts = [...(report.content?.charts ?? []), ...(report.content?.items ?? []).map((i) => i.chart), ...shown];
  return [...new Set(charts.flatMap((c) => (c?.view === "map" && c.map ? [c.map.level] : [])))];
}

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

/** 인사이트 보고서의 '그래프' 절 (12/08 세진: 인사이트 보고서에 그래프가 빠져 있었음).
 *  답마다 화면에서 보던 그래프 그대로 (담을 때 고른 보기 포함) */
function insightCharts(report: Report, maps: Maps): string {
  return snapCharts(report).map(({ question, charts }) => {
    const drawn = charts.map((c) => chartSvg(c, maps)).join("");
    return drawn ? `<section class="result">${question ? `<h3>${escape(question)}</h3>` : ""}${drawn}</section>` : "";
  }).join("");
}

function insightBody(report: Report, at: Date, maps: Maps = {}): string {
  const c = report.content ?? {};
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
  const graphs = insightCharts(report, maps);
  return `${MASTHEAD}<h1>${escape(c.title || c.topic || report.title)}</h1><p class="meta">${escape(when)} 작성 (한국 시간)</p>${body}${graphs ? `<h2>그래프</h2>${graphs}` : ""}${missing}${tests ? `<h2>예측 · 검정 결과</h2>${tests}` : ""}<h2>근거 자료</h2>${data}${sources ? `<ul class="sources">${sources}</ul>` : ""}${notes ? `<h2>유의할 점</h2><ul class="notes">${notes}</ul>` : ""}<footer>대화에서 고른 답의 조회 결과로 작성했습니다. 인사이트의 숫자 근거는 조회 값으로 코드가 계산해 그대로 넣었고, 보고서를 만들며 자료를 다시 조회하거나 의견 · 원인 · 전망을 덧붙이지 않았습니다.</footer>`;
}

export function bundleBody(report: Report, at: Date, maps: Maps = {}): string {
  if (report.content?.kind === "insight") return insightBody(report, at, maps);
  const c = report.content ?? {};
  const items = c.items ?? [];
  const snaps = new Map(report.items.map((i) => [i.turn_id, i.snapshot ?? {}]));
  const section = (title: string, xs: ReportLine[] = []) => xs.length
    ? `<h2>${title}</h2><ul class="lines">${xs.map((l) => `<li>${escape(l.text)}</li>`).join("")}</ul>` : "";
  const scope = (c.scope ?? []).map((s) => `<div><dt>${escape(s.name)}</dt><dd>${escape(s.value)}</dd></div>`).join("");
  const figures = items.map((it) => {
    const fig = it.figure ?? snaps.get(it.turn_id)?.figure;
    return `<div><dt>${escape(fig?.label || it.label || it.question || "")}</dt><dd>${escape(headline(fig, it.value_text))}</dd></div>`;
  }).join("");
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
    const name = group.length === 1 ? (it.figure ?? snaps.get(it.turn_id)?.figure)?.label : "";
    const asked = name && it.question ? `<p class="asked">질문: ${escape(it.question)}</p>` : "";
    return `<section class="result"><h3>${escape(name || it.question || it.label || "")}</h3>${asked}${conditionList(snaps.get(it.turn_id)?.applied ?? [])}${it.chart ? chartSvg(it.chart, maps) : ""}${tables}${analysisBlock(snaps.get(it.turn_id)?.analysis)}${it.sources?.length ? `<ul class="sources">${sourceList(it.sources)}</ul>` : ""}</section>`;
  }).join("");
  const compared = (c.charts ?? []).map((chart) => chartSvg(chart, maps)).join("");
  const notes = [...(c.limits ?? []), ...(c.warnings ?? [])].map((n) => `<li>${escape(n)}</li>`).join("");
  const when = at.toLocaleString("ko-KR", { timeZone: "Asia/Seoul", dateStyle: "long", timeStyle: "short" });
  return [
    MASTHEAD,
    `<h1>${escape(report.title)}</h1>`,
    `<p class="meta">결과 ${items.length}개 · ${escape(when)} 작성 (한국 시간)</p>`,
    report.purpose ? `<p class="purpose">${escape(report.purpose)}</p>` : "",
    scope ? `<dl class="scope">${scope}</dl>` : "",
    overviewText(c.overview),
    figures ? `<h2>핵심 수치</h2><dl class="figures">${figures}</dl>` : "",
    section(c.overview?.length ? "주요 결과" : "요약", c.summary),
    section("비교 · 분석", c.analysis),
    compared ? `<h2>비교 그래프</h2>${compared}` : "",
    `<h2>결과별 내용</h2>${results}`,
    notes ? `<h2>유의할 점</h2><ul class="notes">${notes}</ul>` : "",
    "<footer>대화에서 고른 답의 계산 결과로 작성했습니다. 문장 속 숫자는 계산 결과를 그대로 넣었고, 보고서를 만들며 자료를 다시 조회하거나 새로운 숫자를 생성하지 않았습니다.</footer>",
  ].join("");
}

const FONTS = "https://fonts.googleapis.com/css2?family=Noto+Sans+KR:wght@400;600;700&display=swap";

export function pdfName(report: Report, at = new Date()): string {
  return `${report.title} ${at.toLocaleDateString("sv-SE", { timeZone: "Asia/Seoul" })}`;
}

export function reportDocument(report: Report, at = new Date(), cssUrl: string = reportCssUrl, maps: Maps = {}): string {
  const head = `<base target="_blank"><link rel="stylesheet" href="${escape(FONTS)}"><link rel="stylesheet" href="${escape(cssUrl)}">`;
  return `<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${escape(pdfName(report, at))}</title>${head}</head><body>${bundleBody(report, at, maps)}</body></html>`;
}
