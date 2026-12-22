import { useEffect, useId, useRef, useState } from "react";
import { ChartNoAxesCombined } from "lucide-react";
import { AiSimulationRun } from "../api";
import { amount, clock, shortDate } from "../display";

type Series = "scores" | "equity";
type Point = { time: string; primary: number; average?: number };

function readPoint(run: AiSimulationRun, series: Series): Point | null {
  if (run.status !== "completed") return null;
  const time = run.completed_at;
  if (series === "equity") {
    const primary = Number(run.total_equity);
    return run.total_equity && Number.isFinite(primary) ? { time, primary } : null;
  }
  const scores = run.decision_reports
    .filter((d) => d.score != null && String(d.score).trim())
    .map((d) => Number(d.score))
    .filter(Number.isFinite);
  if (!scores.length) return null;
  return { time, primary: Math.max(...scores), average: scores.reduce((a, b) => a + b, 0) / scores.length };
}

// Every dot is one recorded review. Missing observations break the curve.
function Plot({ points, times, series }: { points: (Point | null)[]; times: string[]; series: Series }) {
  const id = useId();
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(560);
  const [hover, setHover] = useState<number | null>(null);
  useEffect(() => {
    const observer = new ResizeObserver(([entry]) => setWidth(Math.max(200, entry.contentRect.width)));
    observer.observe(container.current!);
    return () => observer.disconnect();
  }, []);
  const valid = points.flatMap((p, i) => (p ? [i] : []));
  const values = points.flatMap((p) => (p ? [p.primary, p.average ?? p.primary] : []));
  const min = Math.min(...values),
    max = Math.max(...values);
  const isScore = series === "scores";
  const rawStep = Math.max((max - min) / 3, isScore || min === max ? 1 : 0.01);
  const scale = 10 ** Math.floor(Math.log10(rawStep));
  const step = ([1, 2, 5, 10].find((tick) => tick * scale >= rawStep) ?? 10) * scale;
  const floor = min === max ? min - 2 * Math.max(step, 1) : Math.floor(min / step) * step;
  const bottom = isScore ? Math.max(0, Math.min(floor, 100 - step * 4)) : floor;
  const top = isScore ? Math.min(100, bottom + step * 4) : bottom + step * 4;
  const ticks = Array.from({ length: 5 }, (_, i) => top - ((top - bottom) * i) / 4);
  const left = isScore ? 31 : 12 + Math.max(...ticks.map((t) => amount(t).length)) * 6.3;
  const span = width - left - 13;
  const x = (index: number) => left + span * (points.length === 1 ? 0.5 : index / (points.length - 1));
  const y = (value: number) => 12 + ((top - value) * 132) / (top - bottom);
  const groups: number[][] = [];
  for (const i of valid) {
    if (!points[i - 1]) groups.push([]);
    groups[groups.length - 1].push(i);
  }
  const multiDay = shortDate(points[valid[0]]!.time) !== shortDate(points[valid[valid.length - 1]]!.time);
  const labels = Math.min(points.length, Math.max(2, Math.floor(span / (multiDay ? 112 : 70))));
  const current = hover == null ? null : points[hover];
  function select(index: number) {
    setHover(valid.reduce((best, i) => (Math.abs(i - index) < Math.abs(best - index) ? i : best)));
  }
  return (
    <div
      className="run-plot"
      ref={container}
      tabIndex={0}
      role="group"
      aria-label={(isScore ? "每轮最高分和平均分" : "复核时账户总权益") + "，左右方向键查看各轮数值"}
      onFocus={() => select(points.length - 1)}
      onBlur={() => setHover(null)}
      onKeyDown={(event) => {
        if (event.key !== "ArrowRight" && event.key !== "ArrowLeft") return;
        event.preventDefault();
        const pos = hover === null ? valid.length - 1 : valid.indexOf(hover);
        setHover(valid[Math.min(valid.length - 1, Math.max(0, pos + (event.key === "ArrowRight" ? 1 : -1)))]);
      }}
      onPointerMove={(event) =>
        select(
          ((event.clientX - event.currentTarget.getBoundingClientRect().left - left) / span) * (points.length - 1),
        )
      }
      onPointerLeave={() => setHover(null)}
    >
      <svg width="100%" height="176" aria-hidden="true">
        <defs>
          <linearGradient id={id} x1="0" x2="0" y1="0" y2="1">
            <stop offset="0%" stopColor="#386dfb" stopOpacity=".21" />
            <stop offset="100%" stopColor="#386dfb" stopOpacity=".015" />
          </linearGradient>
        </defs>
        {ticks.map((tick, i) => (
          <g key={i}>
            <text x={left - 10} y={y(tick) + 4} textAnchor="end">
              {isScore ? Number(tick.toFixed(2)) : amount(tick)}
            </text>
            <line x1={left} x2={width - 10} y1={y(tick)} y2={y(tick)} stroke="#e3e9f3" strokeDasharray="3 4" />
          </g>
        ))}
        {groups.map((group) => {
          const path = (key: "primary" | "average") => group.map((i) => x(i) + "," + y(points[i]![key]!)).join(" ");
          const last = group[group.length - 1];
          return (
            <g key={group[0]}>
              <polygon
                fill={"url(#" + id + ")"}
                points={x(group[0]) + ",144 " + path("primary") + " " + x(last) + ",144"}
              />
              <polyline
                points={path("primary")}
                stroke="#3066f6"
                fill="none"
                strokeWidth="2.5"
                strokeLinejoin="round"
              />
              {isScore && (
                <polyline
                  points={path("average")}
                  stroke="#16afaa"
                  fill="none"
                  strokeWidth="2"
                  strokeLinejoin="round"
                />
              )}
            </g>
          );
        })}
        {valid.map((i) => (
          <g key={i}>
            <circle
              cx={x(i)}
              cy={y(points[i]!.primary)}
              r={i === hover ? 5 : 3.4}
              fill="#3066f6"
              stroke="white"
              strokeWidth="1.5"
            />
            {isScore && (
              <circle
                cx={x(i)}
                cy={y(points[i]!.average!)}
                r={i === hover ? 4 : 2.7}
                fill="#16afaa"
                stroke="white"
              />
            )}
          </g>
        ))}
        {Array.from({ length: labels }, (_, n) => {
          const i = Math.round((n * (points.length - 1)) / Math.max(1, labels - 1));
          const time = times[i];
          return (
            time && (
              <text
                key={i}
                x={x(i)}
                y="168"
                textAnchor={
                  labels === 1 ? "middle" : n === labels - 1 ? "end" : !n && multiDay ? "start" : "middle"
                }
              >
                {multiDay ? shortDate(time) + " " : ""}
                {clock(time)}
              </text>
            )
          );
        })}
        {hover !== null && current && (
          <line x1={x(hover)} x2={x(hover)} y1="6" y2="144" stroke="#9aaac6" strokeDasharray="4 3" />
        )}
      </svg>
      {hover !== null && current && (
        <div
          className="plot-tooltip"
          role="status"
          style={{ left: Math.min(width - 151, Math.max(0, x(hover) - 72)) }}
        >
          {shortDate(current.time)} {clock(current.time, true)}
          <strong>
            {isScore ? "最高分 " : "总权益 "}
            {amount(current.primary)}
          </strong>
          {current.average != null && <strong>平均分 {amount(current.average)}</strong>}
        </div>
      )}
    </div>
  );
}

