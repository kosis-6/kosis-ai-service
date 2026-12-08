import type { Analysis, Applied, AskResponse, Chart, ChartView, Source } from "../../api/types";
import { authFetch } from "../../auth/client";
import { postJson } from "../api";
import { plain } from "../Markdown";

export const MAX_ITEMS = 8;

export type ReportLine = { text: string; refs?: string[] };
export type ReportResult = {
  id: string;
  turn_id: number;
  question?: string | null;
  label?: string | null;
  value_text?: string | null;
  figure?: Figure | null;
  sources?: Source[];
  chart?: Chart | null;
};
// 인사이트 보고서 (통합판 답, app/services/insight_report.py): 주제 → 인사이트 → 정리 → 근거 자료
export type Insight = { id: string; kind: string; statement: string; headline?: string; n?: number };
// 사용자가 원한 모양대로 짠 블록 (12/07). insight 는 뜻(headline) + 숫자 근거(statement)
export type InsightBlock = {
  type: "heading" | "text" | "list" | "insight";
  text?: string;
  refs?: string[];
  items?: ReportLine[];
  id?: string;
  n?: number;
  headline?: string;
  statement?: string;
};
export type InsightData = {
  label?: string | null;
  unit?: string | null;
  cells: { where?: string | null; text?: string | null }[];
  more?: number;
};
// 인사이트 보고서의 '예측 · 검정 결과' 절 (서버 insight_report content.analysis).
// 옛 보고서의 content.analysis(문장 목록)와 키 이름이 같아 insightBody 에서만 이 모양으로 읽는다
export type InsightAnalysis = {
  title?: string | null;
  label?: string | null; // 결과 이름 (예 '남자 연령 분포')
  kind?: string | null;
  rows?: string[][]; // [항목, 값, 뜻]
  caveats?: string[];
  svg?: string | null;
  question?: string | null;
};
export type ReportContent = {
  kind?: "insight";
  topic?: string; // 12/07 전 인사이트 보고서의 제목
  request?: string | null;
  blocks?: InsightBlock[];
  insights?: Insight[];
  missing?: string[];
  notice?: string | null;
  data?: InsightData[];
  sources?: string[];
  title?: string;
  purpose?: string | null;
  scope?: { name: string; value: string }[];
  overview?: ReportLine[];
  charts?: Chart[];
  summary?: ReportLine[];
  analysis?: ReportLine[];
  limits?: string[];
  warnings?: string[];
  items?: ReportResult[];
  error?: string;
};
export type FigureRow = { label: string; value: number | null; rank?: number | null; count?: number | null };
export type Figure = {
  kind?: string;
  label?: string;
  value?: number | null;
  unit?: string;
  axis?: string;
  rows?: FigureRow[];
  operands?: { label: string; value: number | null; unit: string }[];
};
// 담을 때 복사한 답 화면 내용 중 보고서가 쓰는 것
export type ReportSnapshot = {
  applied?: Applied[];
  figure?: Figure | null;
  figures?: Figure[] | null;
  analysis?: Analysis[] | null;
  question?: string | null;
  chart?: Chart | null; // 답 화면의 그래프 (담을 때 고른 보기 view 포함)
  charts?: Chart[] | null; // 그래프가 여럿인 통합판 답
};
export type Report = {
  id: number;
  session_id: string | null;
  title: string;
  purpose: string | null;
  status: "draft" | "ready" | "failed";
  content: ReportContent | null;
  items: { turn_id: number; snapshot?: ReportSnapshot }[];
};

export type Pick = { turnId: number; question: string; answer: string; size: number };

function lead(answer: string): string {
  // 미리보기에 ** · | 같은 마크다운 기호가 보이지 않게 (통합판 답은 마크다운)
  const first = plain(answer).split("\n").find((line) => line.trim()) ?? "";
  return first.length > 90 ? `${first.slice(0, 89)}…` : first;
}

export function pickable(answers: AskResponse[]): Pick[] {
  return answers.flatMap((a) =>
    a.reportable && a.turn_id != null
      ? [{ turnId: a.turn_id, question: a.question ?? "", answer: lead(a.answer), size: Math.max(1, a.figures?.length ?? 0) }]
      : [],
  );
}

/** 고른 답(한 대화의 답만)으로 보고서를 만들고 문장 생성까지 한 번에 */
export function createReport(sessionId: string | null, turnIds: number[], chartViews: Record<number, ChartView>, topic?: string): Promise<Report> {
  return postJson<Report>("/reports", {
    session_id: sessionId, turn_ids: turnIds, generate: true, chart_views: chartViews,
    // 주제: 비우면 서버가 대화를 보고 제안한다 (인사이트 보고서). 기존 보고서에는 목적으로 실린다
    purpose: topic?.trim() || null,
  });
}

export async function getReport(id: number, signal: AbortSignal): Promise<Report> {
  const res = await authFetch(`/reports/${id}`, { signal });
  if (!res.ok) throw new Error("보고서를 불러오지 못했어요.");
  return (await res.json()) as Report;
}
