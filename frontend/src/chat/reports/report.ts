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

// 문서 머리글: 어느 서비스가 만든 보고서인지 (인쇄 · PDF에도 남는다)
const MASTHEAD = `<header class="masthead"><p><strong>LIKE SNAKE</strong>인구 통계 안내</p><p>KOSIS 국가통계포털 자료 기준</p></header>`;

const withUnit = (v: number | null | undefined, unit = "") => number(v) ? `${value(v)}${unit}` : "자료 없음";

/** 핵심 수치 줄에 쓸 한 값: 값이 하나면 그 값, 추이는 마지막 해, 순위 · 비교는 1위, 구성비는 가장 큰 조각 */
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
  const top = rows.reduce((a, b) => ((b.value ?? -Infinity) > (a.value ?? -Infinity) ? b : a));
  return `1위 ${top.label} ${withUnit(top.value, unit)}`;
}

/** 결과 하나의 수치 표: 추이 · 비교 · 순위 · 구성비는 전체 행, 비율은 분자 · 분모, 값 하나는 그 값 */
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
  // 숫자 열은 오른쪽 정렬: 첫 열(연도 · 지역 · 항목 · 순위)과 순위표의 이름 열만 글자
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

const PARAGRAPH = 4; // 전체 요약 한 문단의 문장 수

/** 전체 요약: 담긴 결과를 함께 놓고 쓴 문장들을 문단으로 */
function overviewText(lines: ReportLine[] = []): string {
  const paragraphs: string[] = [];
  for (let i = 0; i < lines.length; i += PARAGRAPH) {
    paragraphs.push(`<p>${lines.slice(i, i + PARAGRAPH).map((l) => escape(l.text)).join(" ")}</p>`);
  }
  return paragraphs.length ? `<h2>전체 요약</h2><div class="overview">${paragraphs.join("")}</div>` : "";
}

/** 보고서의 그래프를 지도로 그릴 때 필요한 경계 (미리보기가 먼저 불러온다) */
export function mapLevels(report: Report): ("시도" | "시군구")[] {
  const charts = [...(report.content?.charts ?? []), ...(report.content?.items ?? []).map((i) => i.chart)];
  return [...new Set(charts.flatMap((c) => (c?.view === "map" && c.map ? [c.map.level] : [])))];
}

/** 대화창 [보고서]: 이 대화에서 고른 답들로 서버가 만든 보고서.
 *  머리글 → 제목 → 개요 → 전체 요약 → 핵심 수치 → 주요 결과 → 비교 · 분석 · 비교 그래프(있을 때)
 *  → 결과별 내용(조건 · 차트 · 표 · 출처) → 유의할 점. 전에 만든 보고서에는 개요 · 전체 요약이 없다 */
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
    // '부산은?'처럼 짧은 질문은 보고서만 읽는 사람에게 뜻이 없다: 결과의 이름을 제목으로, 물은 말은 그 아래에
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

// 보고서 글꼴: 서비스와 같은 Noto Sans KR (제목 굵기 700까지)
const FONTS = "https://fonts.googleapis.com/css2?family=Noto+Sans+KR:wght@400;600;700&display=swap";

/** 인쇄 창의 'PDF로 저장' 파일 이름이 되는 문서 제목 */
export function pdfName(report: Report, at = new Date()): string {
  return `${report.title} ${at.toLocaleDateString("sv-SE", { timeZone: "Asia/Seoul" })}`;
}

/** 앱 안 미리보기(iframe srcdoc)이자 인쇄 · PDF로 저장하는 문서.
 *  페이지 보안 정책(CSP)이 문서 안 스타일 · 스크립트를 막아 스타일은 파일로 불러오고, 스크립트는 두지 않는다.
 *  출처 링크는 미리보기 안이 아니라 새 탭에서 연다 */
export function reportDocument(report: Report, at = new Date(), cssUrl: string = reportCssUrl, maps: Maps = {}): string {
  const head = `<base target="_blank"><link rel="stylesheet" href="${escape(FONTS)}"><link rel="stylesheet" href="${escape(cssUrl)}">`;
  return `<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${escape(pdfName(report, at))}</title>${head}</head><body>${bundleBody(report, at, maps)}</body></html>`;
}
