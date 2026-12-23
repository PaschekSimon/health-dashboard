// Training: daily Strain, every workout, weekly load, personal records.
// #/training/w/<id> opens one workout.

import { Icon } from "../components/icons";
import { useMemo, useRef, useLayoutEffect, useState } from "react";
import { get } from "../api/client";
import type { RunDetail, RunsResponse, TrainingResponse, WorkoutSeries } from "../api/types";
import { EventNote, Kv, Paged, RangeSeg, Totals } from "../components/bits";
import { Chart, ChartBox, Legend, Route } from "../components/Chart";
import { Facts, RunField } from "../components/fields";
import { Hint } from "../components/Hint";
import { PACED, addDays, byKey, fClock, fDay, fDur, fHM, fPace, fShort, fWeek, mean, n0, n1, n2, niceTicksBy, pad2, pct, pick, sgn, shades, today, xDates } from "../lib/format";
import { rangeDates, useUi, type Ui } from "../ui";

const TYPE: Record<string, string> = { RUNNING: "Run", WALKING: "Walk", STRENGTH_TRAINING: "Strength", TABLE_TENNIS: "Table tennis",
  SWIMMING: "Swim", BIKING: "Ride", HIKING: "Hike" };
const typeName = (t: string) => TYPE[t] || (t || "").toLowerCase().replace(/_/g, " ").replace(/^\w/, c => c.toUpperCase());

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

// --------------------------------------------------------------- workout ----

async function loadWorkout(id: string) {
  const [w, s] = await Promise.all([get<RunDetail>(`/runs/${id}`), get<WorkoutSeries>(`/workout-series/${id}`).catch(() => null)]);
  return <Workout w={w} s={s} />;
}

const PACE_SRC: Record<string, string> = { watch: "from the watch's distance", gps: "from the GPS track" };
const CAD_SRC: Record<string, string> = { watch: "30 s averages", "steps per minute": "watch steps per minute" };
const fT = (v: number) => `${Math.floor(v / 60)}:${pad2(Math.round(v % 60))}`;

// the parts of Google's metrics summary shown here (the API passes it on as is)
interface MetricsSummary {
  elevationGainMillimeters?: number;
  activeZoneMinutes?: string;
  mobilityMetrics?: { avgCadenceStepsPerMinute?: number; avgStrideLengthMillimeters?: number; avgVerticalOscillationMillimeters?: number;
    avgVerticalRatio?: number; avgGroundContactTimeDuration?: string };
}

