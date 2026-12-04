import type { Axis, Family, Parsed, Picked, Recommendation, SearchResponse } from "../../api/types";

export const AXIS_LABELS: Record<string, string> = { target: "대상", sex: "성별", edition: "연도" };
const CHECK_LABELS: Record<string, string> = {
  year: "연도",
  region_level: "지역 수준",
  sex: "성별",
  target: "대상",
  projection: "장래 추계",
  spouse: "배우자",
  exclude: "제외 조건",
};
export const NO_RESULT_TITLES: Record<string, string> = {
  out_of_scope: "제공 범위 밖의 질문",
  not_statistics: "통계 질문 안내",
  parse_error: "다시 질문해 주세요",
};
const CARD_LINES = ["추천 통계표:", "조건 확인:", "확인 필요:", "같은 표의 다른 버전:", "바로가기:", "함께 볼 통계표:"];

export function checkLabel(key: string, parsed?: Parsed): string {
  const c = parsed?.conditions ?? {};
  if (key === "year" && c.year) return c.year_end ? `${c.year}~${c.year_end}년` : `${c.year}년`;
  if (key === "region_level" && c.region_level) return c.region_level;
  if (key.includes(":")) return key.split(":")[1];
  return CHECK_LABELS[key] || key;
}

export function checkPills(r: Recommendation, parsed?: Parsed): [string, boolean][] {
  return Object.entries(r.checks ?? {}).map(([k, ok]) => [`${checkLabel(k, parsed)}  ${ok ? "✓" : "✕"}`, ok]);
}

export function metaLine(r: Recommendation): string {
  return [r.org_nm, r.survey_nm, `제공 기간 ${r.period}년`].join(" · ");
}

/** 표의 KOSIS 목록 경로. 조사 이름까지는 기관 · 조사 줄과 겹쳐서 그 뒤만 보인다 */
export function pathText(r: Recommendation): string | null {
  if (!r.path) return null;
  let parts = r.path.split(" > ");
  if (parts[parts.length - 1] === r.tbl_nm) parts.pop();
  const survey = parts.indexOf(r.survey_nm);
  if (survey >= 0) parts = parts.slice(survey + 1);
  return parts.length ? parts.join("  ›  ") : null;
}

export function defaultOption(a: Axis): string | undefined {
  if (a.axis === "edition") return a.options[0];
  return a.options.find((o) => o === "전체" || o === "계");
}

/** 앞 축에서 고른 것과 함께 표가 있는 선택지 (대상 → 성별 → 연도 순). combos 가 없는 지난 답은 모두 보인다 */
export function openOptions(axes: Axis[], combos: Picked[] | undefined, picked: Picked, axis: string): string[] {
  const at = axes.findIndex((a) => a.axis === axis);
  if (!combos?.length) return axes[at].options;
  const before = axes.slice(0, at).filter((a) => picked[a.axis]);
  const open = combos.filter((c) => before.every((a) => c[a.axis] === picked[a.axis]));
  return axes[at].options.filter((o) => open.some((c) => c[axis] === o));
}

/** 앞 축을 바꿔 표가 없는 조합이 되면 뒤 축을 남은 선택지의 기본값으로 바꾼다 */
export function settlePicked(axes: Axis[], combos: Picked[] | undefined, picked: Picked): Picked {
  const next = { ...picked };
  for (const { axis } of axes) {
    const options = openOptions(axes, combos, next, axis);
    if (!next[axis] || options.includes(next[axis])) continue;
    const other = defaultOption({ axis, options });
    if (other) next[axis] = other;
    else delete next[axis];
  }
  return next;
}

export function otherVersions(fam: Family | undefined): string | null {
  const versions = [
    ...(fam?.members ?? []).map((m) => m.label),
    ...(fam?.editions ?? []).map((e) => `${e.period}년판`),
  ];
  if (!versions.length) return null;
  const shown = versions.slice(0, 10).join(", ");
  const rest = versions.length > 10 ? ` 외 ${versions.length - 10}개` : "";
  return `같은 표의 다른 버전: ${shown}${rest}`;
}

export function bubbleText(data: SearchResponse): string {
  const lines = data.answer.split("\n");
  if (data.clarify) return lines[0];
  if (!data.recommendations?.length) return data.answer;
  const kept = lines.filter((l) => {
    if (l.startsWith("함께 볼 통계표:") && !data.together?.length) return true;
    return !CARD_LINES.some((p) => l.startsWith(p));
  }).map((l) => l.replace(/^참고: /, ""));
  if (kept.length === 1) kept.push("아래 통계표에서 자세한 자료를 살펴보세요.");
  return kept.join("\n");
}

export function noticeLines(data: SearchResponse): string {
  const lines = (data.notice ?? "").split("; ");
  if (data.status === "partial_match") lines.push("표의 제공 기간과 조건을 확인해 주세요.");
  return lines.join("\n");
}

export function splitLinks(text: string): { text: string; href?: string }[] {
  const parts: { text: string; href?: string }[] = [];
  let last = 0;
  for (const m of text.matchAll(/https?:\/\/[^\s)]+/g)) {
    if (m.index > last) parts.push({ text: text.slice(last, m.index) });
    parts.push({ text: m[0], href: m[0] });
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push({ text: text.slice(last) });
  return parts;
}

export function safeUrl(url: string): string | undefined {
  return /^https?:\/\//i.test(url) ? url : undefined;
}

export function memberAnswer(picked: Picked): { text: string; selections: Picked } {
  const parts: string[] = [];
  const selections: Picked = {};
  for (const axis of ["target", "sex", "edition"]) {
    if (!picked[axis]) continue;
    parts.push(axis === "edition" ? `${picked[axis]}년판` : picked[axis]);
    selections[axis] = picked[axis];
  }
  return { text: parts.join(", "), selections };
}
