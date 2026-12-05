import type { AskProgress, AskRequest, AskResponse } from "../api/types";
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

// 실험 (exp/conversation-agent-1205): 주소에 ?engine=agent 를 붙여 열면 이 탭의 질문을 대화 계층으로 보낸다.
// 앱이 화면을 옮기며 주소의 ?engine 을 지우기 전에, 모듈을 읽는 순간 저장해 둔다.
const askedEngine = new URLSearchParams(window.location.search).get("engine");
if (askedEngine === "agent" || askedEngine === "workflow") {
  sessionStorage.setItem("ask_engine", askedEngine);
}
if (sessionStorage.getItem("ask_engine") === "agent" && !document.title.startsWith("[실험]")) {
  document.title = `[실험] ${document.title}`;
}

export function ask(body: AskRequest): Promise<AskResponse> {
  const engine = sessionStorage.getItem("ask_engine");
  return postJson<AskResponse>("/ask", engine === "agent" ? { ...body, engine } : body);
}

export async function askProgress(progressId: string): Promise<string[]> {
  const res = await fetch(`/ask/progress/${encodeURIComponent(progressId)}`);
  if (!res.ok) return [];
  return ((await res.json()) as AskProgress).steps;
}
