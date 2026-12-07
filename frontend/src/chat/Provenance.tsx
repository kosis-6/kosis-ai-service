import { useState } from "react";
import type { Provenance, ProvenanceRef, ProvenanceStep, ProvenanceValue, Recommendation } from "../api/types";
import { Icon } from "../components/Icon";
import { safeUrl } from "./format";

/** 출처 + '이렇게 구했어요'를 한 카드로 (12/07 세진, 디자인 초안 D 통합 리본).
 *  왼쪽: 값을 읽은 표 전부 (번호 · 이름 · 기관 · KOSIS). 오른쪽: 읽은 값 → 계산 → 결과.
 *  모두 서버 코드가 남긴 기록 그대로이고, 계획 LLM이 정한 목표 이름만 'LLM'으로 따로 표시한다.
 *  처음에는 높이를 고정해 넘치는 아래는 흐리게 자르고, 자세히 보기로 전부 펼친다.
 *  계산은 단계마다 한 줄 식으로 써서 단계가 많거나 길어도 줄이 자연스럽게 넘어간다. */
export function SourceRibbon({
  items,
  badge = "이 수치의 통계표",
  extra,
  onlyIfEmpty = false,
}: {
  items: Provenance[];
  badge?: string;
  /** 화면의 통계표 카드 정보(쓴 표 · 고른 표) — 기록에 없는 표를 뒤에 더한다 (onlyIfEmpty: 기록에 표가 없을 때만) */
  extra?: Recommendation[];
  onlyIfEmpty?: boolean;
}) {
  const [open, setOpen] = useState(false);
  const [showUnused, setShowUnused] = useState(false);
  // 답에 쓰지 않은 조회(used === false)는 요약에서 빼고 맨 아래에 접어 둔다 (12/08 세진).
  // 번호는 쓴 조회부터 매겨, 접힌 조회는 그 뒤 번호를 이어 받는다
  const usedItems = items.filter((p) => p.used !== false);
  const unusedItems = items.filter((p) => p.used === false);
  const all = number([...usedItems, ...unusedItems]);
  const numbered = all.slice(0, all.length - unusedItems.length);
  const unused = all.slice(all.length - unusedItems.length);
  const values = numbered.flatMap((p) => p.values);
  const steps = numbered.flatMap((p) => p.steps);
  const combines = usedItems.filter((p) => p.kind === "combine");
  const tables = tablesOf(values.map(({ v }) => v), extra, onlyIfEmpty);
  const tableNo = new Map(tables.map((t, i) => [t.id, i + 1]));
  const last = steps[steps.length - 1];
  const goal = last?.s.goal ?? (steps.length === 0 && values.length === 1 ? values[0].v.goal : undefined);
  const notes = [
    ...changedNotes(numbered),
    ...values.flatMap(({ v, mark }) => ((v.dropped?.length ?? 0) > 0 ? [`${mark} 계산에서 뺀 칸: ${v.dropped!.join(" · ")}`] : [])),
  ];
  return (
    <article className={`card ribbon${open ? " open" : ""}`}>
      <div className="ribbon-body">
        <section className="ribbon-sources">
          <div className="ribbon-head">
            <span className="card-badge">{tables.length > 1 ? `${badge} ${tables.length}개` : badge}</span>
          </div>
          <ol className="ribbon-tables">
            {tables.map((t, i) => (
              <li key={t.id}>
                <span className="ribbon-no">{i + 1}</span>
                <div className="ribbon-table">
                  <h3>{t.name ?? t.id}</h3>
                  <p className="card-meta">
                    {[t.org, t.survey].filter(Boolean).join(" · ")}
                    <code className="tbl-id">{t.id}</code>
                  </p>
                  {t.url && (
                    <a className="btn kosis-link ribbon-kosis" href={safeUrl(t.url)} target="_blank" rel="noopener">
                      KOSIS에서 보기
                      <Icon name="external" size={14} />
                    </a>
                  )}
                </div>
              </li>
            ))}
          </ol>
        </section>
        <section className="ribbon-calc">
          <div className="ribbon-head">
            <span className="ribbon-title">이렇게 구했어요</span>
            {goal && (
              <span className="ribbon-goal">
                <span className="ribbon-llm">LLM 목표</span>
                {goal}
              </span>
            )}
          </div>
          <ul className="ribbon-values">
            {values.map(({ v, mark }) => (
              <ValueBox key={mark} v={v} mark={mark} tableNo={v.table?.id ? tableNo.get(v.table.id) : undefined} onExpand={() => setOpen(true)} />
            ))}
          </ul>
          {(steps.length > 0 || combines.length > 0) && (
            <ol className="ribbon-steps">
              {steps.map(({ s, name, refs }, i) => (
                <StepRow key={name} s={s} name={name} refs={refs} final={i === steps.length - 1 && combines.length === 0} onExpand={() => setOpen(true)} />
              ))}
              {combines.map((c, i) => (
                <li key={c.id} className={i === combines.length - 1 ? "final" : undefined}>
                  <span className="ribbon-step">{c.id}</span>
                  <span className="ribbon-expr">{`${c.op_ko}(${(c.inputs ?? []).map(short).join(", ")})`}</span>
                  <span className="ribbon-eq">=</span>
                  <span className="ribbon-res">{c.text}</span>
                </li>
              ))}
            </ol>
          )}
          {notes.length > 0 && (
            <ul className="ribbon-notes">
              {notes.map((n) => (
                <li key={n}>{n}</li>
              ))}
            </ul>
          )}
        </section>
      </div>
      {open && (
        <div className="ribbon-detail">
          {numbered.map((p) => (
            <LookupDetail key={p.item.id} p={p} />
          ))}
        </div>
      )}
      {unused.length > 0 && (
        <div className="ribbon-unused">
          <button type="button" className="cell-more" aria-expanded={showUnused} onClick={() => setShowUnused((x) => !x)}>
            {showUnused ? "답에 쓰지 않은 조회 접기" : `답에 쓰지 않은 조회 ${unused.length}개`}
          </button>
          {showUnused && unused.map((p) => <LookupDetail key={p.item.id} p={p} />)}
        </div>
      )}
      <button type="button" className="ribbon-toggle" aria-expanded={open} onClick={() => setOpen((x) => !x)}>
        {open ? "접기" : "자세히 보기"}
      </button>
    </article>
  );
}

