import { useEffect, useState } from "react";
import { Icon } from "../../components/Icon";
import { askProgress } from "../api";

const POLL_MS = 700;

export function newProgressId(): string {
  return (
    globalThis.crypto?.randomUUID?.() ??
    `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10).padEnd(8, "0")}`
  );
}

export function Waiting({ progressId, fallback }: { progressId: string | null; fallback: string }) {
  const [steps, setSteps] = useState<string[]>([]);
  const [seconds, setSeconds] = useState(0);

  useEffect(() => {
    if (!progressId) return;
    const started = Date.now();
    let stopped = false;
    let timer = 0;
    const tick = async () => {
      const got = await askProgress(progressId).catch(() => []);
      if (stopped) return;
      if (got.length > 0) setSteps(got);
      setSeconds(Math.floor((Date.now() - started) / 1000));
      timer = window.setTimeout(tick, POLL_MS);
    };
    timer = window.setTimeout(tick, POLL_MS);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
    };
  }, [progressId]);

  if (steps.length === 0) {
    return (
      <div className="bubble">
        {fallback}
        <span className="dots" />
      </div>
    );
  }
  const now = steps[steps.length - 1];
  return (
    <div className="bubble">
      <ol className="wait-steps" aria-label="처리 과정">
        {steps.slice(0, -1).map((step) => (
          <li className="done" key={step}>
            <Icon name="check" size={14} stroke={2} />
            {step}
          </li>
        ))}
        <li className="now" key={now}>
          <span className="wait-mark" aria-hidden="true" />
          <span>
            {`${now} 중`}
            <span className="dots" />
          </span>
          {seconds > 0 && <span className="wait-secs">{seconds}초</span>}
        </li>
      </ol>
    </div>
  );
}