function Workout({ w, s }: { w: RunDetail; s: WorkoutSeries | null }) {
  const a = w.analysis, g = w.google, ms: MetricsSummary = g?.metrics_summary || {}, mob = ms.mobilityMetrics || {};
  // the API also sends day/night annotations (alcohol, illness); only notes on the run itself belong here
  const runAnns = w.annotations.filter(x => (x.target || "").startsWith("workout:"));
  // Z1, Z2 and Z5 are Google's light, moderate and peak zones; Z3 and Z4 split
  // its vigorous zone at the middle (the server does the sums). to_bpm is the
  // first bpm above a zone.
  const zoneBpm = (z: RunDetail["hr_zones"]["zones"][number]) => z.from_bpm == null ? (z.to_bpm != null ? `< ${z.to_bpm}` : null)
    : z.to_bpm == null ? `${z.from_bpm}+` : `${z.from_bpm}–${z.to_bpm - 1}`;
  // pace, cadence, efficiency and running form only mean something for a run;
  // other workouts get a card with what Google records for every type instead
  const run = a.type === "RUNNING";
  const pace = run && a.km && a.minutes != null ? a.minutes * 60 / a.km : null;
  const splits = g?.km_splits || [];
  const splitHr = splits.some(k => k.avg_hr != null);
  const timed = splits.filter(k => k.pace_s_per_km).sort((x, y) => x.pace_s_per_km! - y.pace_s_per_km!);
  const fastest = timed[0], slowest = timed[timed.length - 1];
  // bars show speed from zero, so their lengths compare honestly
  const speedW = (p: number | null | undefined) => p && fastest ? fastest.pace_s_per_km! / p * 100 : 0;
  // pace, heart rate and cadence share one time axis; walking breaks (cadence
  // under a jog) are shaded on all three and left out of the running figures
  const hr = s ? s.hr.filter(p => p.s >= 0).map(p => ({ s: p.s, v: p.bpm })) : [];
  const paceS = run ? s?.pace || [] : [], cadS = run ? s?.cadence || [] : [], walks = run ? s?.walks || [] : [];
  const walking = (x: number) => walks.some(w => x >= w.from && x < w.to);
  const walkS = walks.reduce((t, w) => t + w.to - w.from, 0);
  const runPace = paceS.filter(p => p.v && !walking(p.s)).map(p => 1000 / p.v!);   // speeds, averaged as speeds
  const runCad = cadS.filter(p => !walking(p.s)).map(p => p.v);
  const runOnly = walks.length ? `, walking breaks shaded (${fDur(walkS)} in total) and left out of the average` : "";
  const elapsed = g?.start_time && g.end_time ? (Date.parse(g.end_time) - Date.parse(g.start_time)) / 1000 : null;
  const paused = elapsed != null && g?.active_seconds != null ? elapsed - g.active_seconds : null;

  // time ticks on whole minutes, about one per 90 px of the chart card
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  useLayoutEffect(() => setWidth(box.current?.clientWidth || 0), []);
  const cfg = useMemo(() => {
    if (!width) return null;
    const tStep = [60, 120, 300, 600, 900, 1800].find(t => (s?.duration || 0) / t <= width / 90) || 3600;
    const axis = { numeric: true, xmin: 0, xmax: s?.duration, height: 150, xfmt: fT, sync: "run",
      xticks: Array.from({ length: Math.floor((s?.duration || 0) / tStep) + 1 }, (_, k) => k * tStep),
      shades: walks.map(w => ({ ...w, label: "walking" })) };
    const tipWalk = (xs: number[]) => (i: number) => walking(xs[i]) ? "<div><span>walking</span></div>" : "";
    const out: Record<string, object> = {};
    if (paceS.length) {
      const pv = paceS.map(p => p.v).filter((v): v is number => !!v).sort((x, y) => x - y);
      const pq = (q: number) => pv[Math.min(pv.length - 1, Math.floor(q * pv.length))];
      const pLo = pv.length ? Math.floor(pq(0.02) / 60) * 60 : 0, pHi = pv.length ? Math.ceil(pq(0.98) / 60) * 60 : 0;
      const pStep = pHi - pLo > 360 ? 120 : 60;
      const xs = paceS.map(p => p.s);
      out.pace = { ...axis, x: xs, gap: 30, tipExtra: tipWalk(xs),
        y: { invert: true, fmt: fPace, min: pLo, max: pHi, ticks: Array.from({ length: (pHi - pLo) / pStep + 1 }, (_, k) => pLo + k * pStep) },
        series: [{ name: "pace", type: "line", width: 1.6, data: paceS.map(p => p.v), fmt: (v: number | null) => v ? fPace(v) + " /km" : "stopped" }] };
    }
    if (hr.length) {
      const xs = hr.map(p => p.s), hv = hr.map(p => p.v);
      const hLo = Math.floor(Math.min(...hv) / 20) * 20, hHi = Math.ceil(Math.max(...hv) / 20) * 20;
      out.hr = { ...axis, x: xs, gap: 120, tipExtra: tipWalk(xs), y: { min: hLo, max: hHi, fmt: n0, ticks: niceTicksBy(hLo, hHi, hHi - hLo > 100 ? 40 : 20) },
        series: [{ name: "heart rate", type: "line", width: 1.6, data: hv, fmt: (v: number | null) => n0(v) + " bpm" }] };
    }
    if (cadS.length) {
      const xs = cadS.map(p => p.s);
      out.cad = { ...axis, x: xs, tipExtra: (i: number) => walking(xs[i]) ? `<div><span>walking</span><b>${cadS[i].v} spm</b></div>` : "",
        series: [{ name: "cadence", type: "line", width: 1.6, data: cadS.map(p => walking(p.s) ? null : p.v), fmt: (v: number | null) => v != null ? v + " spm" : "–" }] };
    }
    return out as Record<string, Parameters<typeof Chart>[0]["cfg"]>;
  }, [width, s]);   // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
      <a href="#/training" className="back"><Icon n="prev" />Back to Training</a>
      <div className="head"><h1>{a.name}</h1><span className="sub">{typeName(a.type) === a.name ? "" : typeName(a.type) + ", "}{fDay(a.date)}{g?.start_time ? ", " + fClock(g.start_time) : ""}</span></div>
      <div className="field run runlead">
        <div className="txt">
          <div className="f-head"><h2>{run ? "Distance" : "Time"}</h2></div>
          <div className="figure">{run ? <>{a.km ? n2(a.km) : "–"}<small>km</small></> : fDur(a.minutes != null ? a.minutes * 60 : null)}</div>
          {fastest && slowest && splits.length > 2 ? <p className="f-line">Fastest: kilometre {fastest.km} in <b>{fPace(fastest.pace_s_per_km)}</b>. Slowest: kilometre {slowest.km} in {fPace(slowest.pace_s_per_km)}.</p> : null}
          <Facts items={[
            run && ["Time", fDur(a.minutes != null ? a.minutes * 60 : null)],
            run && ["Pace", <>{fPace(pace)}<small>{pace ? " /km" : ""}</small></>],
            ["Avg heart rate", <>{n0(a.avg_hr)} <small>bpm</small></>],
            [<Hint k="strain">Strain</Hint>, n1(w.strain)],
            [<Hint k="trimp">TRIMP</Hint>, n0(a.trimp)]]} />
        </div>
        {s?.route ? <div className="map-box"><Route pts={s.route} /></div> : null}
      </div>
      <section><div className="card runcharts" ref={box}>
        {run ? <>
          <div className="chart-title"><h3>Pace</h3><span className="now">{runPace.length ? fPace(1000 / mean(runPace)!) + " /km" : ""}</span></div>
          <div className="note csub">{paceS.length ? `min/km over 30 s, ${PACE_SRC[s!.pace_source || ""] || ""}${runOnly}` : "No distance samples for this workout."}</div>
          {paceS.length && cfg?.pace ? <Chart id="c-pace" cfg={cfg.pace} /> : null}
        </> : null}
        <div className="chart-title"><h3>Heart rate</h3><span className="now">{hr.length ? n0(mean(hr.map(p => p.v))) + " bpm" : ""}</span></div>
        {hr.length ? (cfg?.hr ? <Chart id="c-whr" cfg={cfg.hr} /> : null) : <div id="c-whr"><div className="empty">No heart-rate samples.</div></div>}
        {cadS.length ? <>
          <div className="chart-title"><h3><Hint k="cadence">Cadence</Hint></h3><span className="now">{runCad.length ? n0(mean(runCad)) + " spm" : ""}</span></div>
          <div className="note csub">steps/min, {CAD_SRC[s!.cadence_source || ""] || ""}{walks.length ? ", running only" : ""}</div>
          {cfg?.cad ? <Chart id="c-cad" cfg={cfg.cad} /> : null}
        </> : null}
      </div></section>
      <section><div className={run ? "grid g3" : "grid g2"}>
        <div className="card"><h3><Hint k="zones">Heart rate zones</Hint></h3>
          <div className="zones">{w.hr_zones.zones.map(z => { const bpm = zoneBpm(z);
            return <div className="row" key={z.zone}><b>{z.zone}</b><span className="note">{bpm ? `${bpm} bpm` : ""}</span>
              <span>{z.pct ? <span className="bar" style={{ display: "block", width: `${z.pct}%` }} /> : null}</span>
              <span>{z.minutes != null ? <>{n1(z.minutes)} <span className="note">min</span></> : "–"}</span></div>; })}</div>
          {a.max_hr != null ? <Kv k="Max HR">{n0(a.max_hr)} bpm</Kv> : null}</div>
        {run ? <><div className="card"><h3>Efficiency</h3>
          <Kv k={<Hint k="drift">Aerobic decoupling</Hint>}>{a.decoupling_pct != null ? sgn(a.decoupling_pct, 1) + "%" : "–"}</Kv>
          <Kv k={<Hint k="ef">Efficiency factor</Hint>}>{n2(a.ef)}</Kv>
          <Kv k={<Hint k="hrr">HR recovery 60 s</Hint>}>{a.hrr60 != null ? n0(a.hrr60) + " bpm" : "–"}</Kv>
          <Kv k={<Hint k="hrr">HR recovery 120 s</Hint>}>{a.hrr120 != null ? n0(a.hrr120) + " bpm" : "–"}</Kv>
          <Kv k={<Hint k="steady">Steady pace</Hint>}>{a.steady == null ? "–" : a.steady ? "yes" : "no"}</Kv>
          <Kv k={<Hint k="split_cv">Split variation</Hint>}>{a.split_cv != null ? n1(a.split_cv) + "%" : "–"}</Kv>
          <Kv k={<Hint k="climb">Climb</Hint>}>{a.climb_m_per_km != null ? n1(a.climb_m_per_km) + " m/km" : "–"}</Kv></div>
        <div className="card"><h3>Running form</h3>
          <Kv k={<Hint k="cadence">Cadence</Hint>}>{mob.avgCadenceStepsPerMinute ? mob.avgCadenceStepsPerMinute + " spm" : "–"}</Kv>
          <Kv k={<Hint k="stride">Stride</Hint>}>{mob.avgStrideLengthMillimeters ? n0(mob.avgStrideLengthMillimeters / 10) + " cm" : "–"}</Kv>
          <Kv k={<Hint k="vert_osc">Vertical oscillation</Hint>}>{mob.avgVerticalOscillationMillimeters ? n1(mob.avgVerticalOscillationMillimeters / 10) + " cm" : "–"}</Kv>
          <Kv k={<Hint k="vert_ratio">Vertical ratio</Hint>}>{mob.avgVerticalRatio ? n1(mob.avgVerticalRatio) + "%" : "–"}</Kv>
          <Kv k={<Hint k="gct">Ground contact</Hint>}>{mob.avgGroundContactTimeDuration ? n0(parseFloat(mob.avgGroundContactTimeDuration) * 1000) + " ms" : "–"}</Kv>
          <Kv k="Elevation gain">{ms.elevationGainMillimeters ? n0(ms.elevationGainMillimeters / 1000) + " m" : "–"}</Kv>
          <Kv k="Calories">{n0(g?.calories)}</Kv><Kv k="Steps">{n0(g?.steps)}</Kv></div></>
        : <div className="card"><h3>Workout</h3>
          <Kv k="Start – end">{g?.start_time ? `${fClock(g.start_time)}–${fClock(g.end_time)}` : "–"}</Kv>
          {paused != null && paused >= 30 ? <Kv k="Paused">{fDur(paused)}</Kv> : null}
          <Kv k="Calories">{g?.calories != null ? n0(g.calories) + " kcal" : "–"}</Kv>
          <Kv k={<Hint k="azm">Active Zone Minutes</Hint>}>{ms.activeZoneMinutes ?? "–"}</Kv>
          {g?.steps ? <Kv k="Steps">{n0(g.steps)}</Kv> : null}
          {a.km ? <Kv k="Distance">{n2(a.km)} km</Kv> : null}
          {ms.elevationGainMillimeters ? <Kv k="Elevation gain">{n0(ms.elevationGainMillimeters / 1000)} m</Kv> : null}</div>}
      </div></section>
      {splits.length ? <section><h2>Kilometre by kilometre</h2><div className="card"><div className="splits">
        {splits.map(k => <div key={k.km} className={"row" + (k === fastest && splits.length > 1 ? " fast" : "")}><span>{k.km}</span>
          <span className="bar" style={{ width: `${speedW(k.pace_s_per_km)}%` }} /><span>{fPace(k.pace_s_per_km)} <span className="note">/km</span></span>
          {splitHr ? <span>{n0(k.avg_hr)} <span className="note">bpm</span></span> : <span />}</div>)}
      </div><p className="note">Longer bar: faster.</p></div></section> : null}
      {a.notes || runAnns.length ? <section><h2>Notes</h2>{a.notes ? <p>{a.notes}</p> : null}
        {runAnns.map(x => <p key={x.id} className="note">{x.kind} ({x.status}): {x.note || ""}</p>)}</section> : null}
    </>
  );
}