type Table = { id: string; name?: string | null; org?: string | null; survey?: string | null; url?: string | null };

function tablesOf(values: ProvenanceValue[], extra: Recommendation[] = [], onlyIfEmpty = false): Table[] {
  const out = new Map<string, Table>();
  for (const v of values) {
    const t = v.table;
    if (t?.id && !out.has(t.id)) out.set(t.id, { ...t, id: t.id });
  }
  if (onlyIfEmpty && out.size > 0) return [...out.values()];
  for (const r of extra) {
    const have = out.get(r.tbl_id);
    const card = { id: r.tbl_id, name: r.tbl_nm, org: r.org_nm, survey: r.survey_nm, url: r.url };
    out.set(r.tbl_id, have ? { ...card, ...Object.fromEntries(Object.entries(have).filter(([, x]) => x)) } : card);
  }
  return [...out.values()];
}

type NumberedLookup = {
  item: Provenance;
  values: { v: ProvenanceValue; mark: string }[];
  steps: { s: ProvenanceStep; name: string; refs: string[] }[];
};

/** 여러 조회의 값 · 연산을 하나로 이어 번호를 붙인다 (조회마다 번호가 겹치지 않게) */
function number(items: Provenance[]): NumberedLookup[] {
  let v = 0;
  let s = 0;
  return items
    .filter((p) => p.kind !== "combine")
    .map((item) => {
      const values = (item.values ?? []).map((x) => ({ v: x, mark: circled(++v) }));
      const valueMark = values.map((x) => x.mark);
      const stepName: string[] = [];
      const steps = (item.steps ?? []).map((x) => {
        const name = `계산 ${++s}`;
        stepName.push(name);
        const refs = x.in.map((r: ProvenanceRef) =>
          r.kind === "value" ? valueMark[r.n! - 1] ?? "?" : r.kind === "step" ? stepName[r.n! - 1] ?? "?" : r.id ?? "?",
        );
        return { s: x, name, refs };
      });
      return { item, values, steps };
    });
}

