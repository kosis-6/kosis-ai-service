import type { ReactNode } from "react";
import { safeUrl } from "./answer/format";

/** 답 쓰기(통합판 Sonnet)가 쓴 짧은 마크다운: 표 · 제목 · 목록(들여쓴 하위 목록) · 문단,
 *  글 안의 **굵게** · *기울임* · `코드` · [글](주소).
 *  HTML 은 해석하지 않는다 (글자 그대로 React 가 그린다). 주소는 http(s) 만 링크로 */
export type Item = { text: string; sub?: ListBlock };
export type ListBlock = { kind: "ul" | "ol"; items: Item[] };
export type Block =
  | { kind: "p"; lines: string[] }
  | { kind: "h"; text: string }
  | ListBlock
  | { kind: "table"; head: string[]; rows: string[][] };

// 표: 머리 줄과 구분 줄 모두 | 가 있어야 한다. 바깥 | 는 없어도 되고, 구분 줄의 - 는 하나여도 된다
const TABLE_RULE = /^\s*\|?\s*:?-+:?\s*(\|\s*:?-+:?\s*)*\|?\s*$/;
const HEADING = /^\s*#{1,6}\s+(.*)$/;
const LIST = /^(\s*)([-*•·]|\d+[.)])\s+(.*)$/;

function hasPipe(line: string): boolean {
  return line.includes("|");
}

function isRule(line: string): boolean {
  return hasPipe(line) && TABLE_RULE.test(line);
}

function cells(line: string): string[] {
  return line.trim().replace(/^\|/, "").replace(/\|$/, "").split("|").map((c) => c.trim());
}

function indentOf(space: string): number {
  return space.replace(/\t/g, "    ").length;
}

/** 이어진 목록 줄들 → 목록 하나. 앞 항목보다 두 칸 이상 들여쓴 줄은 그 항목의 하위 목록 */
function list(lines: string[], start: number): [ListBlock, number] {
  const first = LIST.exec(lines[start])!;
  const root: ListBlock = { kind: /\d/.test(first[2]) ? "ol" : "ul", items: [] };
  const stack: { indent: number; block: ListBlock }[] = [{ indent: indentOf(first[1]), block: root }];
  let i = start;
  for (; i < lines.length; i++) {
    const m = LIST.exec(lines[i]);
    if (!m) break;
    const indent = indentOf(m[1]);
    const kind = /\d/.test(m[2]) ? "ol" : "ul";
    while (stack.length > 1 && indent < stack[stack.length - 1].indent) stack.pop();
    const top = stack[stack.length - 1];
    const last = top.block.items[top.block.items.length - 1];
    if (last && indent >= top.indent + 2) {
      last.sub ??= { kind, items: [] };
      stack.push({ indent, block: last.sub });
      last.sub.items.push({ text: m[3] });
      continue;
    }
    if (stack.length === 1 && kind !== root.kind) break; // 바깥 목록 종류가 바뀌면 새 목록
    top.block.items.push({ text: m[3] });
  }
  return [root, i];
}

export function blocks(text: string): Block[] {
  const out: Block[] = [];
  const lines = text.split("\n");
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    if (!line.trim()) continue;
    if (hasPipe(line) && !isRule(line) && i + 1 < lines.length && isRule(lines[i + 1])) {
      const head = cells(line);
      const rows: string[][] = [];
      i += 2;
      while (i < lines.length && lines[i].trim() && hasPipe(lines[i])) rows.push(cells(lines[i++]));
      i--;
      out.push({ kind: "table", head, rows });
      continue;
    }
    const h = HEADING.exec(line);
    if (h) {
      out.push({ kind: "h", text: h[1] });
      continue;
    }
    if (LIST.test(line)) {
      const [got, next] = list(lines, i);
      i = next - 1;
      const last = out[out.length - 1];
      // 빈 줄을 사이에 둔 같은 종류의 목록은 하나로
      if (last && last.kind === got.kind) (last as ListBlock).items.push(...got.items);
      else out.push(got);
      continue;
    }
    const last = out[out.length - 1];
    const prev = lines[i - 1];
    if (last && last.kind === "p" && prev !== undefined && prev.trim()) last.lines.push(line.trim());
    else out.push({ kind: "p", lines: [line.trim()] });
  }
  return out;
}

// `코드` | **굵게** | [글](주소) | *기울임* (별표 안쪽 양 끝이 빈칸이면 곱하기 기호로 보고 그대로)
const INLINE = /`([^`]+)`|\*\*(.+?)\*\*|\[([^\]]+)\]\(([^)\s]+)\)|(?<![*\w])\*(?![\s*])([^*]+?)(?<!\s)\*(?!\*)/g;

/** 글 안의 꾸밈만 따로, 나머지 글은 render(수치 형광펜 · 주소 링크)로 */
export function Inline({ text, render }: { text: string; render: (s: string) => ReactNode }) {
  const out: ReactNode[] = [];
  let last = 0;
  let k = 0;
  for (const m of text.matchAll(INLINE)) {
    if (m.index > last) out.push(<span key={k++}>{render(text.slice(last, m.index))}</span>);
    if (m[1] !== undefined) out.push(<code key={k++}>{m[1]}</code>);
    else if (m[2] !== undefined) out.push(<strong key={k++}><Inline text={m[2]} render={render} /></strong>);
    else if (m[3] !== undefined) {
      const href = safeUrl(m[4]);
      out.push(
        href ? (
          <a key={k++} href={href} target="_blank" rel="noopener">{m[3]}</a>
        ) : (
          <span key={k++}>{render(m[3])}</span>
        ),
      );
    } else out.push(<em key={k++}><Inline text={m[5]} render={render} /></em>);
    last = m.index + m[0].length;
  }
  if (last < text.length) out.push(<span key={k++}>{render(text.slice(last))}</span>);
  return <>{out}</>;
}

/** 마크다운 기호를 걷어 낸 글 (답 미리보기 · 한 줄 요약용). 표 줄은 칸을 ' · ' 로 잇는다 */
export function plain(text: string): string {
  return text
    .split("\n")
    .filter((line) => !isRule(line))
    .map((line) => {
      let s = line;
      if (hasPipe(s) && /^\s*\|/.test(s)) s = cells(s).filter(Boolean).join(" · ");
      s = s.replace(HEADING, "$1").replace(LIST, "$1$3");
      return s
        .replace(/`([^`]+)`/g, "$1")
        .replace(/\*\*(.+?)\*\*/g, "$1")
        .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, "$1")
        .replace(/(?<![*\w])\*(?![\s*])([^*]+?)(?<!\s)\*(?!\*)/g, "$1");
    })
    .join("\n");
}

function List({ block, render }: { block: ListBlock; render: (s: string) => ReactNode }) {
  const Tag = block.kind;
  return (
    <Tag className="md-list">
      {block.items.map((it, j) => (
        <li key={j}>
          <Inline text={it.text} render={render} />
          {it.sub && <List block={it.sub} render={render} />}
        </li>
      ))}
    </Tag>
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
        return <List key={i} block={b} render={render} />;
      })}
    </div>
  );
}
