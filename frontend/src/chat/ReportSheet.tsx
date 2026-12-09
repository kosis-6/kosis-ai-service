import { useEffect, useMemo, useRef, useState } from "react";
import type { AskResponse } from "../api/types";
import { Icon } from "../components/Icon";
import { loadMap } from "./maps";
import { ChartStill } from "./Chart";
import { mapLevels, pdfName, reportDocument, shotCharts, stillHtml, type ReportMaps, type ReportShots } from "./report";
import { createReport, MAX_ITEMS, pickable, type Report } from "./reports";
import { Sheet } from "./Sheet";

type Props = { sessionId: string | null; answers: AskResponse[]; onClose: () => void };

const STILL_WAIT_MS = 1200; // 채팅 차트가 그려지는 움직임(0.7초)이 끝난 뒤 뜬다

/** 만든 보고서를 앱 안에서 먼저 보여 준다. [PDF로 저장]은 이 문서만 인쇄 창으로 보낸다 (대화 화면은 찍히지 않는다) */
export function ReportPreview({ report, onBack }: { report: Report; onBack: () => void }) {
  const frame = useRef<HTMLIFrameElement>(null);
  const [at] = useState(() => new Date());
  // 지도 보기로 담은 그래프가 있으면 그 경계를 불러 둔다 (불러오기 전 · 실패하면 지역별 막대로 그린다)
  const [maps, setMaps] = useState<ReportMaps>({});
  useEffect(() => {
    let live = true;
    for (const level of mapLevels(report)) {
      loadMap(level)
        .then((shape) => live && setMaps((m) => ({ ...m, [level]: shape })))
        .catch(() => undefined);
    }
    return () => {
      live = false;
    };
  }, [report]);
  // 채팅 화면과 같은 그래프 (12/10): 화면 밖에 채팅 차트를 그려 두고, 그려지는 움직임이 끝나면 떠서 보고서에 넣는다.
  // 뜨기 전 · 실패하면 보고서 자체 그림(SVG)으로 보인다
  const stills = useMemo(() => shotCharts(report), [report]);
  const hold = useRef<HTMLDivElement>(null);
  const [shots, setShots] = useState<ReportShots>(new Map());
  useEffect(() => {
    if (!stills.length) return;
    const timer = window.setTimeout(() => {
      const got: ReportShots = new Map();
      hold.current?.querySelectorAll<HTMLElement>("[data-still]").forEach((el) => {
        const chart = stills[Number(el.dataset.still)];
        if (chart && el.querySelector("svg")) got.set(chart, stillHtml(el.innerHTML));
      });
      if (got.size) setShots(got);
    }, STILL_WAIT_MS);
    return () => window.clearTimeout(timer);
  }, [stills]);
  const doc = useMemo(() => reportDocument(report, at, undefined, maps, shots), [report, at, maps, shots]);

  function save() {
    const win = frame.current?.contentWindow;
    if (!win) return;
    // 'PDF로 저장' 파일 이름은 문서 제목: 브라우저에 따라 바깥 페이지 제목을 쓰기도 해서 인쇄하는 동안 맞춘다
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
        <button type="button" className="btn primary" onClick={save}>
          PDF로 저장
        </button>
      </div>
      <div ref={hold} className="report-stills" aria-hidden="true">
        {stills.map((chart, i) => (
          <div key={i} data-still={i} className="report-still">
            <ChartStill chart={chart} />
          </div>
        ))}
      </div>
      {/* 스크립트는 돌지 않게 막고, 인쇄 창과 출처 링크(새 탭)만 허용한다 */}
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

/** 대화창 [보고서]: 이 대화의 답 중 고른 것만으로 보고서를 만들고, 앱 안에서 먼저 보여 준다
 *  (한 대화의 답만, 수치 MAX_ITEMS개까지) */
export function ReportSheet({ sessionId, answers, onClose }: Props) {
  const picks = pickable(answers);
  const [chosen, setChosen] = useState<number[]>([]);
  const [topic, setTopic] = useState("");
  const [making, setMaking] = useState(false);
  const [made, setMade] = useState<Report | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  // 한도는 수치 수로 센다: 지표 여럿을 함께 물은 답은 지표마다 하나 (서버 reports._add와 같다)
  const used = picks.filter((p) => chosen.includes(p.turnId)).reduce((n, p) => n + p.size, 0);

  function toggle(turnId: number) {
    setMessage(null);
    setChosen((prev) => (prev.includes(turnId) ? prev.filter((t) => t !== turnId) : [...prev, turnId]));
  }

  async function make() {
    if (!chosen.length || making) return;
    setMaking(true);
    setMessage(null);
    // 보고서에는 대화 순서대로 담는다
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