/** 계산 한 줄: 산수는 식으로 (① ÷ ② × 100), 그 밖은 연산 이름(입력) */
export function expr(s: ProvenanceStep, refs: string[]): string {
  const scale = Number((s.args as { scale?: number } | undefined)?.scale ?? 100);
  switch (s.op) {
    case "ratio":
      return `${refs[0]} ÷ ${refs[1]}${scale !== 1 ? ` × ${scale}` : ""}`;
    case "divide":
      return refs.join(" ÷ ");
    case "multiply":
      return refs.join(" × ");
    case "subtract":
    case "diff":
      return refs.join(" − ");
    case "add":
    case "sum":
      return refs.length > 3 ? `${joinRefs(refs)} 합` : refs.join(" + ");
    default:
      return `${s.op_ko}(${joinRefs(refs)})`;
  }
}

function stepFailed(s: ProvenanceStep): boolean {
  return s.result.length === 0 || s.result.every((r) => tail(r) === "못 냄");
}

type HeadParts = { value: string; extra: number };

/** 요약의 값 상자: '외 N칸'이면 눌러서 읽은 칸 전부를 상자 안에 펼친다 (카드도 함께 펼침) */
function ValueBox({ v, mark, tableNo, onExpand }: { v: ProvenanceValue; mark: string; tableNo?: number; onExpand: () => void }) {
  const [cellsOpen, setCellsOpen] = useState(false);
  const head = headValue(v);
  const canOpen = !v.not_found && head.extra > 0;
  const toggle = () => {
    if (!cellsOpen) onExpand();
    setCellsOpen((x) => !x);
  };
  return (
    <li className={[v.not_found ? "missing" : "", cellsOpen ? "wide" : ""].filter(Boolean).join(" ") || undefined}>
      <div className="ribbon-vhead">
        <span className="ribbon-mark">{mark}</span>
        {tableNo !== undefined && <span className="ribbon-ref">{`표 ${tableNo}`}</span>}
      </div>
      <p className="ribbon-cell">{cellName(v)}</p>
      <p className="ribbon-num">
        {v.not_found ? (
          "찾지 못함"
        ) : (
          <>
            {head.value}
            {canOpen && (
              <button type="button" className="ribbon-extra ribbon-extra-btn" aria-expanded={cellsOpen} onClick={toggle}>
                {cellsOpen ? "접기" : `외 ${head.extra}칸`}
              </button>
            )}
          </>
        )}
        {!v.not_found && v.read_periods.length > 0 && <span className="ribbon-when">{periods(v.read_periods)}</span>}
      </p>
      {cellsOpen && <CellList lines={v.cells} more={v.more} dropped={v.dropped} />}
    </li>
  );
}

/** 요약의 계산 한 줄: 결과가 여러 칸이면 '외 N칸'을 눌러 줄 아래에 전부 펼친다 */
function StepRow({ s, name, refs, final, onExpand }: { s: ProvenanceStep; name: string; refs: string[]; final: boolean; onExpand: () => void }) {
  const [cellsOpen, setCellsOpen] = useState(false);
  const failed = stepFailed(s);
  const head = stepResult(s);
  const toggle = () => {
    if (!cellsOpen) onExpand();
    setCellsOpen((x) => !x);
  };
  return (
    <li className={final ? "final" : undefined}>
      <span className="ribbon-step">{name}</span>
      <span className="ribbon-expr">{expr(s, refs)}</span>
      <span className="ribbon-eq">=</span>
      <span className={`ribbon-res${failed ? " bad" : ""}`}>
        {failed ? (
          "못 냄"
        ) : (
          <>
            {head.value}
            {head.extra > 0 && (
              <button type="button" className="ribbon-extra ribbon-extra-btn" aria-expanded={cellsOpen} onClick={toggle}>
                {cellsOpen ? "접기" : `외 ${head.extra}칸`}
              </button>
            )}
          </>
        )}
      </span>
      {cellsOpen && (
        <div className="ribbon-step-cells">
          <CellList lines={s.result} more={s.more} />
        </div>
      )}
    </li>
  );
}

