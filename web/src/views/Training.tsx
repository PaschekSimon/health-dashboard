// Training: daily Strain, every workout, weekly load, personal records.
// #/training/w/<id> opens one workout.

import { useMemo } from "react";
import { get } from "../api/client";
import type { RunDetail, RunsResponse, TrainingResponse, WorkoutSeries } from "../api/types";
import { EventNote, Paged, RangeSeg, Totals } from "../components/bits";
import { Chart, ChartBox, Legend } from "../components/Chart";
import { RunField } from "../components/fields";
import { Hint } from "../components/Hint";
import { PACED, addDays, byKey, fDay, fDur, fHM, fPace, fShort, fWeek, n0, n1, n2, pct, pick, sgn, shades, today, xDates } from "../lib/format";
import { rangeDates, useUi, type Ui } from "../ui";

const TYPE: Record<string, string> = { RUNNING: "Run", WALKING: "Walk", STRENGTH_TRAINING: "Strength", TABLE_TENNIS: "Table tennis",
  SWIMMING: "Swim", BIKING: "Ride", HIKING: "Hike" };
export const typeName = (t: string) => TYPE[t] || (t || "").toLowerCase().replace(/_/g, " ").replace(/^\w/, c => c.toUpperCase());

export async function loadTraining(args: string[], _q: URLSearchParams, ui: Ui) {
  if (args[0] === "w" && args[1]) return loadWorkout(args[1]);
  const [fr, to] = rangeDates(ui);
  const [rs, tr] = await Promise.all([get<RunsResponse>(`/runs?from=${fr}&to=${to}&all_types=true`), get<TrainingResponse>(`/training?from=${fr}&to=${to}`)]);
  // the last run leads, also when it is older than the range
  const year = await get<RunsResponse>(`/runs?from=${addDays(today(), -365)}&to=${today()}`).catch(() => null);
  const run = (year?.runs ?? rs.runs).filter(r => r.type === "RUNNING").pop() ?? null;
  const series = run ? await get<WorkoutSeries>(`/workout-series/${run.id}`).catch(() => null) : null;
  return <Training fr={fr} to={to} rs={rs} tr={tr} run={run} series={series} />;
}

