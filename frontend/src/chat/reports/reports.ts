import type { Applied, AskResponse, Chart, ChartView, Source } from "../../api/types";
import { authFetch } from "../../auth/client";
import { postJson } from "../api";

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
export type ReportContent = {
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
export type ReportSnapshot = { applied?: Applied[]; figure?: Figure | null; figures?: Figure[] | null };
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
  const first = answer.split("\n").find((line) => line.trim()) ?? "";
  return first.length > 90 ? `${first.slice(0, 89)}…` : first;
}

export function pickable(answers: AskResponse[]): Pick[] {
  return answers.flatMap((a) =>
    a.reportable && a.turn_id != null
      ? [{ turnId: a.turn_id, question: a.question ?? "", answer: lead(a.answer), size: Math.max(1, a.figures?.length ?? 0) }]
      : [],
  );
}

export function createReport(sessionId: string | null, turnIds: number[], chartViews: Record<number, ChartView>): Promise<Report> {
  return postJson<Report>("/reports", {
    session_id: sessionId, turn_ids: turnIds, generate: true, chart_views: chartViews,
  });
}

export async function getReport(id: number, signal: AbortSignal): Promise<Report> {
  const res = await authFetch(`/reports/${id}`, { signal });
  if (!res.ok) throw new Error("보고서를 불러오지 못했어요.");
  return (await res.json()) as Report;
}