function stepResult(s: ProvenanceStep): HeadParts {
  return { value: tail(s.result[0] ?? ""), extra: Math.max(0, s.result.length - 1 + s.more) };
}

function headValue(v: ProvenanceValue): HeadParts {
  if (!v.cells.length) return { value: "—", extra: 0 };
  return { value: tail(v.cells[0]), extra: v.cells.length - 1 + v.more };
}

/** 코드가 읽으며 바꾼 것 ('total: 최신 달 … 연간 2025년 값') → 값 번호로 */
function changedNotes(numbered: NumberedLookup[]): string[] {
  const out: string[] = [];
  for (const p of numbered) {
    const mark = new Map(p.values.map(({ v, mark }) => [v.id, mark]));
    for (const c of p.item.changed ?? []) {
      const m = /^([^:]+):\s*(.*)$/.exec(c);
      out.push(m && mark.has(m[1]) ? `${mark.get(m[1])} ${m[2]}` : c);
    }
  }
  return [...new Set(out)];
}

function LookupDetail({ p }: { p: NumberedLookup }) {
  const { item } = p;
  return (
    <section className="prov-block">
      <h4>{`${item.id} · ${item.kind === "earlier" ? "앞 턴 조회를 다시 씀" : "조회"}`}</h4>
      {item.input && <p className="prov-sub">{`엔진에 넘긴 문장: ${item.input}`}</p>}
      {p.values.map(({ v, mark }) => (
        <ValueBlock key={mark} v={v} mark={mark} />
      ))}
      {p.steps.length > 0 && (
        <div className="prov-steps">
          <h5>계산</h5>
          <ol>
            {p.steps.map(({ s, name, refs }) => (
              <li key={name}>
                {`${name} = ${expr(s, refs)}`}
                {s.result.length > 0 && <CellList lines={s.result} more={s.more} />}
                {(s.dropped?.length ?? 0) > 0 && <span className="prov-sub prov-block-line">{`뺀 칸: ${s.dropped!.join(" · ")}`}</span>}
                {(s.missing?.length ?? 0) > 0 && <span className="prov-bad">{` ⚠ ${s.missing!.join(" · ")}`}</span>}
                {s.goal && <span className="prov-goal">{`LLM 목표: ${s.goal}`}</span>}
              </li>
            ))}
          </ol>
        </div>
      )}
      {(item.missing?.length ?? 0) > 0 && <p className="prov-sub prov-bad">{`빠진 것: ${item.missing!.join(" · ")}`}</p>}
    </section>
  );
}

function ValueBlock({ v, mark }: { v: ProvenanceValue; mark: string }) {
  return (
    <div className="prov-value">
      <h5>{`${mark} ${cellName(v)}`}</h5>
      {v.goal && <p className="prov-goal">{`LLM 목표: ${v.goal}`}</p>}
      <dl className="prov-dl">
        <dt>표</dt>
        <dd>{v.table ? `${v.table.name ?? ""} ${v.table.id ?? ""}`.trim() : "—"}</dd>
        {v.item && (
          <>
            <dt>항목</dt>
            <dd>{v.item}</dd>
          </>
        )}
        {(v.axes ?? []).map((a) => (
          <div key={a.axis} className="prov-row">
            <dt>{a.axis}</dt>
            <dd>
              {a.cells.join(", ")}
              {a.each && <span className="prov-sub"> (칸마다 따로)</span>}
            </dd>
          </div>
        ))}
        <dt>시점</dt>
        <dd>{`계획한 시점 ${v.asked_period}${v.read_periods.length ? ` → 읽은 시점 ${v.read_periods.join(", ")}` : ""}`}</dd>
        <dt>읽은 값</dt>
        <dd>
          {v.not_found ? (
            <span className="prov-bad">맞는 칸을 찾지 못함</span>
          ) : (
            <CellList lines={v.cells} more={v.more} dropped={v.dropped} />
          )}
        </dd>
        {(v.dropped?.length ?? 0) > 0 && (
          <>
            <dt>계산에서 뺀 칸</dt>
            <dd>{v.dropped!.join(" · ")}</dd>
          </>
        )}
      </dl>
    </div>
  );
}