function Training({ fr, to, rs, tr, run, series }: { fr: string; to: string; rs: RunsResponse; tr: TrainingResponse; run: RunsResponse["runs"][number] | null; series: WorkoutSeries | null }) {
  const [ui, setUi] = useUi();
  const runs = rs.runs.filter(r => r.type === "RUNNING");
  const list = (ui.runsOnly ? runs : rs.runs).slice().reverse();
  const sum = rs.running;
  const weeks = tr.weeks, ac = tr.acwr;
  const open = (id: string) => { location.hash = `#/training/w/${id}`; };

  const cfg = useMemo(() => {
    const smap = byKey(tr.strain), xs = xDates(fr, to, tr.strain), sh = shades(tr.annotations);
    const amap = byKey(ac), ax = xDates(fr, ac.length ? ac[ac.length - 1].date : to, ac);
    return {
      strain: { x: xs, height: 210, y: { min: 0, max: 21, ticks: [0, 7, 14, 21] }, shades: sh, xfmt: fShort, tipx: fDay,
        refs: [{ y: 10 }, { y: 14 }, { y: 18 }],
        series: [{ name: "Strain", type: "bar" as const, data: pick(xs, smap, r => r.strain), fmt: n1 }] },
      load: { x: weeks.map(w => w.monday), height: 170, xfmt: fShort, tipx: fWeek, series: [
        { name: "TRIMP / 7", type: "bar" as const, color: "var(--line)", data: weeks.map(w => w.trimp != null ? w.trimp / 7 : null), fmt: n1 },
        { name: "Fitness", type: "line" as const, color: "var(--data)", width: 2.5, data: weeks.map(w => w.fitness), fmt: n1 },
        { name: "Fatigue", type: "line" as const, color: "var(--ink-2)", data: weeks.map(w => w.fatigue), fmt: n1 }] },
      acwr: { x: ax, height: 170, band: { lo: 0.8, hi: 1.3 }, xfmt: fShort, tipx: fDay,
        series: [{ name: "ACWR", type: "line" as const, data: pick(ax, amap, r => r.acwr), fmt: n2 }] },
    };
  }, [tr, fr, to]);   // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
      <div className="head"><h1>Training</h1></div>
      <RunField run={run} series={series} />
      <section><div className="head"><h2>Over time</h2><RangeSeg /></div>
        <Totals items={[["Runs", sum.runs], ["Distance", <>{n1(sum.km)}<small> km</small></>], ["Run time", fHM(sum.minutes)],
          [<Hint k="easy">Easy, Z1–Z2</Hint>, pct(sum.easy_pct)], ["All workouts", rs.runs.length]]} />
        <div className="card" style={{ marginTop: 28 }}><div className="chart-title"><h3><Hint k="strain">Daily Strain</Hint></h3><span className="note">Dashed: moderate from 10, high from 14, all out from 18. </span><EventNote anns={tr.annotations} fr={fr} to={to} /></div>
        <Chart id="c-strain" cfg={cfg.strain} /></div></section>
      <section><div className="head"><h2>Workouts</h2><div className="seg" id="wt">
          <button className={!ui.runsOnly ? "on" : ""} onClick={() => setUi({ runsOnly: false })}>All</button>
          <button className={ui.runsOnly ? "on" : ""} onClick={() => setUi({ runsOnly: true })}>Runs</button>
        </div></div>
        <Paged head={<tr><th>Date</th><th>Type</th><th>Name</th><th className="num">Time</th><th className="num">km</th><th className="num">Pace</th><th className="num">Avg HR</th>
          <th className="num"><Hint k="easy">Z1–Z2</Hint></th><th className="num"><Hint k="drift">Drift</Hint></th><th className="num"><Hint k="ef">EF</Hint></th>
          <th className="num"><Hint k="trimp">TRIMP</Hint></th><th className="num"><Hint k="strain">Strain</Hint></th></tr>}
          rows={list.length ? list.map(r => (
            <tr key={r.id} className="click" data-id={r.id} onClick={() => open(r.id)}>
              <td>{fDay(r.date)}</td><td>{typeName(r.type)}</td><td>{r.name}</td><td className="num">{fHM(r.minutes)}</td><td className="num">{r.km ? n2(r.km) : "–"}</td>
              <td className="num">{r.km && r.minutes != null && PACED.has(r.type) ? fPace(r.minutes * 60 / r.km) : "–"}</td><td className="num">{n0(r.avg_hr)}</td><td className="num">{pct(r.pct_below_vigorous)}</td>
              <td className="num">{r.decoupling_pct != null ? sgn(r.decoupling_pct, 1) + "%" : "–"}</td><td className="num">{n2(r.ef)}</td><td className="num">{n0(r.trimp)}</td><td className="num">{n1(r.strain)}</td>
            </tr>
          )) : [<tr key="none"><td colSpan={12} className="note">No workouts in this range.</td></tr>]} />
      </section>
      <section><h2>Weekly load</h2><div className="grid g2">
        <div className="card"><div className="chart-title"><h3><Hint k="fitness">Fitness</Hint> and <Hint k="fatigue">fatigue</Hint></h3></div>
          <Legend items={[["Fitness (42 d)", "var(--data)"], ["Fatigue (7 d)", "var(--ink-2)"], ["Weekly TRIMP", "var(--line)"]]} /><Chart id="c-load" cfg={cfg.load} /></div>
        <ChartBox id="c-acwr" title={<Hint k="acwr">Acute:chronic load</Hint>} now={ac.length ? n2(ac[ac.length - 1].acwr) : ""} sub="from the latest Takeout export" cfg={cfg.acwr} />
      </div>
        <Paged style={{ marginTop: "var(--gap)" }} head={<tr><th>Week</th><th className="num">Workouts</th><th className="num"><Hint k="trimp">TRIMP</Hint></th><th className="num"><Hint k="fitness">Fitness</Hint></th>
          <th className="num"><Hint k="fatigue">Fatigue</Hint></th><th className="num"><Hint k="form">Form</Hint></th><th className="num"><Hint k="easy">Z1–Z2 (easy)</Hint></th>
          <th className="num">Z1 only</th><th className="num"><Hint k="sri">Sleep regularity</Hint></th></tr>}
          rows={weeks.slice().reverse().map(w => (
            <tr key={w.monday}><td>{fWeek(w.monday)}{w.partial ? <> <span className="pill">so far</span></> : null}</td><td className="num">{w.workouts}</td><td className="num">{n0(w.trimp)}</td>
              <td className="num">{n1(w.fitness)}</td><td className="num">{n1(w.fatigue)}</td><td className="num">{sgn(w.form, 1)}</td><td className="num">{pct(w.pct_below_vigorous)}</td>
              <td className="num">{pct(w.pct_below_first)}</td><td className="num">{n0(w.sri)}</td></tr>
          ))} />
      </section>
      <section><h2>Personal records</h2><p className="note">From Google (latest Takeout export).</p>
        <Paged head={<tr><th>Record</th><th className="num">Value</th><th className="num">Pace</th><th>Date</th></tr>}
          rows={tr.records.map(p => (
            <tr key={p.record}><td>{p.record}</td><td className="num">{p.seconds != null ? fDur(p.seconds) : n2(p.km) + " km"}</td>
              <td className="num">{p.seconds != null && p.km ? fPace(p.seconds / p.km) + " /km" : "–"}</td><td>{fDay(p.date)}</td></tr>
          ))} />
      </section>
    </>
  );
}

// The workout screen is its own download, fetched together with its data.
async function loadWorkout(id: string) {
  const [{ Workout }, w, s] = await Promise.all([import("./Workout"), get<RunDetail>(`/runs/${id}`),
    get<WorkoutSeries>(`/workout-series/${id}`).catch(() => null)]);
  return <Workout w={w} s={s} />;
}
