import { lazy, Suspense, useEffect, useRef, useState } from "react";
import type { Analysis, Applied, AskResponse, ChartView, Parsed, Recommendation, Reflection, ReflectJob, SearchResponse } from "../../api/types";
import { askReflect } from "../api";
import { Icon } from "../../components/Icon";
import { safeUrl, splitLinks } from "./format";
import { Inline, Markdown } from "../Markdown";
import { SourceRibbon } from "./Provenance";
import { Reply, TopCard, type Send } from "./Reply";
import { getReport, type Report } from "../reports/reports";

const ChartCard = lazy(() => import("../charts/Chart"));

export function splitAnswer(answer: string): { lead: string; detail: string } {
  const [lead, ...rest] = answer.split("\n\n");
  const detail = rest
    .join("\n\n")
    .split("\n")
    .filter((line) => !line.startsWith("출처:") && !line.startsWith("통계표:"))
    .join("\n")
    .trim();
  return { lead, detail };
}

export function splitNotes(text: string): { body: string; notes: string[] } {
  const body: string[] = [];
  const notes: string[] = [];
  for (const line of text.split("\n")) {
    const note = /^\s*※\s*(.*)$/.exec(line);
    if (note) {
      if (note[1]) notes.push(note[1]);
    } else body.push(line);
  }
  return { body: body.join("\n").trim(), notes };
}

function Linked({ text }: { text: string }) {
  return (
    <>
      {splitLinks(text).map((part, i) =>
        part.href ? (
          <a key={i} href={part.href} target="_blank" rel="noopener">
            {part.text}
          </a>
        ) : (
          part.text
        ),
      )}
    </>
  );
}

const VALUE = String.raw`[+-]?\d[\d,]*(?:\.\d+)?\s?(?:천명|만명|명|건|가구|세대|%p|%|배|개|쌍|호|원|㎢)(?!당)`;
const HAS_VALUE = new RegExp(VALUE);
const VALUE_PARTS = new RegExp(`(${VALUE})`, "g");
const SENTENCE_END = /(?<=[다요)]\.)\s+/;
const POINT = /^[-•·]\s+(.*)$/;
const YES_NO = /^(?:네|예|아니요|아니오)(?:[,.!\s]|$)/;

export function answerParts(text: string): { preface: string[]; lead: string; points: string[] } {
  const items: { text: string; point: boolean }[] = [];
  for (const raw of text.split("\n")) {
    const line = raw.trim();
    if (!line) continue;
    const point = POINT.exec(line);
    if (point) items.push({ text: point[1], point: true });
    else items.push(...line.split(SENTENCE_END).filter(Boolean).map((s) => ({ text: s, point: false })));
  }
  // 예/아니요 질문의 결론("아니요, 두 지역 모두 …")은 숫자가 없어도 핵심 문장 — 작은 앞 안내로 두지 않는다
  let at = items.findIndex((it) => !it.point && YES_NO.test(it.text));
  if (at < 0) at = items.findIndex((it) => !it.point && HAS_VALUE.test(it.text));
  if (at < 0) at = items.findIndex((it) => !it.point);
  if (at < 0) return { preface: [], lead: "", points: items.map((it) => it.text) };
  return {
    preface: items.slice(0, at).map((it) => it.text),
    lead: items[at].text,
    points: items.slice(at + 1).map((it) => it.text),
  };
}

