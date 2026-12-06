import type { ReactNode } from "react";

/** 답 쓰기(통합판 Sonnet)가 쓴 짧은 마크다운: 표 · 제목 · 목록 · 굵게 · 문단.
 *  HTML 은 해석하지 않는다 (글자 그대로 React 가 그린다) */
export type Block =
  | { kind: "p"; lines: string[] }
  | { kind: "h"; text: string }
  | { kind: "ul" | "ol"; items: string[] }
  | { kind: "table"; head: string[]; rows: string[][] };

const TABLE_LINE = /^\s*\|.*\|\s*$/;
const TABLE_RULE = /^\s*\|?\s*:?-{2,}:?\s*(\|\s*:?-{2,}:?\s*)*\|?\s*$/;
const HEADING = /^\s*#{1,6}\s+(.*)$/;
const BULLET = /^\s*[-*•·]\s+(.*)$/;
const NUMBERED = /^\s*\d+[.)]\s+(.*)$/;

function cells(line: string): string[] {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

export function blocks(text: string): Block[] {
  const out: Block[] = [];
  const lines = text.split("\n");
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim()) continue;
    if (TABLE_LINE.test(line) && i + 1 < lines.length && TABLE_RULE.test(lines[i + 1])) {
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && TABLE_LINE.test(lines[i])) rows.push(cells(lines[i++]));
      i--;
      out.push({ kind: "table", head, rows });
      continue;
    }
    const h = HEADING.exec(line);
    if (h) {
      out.push({ kind: "h", text: h[1] });
      continue;
    }
    const b = BULLET.exec(line);
    const n = b ? null : NUMBERED.exec(line);
    if (b || n) {
      const kind = b ? "ul" : "ol";
      const last = out[out.length - 1];
      const item = (b ?? n)![1];
      if (last && last.kind === kind) last.items.push(item);
      else out.push({ kind, items: [item] });
      continue;
    }
    const last = out[out.length - 1];
    const prev = lines[i - 1];
    if (last && last.kind === "p" && prev !== undefined && prev.trim()) last.lines.push(line.trim());
    else out.push({ kind: "p", lines: [line.trim()] });
  }
  return out;
}

/** **굵게** 만 따로, 나머지 글은 text(수치 형광펜 · 링크)로 */
function Inline({ text, render }: { text: string; render: (s: string) => ReactNode }) {
  const parts = text.split(/\*\*(.+?)\*\*/g);
  return (
    <>
      {parts.map((part, i) => (i % 2 ? <strong key={i}>{render(part)}</strong> : <span key={i}>{render(part)}</span>))}
    </>
  );
}

export function Markdown({ text, render }: { text: string; render: (s: string) => ReactNode }) {
  return (
    <div className="md">
      {blocks(text).map((b, i) => {
        if (b.kind === "h") return <p key={i} className="md-h"><Inline text={b.text} render={render} /></p>;
        if (b.kind === "p")
          return (
            <p key={i}>
              {b.lines.map((l, j) => (
                <span key={j}>
                  {j > 0 && <br />}
                  <Inline text={l} render={render} />
                </span>
              ))}
            </p>
          );
        if (b.kind === "table")
          return (
            <div key={i} className="md-table-wrap">
              <table className="md-table">
                <thead>
                  <tr>{b.head.map((c, j) => <th key={j}><Inline text={c} render={render} /></th>)}</tr>
                </thead>
                <tbody>
                  {b.rows.map((r, j) => (
                    <tr key={j}>{b.head.map((_, k) => <td key={k}><Inline text={r[k] ?? ""} render={render} /></td>)}</tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        const List = b.kind;
        return (
          <List key={i} className="md-list">
            {b.items.map((it, j) => <li key={j}><Inline text={it} render={render} /></li>)}
          </List>
        );
      })}
    </div>
  );
}
