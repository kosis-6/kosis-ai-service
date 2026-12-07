import { useEffect, useMemo, useRef, useState } from "react";
import type { AskResponse } from "../../api/types";
import { Icon } from "../../components/Icon";
import { loadMap } from "../maps";
import { mapLevels, pdfName, reportDocument } from "./report";
import type { Maps } from "./reportChart";
import { createReport, MAX_ITEMS, pickable, type Report } from "./reports";
import { Sheet } from "../Sheet";

type Props = { sessionId: string | null; answers: AskResponse[]; onClose: () => void };

const NO_MAPS: Maps = {};

export function ReportPreview({ report, onBack }: { report: Report; onBack: () => void }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [at] = useState(() => new Date());
  const levels = useMemo(() => mapLevels(report), [report]);
  const [loaded, setLoaded] = useState<Maps | null>(null);
  const maps = levels.length ? loaded : NO_MAPS;
  const doc = useMemo(() => (maps ? reportDocument(report, at, undefined, maps) : undefined), [report, at, maps]);

  useEffect(() => {
    if (!levels.length) return;
    let live = true;
    void Promise.all(levels.map((level) => loadMap(level).then((shape) => [level, shape] as const, () => null)))
      .then((found) => live && setLoaded(Object.fromEntries(found.filter((f) => f !== null))));
    return () => {
      live = false;
    };
  }, [levels]);

  function save() {
    const win = frame.current?.contentWindow;
    if (!win) return;
    const before = document.title;
    document.title = pdfName(report, at);
    try {
      win.focus();
      win.print();
    } finally {
      document.title = before;
    }
  }

  return (
    <>
      <div className="report-view-bar">
        <button type="button" className="text-btn" onClick={onBack}>
          <Icon name="arrowLeft" size={14} />
          답 다시 고르기
        </button>
        <p className="sheet-text">인쇄 창의 대상에서 ‘PDF로 저장’을 고르면 PDF 파일로 받아요.</p>
        <button type="button" className="btn primary" disabled={!doc} onClick={save}>
          PDF로 저장
        </button>
      </div>
      <iframe
        ref={frame}
        className="report-frame"
        title="보고서 미리보기"
        srcDoc={doc}
        sandbox="allow-same-origin allow-modals allow-popups allow-popups-to-escape-sandbox"
      />
    </>
  );
}

export function ReportSheet({ sessionId, answers, onClose }: Props) {
  const picks = pickable(answers);
  const [chosen, setChosen] = useState<number[]>([]);
  const [topic, setTopic] = useState("");
  const [making, setMaking] = useState(false);
  const [made, setMade] = useState<Report | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const used = picks.filter((p) => chosen.includes(p.turnId)).reduce((n, p) => n + p.size, 0);

  function toggle(turnId: number) {
    setMessage(null);
    setChosen((prev) => (prev.includes(turnId) ? prev.filter((t) => t !== turnId) : [...prev, turnId]));
  }

  async function make() {
    if (!chosen.length || making) return;
    setMaking(true);
    setMessage(null);
    const order = picks.map((p) => p.turnId).filter((t) => chosen.includes(t));
    const chartViews = Object.fromEntries(answers.flatMap((answer) =>
      answer.turn_id != null && order.includes(answer.turn_id) && answer.chart?.view
        ? [[answer.turn_id, answer.chart.view] as const] : [],
    ));
    try {
      const report = await createReport(sessionId, order, chartViews, topic);
      if (report.status !== "ready") {
        setMessage("보고서 문장을 만들지 못했어요. 잠시 후 다시 시도해 주세요.");
        return;
      }
      setMade(report);
    } catch (e) {
      setMessage(e instanceof Error ? e.message : "보고서를 만들지 못했어요. 다시 시도해 주세요.");
    } finally {
      setMaking(false);
    }
  }

  if (made) {
    return (
      <Sheet title="보고서 미리보기" doc onClose={onClose}>
        <ReportPreview report={made} onBack={() => setMade(null)} />
      </Sheet>
    );
  }

  if (!picks.length) {
    return (
      <Sheet title="보고서 만들기" onClose={onClose}>
        <p className="sheet-text">
          이 대화에는 보고서에 담을 답이 아직 없어요. 수치를 계산해 답한 결과가 있으면 그 답으로 보고서를 만들 수 있어요.
        </p>
      </Sheet>
    );
  }

  return (
    <Sheet title="보고서 만들기" onClose={onClose}>
      <p className="sheet-text">
        이 대화에서 수치로 답한 결과 중 보고서에 담을 것을 고르세요. 수치 {MAX_ITEMS}개까지 담을 수 있어요.
        요약은 보고서가 고른 답으로 직접 만들어요.
      </p>
      <ul className="report-picks">
        {picks.map((p) => {
          const picked = chosen.includes(p.turnId);
          return (
            <li key={p.turnId}>
              <label className="report-pick">
                <input
                  type="checkbox"
                  checked={picked}
                  disabled={making || (!picked && used + p.size > MAX_ITEMS)}
                  onChange={() => toggle(p.turnId)}
                />
                <span className="report-pick-text">
                  <span className="report-pick-q">{p.question || "질문"}</span>
                  <span className="report-pick-a">{p.answer}</span>
                </span>
              </label>
            </li>
          );
        })}
      </ul>
      <label className="report-topic">
        <span className="sheet-text">원하는 보고서 (선택) · 주제 · 초점 · 순서 · 길이를 자유롭게 적어 주세요. 비우면 대화를 보고 정리해요. 만든 뒤에도 채팅으로 고칠 수 있어요</span>
        <input
          type="text"
          value={topic}
          maxLength={300}
          placeholder="예: 마포구 1인가구 위주로 결론부터 짧게 / 카페 창업 입지 판단의 근거"
          disabled={making}
          onChange={(e) => setTopic(e.target.value)}
        />
      </label>
      <div className="report-actions">
        <span className="sheet-text">{`${used}/${MAX_ITEMS} 선택`}</span>
        <button type="button" className="btn primary" disabled={!chosen.length || making} onClick={() => void make()}>
          {making ? "보고서를 만들고 있어요" : "보고서 만들기"}
        </button>
      </div>
      {message && (
        <p className="sheet-text" role="alert">
          {message}
        </p>
      )}
    </Sheet>
  );
}
