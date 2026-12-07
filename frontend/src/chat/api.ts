import type { AskProgress, AskRequest, AskResponse, ReflectJob } from "../api/types";
import { authFetch } from "../auth/client";

export async function postJson<T>(url: string, body: unknown): Promise<T> {
  const res = await authFetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) {
    let detail: unknown;
    try {
      detail = (await res.json()).detail;
    } catch {
    }
    if (typeof detail === "string") throw new Error(detail);
    throw new Error(`서버 오류 ${res.status}${detail ? `: ${JSON.stringify(detail)}` : ""}`);
  }
  return (await res.json()) as T;
}

export function ask(body: AskRequest): Promise<AskResponse> {
  return postJson<AskResponse>("/ask", body);
}

/** 답 뒤 자기 점검 결과 (새 흐름). 없거나 못 읽으면 null */
export async function askReflect(id: string): Promise<ReflectJob | null> {
  const res = await fetch(`/ask/reflect/${encodeURIComponent(id)}`);
  if (!res.ok) return null;
  return (await res.json()) as ReflectJob;
}

/** 답을 기다리는 동안 서버가 거친 처리 단계 (마지막이 지금 하는 일). 못 읽으면 빈 목록 */
export async function askProgress(progressId: string): Promise<string[]> {
  const res = await fetch(`/ask/progress/${encodeURIComponent(progressId)}`);
  if (!res.ok) return [];
  return ((await res.json()) as AskProgress).steps;
}