export function RunChart({ runs, currency }: { runs: AiSimulationRun[]; currency: string }) {
  const [selection, setSelection] = useState<Series | null>(null);
  const series = selection ?? (runs.some((run) => readPoint(run, "scores")) ? "scores" : "equity");
  const reviews = runs.slice().reverse();
  const points = reviews.map((run) => readPoint(run, series));
  const missing = points.filter((p) => !p).length;
  return (
    <section className="desk-card trend-card">
      <div className="desk-head">
        <h2>
          <ChartNoAxesCombined />
          复核趋势
        </h2>
        <div className="view-options" role="group" aria-label="走势指标">
          <button aria-pressed={series === "scores"} onClick={() => setSelection("scores")}>
            候选评分
          </button>
          <button aria-pressed={series === "equity"} onClick={() => setSelection("equity")}>
            账户权益
          </button>
        </div>
      </div>
      <div className="plot-key">
        {series === "scores" ? (
          <>
            <span>最高分</span>
            <span>平均分</span>
          </>
        ) : (
          <span>总权益（{currency}）</span>
        )}
        {!!runs.length && (
          <small>
            最近 {runs.length} 轮{missing > 0 && ` · ${missing} 轮无数据`}
          </small>
        )}
      </div>
      {points.some(Boolean) ? (
        <Plot key={series} series={series} points={points} times={reviews.map((run) => run.completed_at)} />
      ) : (
        <div className="chart-empty">暂无有效{series === "scores" ? "候选评分" : "权益记录"}</div>
      )}
    </section>
  );
}