/** 값의 이름 = 실제로 읽은 항목 · 축별 칸 (축마다 앞 두 개 + 개수) */
export function cellName(v: ProvenanceValue): string {
  const parts = [v.item, ...(v.axes ?? []).map((a) => compact(a.cells))].filter(Boolean);
  return parts.length ? parts.join(" · ") : v.table?.name ?? v.id;
}

function compact(cells: string[]): string {
  const m = /^외 (\d+)개$/.exec(cells[cells.length - 1] ?? "");
  const base = m ? cells.slice(0, -1) : cells;
  const extra = (m ? Number(m[1]) : 0) + Math.max(0, base.length - 2);
  const shown = base.slice(0, 2).map((c) => c.split(" > ").pop()).join(", ");
  return extra > 0 ? `${shown} 외 ${extra}개` : shown;
}

function periods(list: string[]): string {
  return list.length > 2 ? `${list[0]}~${list[list.length - 1]}` : list.join(", ");
}

function tail(line: string): string {
  const i = line.lastIndexOf(" = ");
  return i >= 0 ? line.slice(i + 3) : line;
}

function short(line: string): string {
  const m = /\(([^)]*)\)$/.exec(line);
  return m ? m[1] : line;
}

function circled(n: number): string {
  return n >= 1 && n <= 20 ? String.fromCharCode(0x2460 + n - 1) : `(${n})`;
}

/** 연이은 동그라미 번호는 범위로 (①, ②, ③, ④ → ①~④) */
function joinRefs(refs: string[]): string {
  const code = (r: string) => (r.length === 1 && r >= "①" && r <= "⑳" ? r.charCodeAt(0) : null);
  const out: string[] = [];
  let i = 0;
  while (i < refs.length) {
    let j = i;
    while (j + 1 < refs.length && code(refs[j]) !== null && code(refs[j + 1]) === code(refs[j])! + 1) j++;
    out.push(j - i >= 2 ? `${refs[i]}~${refs[j]}` : refs.slice(i, j + 1).join(", "));
    i = j + 1;
  }
  return out.join(", ");
}

const PREVIEW = 6;

/** 칸 목록: 처음 몇 칸만 보이고 '더보기'로 전부 (서버가 남긴 칸 그대로, 최대 400칸).
 *  계산에서 뺀 칸(dropped: '지역 · 항목' 이름)은 흐리게 표시한다 */
function CellList({ lines, more = 0, dropped = [] }: { lines: string[]; more?: number; dropped?: string[] }) {
  const [all, setAll] = useState(false);
  const shown = all ? lines : lines.slice(0, PREVIEW);
  const hidden = lines.length - shown.length;
  const out = (line: string) => dropped.some((d) => line === d || line.startsWith(`${d} · `) || line.startsWith(`${d} = `));
  return (
    <div className="cell-list">
      <ul>
        {shown.map((line, i) => (
          <li key={i} className={out(line) ? "dropped" : undefined}>
            {line}
            {out(line) && <span className="prov-sub"> (계산에서 뺌)</span>}
          </li>
        ))}
      </ul>
      {(hidden > 0 || (all && lines.length > PREVIEW)) && (
        <button type="button" className="cell-more" onClick={() => setAll((x) => !x)}>
          {all ? "접기" : `더보기 (${hidden}칸)`}
        </button>
      )}
      {more > 0 && (all || hidden === 0) && <span className="prov-sub">{`외 ${more}칸은 기록하지 않음`}</span>}
    </div>
  );
}
