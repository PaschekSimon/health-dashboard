// The coloured panels that answer a section's question at a glance: last
// night, the day, a run, Recovery's signals and the healthspan age. The
// Dashboard shows them side by side; each section leads with its own.

import { useMemo, type ReactNode } from "react";
import type { DayDetail, ExplainSleep, HealthspanRow, Night, Workout, WorkoutSeries } from "../api/types";
import { LANES, STEP_GOAL, daysAgo, fClock, fDay, fDur, fHM, fPace, iso, n0, n1, n2, niceTicksBy, pad2, pct, sgn } from "../lib/format";
import { Chart, Hypnogram } from "./Chart";
import { Hint } from "./Hint";

// "8h 25m" with small units
export function HM({ min }: { min: number | null | undefined }) {
  if (min == null) return <>–</>;
  const m = Math.round(min);
  return <><b>{Math.floor(m / 60)}</b><small>h</small><b>{pad2(m % 60)}</b><small>m</small></>;
}

export const Facts = ({ items }: { items: ([ReactNode, ReactNode] | null | false)[] }) => (
  <dl className="facts">{items.map((x, i) => x ? <div key={i}><dt>{x[0]}</dt><dd>{x[1]}</dd></div> : null)}</dl>
);

// ----------------------------------------------------------------- night ----

// A night synced mid-sleep (complete: false) says "so far" and isn't held
// against the need; `since` is when it began, for one Google has nothing on yet.
export function NightField({ title, night, explain, href, full, since }:
  { title: string; night: Pick<Night, "google" | "performance"> & { complete?: boolean | null } | null | undefined; explain: Partial<ExplainSleep> | null;
    href?: string; full?: boolean; since?: string | null }) {
  const partial = night?.complete === false;
  const g = night?.google, p = night?.performance, hyp = explain?.hypnogram ?? null;
  const asleep = p?.asleep_min ?? g?.total_minutes, need = p?.need_min;
  const cfg = useMemo(() => hyp ? { ...hyp, lane: 50, lanes: LANES, tfmt: (t: Date) => fClock(t), dfmt: fHM } : null, [hyp]);
  const diff = asleep != null && need != null ? Math.round(asleep - need) : null;
  const vs = diff == null ? "" : Math.abs(diff) < 3 ? "as much as you needed" : `${fSpan(Math.abs(diff))} ${diff > 0 ? "more" : "less"} than you needed`;
  const body = <>
    <div className="f-head"><h2>{title}</h2>{g?.start_time ? <span>{fClock(g.start_time)} – {fClock(g.end_time)}</span> : null}</div>
    {asleep == null ? <><div className="figure">–</div><p className="f-line">{partial && since ? <><Hint k="asleep">Asleep</Hint> since about {fClock(since)}.</> : "No sleep recorded."}</p></> : <>
      <div className="figure"><HM min={asleep} /></div>
      <p className="f-line">asleep{partial ? <> <Hint k="asleep">so far</Hint>{need != null ? `, of the ${fHM(need)} you need` : ""}</> : vs ? `, ${vs}` : null}. <Hint k="sleep_perf">Sleep Performance</Hint> <b>{pct(explain?.value ?? p?.sleep_performance)}</b></p>
      {cfg ? <Hypnogram id="c-hypno" cfg={cfg} /> : null}
      {full && cfg?.brief.length ? <p className="note">Thin marks: {cfg.brief.length} brief wake-ups.</p> : null}
    </>}
  </>;
  return href ? <a className="field night" href={href}>{body}</a> : <div className="field night">{body}</div>;
}
const fSpan = (m: number) => m < 60 ? `${m} min` : fHM(m);

// ------------------------------------------------------------------- day ----

const mins = (t: string) => { const [h, m] = t.slice(11, 16).split(":"); return +h * 60 + +m; };
const clockMin = (t: string) => { const d = new Date(t); return d.getHours() * 60 + d.getMinutes(); };

// heart rate over the day; from the wake-up on the Dashboard, midnight to midnight in Activity
export function DayHeart({ dd, day, fromWake, height }: { dd: DayDetail; day: string; fromWake?: boolean; height: number }) {
  const cfg = useMemo(() => {
    const sh: { from: number; to: number; label: string }[] = [];
    const wake = dd.sleep?.end_time ? clockMin(dd.sleep.end_time) : 0;
    const x0 = fromWake ? Math.floor(wake / 60) * 60 : 0;
    if (!fromWake && dd.sleep?.start_time && dd.sleep.end_time)
      sh.push({ from: iso(new Date(dd.sleep.start_time)) < day ? 0 : clockMin(dd.sleep.start_time), to: wake, label: "sleep" });
    for (const n of dd.naps ?? []) sh.push({ from: clockMin(n.start_time), to: clockMin(n.end_time), label: "nap" });
    const pts = dd.hr_5min.filter(p => mins(p.t) >= x0);
    return { x: pts.map(p => mins(p.t)), numeric: true, xmin: x0, xmax: 1440, xticks: niceTicksBy(0, 1440, 120), gap: 20, height, shades: sh,
      xfmt: (v: number) => pad2(Math.floor(v / 60)) + ":" + pad2(v % 60), series: [
        { name: "highest", type: "line" as const, width: 1, color: "var(--ink-3)", data: pts.map(p => p.max), fmt: n0 },
        { name: "average", type: "line" as const, width: 2, color: "var(--data)", data: pts.map(p => p.bpm), fmt: (v: number | null) => n0(v) + " bpm" }] };
  }, [dd, day, fromWake, height]);
  return <Chart id="c-hr" cfg={cfg} />;
}

