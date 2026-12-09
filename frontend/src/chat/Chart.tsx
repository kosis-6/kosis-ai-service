import { createContext, useContext, useEffect, useState } from "react";
import {
  Bar,
  BarChart,
  CartesianGrid,
  Cell,
  LabelList,
  Line,
  LineChart,
  Pie,
  PieChart,
  ReferenceLine,
  ResponsiveContainer,
  Scatter,
  ScatterChart,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import type { Chart, ChartView } from "../api/types";
import {
  DOWN,
  LINE_COLORS,
  MAX_OVERLAP,
  NO_DATA,
  PART_COLORS,
  UP,
  VIEW_LABELS,
  axisTick,
  changeRows,
  changeText,
  changeUnit,
  chartViews,
  fitsLabel,
  formatValue,
  labelWidth,
  mapBounds,
  mapName,
  mapScale,
  maxAbs,
  pairRows,
  panels,
  pyramidRows,
  pyramidStep,
  rowLabel,
  seriesMax,
  seriesRows,
  shortRegion,
  shortUnit,
  withUnit,
  type PairRow,
} from "./chartFormat";
import { loadMap, type MapShape } from "./maps";

const INK = "#173b2e";
const MUTED = "#5f7265";
const GRID = "#e1e9df";
const SERIES = "#245941";
const SURFACE = "#ffffff";
const HOVER = "#e7f1e5";

const TICK = { fontSize: 11, fill: MUTED };

const MOTION = typeof window !== "undefined" && !window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
const DRAW = { isAnimationActive: MOTION, animationDuration: 700, animationEasing: "ease-out" } as const;
// 보고서용으로 그릴 때(ChartStill)는 움직임 없이 — 다 그려진 모양 · 값 숫자(움직임이 끝나야 나옴)를 바로 뜨려고 (12/10)
const STILL = { ...DRAW, isAnimationActive: false } as const;
const StillContext = createContext(false);
const useDraw = () => (useContext(StillContext) ? STILL : DRAW);

type TipProps = { active?: boolean; payload?: readonly { value?: unknown }[]; label?: unknown };

const REF = "#b4532a";

/** 기준선 (평균 · 중앙값 등, chart.refs). 값이 축 밖이면 축을 늘린다 */
function refLines(chart: Chart, axis: "x" | "y") {
  // 가까운 두 선의 이름이 겹치지 않게 번갈아 둔다 (세로선: 선 왼쪽 · 오른쪽, 가로선: 선 위 · 아래)
  const side = (i: number) =>
    axis === "x" ? (i % 2 ? "insideTopLeft" : "insideTopRight") : i % 2 ? "insideBottomRight" : "insideTopRight";
  return (chart.refs ?? []).map((r, i) => (
    <ReferenceLine
      key={`${r.label}-${r.value}`}
      {...(axis === "x" ? { x: r.value } : { y: r.value })}
      stroke={REF}
      strokeDasharray="5 4"
      strokeWidth={1.5}
      ifOverflow="extendDomain"
      label={{ value: r.label, position: side(i), fontSize: 11, fill: REF }}
    />
  ));
}

export function refText(chart: Pick<Chart, "refs" | "unit">): string | null {
  const refs = chart.refs ?? [];
  if (!refs.length) return null;
  return `기준선: ${refs.map((r) => `${r.label} ${withUnit(r.value, chart.unit)}`).join(" · ")}`;
}

function Tip({ active, payload, label, chart }: TipProps & { chart: Chart }) {
  const value = payload?.[0]?.value;
  if (!active || typeof value !== "number") return null;
  return (
    <div className="chart-tip">
      <strong>{withUnit(value, chart.unit)}</strong>
      <span>{rowLabel(chart, { label: String(label) })}</span>
    </div>
  );
}

function LineView({ chart }: { chart: Chart }) {
  const draw = useDraw();
  const rows = chart.rows.map((r) => ({ ...r, year: Number(r.label) }));
  const last = rows.length - 1;
  const top = maxAbs(rows);
  return (
    <ResponsiveContainer width="100%" height={248}>
      <LineChart data={rows} margin={{ top: 24, right: 28, bottom: 0, left: 0 }}>
        <CartesianGrid vertical={false} stroke={GRID} />
        <XAxis
          dataKey="year"
          type="number"
          domain={["dataMin", "dataMax"]}
          ticks={rows.map((r) => r.year)}
          interval="preserveStartEnd"
          allowDecimals={false}
          padding={{ left: 12, right: 12 }}
          tickLine={false}
          axisLine={{ stroke: GRID }}
          tick={TICK}
          minTickGap={20}
        />
        <YAxis
          width={48}
          tickLine={false}
          axisLine={false}
          tick={TICK}
          domain={["auto", "auto"]}
          tickFormatter={(v: number) => axisTick(v, top)}
        />
        <Tooltip cursor={{ stroke: MUTED, strokeWidth: 1 }} content={(p) => <Tip {...p} chart={chart} />} />
        {refLines(chart, "y")}
        <Line
          dataKey="value"
          stroke={SERIES}
          strokeWidth={2}
          strokeLinecap="round"
          strokeLinejoin="round"
          dot={rows.length <= 24 ? { r: 4, fill: SERIES, stroke: SURFACE, strokeWidth: 2 } : false}
          activeDot={{ r: 6, fill: SERIES, stroke: SURFACE, strokeWidth: 2 }}
          {...draw}
        >
          <LabelList
            dataKey="value"
            content={({ x, y, index, value }) =>
              (index === 0 || index === last) && typeof value === "number" ? (
                <text
                  x={Number(x) + (index === 0 ? 8 : 0)}
                  y={Number(y) - 12}
                  textAnchor={index === 0 ? "start" : "middle"}
                  fontSize={11}
                  fontWeight={500}
                  fill={INK}
                >
                  {formatValue(value)}
                </text>
              ) : null
            }
          />
        </Line>
      </LineChart>
    </ResponsiveContainer>
  );
}

function ColumnView({ chart }: { chart: Chart }) {
  const draw = useDraw();
  const top = maxAbs(chart.rows);
  return (
    <ResponsiveContainer width="100%" height={248}>
      <BarChart data={chart.rows} margin={{ top: 24, right: 12, bottom: 0, left: 0 }}>
        <CartesianGrid vertical={false} stroke={GRID} />
        <XAxis dataKey="label" tickLine={false} axisLine={{ stroke: GRID }} tick={TICK} minTickGap={8} />
        <YAxis width={48} tickLine={false} axisLine={false} tick={TICK} tickFormatter={(v: number) => axisTick(v, top)} />
        <Tooltip cursor={{ fill: HOVER }} content={(p) => <Tip {...p} chart={chart} />} />
        {refLines(chart, "y")}
        <Bar dataKey="value" fill={SERIES} maxBarSize={24} radius={[4, 4, 0, 0]} {...draw} />
      </BarChart>
    </ResponsiveContainer>
  );
}

type SeriesTipProps = {
  active?: boolean;
  payload?: readonly { value?: unknown; dataKey?: unknown }[];
  label?: unknown;
};

function SeriesTip({ active, payload, label, chart }: SeriesTipProps & { chart: Chart }) {
  if (!active || !payload?.length) return null;
  const names = chart.series ?? [];
  const items = payload
    .map((p) => ({ i: Number(String(p.dataKey).slice(1)), value: p.value }))
    .filter((p): p is { i: number; value: number } => typeof p.value === "number")
    .sort((a, b) => b.value - a.value);
  if (!items.length) return null;
  return (
    <div className="chart-tip">
      <span>{`${String(label)}년`}</span>
      {items.map(({ i, value }) => (
        <span key={i} className="chart-tip-row">
          <span className="parts-key" style={{ background: LINE_COLORS[i] }} />
          {names[i]}
          <strong>{withUnit(value, chart.unit)}</strong>
        </span>
      ))}
    </div>
  );
}

function SeriesLegend({ chart }: { chart: Chart }) {
  return (
    <ul className="parts-legend chart-legend">
      {(chart.series ?? []).map((name, i) => (
        <li key={name}>
          <span className="line-key" style={{ background: LINE_COLORS[i] }} />
          {name}
        </li>
      ))}
    </ul>
  );
}

function MultiLineView({ chart }: { chart: Chart }) {
  const draw = useDraw();
  const rows = seriesRows(chart);
  const top = seriesMax(chart);
  const names = chart.series ?? [];
  return (
    <>
      <SeriesLegend chart={chart} />
      <ResponsiveContainer width="100%" height={248}>
        <LineChart data={rows} margin={{ top: 16, right: 28, bottom: 0, left: 0 }}>
          <CartesianGrid vertical={false} stroke={GRID} />
          <XAxis
            dataKey="year"
            type="number"
            domain={["dataMin", "dataMax"]}
            ticks={rows.map((r) => r.year as number)}
            interval="preserveStartEnd"
            allowDecimals={false}
            padding={{ left: 12, right: 12 }}
            tickLine={false}
            axisLine={{ stroke: GRID }}
            tick={TICK}
            minTickGap={20}
          />
          <YAxis
            width={48}
            tickLine={false}
            axisLine={false}
            tick={TICK}
            domain={["auto", "auto"]}
            tickFormatter={(v: number) => axisTick(v, top)}
          />
          <Tooltip cursor={{ stroke: MUTED, strokeWidth: 1 }} content={(p) => <SeriesTip {...p} chart={chart} />} />
          {refLines(chart, "y")}
          {names.map((name, i) => (
            <Line
              key={name}
              name={name}
              dataKey={`s${i}`}
              stroke={LINE_COLORS[i]}
              strokeWidth={2}
              strokeLinecap="round"
              strokeLinejoin="round"
              dot={rows.length <= 24 ? { r: 4, fill: LINE_COLORS[i], stroke: SURFACE, strokeWidth: 2 } : false}
              activeDot={{ r: 6, fill: LINE_COLORS[i], stroke: SURFACE, strokeWidth: 2 }}
              {...draw}
            />
          ))}
        </LineChart>
      </ResponsiveContainer>
    </>
  );
}

type PointTipProps = { active?: boolean; payload?: readonly { value?: unknown }[]; label?: unknown };

function PointTip({ active, payload, label, unit }: PointTipProps & { unit: string }) {
  const value = payload?.[0]?.value;
  if (!active || typeof value !== "number") return null;
  return (
    <div className="chart-tip">
      <strong>{withUnit(value, unit)}</strong>
      <span>{`${String(label)}년`}</span>
    </div>
  );
}

function GridView({ chart }: { chart: Chart }) {
  const draw = useDraw();
  const all = panels(chart);
  const years = chart.rows.map((r) => Number(r.label));
  const span = years.length ? `${years[0]}~${years[years.length - 1]}년` : "";
  return (
    <>
      <p className="chart-unit">{`지역이 많아 지역마다 따로 그렸습니다. 세로축은 지역마다 다르니 크기는 숫자로 비교해 주세요. 증감률은 ${span} 처음 대비 마지막`}</p>
      <ul className="chart-grid">
        {all.map((panel) => {
          const known = panel.points.filter((p) => p.value != null);
          const last = known[known.length - 1];
          const top = Math.max(0, ...known.map((p) => Math.abs(p.value ?? 0)));
          const label = `${panel.name}: ${known.map((p) => `${p.year}년 ${withUnit(p.value, chart.unit)}`).join(", ")}`;
          return (
            <li key={panel.name} className="chart-cell">
              <div className="chart-cell-head">
                <h4>{panel.name}</h4>
                <span className="chart-cell-change">{changeText(panel.change)}</span>
              </div>
              <p className="chart-cell-value">{last ? `${last.year}년 ${withUnit(last.value, chart.unit)}` : "–"}</p>
              <div role="img" aria-label={label}>
                <ResponsiveContainer width="100%" height={88}>
                  <LineChart data={panel.points} margin={{ top: 8, right: 8, bottom: 0, left: 8 }}>
                    <XAxis dataKey="year" type="number" domain={["dataMin", "dataMax"]} hide />
                    <YAxis domain={["auto", "auto"]} hide tickFormatter={(v: number) => axisTick(v, top)} />
                    <Tooltip cursor={{ stroke: MUTED, strokeWidth: 1 }} content={(p) => <PointTip {...p} unit={chart.unit} />} />
                    <Line
                      dataKey="value"
                      stroke={SERIES}
                      strokeWidth={2}
                      strokeLinecap="round"
                      strokeLinejoin="round"
                      dot={false}
                      activeDot={{ r: 5, fill: SERIES, stroke: SURFACE, strokeWidth: 2 }}
                      connectNulls={false}
                      {...draw}
                    />
                  </LineChart>
                </ResponsiveContainer>
              </div>
            </li>
          );
        })}
      </ul>
    </>
  );
}

function MultiColumnView({ chart }: { chart: Chart }) {
  const draw = useDraw();
  const rows = seriesRows(chart);
  const top = seriesMax(chart);
  const names = chart.series ?? [];
  return (
    <>
      <SeriesLegend chart={chart} />
      <ResponsiveContainer width="100%" height={248}>
        <BarChart data={rows} margin={{ top: 16, right: 12, bottom: 0, left: 0 }} barGap={2}>
          <CartesianGrid vertical={false} stroke={GRID} />
          <XAxis dataKey="year" tickLine={false} axisLine={{ stroke: GRID }} tick={TICK} minTickGap={8} />
          <YAxis width={48} tickLine={false} axisLine={false} tick={TICK} tickFormatter={(v: number) => axisTick(v, top)} />
          <Tooltip cursor={{ fill: HOVER }} content={(p) => <SeriesTip {...p} chart={chart} />} />
          {names.map((name, i) => (
            <Bar
              key={name}
              name={name}
              dataKey={`s${i}`}
              fill={LINE_COLORS[i]}
              maxBarSize={16}
              radius={[4, 4, 0, 0]}
              {...draw}
            />
          ))}
        </BarChart>
      </ResponsiveContainer>
    </>
  );
}

function PairTip({ active, payload, chart }: { active?: boolean; payload?: readonly { payload?: unknown }[]; chart: Chart }) {
  const row = payload?.[0]?.payload as PairRow | undefined;
  if (!active || !row) return null;
  const [a, b] = chart.series ?? ["", ""];
  return (
    <div className="chart-tip">
      <span>{row.label}</span>
      {[[a, row.s0] as const, [b, row.s1] as const].map(([name, value], i) => (
        <span key={name} className="chart-tip-row">
          <span className="parts-key" style={{ background: LINE_COLORS[i] }} />
          {name}
          <strong>{withUnit(value == null ? null : Math.abs(value), chart.unit)}</strong>
        </span>
      ))}
      {row.total != null && (
        <span className="chart-tip-row">
          합계
          <strong>{withUnit(row.total, chart.unit)}</strong>
        </span>
      )}
    </div>
  );
}

function PairLegend({ chart }: { chart: Chart }) {
  return (
    <ul className="parts-legend chart-legend">
      {(chart.series ?? []).map((name, i) => (
        <li key={name}>
          <span className="parts-key" style={{ background: LINE_COLORS[i] }} />
          {name}
        </li>
      ))}
    </ul>
  );
}

function pairSummary(chart: Chart): string {
  const [a, b] = chart.series ?? ["", ""];
  const of = (i: number, r: Chart["rows"][number]) => withUnit(r.values?.[i], chart.unit);
  return `${chart.title}: ${chart.rows.map((r) => `${r.label} ${a} ${of(0, r)} ${b} ${of(1, r)}`).join(", ")}`;
}

/** 행이 시도 수(17)보다 많으면(연령대별) 막대마다 숫자를 쓰지 않고 가로축 눈금으로 읽는다 */
const PAIR_LABEL_ROWS = 17;

/** 남녀 막대: 나란히 놓거나(묶음) 쌓는다(누적. 막대 끝의 수는 남녀 합) */
function PairBarView({ chart, stacked }: { chart: Chart; stacked: boolean }) {
  const draw = useDraw();
  const rows = pairRows(chart);
  const labeled = rows.length <= PAIR_LABEL_ROWS;
  const top = stacked ? Math.max(0, ...rows.map((r) => r.total ?? 0)) : seriesMax(chart);
  const tip = { fontSize: 11, fill: INK };
  const shown = (v: unknown) => (typeof v === "number" ? withUnit(v, chart.unit) : "");
  return (
    <>
      <PairLegend chart={chart} />
      <div role="img" aria-label={pairSummary(chart)}>
        <ResponsiveContainer width="100%" height={rows.length * (stacked ? (labeled ? 36 : 24) : labeled ? 48 : 34) + (labeled ? 16 : 40)}>
          <BarChart data={rows} layout="vertical" margin={{ top: 4, right: labeled ? 84 : 24, bottom: 4, left: 0 }} barGap={2} barCategoryGap={stacked ? "22%" : "18%"}>
            {!labeled && <CartesianGrid horizontal={false} stroke={GRID} />}
            <XAxis
              type="number"
              hide={labeled}
              domain={[0, "auto"]}
              tickLine={false}
              axisLine={false}
              tick={TICK}
              tickFormatter={(v: number) => axisTick(v, top)}
            />
            <YAxis type="category" dataKey="label" width={labelWidth(rows)} tickLine={false} axisLine={false} tick={{ fontSize: 12, fill: INK }} interval={0} />
            <Tooltip cursor={{ fill: HOVER }} content={(p) => <PairTip {...p} chart={chart} />} />
            {stacked ? (
              <>
                <Bar dataKey="s0" stackId="sexes" fill={LINE_COLORS[0]} stroke={SURFACE} strokeWidth={1} maxBarSize={20} {...draw} />
                <Bar dataKey="s1" stackId="sexes" fill={LINE_COLORS[1]} stroke={SURFACE} strokeWidth={1} maxBarSize={20} radius={[0, 4, 4, 0]} {...draw}>
                  {labeled && <LabelList dataKey="total" position="right" {...tip} formatter={shown} />}
                </Bar>
              </>
            ) : (
              (["s0", "s1"] as const).map((key, i) => (
                <Bar key={key} dataKey={key} fill={LINE_COLORS[i]} maxBarSize={16} radius={[0, 4, 4, 0]} {...draw}>
                  {labeled && <LabelList dataKey={key} position="right" {...tip} formatter={shown} />}
                </Bar>
              ))
            )}
          </BarChart>
        </ResponsiveContainer>
      </div>
    </>
  );
}

/** 인구 피라미드: 연령대마다 남자는 왼쪽, 여자는 오른쪽. 나이가 많은 쪽이 위 */
function PyramidView({ chart }: { chart: Chart }) {
  const draw = useDraw();
  const rows = pyramidRows(chart);
  const step = pyramidStep(seriesMax(chart));
  return (
    <>
      <PairLegend chart={chart} />
      <div role="img" aria-label={pairSummary(chart)}>
        <ResponsiveContainer width="100%" height={rows.length * 20 + 40}>
          <BarChart data={rows} layout="vertical" stackOffset="sign" margin={{ top: 4, right: 24, bottom: 4, left: 0 }} barCategoryGap={2}>
            <CartesianGrid horizontal={false} stroke={GRID} />
            <XAxis
              type="number"
              domain={[-2 * step, 2 * step]}
              ticks={[-2 * step, -step, 0, step, 2 * step]}
              tickLine={false}
              axisLine={false}
              tick={TICK}
              tickFormatter={(v: number) => axisTick(Math.abs(v), 2 * step)}
            />
            <YAxis type="category" dataKey="label" width={labelWidth(rows)} tickLine={false} axisLine={false} tick={TICK} interval={0} />
            <Tooltip cursor={{ fill: HOVER }} content={(p) => <PairTip {...p} chart={chart} />} />
            <Bar dataKey="s0" stackId="sexes" fill={LINE_COLORS[0]} radius={[0, 4, 4, 0]} {...draw} />
            <Bar dataKey="s1" stackId="sexes" fill={LINE_COLORS[1]} radius={[0, 4, 4, 0]} {...draw} />
            <ReferenceLine x={0} stroke={SURFACE} strokeWidth={2} />
          </BarChart>
        </ResponsiveContainer>
      </div>
    </>
  );
}

function signColor(value: number | null | undefined): string {
  return (value ?? 0) < 0 ? DOWN : UP;
}

/** 막대의 가로축은 늘 0을 담는다. 값이 모두 음수일 때 0이 빠지면 막대 길이가 값과 달라진다 */
const WITH_ZERO: [(lo: number) => number, (hi: number) => number] = [(lo) => Math.min(0, lo), (hi) => Math.max(0, hi)];

/** 가로 막대의 수: 막대 오른쪽에 쓴다. 음수는 0의 오른쪽에 써서 왼쪽 이름과 겹치지 않게 */
function signedLabel(format: (value: number) => string) {
  return function SignedLabel({ x, y, width, height, value }: { x?: unknown; y?: unknown; width?: unknown; height?: unknown; value?: unknown }) {
    if (typeof value !== "number") return null;
    const end = Math.max(Number(x), Number(x) + Number(width));
    return (
      <text x={end + 6} y={Number(y) + Number(height) / 2} dominantBaseline="central" fontSize={12} fill={INK}>
        {format(value)}
      </text>
    );
  };
}

function BarView({ chart }: { chart: Chart }) {
  const draw = useDraw();
  const rows = chart.rows;
  const negative = rows.some((r) => (r.value ?? 0) < 0);
  return (
    <ResponsiveContainer width="100%" height={rows.length * 36 + 16 + (chart.refs?.length ? 18 : 0)}>
      <BarChart data={rows} layout="vertical" margin={{ top: chart.refs?.length ? 22 : 4, right: 72, bottom: 4, left: 0 }}>
        <XAxis type="number" hide domain={negative ? WITH_ZERO : [0, "auto"]} />
        <YAxis
          type="category"
          dataKey="label"
          width={labelWidth(rows)}
          tickLine={false}
          axisLine={false}
          tick={{ fontSize: 12, fill: INK }}
          interval={0}
        />
        <Tooltip cursor={{ fill: HOVER }} content={(p) => <Tip {...p} chart={chart} />} />
        {negative && <ReferenceLine x={0} stroke={MUTED} />}
        {refLines(chart, "x")}
        <Bar dataKey="value" fill={SERIES} maxBarSize={20} radius={[0, 4, 4, 0]} {...draw}>
          {negative && rows.map((r) => <Cell key={r.label} fill={signColor(r.value)} />)}
          <LabelList dataKey="value" content={signedLabel((v) => withUnit(v, chart.unit))} />
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}

function PartsView({ chart }: { chart: Chart }) {
  const rows = chart.rows;
  const describe = (i: number) => {
    const r = rows[i];
    const count = r.count == null ? "" : ` (${formatValue(r.count)}${chart.count_unit ?? ""})`;
    return `${r.label}: ${withUnit(r.value, chart.unit)}${count}`;
  };
  return (
    <div className="parts">
      <div className="parts-bar" role="img" aria-label={rows.map((_, i) => describe(i)).join(", ")}>
        {rows.map((r, i) =>
          r.value ? (
            <span
              key={r.label}
              className="parts-seg"
              title={describe(i)}
              style={{ flexGrow: r.value, background: PART_COLORS[i].fill, color: PART_COLORS[i].text }}
            >
              {fitsLabel(r.value) ? withUnit(r.value, chart.unit) : ""}
            </span>
          ) : null,
        )}
      </div>
      <ul className="parts-legend">
        {rows.map((r, i) => (
          <li key={r.label}>
            <span className="parts-key" style={{ background: PART_COLORS[i].fill }} />
            {r.label}
          </li>
        ))}
      </ul>
    </div>
  );
}

type SliceLabel = {
  cx?: number;
  cy?: number;
  midAngle?: number;
  innerRadius?: number;
  outerRadius?: number;
  index?: number;
  value?: number;
};

function PieView({ chart }: { chart: Chart }) {
  const draw = useDraw();
  const rows = chart.rows.filter((r) => r.value != null && r.value > 0);
  const describe = (i: number) => {
    const r = rows[i];
    const count = r.count == null ? "" : ` (${formatValue(r.count)}${chart.count_unit ?? ""})`;
    return `${r.label}: ${withUnit(r.value, chart.unit)}${count}`;
  };
  const label = ({ cx = 0, cy = 0, midAngle = 0, innerRadius = 0, outerRadius = 0, index = 0, value }: SliceLabel) => {
    if (typeof value !== "number" || !fitsLabel(value)) return null;
    const r = (Number(innerRadius) + Number(outerRadius)) / 2;
    const x = cx + r * Math.cos((-midAngle * Math.PI) / 180);
    const y = cy + r * Math.sin((-midAngle * Math.PI) / 180);
    return (
      <text x={x} y={y} textAnchor="middle" dominantBaseline="central" fontSize={12} fontWeight={600} fill={PART_COLORS[index].text}>
        {withUnit(value, chart.unit)}
      </text>
    );
  };
  return (
    <div className="parts">
      <div role="img" aria-label={rows.map((_, i) => describe(i)).join(", ")}>
        <ResponsiveContainer width="100%" height={240}>
          <PieChart>
            <Pie
              data={rows}
              dataKey="value"
              nameKey="label"
              innerRadius="52%"
              outerRadius="88%"
              startAngle={90}
              endAngle={-270}
              stroke={SURFACE}
              strokeWidth={2}
              label={label}
              labelLine={false}
              isAnimationActive={draw.isAnimationActive}
            >
              {rows.map((r, i) => (
                <Cell key={r.label} fill={PART_COLORS[i].fill} />
              ))}
            </Pie>
            <Tooltip
              content={({ active, payload }) => {
                const i = rows.findIndex((r) => r.label === payload?.[0]?.name);
                return active && i >= 0 ? (
                  <div className="chart-tip">
                    <strong>{withUnit(rows[i].value, chart.unit)}</strong>
                    <span>{describe(i)}</span>
                  </div>
                ) : null;
              }}
            />
          </PieChart>
        </ResponsiveContainer>
      </div>
      <ul className="parts-legend">
        {rows.map((r, i) => (
          <li key={r.label}>
            <span className="parts-key" style={{ background: PART_COLORS[i].fill }} />
            {r.label}
          </li>
        ))}
      </ul>
    </div>
  );
}

function signed(value: number | null, unit: string): string {
  if (value == null) return "–";
  return `${value > 0 ? "+" : ""}${withUnit(value, unit)}`;
}

function ChangeTip({ active, payload, unit }: { active?: boolean; payload?: readonly { payload?: unknown }[]; unit: string }) {
  const row = payload?.[0]?.payload as { label: string; value: number | null; from: string; to: string } | undefined;
  if (!active || !row || row.value == null) return null;
  return (
    <div className="chart-tip">
      <strong>{signed(row.value, unit)}</strong>
      <span>{`${row.label === row.to ? "" : `${row.label} · `}${row.from}년 → ${row.to}년`}</span>
    </div>
  );
}

/** 증감 막대: 0을 기준으로 늘어난 값은 위(오른쪽) 빨강, 줄어든 값은 아래(왼쪽) 파랑.
 *  꺾은선 하나는 해마다 앞 해 대비, 지역별 꺾은선은 지역마다 처음 대비 마지막 해 */
function ChangeView({ chart }: { chart: Chart }) {
  const draw = useDraw();
  const rows = changeRows(chart);
  const unit = changeUnit(chart.unit);
  const top = maxAbs(rows);
  const fill = (r: { value: number | null }, i: number) => <Cell key={i} fill={signColor(r.value)} />;
  if (!chart.series?.length) {
    return (
      <ResponsiveContainer width="100%" height={248}>
        <BarChart data={rows} margin={{ top: 24, right: 12, bottom: 0, left: 0 }}>
          <CartesianGrid vertical={false} stroke={GRID} />
          <XAxis dataKey="label" tickLine={false} axisLine={false} tick={TICK} minTickGap={8} />
          <YAxis width={48} tickLine={false} axisLine={false} tick={TICK} tickFormatter={(v: number) => axisTick(v, top)} />
          <ReferenceLine y={0} stroke={MUTED} />
          <Tooltip cursor={{ fill: HOVER }} content={(p) => <ChangeTip {...p} unit={unit} />} />
          <Bar dataKey="value" maxBarSize={24} radius={4} {...draw}>
            {rows.map(fill)}
            {rows.length <= 12 && (
              <LabelList dataKey="value" position="top" fontSize={11} fill={INK} formatter={(v: unknown) => (typeof v === "number" ? signed(v, "") : "")} />
            )}
          </Bar>
        </BarChart>
      </ResponsiveContainer>
    );
  }
  return (
    <ResponsiveContainer width="100%" height={rows.length * 32 + 16}>
      <BarChart data={rows} layout="vertical" margin={{ top: 4, right: 72, bottom: 4, left: 0 }}>
        <XAxis type="number" hide domain={WITH_ZERO} />
        <YAxis type="category" dataKey="label" width={labelWidth(rows)} tickLine={false} axisLine={false} tick={{ fontSize: 12, fill: INK }} interval={0} />
        <ReferenceLine x={0} stroke={MUTED} />
        <Tooltip cursor={{ fill: HOVER }} content={(p) => <ChangeTip {...p} unit={unit} />} />
        <Bar dataKey="value" maxBarSize={20} radius={4} {...draw}>
          {rows.map(fill)}
          <LabelList dataKey="value" content={signedLabel((v) => signed(v, unit))} />
        </Bar>
      </BarChart>
    </ResponsiveContainer>
  );
}

type Point = { label: string; short: string; x: number; y: number };

function ScatterView({ chart }: { chart: Chart }) {
  const draw = useDraw();
  const [xName, yName] = chart.series ?? ["", ""];
  const [xUnit, yUnit] = chart.units ?? ["", ""];
  const points: Point[] = chart.rows.flatMap((r) => {
    const [x, y] = r.values ?? [];
    return x != null && y != null ? [{ label: r.label, short: shortRegion(r.label), x, y }] : [];
  });
  const xTop = Math.max(0, ...points.map((p) => Math.abs(p.x)));
  const yTop = Math.max(0, ...points.map((p) => Math.abs(p.y)));
  const axisName = (name: string, unit: string) => (shortUnit(unit) || !unit ? `${name}${unit ? ` (${unit})` : ""}` : `${name} (${unit})`);
  return (
    <ResponsiveContainer width="100%" height={300}>
      <ScatterChart margin={{ top: 16, right: 32, bottom: 28, left: 8 }}>
        <CartesianGrid stroke={GRID} />
        <XAxis
          type="number"
          dataKey="x"
          domain={["auto", "auto"]}
          tickLine={false}
          axisLine={{ stroke: GRID }}
          tick={TICK}
          tickFormatter={(v: number) => axisTick(v, xTop)}
          label={{ value: axisName(xName, xUnit), position: "insideBottom", offset: -16, fill: MUTED, fontSize: 11 }}
        />
        <YAxis
          type="number"
          dataKey="y"
          width={56}
          domain={["auto", "auto"]}
          tickLine={false}
          axisLine={false}
          tick={TICK}
          tickFormatter={(v: number) => axisTick(v, yTop)}
          label={{ value: axisName(yName, yUnit), angle: -90, position: "insideLeft", offset: 4, fill: MUTED, fontSize: 11, style: { textAnchor: "middle" } }}
        />
        <Tooltip
          cursor={{ stroke: MUTED, strokeDasharray: "3 3" }}
          content={({ active, payload }) => {
            const p = payload?.[0]?.payload as Point | undefined;
            return active && p ? (
              <div className="chart-tip">
                <span>{p.label}</span>
                <span className="chart-tip-row">
                  {xName}
                  <strong>{withUnit(p.x, xUnit)}</strong>
                </span>
                <span className="chart-tip-row">
                  {yName}
                  <strong>{withUnit(p.y, yUnit)}</strong>
                </span>
              </div>
            ) : null;
          }}
        />
        <Scatter data={points} fill={SERIES} stroke={SURFACE} strokeWidth={2} {...draw}>
          {points.length <= 20 && <LabelList dataKey="short" position="right" offset={8} fontSize={11} fill={INK} />}
        </Scatter>
      </ScatterChart>
    </ResponsiveContainer>
  );
}

/** 지도의 경로에서 꼭짓점 범위를 읽는다 (한 시도 안 시군구만 있으면 그 시도로 확대) */
type MapHover = { name: string; value: number | null | undefined; x: number; y: number };

function MapView({ chart }: { chart: Chart }) {
  const map = chart.map;
  const [shape, setShape] = useState<MapShape | null>(null);
  const [failed, setFailed] = useState(false);
  const [hover, setHover] = useState<MapHover | null>(null);
  useEffect(() => {
    if (!map) return;
    let live = true;
    loadMap(map.level)
      .then((s) => live && setShape(s))
      .catch(() => live && setFailed(true));
    return () => {
      live = false;
    };
  }, [map]);
  if (!map) return null;
  if (failed) return <p className="chart-note">지도를 불러오지 못했습니다. 막대나 표로 봐 주세요.</p>;
  if (!shape) return <p className="chart-note map-loading" aria-busy="true">지도를 불러오는 중입니다.</p>;

  const values = new Map(map.rows.map((r) => [mapName(r.label), r.value]));
  const known = map.rows.map((r) => r.value).filter((v): v is number => v != null);
  const scale = mapScale(known, chart.unit);
  // 시군구가 모두 한 시도 안이면 그 시도만 그린다 ('서울 구별' 지도를 전국 지도로 그리면 보이지 않는다)
  const sido = new Set([...values.keys()].map((n) => n.split(" ")[0]));
  const regions =
    shape.level === "시군구" && sido.size === 1
      ? shape.regions.filter((r) => r.name.split(" ")[0] === [...sido][0])
      : shape.regions;
  let viewBox = shape.viewBox;
  if (regions.length !== shape.regions.length) {
    const [x0, y0, x1, y1] = mapBounds(regions.map((r) => r.d));
    const pad = Math.max(x1 - x0, y1 - y0) * 0.04;
    viewBox = `${x0 - pad} ${y0 - pad} ${x1 - x0 + 2 * pad} ${y1 - y0 + 2 * pad}`;
  }
  const missing = regions.some((r) => !values.has(r.name));
  const strokeWidth = regions.length === shape.regions.length ? 0.6 : 0.6 * (Number(viewBox.split(" ")[2]) / 568);
  const hovered = hover && regions.find((r) => r.name === hover.name);
  const summary = map.rows.map((r) => `${r.label} ${withUnit(r.value, chart.unit)}`).join(", ");

  return (
    <div className="map">
      <div className="map-frame" onMouseLeave={() => setHover(null)}>
        <svg viewBox={viewBox} role="img" aria-label={`${chart.title} 지도: ${summary}`}>
          {regions.map((r) => (
            <path
              key={r.code}
              d={r.d}
              fill={scale.color(values.get(r.name))}
              fillRule="evenodd"
              stroke={SURFACE}
              strokeWidth={strokeWidth}
              aria-hidden="true"
              onMouseMove={(e) => {
                const box = (e.currentTarget.ownerSVGElement?.parentElement as HTMLElement).getBoundingClientRect();
                setHover({ name: r.name, value: values.get(r.name), x: e.clientX - box.left, y: e.clientY - box.top });
              }}
            />
          ))}
          {hovered && <path d={hovered.d} fill="none" stroke={INK} strokeWidth={strokeWidth * 2.5} pointerEvents="none" />}
        </svg>
        {hover && (
          <div className="chart-tip map-tip" style={{ left: hover.x, top: hover.y }}>
            <strong>{hover.value == null ? "자료 없음" : withUnit(hover.value, chart.unit)}</strong>
            <span>{hover.name}</span>
          </div>
        )}
      </div>
      <ul className="parts-legend map-legend">
        {scale.legend.map((item) => (
          <li key={item.label}>
            <span className="parts-key" style={{ background: item.color }} />
            {item.label}
          </li>
        ))}
        {missing && (
          <li>
            <span className="parts-key map-key-empty" style={{ background: NO_DATA }} />
            자료 없음
          </li>
        )}
      </ul>
      <p className="map-source">{shape.source}</p>
    </div>
  );
}

function SeriesTableView({ chart }: { chart: Chart }) {
  const names = chart.series ?? [];
  // 남녀 막대 · 피라미드는 더할 수 있는 값이면 남녀 합도 보인다
  const summed = (chart.type === "group" || chart.type === "pyramid") && chart.rows.every((r) => r.value != null);
  return (
    <table className="chart-table">
      <thead>
        <tr>
          <th scope="col">{chart.category}</th>
          {names.map((name, i) => {
            const unit = chart.units?.[i] ?? chart.unit;
            return (
              <th scope="col" key={name}>
                {chart.units?.length ? `${name}${unit ? ` (${unit})` : ""}` : shortUnit(unit) ? `${name} (${unit})` : name}
              </th>
            );
          })}
          {summed && <th scope="col">{`합계 (${chart.unit})`}</th>}
        </tr>
      </thead>
      <tbody>
        {chart.rows.map((r) => (
          <tr key={r.label}>
            <th scope="row">{rowLabel(chart, r)}</th>
            {names.map((name, i) => (
              <td key={name}>{formatValue(r.values?.[i])}</td>
            ))}
            {summed && <td>{formatValue(r.value)}</td>}
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function TableView({ chart }: { chart: Chart }) {
  if (chart.series?.length) return <SeriesTableView chart={chart} />;
  const hasCount = chart.rows.some((r) => r.count != null);
  return (
    <table className="chart-table">
      <thead>
        <tr>
          <th scope="col">{chart.category}</th>
          {hasCount && <th scope="col">{`값 (${chart.count_unit ?? ""})`}</th>}
          <th scope="col">{hasCount ? `비중 (${chart.unit})` : `값${shortUnit(chart.unit) ? ` (${chart.unit})` : ""}`}</th>
        </tr>
      </thead>
      <tbody>
        {chart.rows.map((r) => (
          <tr key={r.label}>
            <th scope="row">{rowLabel(chart, r)}</th>
            {hasCount && <td>{formatValue(r.count)}</td>}
            <td>{formatValue(r.value)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

function unitLine(chart: Chart, view: ChartView): string {
  if (chart.type === "scatter" && chart.series?.length === 2) {
    const [x, y] = chart.series;
    const [xu, yu] = chart.units ?? ["", ""];
    return `가로: ${x}${xu ? ` (${xu})` : ""} · 세로: ${y}${yu ? ` (${yu})` : ""}`;
  }
  if (view === "change") {
    const rows = chart.rows;
    const span = chart.series?.length && rows.length ? ` · ${rows[0].label}년 대비 ${rows[rows.length - 1].label}년` : " · 앞 해 대비";
    return `단위: ${changeUnit(chart.unit)}${span} · 늘어남은 빨강, 줄어듦은 파랑`;
  }
  if (view === "stack") return `단위: ${chart.unit} · 막대 길이는 ${(chart.series ?? []).join("와 ")}를 더한 수`;
  return `단위: ${chart.unit}`;
}

function ChartBody({ chart, view, crowded }: { chart: Chart; view: ChartView; crowded: boolean }) {
  if (view === "table") return <TableView chart={chart} />;
  if (view === "map") return <MapView chart={chart} />;
  if (view === "pie") return <PieView chart={chart} />;
  if (view === "change") return <ChangeView chart={chart} />;
  if (view === "pyramid") return <PyramidView chart={chart} />;
  if (chart.type === "group" || chart.type === "pyramid") return <PairBarView chart={chart} stacked={view === "stack"} />;
  if (chart.type === "scatter") return <ScatterView chart={chart} />;
  if (chart.type === "parts") return <PartsView chart={chart} />;
  if (chart.type === "bar") return <BarView chart={chart} />;
  if (crowded) return <GridView chart={chart} />;
  if (chart.series?.length) return view === "bar" ? <MultiColumnView chart={chart} /> : <MultiLineView chart={chart} />;
  return view === "bar" ? <ColumnView chart={chart} /> : <LineView chart={chart} />;
}

/** 보고서용 (12/10): 채팅 화면과 같은 차트 본문을 보기 버튼 없이. 고른 보기(chart.view)를 따른다.
 *  보고서 미리보기가 화면 밖에 그려 두고 다 그려진 SVG · 범례를 떠서 보고서 문서에 넣는다 */
export function ChartStill({ chart }: { chart: Chart }) {
  const crowded = chart.crowded ?? (chart.series?.length ?? 0) > MAX_OVERLAP;
  const views = chartViews(chart);
  const view = views.find((key) => key === chart.view) ?? views[0];
  return (
    <StillContext.Provider value={true}>
      <ChartBody chart={chart} view={view} crowded={crowded} />
    </StillContext.Provider>
  );
}

export default function ChartCard({ chart, onViewChange }: { chart: Chart; onViewChange?: (view: ChartView) => void }) {
  // 겹쳐 그릴지 · 어떤 보기를 둘지는 서버가 정한다(chart.crowded · chart.views). 값이 없는 예전 대화만 종류로 센다
  const crowded = chart.crowded ?? (chart.series?.length ?? 0) > MAX_OVERLAP;
  const views = chartViews(chart);
  const label = (key: ChartView) => (key === "line" && crowded ? "지역별" : VIEW_LABELS[key]);
  const asked = views.find((key) => key === chart.view);
  const [view, setView] = useState<ChartView>(asked ?? views[0]);

  return (
    <figure className="chart-card">
      <figcaption className="chart-head">
        <div className="chart-titles">
          <h3>{chart.title}</h3>
          <p className="chart-unit">{unitLine(chart, view)}</p>
        </div>
        <div className="chart-views" role="group" aria-label="보기 방식">
          {views.map((key) => (
            <button
              type="button"
              key={key}
              className={view === key ? "pill on" : "pill"}
              aria-pressed={view === key}
              onClick={() => {
                setView(key);
                onViewChange?.(key);
              }}
            >
              {label(key)}
            </button>
          ))}
        </div>
      </figcaption>
      <div className="chart-body" key={view}>
        <ChartBody chart={chart} view={view} crowded={crowded} />
      </div>
      {chart.note && <p className="chart-note">{chart.note}</p>}
      {refText(chart) && <p className="chart-note">{refText(chart)}</p>}
    </figure>
  );
}