function Marked({ text }: { text: string }) {
  if (/https?:\/\//.test(text)) return <Linked text={text} />;
  return (
    <>
      {text.split(VALUE_PARTS).map((part, i) =>
        i % 2 ? (
          <mark key={i} className="num">
            {part}
          </mark>
        ) : (
          part
        ),
      )}
    </>
  );
}

/** 본문 아래에 ※ 안내를 구분선 · 작은 글자로 따로 둔다. structured: 답 말풍선의 본문을
 *  핵심 문장 + 들여쓴 목록 + 수치 강조로 그린다 (답 글 자체는 그대로 · 보고서 · 판정도 같은 글을 쓴다) */
function AnswerText({
  text,
  structured = false,
  markdown = false,
}: {
  text: string;
  structured?: boolean;
  /** 통합판: 답 쓰기가 쓴 마크다운(표 · 목록 · 굵게)을 그대로 그린다 */
  markdown?: boolean;
}) {
  const { body, notes } = splitNotes(text);
  const parts = structured && body && !markdown ? answerParts(body) : null;
  return (
    <>
      {markdown ? (
        body && <Markdown text={body} render={(s) => <Marked text={s} />} />
      ) : parts ? (
        <>
          {parts.preface.map((p, i) => (
            <p key={i} className="answer-preface">
              <Marked text={p} />
            </p>
          ))}
          {parts.lead && (
            <p className="answer-lead">
              <Marked text={parts.lead} />
            </p>
          )}
          {parts.points.length > 0 && (
            <ul className="answer-points">
              {parts.points.map((p, i) => (
                <li key={i}>
                  <Marked text={p} />
                </li>
              ))}
            </ul>
          )}
        </>
      ) : (
        body && <Linked text={body} />
      )}
      {notes.length > 0 && (
        <ul className="answer-notes">
          {notes.map((note, i) => (
            <li key={i}>
              {markdown ? <Inline text={note} render={(s) => <Linked text={s} />} /> : <Linked text={note} />}
            </li>
          ))}
        </ul>
      )}
    </>
  );
}

const SOURCE_WORDS: Record<string, string> = { inherited: "이어받음", default: "기본값" };

function Conditions({ applied }: { applied: Applied[] }) {
  if (!applied.length) return null;
  return (
    <ul className="conditions" aria-label="적용한 조건">
      {applied.map((c) => (
        <li key={c.name} className={c.source === "user" ? undefined : "soft"}>
          <span className="condition-name">{c.name}</span>
          {c.value}
          {SOURCE_WORDS[c.source] && <span className="condition-source">{SOURCE_WORDS[c.source]}</span>}
        </li>
      ))}
    </ul>
  );
}

/** 자기 점검이 답을 고쳤을 때: 답 위 노란 안내 + 접힌 '처음 답 보기' */
function ReflectionNote({ r }: { r: Reflection }) {
  return (
    <div className="answer-reflect" role="note">
      <p>{r.kept_first ? `${r.note} 다시 계산했지만 처음 답을 유지합니다.` : r.note}</p>
      {r.first_text && !r.kept_first && (
        <details>
          <summary>처음 답 보기</summary>
          <p className="answer-reflect-first">{r.first_text}</p>
        </details>
      )}
    </div>
  );
}

export function pText(p: number | null | undefined): string {
  if (p == null) return "";
  return p < 0.001 ? "p < 0.001" : `p = ${p.toFixed(3)}`;
}

/** 서버가 만든 SVG 를 그림(img)으로: 그림 안의 글이 무엇이든 스크립트로 돌지 않는다 */
export function svgSrc(svg: string): string {
  const fixed = svg.includes("xmlns=") ? svg : svg.replace("<svg", '<svg xmlns="http://www.w3.org/2000/svg"');
  return `data:image/svg+xml;charset=utf-8,${encodeURIComponent(fixed)}`;
}

/** 검정 · 예측 결과: 제목 · 귀무가설 · p값 · 방법 한 줄 · 그림 · 주의 */
function AnalysisCards({ items }: { items: Analysis[] }) {
  return (
    <>
      {items.map((a, i) => (
        <figure key={i} className="analysis-card">
          <figcaption>
            {a.label && <span className="analysis-label">{a.label}</span>}
            <strong>{a.title}</strong>
            {a.h0 && <span>{` · 귀무가설: ${a.h0}`}</span>}
            {a.p != null && <span>{` · ${pText(a.p)}${a.alpha != null ? ` (유의수준 ${a.alpha})` : ""}`}</span>}
          </figcaption>
          {a.how && <p className="analysis-how">{a.how}</p>}
          {a.svg && <img className="analysis-svg" src={svgSrc(a.svg)} alt={a.title ?? "분석 그림"} />}
          {(a.caveats?.length ?? 0) > 0 && (
            <ul className="analysis-caveats">
              {a.caveats!.map((c, j) => <li key={j}>{c}</li>)}
            </ul>
          )}
        </figure>
      ))}
    </>
  );
}

const REFLECT_POLL_MS = 1500;
const REFLECT_GIVE_UP_MS = 180_000;

/** 첫 답을 먼저 보여 준 뒤 뒤에서 도는 자기 점검: 점검 중 표시 → 고쳤으면 '앗, …' + 고친 답을 아래에 */
function ReflectFollow({ id, props }: { id: string; props: Props }) {
  const [job, setJob] = useState<ReflectJob>({ status: "checking" });
  const box = useRef<HTMLDivElement | null>(null);
  useEffect(() => {
    // 고친 답이 붙으면 그쪽으로 내려 보여 준다
    if (job.status === "revised") box.current?.scrollIntoView({ behavior: "smooth", block: "start" });
  }, [job.status]);
  useEffect(() => {
    let stopped = false;
    const started = Date.now();
    const tick = async () => {
      const got = await askReflect(id).catch(() => null);
      if (stopped) return;
      if (!got) { setJob({ status: "error" }); return; }
      setJob(got);
      const waiting = got.status === "checking" || got.status === "rechecking";
      if (waiting && Date.now() - started < REFLECT_GIVE_UP_MS) timer = setTimeout(tick, REFLECT_POLL_MS);
    };
    let timer = setTimeout(tick, REFLECT_POLL_MS);
    return () => { stopped = true; clearTimeout(timer); };
  }, [id]);
  if (job.status === "checking") return <p className="answer-notice reflect-checking">답을 한 번 더 점검하고 있어요…</p>;
  // 점검이 돌았다는 것이 보이게: 고칠 것이 없으면 짧은 완료 표시, 점검을 못 했으면 그렇다고
  if (job.status === "same") return <p className="answer-notice reflect-done">✓ 답을 한 번 더 점검했어요. 고칠 것이 없습니다.</p>;
  if (job.status === "error") return <p className="answer-notice">답 점검을 마치지 못했어요. 위 답은 첫 계산 그대로입니다.</p>;
  if (job.status === "kept") {
    return <div className="answer-reflect" role="note"><p>{`${job.note ?? "다시 확인해 봤지만"} 다시 계산했지만 처음 답을 유지합니다.`}</p></div>;
  }
  return (
    <div className="reflect-follow" ref={box}>
      <div className="answer-reflect" role="note">
        <p>{job.note}</p>
        {job.status === "rechecking" && <p className="reflect-checking">다시 계산하고 있어요…</p>}
      </div>
      {job.status === "revised" && job.answer && <Answer {...props} data={{ ...job.answer, reflect_id: null }} />}
    </div>
  );
}

type Props = {
  data: AskResponse;
  busy: boolean;
  onReport?: () => void;
  onShowReport?: (report: Report) => void;
  onChartViewChange?: (view: ChartView) => void;
  onSend: Send;
  onOthers: (recs: Recommendation[], parsed: Parsed) => void;
  onAskAgain: () => void;
};

function ReportOffer({ data, busy, onReport, onSend }: { data: AskResponse; busy: boolean; onReport?: () => void; onSend: Send }) {
  const [closed, setClosed] = useState(false);
  const offer = data.report_offer;
  if (!offer || !onReport || closed) return null;
  return (
    <div className="report-offer" role="group" aria-label="보고서 제안">
      <p>
        지금까지 본 <strong>{offer.topic}</strong> 통계 {offer.count}개로 보고서를 만들까요?
      </p>
      <div className="offer-actions">
        <button type="button" className="btn primary" disabled={busy} onClick={() => { setClosed(true); onSend("보고서 만들어줘"); }}>
          만들기
        </button>
        <button type="button" className="btn outline" onClick={onReport}>
          고르기
        </button>
        <button type="button" className="text-btn" disabled={busy} onClick={() => { setClosed(true); onSend("괜찮아요"); }}>
          괜찮아요
        </button>
      </div>
    </div>
  );
}

function ReportLink({ report, id, onShow }: { report?: Report; id?: number; onShow: (report: Report) => void }) {
  const request = useRef<AbortController | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(false);
  useEffect(() => () => request.current?.abort(), []);

  async function open() {
    if (report) {
      onShow(report);
      return;
    }
    if (id == null || loading) return;
    const pending = new AbortController();
    request.current = pending;
    setLoading(true);
    setError(false);
    try {
      const loaded = await getReport(id, pending.signal);
      if (!pending.signal.aborted) {
        if (loaded.status === "ready") onShow(loaded);
        else setError(true);
      }
    } catch {
      if (!pending.signal.aborted) setError(true);
    } finally {
      if (!pending.signal.aborted) setLoading(false);
    }
  }

  return (
    <>
      <button type="button" className="btn secondary card-link" disabled={loading} onClick={() => void open()}>
        보고서 보기
      </button>
      {error && <p role="alert">보고서를 열지 못했어요. 다시 시도해 주세요.</p>}
    </>
  );
}

type Clarification = NonNullable<AskResponse["clarification"]>;

function Choices({ clarification, busy, onSend }: { clarification: Clarification; busy: boolean; onSend: Send }) {
  const [picked, setPicked] = useState<string[]>([]);
  const options = clarification.options ?? [];
  const send = (text: string) => onSend(text, { clarification_kind: clarification.kind, clarification_value: text });

  if (!clarification.multiple) {
    return (
      <div className="option-list" role="group" aria-label="선택지">
        {options.map((option) => (
          <button key={option} type="button" className="btn" disabled={busy} onClick={() => send(option)}>
            {option}
          </button>
        ))}
      </div>
    );
  }

  const chosen = options.filter((option) => picked.includes(option));
  const all = chosen.length === options.length;
  const toggle = (option: string) =>
    setPicked((prev) => (prev.includes(option) ? prev.filter((p) => p !== option) : [...prev, option]));
  return (
    <div className="option-pick">
      <div className="option-list" role="group" aria-label="선택지 (여러 개 선택)">
        {options.map((option) => {
          const on = picked.includes(option);
          return (
            <button key={option} type="button" className="btn" aria-pressed={on} disabled={busy} onClick={() => toggle(option)}>
              {on && <Icon name="check" size={14} />}
              {option}
            </button>
          );
        })}
      </div>
      <div className="option-submit">
        <span>여러 개를 함께 고를 수 있어요.</span>
        <button type="button" className="text-btn" disabled={busy} onClick={() => setPicked(all ? [] : options)}>
          {all ? "모두 해제" : "모두 고르기"}
        </button>
        <button type="button" className="btn primary" disabled={busy || !chosen.length} onClick={() => send(chosen.join(", "))}>
          {chosen.length ? `선택한 ${chosen.length}개 담기` : "담을 내용을 고르세요"}
        </button>
      </div>
    </div>
  );
}

export function Answer(allProps: Props) {
  const { data, busy, onReport, onShowReport, onChartViewChange, onSend, onOthers, onAskAgain } = allProps;
  const follow = data.reflect_id ? <ReflectFollow key={data.reflect_id} id={data.reflect_id} props={allProps} /> : null;
  const notice = data.notice && <p className="answer-notice">{data.notice}</p>;
  const tables = data.tables;
  const clarification = data.clarification;
  const options = clarification?.options ?? [];
  const report = data.report as Report | undefined;
  const reportId = data.report_ref?.status === "ready" ? data.report_ref.id : undefined;
  const reportButton = onShowReport && (report?.status === "ready" || reportId != null) && (
    <ReportLink report={report?.status === "ready" ? report : undefined} id={reportId} onShow={onShowReport} />
  );

  if ((data.status === "tables" || data.result?.status === "tables") && tables) {
    const search: SearchResponse = {
      session_id: data.session_id ?? "",
      status: tables.status ?? "ok",
      answer: data.answer,
      parsed: tables.parsed ?? {},
      clarify: tables.clarify ?? null,
      recommendations: tables.recommendations ?? [],
      together: tables.together,
      notice: tables.notice ?? null,
    };
    return (
      <>
        {notice}
        <Reply
          data={search}
          fullAnswer={Boolean(data.talk_summary && search.clarify) || Boolean(data.full_answer)}
          busy={busy}
          onSend={onSend}
          onOthers={onOthers}
          onAskAgain={onAskAgain}
        />
        {reportButton}
      </>
    );
  }

  const reflected = data.reflection && <ReflectionNote r={data.reflection} />;
  if (data.status !== "ok") {
    return (
      <>
        {notice}
        {reflected}
        <div className="bubble">
          <AnswerText text={data.answer} markdown={Boolean(data.full_answer)} />
        </div>
        {reportButton}
        {/* 답하지 못했어도 고른 표 · 후보는 안내한다 (새 흐름, 세진 12/05 "표 안내는 항상").
            찾은 것 · 못 찾은 것의 기록이 있으면 옆에 (12/07 세진) */}
        {(data.provenance?.length ?? 0) > 0 ? (
          <SourceRibbon items={data.provenance!} badge="관련 통계표" extra={tables?.recommendations?.slice(0, 1)} onlyIfEmpty />
        ) : (
          (tables?.recommendations?.length ?? 0) > 0 && <TopCard r={tables!.recommendations[0]} badge="관련 통계표" />
        )}
        {(tables?.recommendations?.length ?? 0) > 1 && (
          <button type="button" className="btn secondary card-link" onClick={() => onOthers(tables!.recommendations.slice(1), {})}>
            {`다른 통계표 ${tables!.recommendations.length - 1}개 더 보기`}
            <Icon name="chevronDown" />
          </button>
        )}
        {clarification && options.length > 0 && (
          <Choices clarification={clarification} busy={busy} onSend={onSend} />
        )}
        {follow}
      </>
    );
  }

  const whole = Boolean(data.talk_summary) || Boolean(data.full_answer);
  const { lead, detail } = whole ? { lead: data.answer, detail: "" } : splitAnswer(data.answer);
  const drawn = data.charts?.length ? data.charts : data.chart ? [data.chart] : [];
  const cards = tables?.recommendations ?? [];
  const carded = new Set(cards.map((c) => c.tbl_id));
  const sources = data.sources.filter((s) => !s.tbl_id || !carded.has(s.tbl_id));
  return (
    <>
      {notice}
      {reflected}
      <div className="bubble">
        <AnswerText text={lead} structured markdown={Boolean(data.full_answer)} />
      </div>
      <Conditions applied={data.applied ?? []} />
      {reportButton}
      <ReportOffer data={data} busy={busy} onReport={onReport} onSend={onSend} />
      {drawn.map((chart, i) => (
        <Suspense key={i} fallback={<div className="chart-card chart-loading">차트를 그리고 있어요</div>}>
          <ChartCard chart={chart} onViewChange={i === 0 ? onChartViewChange : undefined} />
        </Suspense>
      ))}
      {(data.analysis?.length ?? 0) > 0 && <AnalysisCards items={data.analysis!} />}
      {detail && data.request_type !== "chart" && data.request_type !== "summary" && (
        <details className="answer-detail" open={!data.chart || data.request_type === "detail"}>
          <summary>수치와 계산식 보기</summary>
          <div className="answer-detail-body">
            <AnswerText text={detail} />
          </div>
        </details>
      )}
      {/* 출처 + 이렇게 구했어요를 한 카드로 (12/07 세진, 초안 D). 쓴 표는 카드 안에 모두 */}
      {(data.provenance?.length ?? 0) > 0 ? (
        <SourceRibbon items={data.provenance!} extra={cards} />
      ) : (
        cards.length > 0 && <TopCard r={cards[0]} badge="이 수치의 통계표" />
      )}
      {cards.length > 1 && !(data.provenance?.length ?? 0) && (
        <button type="button" className="btn secondary card-link" onClick={() => onOthers(cards.slice(1), {})}>
          {`함께 쓴 통계표 ${cards.length - 1}개 더 보기`}
          <Icon name="chevronDown" />
        </button>
      )}
      {(tables?.related?.length ?? 0) > 0 && (
        <button type="button" className="btn secondary card-link" onClick={() => onOthers(tables!.related!, {})}>
          {`관련 통계표 ${tables!.related!.length}개 보기`}
          <Icon name="chevronDown" />
        </button>
      )}
      {sources.length > 0 && (
        <ul className="sources">
          {sources.map((s) => (
            <li key={s.name}>
              <span className="source-label">출처</span>
              <span className="source-name">
                {s.tbl_id ? s.name.replace(` (${s.tbl_id})`, "") : s.name}
                {s.tbl_id && <code className="tbl-id">{s.tbl_id}</code>}
              </span>
              <span className="source-basis">{s.basis}</span>
              {s.url && safeUrl(s.url) && (
                <a className="source-link" href={safeUrl(s.url)} target="_blank" rel="noopener">
                  KOSIS에서 보기
                  <Icon name="external" />
                </a>
              )}
            </li>
          ))}
        </ul>
      )}
      {follow}
    </>
  );
}