export function Scale({ value, max, target }: { value: number | null | undefined; max: number; target?: { low: number; high: number } | null }) {
  const w = (v: number) => `${Math.max(0, Math.min(1, v / max)) * 100}%`;
  return (
    <div className="scale" aria-hidden="true">
      {value ? <span className="val" style={{ width: w(value) }} /> : null}
      {target ? <span className="tgt" style={{ left: w(target.low), width: `calc(${w(target.high)} - ${w(target.low)})` }} /> : null}
    </div>
  );
}

export function StepFacts({ steps, km, floors }: { steps?: number | null; km?: number | null; floors?: number | null }) {
  return <Facts items={[
    steps !== undefined && ["Steps", <>{n0(steps)} <small>of {n0(STEP_GOAL)}</small></>],
    km != null && ["Distance", <>{n1(km)} <small>km</small></>],
    floors != null && ["Floors", n0(floors)]]} />;
}

// ------------------------------------------------------------------- run ----

// the route's outline, start (ring) to finish (dot), without a map
export function RouteShape({ pts }: { pts: number[][] }) {
  const s = useMemo(() => {
    const k = Math.cos(pts[0][0] * Math.PI / 180);
    const xy = pts.map(([la, lo]) => [lo * k, -la]);
    const xs = xy.map(p => p[0]), ys = xy.map(p => p[1]);
    const x0 = Math.min(...xs), y0 = Math.min(...ys), w = Math.max(...xs) - x0 || 1e-6, h = Math.max(...ys) - y0 || 1e-6;
    const f = 100 / Math.max(w, h), q = xy.map(([x, y]) => [(x - x0) * f, (y - y0) * f]);
    return { d: q.map(([x, y], i) => `${i ? "L" : "M"}${x.toFixed(2)},${y.toFixed(2)}`).join(""), w: w * f, h: h * f, a: q[0], b: q[q.length - 1] };
  }, [pts]);
  return (
    <svg viewBox={`-7 -7 ${s.w + 14} ${s.h + 14}`} preserveAspectRatio="xMidYMid meet" role="img" aria-label="Route">
      <path d={s.d} />
      <circle cx={s.b[0]} cy={s.b[1]} r="4" fill="var(--data)" />
      <circle cx={s.a[0]} cy={s.a[1]} r="3.4" fill="var(--f-bg)" stroke="var(--data)" strokeWidth="2.2" />
    </svg>
  );
}

export function RunField({ run, series, foot }: { run: Workout | null | undefined; series: WorkoutSeries | null; foot?: ReactNode }) {
  if (!run) return <div className="field run"><div className="f-head"><h2>Last run</h2></div><p className="f-line" style={{ marginTop: 18 }}>No runs recorded yet.</p>{foot ? <div className="f-foot">{foot}</div> : null}</div>;
  const route = series?.route && series.route.length > 1 ? series.route : null;
  return (
    <a className="field run" href={`#/training/w/${run.id}`}>
      <div className="f-head"><h2>Last run</h2><span>{fDay(run.date)}, {daysAgo(run.date)}</span></div>
      <div className="lastrun">
        <div>
          <div className="figure">{run.km ? n2(run.km) : "–"}<small>km</small></div>
          <Facts items={[
            ["Pace", <>{run.km && run.minutes != null ? fPace(run.minutes * 60 / run.km) : "–"} <small>/km</small></>],
            ["Time", fDur(run.minutes != null ? run.minutes * 60 : null)],
            ["Heart rate", <>{n0(run.avg_hr)} <small>bpm</small></>]]} />
        </div>
        {route ? <div className="shape"><RouteShape pts={route} /></div> : null}
      </div>
      {foot ? <div className="f-foot">{foot}</div> : null}
    </a>
  );
}

// -------------------------------------------------------------- recovery ----

export interface Signal { key: string; label: ReactNode; value: ReactNode; z: number | null | undefined; extra?: ReactNode }

