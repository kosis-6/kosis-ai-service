import type { Applied, Source } from "../../api/types";
import { safeUrl } from "../answer/format";
import { chartSvg, escape, number, value, type Maps } from "./reportChart";
import type { Figure, Report, ReportLine, ReportResult } from "./reports";
import reportCssUrl from "./report.css?url&no-inline";

function sourceList(sources: Source[]): string {
  return sources.map((s) => {
    const link = s.url && safeUrl(s.url);
    return `<li>${escape(s.name)} · ${escape(s.basis)}${link ? ` · <a href="${escape(link)}" rel="noopener noreferrer">통계표 보기</a>` : ""}</li>`;
  }).join("");
}

const MASTHEAD = `<header class="masthead"><p><strong>LIKE SNAKE</strong>인구 통계 안내</p><p>KOSIS 국가통계포털 자료 기준</p></header>`;

const withUnit = (v: number | null | undefined, unit = "") => number(v) ? `${value(v)}${unit}` : "자료 없음";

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

export function mapLevels(report: Report): ("시도" | "시군구")[] {
  const charts = [...(report.content?.charts ?? []), ...(report.content?.items ?? []).map((i) => i.chart)];
  return [...new Set(charts.flatMap((c) => (c?.view === "map" && c.map ? [c.map.level] : [])))];
}

export function bundleBody(report: Report, at: Date, maps: Maps = {}): string {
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
    return `<section class="result"><h3>${escape(name || it.question || it.label || "")}</h3>${asked}${conditionList(snaps.get(it.turn_id)?.applied ?? [])}${it.chart ? chartSvg(it.chart, maps) : ""}${tables}${it.sources?.length ? `<ul class="sources">${sourceList(it.sources)}</ul>` : ""}</section>`;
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
