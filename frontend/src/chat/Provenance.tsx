import { useLayoutEffect, useRef, useState } from "react";
import type { Provenance, ProvenanceRef, ProvenanceStep, ProvenanceValue } from "../api/types";

/** '이렇게 구했어요' (12/07 세진): 답의 숫자를 어떻게 구했는지 — 엔진이 실제로 읽은 표와 칸,
 *  읽은 값, 수행한 연산은 서버 코드가 남긴 기록 그대로다. 계획 LLM이 정한 목표(goal: 무엇을
 *  구하려 했는지)만 'LLM이 정한 목표'로 따로 보인다 — 목표와 실제 칸 · 연산이 어긋나면 바로 보이게.
 *  접힌 동안은 왼쪽 표 카드와 같은 높이로 자르고(넘치면 …), 자세히 보기를 펼치면 전부 보인다. */
export function ProvenanceCard({ items }: { items: Provenance[] }) {
  // 여러 조회의 값 · 연산을 하나로 이어 번호를 붙인다 (조회마다 번호가 겹치지 않게)
  const numbered = number(items);
  const values = numbered.flatMap((p) => p.values);
  const steps = numbered.flatMap((p) => p.steps);
  const combines = items.filter((p) => p.kind === "combine");
  const [open, setOpen] = useState(false);
  const listRef = useRef<HTMLOListElement>(null);
  const [clipped, setClipped] = useState(false);
  useLayoutEffect(() => {
    const el = listRef.current;
    if (!el || open) return setClipped(false);
    const check = () => setClipped(el.scrollHeight > el.clientHeight + 1);
    check();
    const ro = typeof ResizeObserver !== "undefined" ? new ResizeObserver(check) : null;
    ro?.observe(el);
    return () => ro?.disconnect();
  }, [open, items]);
  return (
    <article className={`card prov-card${open ? " open" : ""}`}>
      <div className="card-top">
        <span className="card-badge">이렇게 구했어요</span>
      </div>
      <p className="card-meta">{`읽은 값 ${values.length}개 · 연산 ${steps.length + combines.length}번`}</p>
      <ol className="prov-summary" ref={listRef}>
        {steps.map(({ s, name, refs }) => (
          <li key={name} className="prov-step-line">
            <span className="prov-line">
              {`${name} = ${s.op_ko}(${refs})`}
              {s.result.length > 0 && <span className="prov-val"> = {s.result.length + s.more > 1 ? s.result[0] : tail(s.result[0])}</span>}
              {s.result.length + s.more > 1 && <span className="prov-sub">{` 외 ${s.result.length + s.more - 1}칸`}</span>}
              {(s.missing?.length ?? 0) > 0 && s.result.length === 0 && <span className="prov-bad"> = 못 냄</span>}
            </span>
            {s.goal && <span className="prov-goal">{`LLM이 정한 목표: ${s.goal}`}</span>}
          </li>
        ))}
        {combines.map((c) => (
          <li key={c.id} className="prov-step-line">
            <span className="prov-line">
              {`${c.id} = ${c.op_ko}(${(c.inputs ?? []).map(short).join(", ")})`}
              <span className="prov-val"> = {c.text}</span>
            </span>
          </li>
        ))}
        {values.map(({ v, mark }) => (
          <li key={mark}>
            <span className="prov-line">
              <span className="prov-mark">{mark}</span> {cellName(v)}
              {v.not_found ? <span className="prov-bad"> — 맞는 칸을 찾지 못함</span> : <ValueTail v={v} />}
            </span>
          </li>
        ))}
      </ol>
      {clipped && <p className="prov-clip">…</p>}
      <details className="prov-detail" onToggle={(e) => setOpen((e.target as HTMLDetailsElement).open)}>
        <summary>{open ? "접기" : "자세히 보기"}</summary>
        {numbered.map((p) => (
          <LookupDetail key={p.item.id} p={p} />
        ))}
        {combines.map((c) => (
          <section key={c.id} className="prov-block">
            <h4>{`${c.id} · 결과끼리 계산 (코드)`}</h4>
            <p>{`${c.op_ko} = ${c.text}`}</p>
            <ul className="prov-list">
              {(c.inputs ?? []).map((i) => (
                <li key={i}>{i}</li>
              ))}
            </ul>
          </section>
        ))}
      </details>
    </article>
  );
}

type NumberedLookup = {
  item: Provenance;
  values: { v: ProvenanceValue; mark: string }[];
  steps: { s: ProvenanceStep; name: string; refs: string }[];
};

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
        const refs = joinRefs(
          x.in.map((r: ProvenanceRef) =>
            r.kind === "value" ? valueMark[r.n! - 1] ?? "?" : r.kind === "step" ? stepName[r.n! - 1] ?? "?" : r.id ?? "?",
          ),
        );
        return { s: x, name, refs };
      });
      return { item, values, steps };
    });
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
          <h5>연산 (코드)</h5>
          <ol>
            {p.steps.map(({ s, name, refs }) => (
              <li key={name}>
                {`${name} = ${s.op_ko}(${refs})${s.args ? ` ${JSON.stringify(s.args)}` : ""}`}
                {s.goal && <span className="prov-goal">{`LLM이 정한 목표: ${s.goal}`}</span>}
                {s.result.length > 0 && <span className="prov-val">{` → ${s.result.join(" / ")}`}</span>}
                {s.more > 0 && <span className="prov-sub">{` 외 ${s.more}칸`}</span>}
                {(s.missing?.length ?? 0) > 0 && <span className="prov-bad">{` ⚠ ${s.missing!.join(" · ")}`}</span>}
              </li>
            ))}
          </ol>
        </div>
      )}
      {(item.changed?.length ?? 0) > 0 && <p className="prov-sub">{`읽으며 바꾼 것: ${item.changed!.join(" · ")}`}</p>}
      {(item.missing?.length ?? 0) > 0 && <p className="prov-sub prov-bad">{`빠진 것: ${item.missing!.join(" · ")}`}</p>}
    </section>
  );
}

function ValueBlock({ v, mark }: { v: ProvenanceValue; mark: string }) {
  return (
    <div className="prov-value">
      <h5>{`${mark} ${cellName(v)}`}</h5>
      {v.goal && <p className="prov-goal">{`LLM이 정한 목표: ${v.goal}`}</p>}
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
            <>
              {v.cells.join(" / ")}
              {v.more > 0 && <span className="prov-sub">{` 외 ${v.more}칸`}</span>}
            </>
          )}
        </dd>
      </dl>
    </div>
  );
}

function ValueTail({ v }: { v: ProvenanceValue }) {
  if (!v.cells.length) return null;
  const extra = v.cells.length - 1 + v.more;
  return (
    <>
      {v.read_periods.length > 0 && <span className="prov-sub">{` (${periods(v.read_periods)})`}</span>}
      <span className="prov-val"> = {extra > 0 ? v.cells[0] : tail(v.cells[0])}</span>
      {extra > 0 && <span className="prov-sub">{` 외 ${extra}칸`}</span>}
    </>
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
  const code = (r: string) => (r.length === 1 && r >= "\u2460" && r <= "\u2473" ? r.charCodeAt(0) : null);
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