// z is already signed so that above 0 is better than your normal
export function Signals({ rows, noKey }: { rows: Signal[]; noKey?: boolean }) {
  return (
    <div className="signals">
      {rows.map(r => {
        const z = r.z, tone = z == null ? "" : z > 1 ? "good" : z < -1 ? "bad" : "";
        return (
          <div className="row" key={r.key}>
            <span>{r.label}</span><span className="v">{r.value}</span>
            <span className="track" aria-hidden="true"><i />{z != null ? <b className={tone} style={{ left: `${(Math.max(-3, Math.min(3, z)) + 3) / 6 * 94 + 3}%` }} /> : null}</span>
            <span className={"w " + tone}>{r.extra ?? (z == null ? "–" : tone === "good" ? "Better" : tone === "bad" ? "Worse" : "Normal")}</span>
          </div>
        );
      })}
      {noKey ? null : <div className="row key"><span className="track-key"><span>worse</span><span><Hint k="z">your normal</Hint></span><span>better</span></span></div>}
    </div>
  );
}

// ------------------------------------------------------------------- age ----

export function AgeScale({ age, actual }: { age: number; actual: number }) {
  const lo = Math.floor(Math.min(age, actual)) - 2, hi = Math.ceil(Math.max(age, actual)) + 2;
  const at = (v: number) => `${(v - lo) / (hi - lo) * 100}%`;
  const near = Math.abs(age - actual) / (hi - lo) < 0.3;   // labels would meet: push them apart
  const step = hi - lo > 12 ? 5 : hi - lo > 7 ? 2 : 1, a = Math.min(age, actual), b = Math.max(age, actual);
  const shift = (left: boolean) => near ? { transform: `translateX(${left ? "calc(-100% + 6px)" : "-6px"})` } : undefined;
  return (
    <div className="agescale" role="img" aria-label={`Healthspan age ${n1(age)}, actual age ${n0(actual)}`}>
      <span className="axis" />
      <span className={"gap" + (age < actual ? " young" : "")} style={{ left: at(a), width: `calc(${at(b)} - ${at(a)})` }} />
      {niceTicksBy(lo, hi, step).filter(t => t <= hi).map(t => <span key={t} className="t" style={{ left: at(t) }}>{t}</span>)}
      <span className="m" style={{ left: at(actual) }} /><span className="m" style={{ left: at(age) }} />
      <span className="l" style={{ left: at(actual), ...shift(actual <= age) }}>You, {n0(actual)}</span>
      <span className="l" style={{ left: at(age), ...shift(age < actual) }}>Body, {n1(age)}</span>
    </div>
  );
}

export const HS: Record<string, string> = { vo2max: "VO2 max", rhr: "Resting heart rate", steps: "Steps", moderate: "Moderate activity", vigorous: "Vigorous activity",
  strength: "Strength training", sleep_h: "Sleep", sri: "Sleep regularity" };
const HS_HINT: Record<string, string> = { vo2max: "vo2max", rhr: "rhr", moderate: "active_min", vigorous: "active_min", sri: "sri" };

export const hsParts = (rows: HealthspanRow[]) => rows.filter(r => HS[r.metric]).sort((a, b) => (b.years_adjusted ?? 0) - (a.years_adjusted ?? 0));

// each factor's years: right of the middle adds, left takes off
export function Factors({ rows }: { rows: HealthspanRow[] }) {
  const parts = hsParts(rows), max = Math.max(0.5, ...parts.map(r => Math.abs(r.years_adjusted ?? 0)));
  return (
    <div className="factors">
      <div className="row"><span /><span className="r">Your average</span><span className="r target">Target</span><span className="axis2"><span>younger</span><span>older</span></span><span className="yr" style={{ fontWeight: 400 }}><Hint k="hs_years">Years</Hint></span></div>
      {parts.map(r => { const y = r.years_adjusted ?? 0; return (
        <div className="row" key={r.metric}>
          <span>{HS_HINT[r.metric] ? <Hint k={HS_HINT[r.metric]}>{HS[r.metric]}</Hint> : HS[r.metric]}</span>
          <span className="r">{r.metric === "steps" ? n0(r.value) : n1(r.value)}{r.metric === "sri" ? null : <span className="note"> {(r.unit || "").replace(/^steps/, "")}</span>}</span>
          <span className="r target">{typeof r.referent === "number" ? n0(r.referent) : String(r.referent ?? "–").replace(/[()]/g, "").replace(/\.0\b/g, "").replace(", ", "–")}</span>
          <span className="bar">{Math.abs(y) >= 0.05 ? <i className={y < 0 ? "off" : ""} style={{ width: `${Math.abs(y) / max * 50}%` }} /> : null}</span>
          <span className="yr">{Math.abs(y) < 0.05 ? <span className="note">0.0</span> : sgn(y, 1)}</span>
        </div>); })}
    </div>
  );
}
