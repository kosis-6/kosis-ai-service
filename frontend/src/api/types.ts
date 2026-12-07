import type { components } from "./schema";

type Schemas = components["schemas"];

export type Token = Schemas["Token"];
export type UserRead = Schemas["UserRead"];
export type EmailCodeSent = Schemas["EmailCodeSent"];
export type AskRequest = Schemas["AskRequest"];
export type AskProgress = Schemas["AskProgress"];
export type AskResponse = Omit<Schemas["AskResponse"], "tables"> & {
  /** related: 수치 답에 쓰지 않은 관련 후보 표 (새 흐름 askflow, 표 안내는 항상) */
  tables?: (Partial<SearchResponse> & { recommendations: Recommendation[]; related?: Recommendation[] }) | null;
  /** "보고서 만들까요?" 제안 칩 (같은 지표를 세 번째로 담을 수 있게 답했을 때 대화마다 한 번) */
  report_offer?: { topic: string; count: number } | null;
  /** 여러 지표를 함께 물은 묶음 답의 대표 수치 (지표마다 하나, app/services/figure.py figures_of) */
  figures?: { label?: string }[] | null;
  /** 보고서 에이전트(request_type report)가 바꾼 뒤의 보고서 (/reports/{id} 응답과 같은 모양) */
  report?: Record<string, unknown> | null;
  /** 통합 실험: 차트가 여럿일 때 전부, 답을 나누지 않고 모두 보여 줄지 */
  charts?: Schemas["Chart"][] | null;
  full_answer?: boolean;
  /** 새 흐름 자기 점검이 답을 고쳤을 때 (askflow ASKFLOW_REFLECT) */
  reflection?: Reflection | null;
  /** 새 흐름 자기 점검이 뒤에서 도는 번호 — GET /ask/reflect/{id} 로 결과를 읽는다 */
  reflect_id?: string | null;
  /** 새 흐름 검정 · 예측 결과 (askflow ASKFLOW_STATS). svg 는 서버가 만든 그림 글 */
  analysis?: Analysis[] | null;
  /** 통합판 '이렇게 구했어요': 필요한 값 · 고른 표와 칸 · 연산 기록 (서버 코드가 남긴 그대로) */
  provenance?: Provenance[] | null;
};
export type ProvenanceValue = {
  id: string; asked_period: string; goal?: string;
  table?: { id?: string | null; name?: string | null; org?: string | null; survey?: string | null; url?: string | null } | null;
  item?: string; axes?: { axis: string; cells: string[]; each?: boolean }[];
  read_periods: string[]; cells: string[]; more: number; not_found?: boolean; dropped?: string[];
};
export type ProvenanceRef = { kind: "value" | "step" | "other"; n?: number; id?: string };
export type ProvenanceStep = {
  id: string; n: number; op: string; op_ko: string; in: ProvenanceRef[]; goal?: string;
  args?: Record<string, unknown>; result: string[]; more: number; missing?: string[]; dropped?: string[];
};
/** 조회(lookup) · 앞 턴 조회를 다시 씀(earlier) · 결과끼리 계산(combine). LLM 글은 goal(목표)만 */
export type Provenance = {
  id: string; kind: "lookup" | "earlier" | "combine";
  input?: string | null; values?: ProvenanceValue[]; steps?: ProvenanceStep[];
  changed?: string[]; missing?: string[];
  op_ko?: string; inputs?: string[]; text?: string;
  /** 조회를 답에 썼는지 (서버 코드가 숫자 대조 · 그래프 · 계산 입력으로 판단). false 면 접어 둔다 */
  used?: boolean;
};
export type ReflectJob = {
  status: "checking" | "rechecking" | "same" | "kept" | "revised" | "error";
  note?: string; why?: string; answer?: AskResponse;
};
export type Reflection = { note: string; first_text?: string | null; problems?: string[]; kept_first?: boolean };
export type Analysis = {
  // label: 계획이 붙인 결과 이름 (예 '남자 연령 분포') — 같은 검정이 여럿일 때 가르는 이름
  title?: string; label?: string | null; kind?: string; h0?: string | null; alpha?: number | null; p?: number | null;
  how?: string | null; caveats?: string[] | null; svg?: string | null;
};
export type Chart = Schemas["Chart"];
export type ChartView = NonNullable<Chart["view"]>;
export type ChartRow = Schemas["ChartRow"];
export type Source = Schemas["Source"];
export type Applied = Schemas["Applied"];

export type ConversationRead = Schemas["ConversationRead"];
export type ConversationList = Schemas["ConversationList"];
export type ConversationDetail = Schemas["ConversationDetail"];
export type ConversationTurn = Schemas["ConversationTurn"];

export type LogSummary = Schemas["LogSummary"];
export type PersonList = Schemas["PersonList"];
export type PersonRead = Schemas["PersonRead"];
export type SessionList = Schemas["SessionList"];
export type SessionRead = Schemas["SessionRead"];
export type SessionDetail = Schemas["SessionDetail"];
export type TurnDetail = Schemas["TurnDetail"];
export type FlowStep = Schemas["FlowStep"];
export type SearchLogList = Schemas["SearchLogList"];
export type SearchLogRead = Schemas["SearchLogRead"];
export type SearchLogDetail = Schemas["SearchLogDetail"];

export type Checks = Record<string, boolean>;

export type Family = {
  members?: { label: string }[];
  editions?: { period: string }[];
};

export type Recommendation = {
  tbl_id: string;
  tbl_nm: string;
  org_nm: string;
  survey_nm: string;
  period: string;
  path?: string | null;
  url: string;
  checks?: Checks;
  notes?: string[];
  family?: Family;
  basis?: string | null;
};

export type Parsed = {
  query_type?: string | null;
  topic?: string | null;
  conditions?: {
    year?: number | string | null;
    year_end?: number | string | null;
    region_level?: string | null;
  };
};

export type Axis = { axis: string; options: string[] };
export type FamilyChoice = { family_id: string; tbl_nm: string; survey_nm: string; period: string; diff?: string | null };
export type Clarify =
  | { level: "member"; axes: Axis[] }
  | { level: "family"; families: FamilyChoice[] };

export type SearchResponse = {
  session_id: string;
  status: string;
  answer: string;
  parsed: Parsed;
  clarify: Clarify | null;
  recommendations: Recommendation[];
  together?: Recommendation[];
  notice: string | null;
};
