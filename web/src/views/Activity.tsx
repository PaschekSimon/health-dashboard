// Activity: steps, zone minutes, active minutes, floors and sitting time over
// the range, one day in detail (#/activity/<date>), weekly totals.

import { useMemo } from "react";
import { get, prefetch } from "../api/client";
import type { ActivityResponse, DayDetail } from "../api/types";
import { DateNav, EventNote, Paged, RangeSeg } from "../components/bits";
import { Chart, ChartBox, Legend } from "../components/Chart";
import { DayHeart, StepFacts } from "../components/fields";
import { Hint } from "../components/Hint";
import { STEP_GOAL, addDays, byKey, fClock, fDay, fHM, fShort, fWeek, mean, mondayOf, n0, n1, pad2, pick, shades, today, xDates } from "../lib/format";
import { rangeDates, type Ui } from "../ui";

export async function loadActivity(args: string[], _q: URLSearchParams, ui: Ui) {
  const [fr, to] = rangeDates(ui);
  const day = args[0] || today();
  const [ac, dd] = await Promise.all([get<ActivityResponse>(`/activity?from=${fr}&to=${to}`), get<DayDetail>(`/day/${day}`)]);
  prefetch(`/day/${addDays(day, -1)}`, ...(day < today() ? [`/day/${addDays(day, 1)}`] : []));
  return <Activity fr={fr} to={to} day={day} ac={ac} dd={dd} />;
}

interface Week { days: number; steps: number; azm: number; active: number; km: number; floors: number }

function Activity({ fr, to, day, ac, dd }: { fr: string; to: string; day: string; ac: ActivityResponse; dd: DayDetail }) {
  const go = (d: string) => { location.hash = `#/activity/${d}`; };
  // weekly totals
  const weeks: Record<string, Week> = {};
  for (const r of ac.days) {
    const w = weeks[mondayOf(r.date)] = weeks[mondayOf(r.date)] || { days: 0, steps: 0, azm: 0, active: 0, km: 0, floors: 0 };
    w.days++; w.steps += r.steps || 0; w.azm += r.azm || 0; w.active += r.active_min || 0; w.km += r.distance_km || 0; w.floors += r.floors || 0;
  }
  const wk = Object.entries(weeks).sort().reverse();
  const avg = mean(ac.days.filter(r => r.date < today()).map(r => r.steps));
  const dsum = dd.steps_by_hour.reduce((s, h) => s + h.steps, 0);
  const bpm = dd.hr_5min.map(p => p.bpm).filter(v => v != null);
  const hrNow = bpm.length ? `${n0(Math.min(...bpm))}–${n0(Math.max(...dd.hr_5min.map(p => p.max ?? p.bpm).filter(v => v != null)))} bpm` : "";

  const dayRow = ac.days.find(r => r.date === day), left = STEP_GOAL - (dayRow?.steps ?? dsum);
  const vsGoal = left > 0 ? `${n0(left)} short of your ${n0(STEP_GOAL)} goal` : `past your ${n0(STEP_GOAL)} goal`;

  // the range charts depend only on the range; the day charts only on the day
  const range = useMemo(() => {
    const map = byKey(ac.days), xs = xDates(fr, to, ac.days), sh = shades(ac.annotations);
    const base = { x: xs, xfmt: fShort, tipx: fDay, shades: sh };
    return {
      xs,
      steps: { ...base, height: 190, refs: [{ y: STEP_GOAL, label: "8,000" }], selected: xs.indexOf(day) >= 0 ? xs.indexOf(day) : null,
        series: [{ name: "Steps", type: "bar" as const, data: pick(xs, map, r => r.steps), fmt: n0 }], onClick: (i: number) => go(xs[i]) },
      azm: { ...base, height: 160, series: [
        { name: "Fat burn", type: "bar" as const, stack: "a", color: "var(--ink-3)", data: pick(xs, map, r => r.azm_fat_burn), fmt: n0 },
        { name: "Cardio ×2", type: "bar" as const, stack: "a", color: "var(--ink-2)", data: pick(xs, map, r => r.azm_cardio != null ? r.azm_cardio * 2 : null), fmt: n0 },
        { name: "Peak ×2", type: "bar" as const, stack: "a", color: "var(--ink)", data: pick(xs, map, r => r.azm_peak != null ? r.azm_peak * 2 : null), fmt: n0 }] },
      act: { ...base, height: 160, series: [
        { name: "Light", type: "bar" as const, stack: "a", color: "var(--ink-3)", data: pick(xs, map, r => r.active_light), fmt: n0 },
        { name: "Moderate", type: "bar" as const, stack: "a", color: "var(--ink-2)", data: pick(xs, map, r => r.active_moderate), fmt: n0 },
        { name: "Vigorous", type: "bar" as const, stack: "a", color: "var(--ink)", data: pick(xs, map, r => r.active_vigorous), fmt: n0 }] },
      floors: { ...base, height: 140, series: [{ name: "Floors", type: "bar" as const, data: pick(xs, map, r => r.floors), fmt: n0 }] },
      sed: { ...base, height: 140, series: [{ name: "Sitting", type: "bar" as const, color: "var(--ink-2)",
        data: pick(xs, map, r => r.sedentary_min != null ? r.sedentary_min / 60 : null), fmt: (v: number | null) => fHM(v != null ? v * 60 : null) }] },
    };
  }, [ac, fr, to, day]);   // eslint-disable-line react-hooks/exhaustive-deps

  const dayCharts = useMemo(() => {
    return {
      hours: { x: dd.steps_by_hour.map(h => h.hour), height: 226, xfmt: (h: number) => pad2(h), tipx: (h: number) => `${pad2(h)}:00–${pad2(h + 1)}:00`,
        series: [{ name: "Steps", type: "bar" as const, data: dd.steps_by_hour.map(h => h.steps), fmt: n0 }] },
    };
  }, [dd, day]);

  return (
    <>
      <div className="head"><h1>Activity</h1><DateNav day={day} go={go} onToday={() => go(today())} /></div>
      <div className="field day">
        <div className="f-head"><h2>{day === today() ? `Today, ${fDay(day)}` : fDay(day)}</h2>
          <span>{dd.sleep ? `Slept ${fClock(dd.sleep.start_time)} – ${fClock(dd.sleep.end_time)}` : ""}{(dd.naps ?? []).map(n => `, nap ${fClock(n.start_time)} – ${fClock(n.end_time)}`).join("")}</span></div>
        <div className="figure">{n0(dayRow?.steps ?? dsum)}<small>steps</small></div>
        <p className="f-line">{vsGoal}{dd.workouts.length ? <>. {dd.workouts.map((w, i) => <span key={w.id}>{i ? ", " : ""}<a href={`#/training/w/${w.id}`}><b>{w.name}</b></a></span>)}</> : null}</p>
        <div className="grid g2 daycharts">
          <div><div className="chart-title"><h3>Heart rate</h3><span className="now">{hrNow}</span><span className="note">5-minute averages; pale line: highest. Shaded: asleep.</span></div>
            <DayHeart dd={dd} day={day} height={190} /></div>
          <div><div className="chart-title"><h3>Steps per hour</h3></div><Chart id="c-hours" cfg={dayCharts.hours} /></div>
        </div>
        {dayRow && (dayRow.distance_km != null || dayRow.floors != null) ? <div style={{ marginTop: 20 }}><StepFacts km={dayRow.distance_km} floors={dayRow.floors} /></div> : null}
      </div>
      <section><div className="head"><h2>Over time</h2><RangeSeg /></div>
        <div className="card"><div className="chart-title"><h3>Steps</h3><span className="now">{n0(avg)}<small className="note"> a day</small></span><span className="note">Pick a day to see it above. </span><EventNote anns={ac.annotations} fr={fr} to={to} /></div>
          <Chart id="c-steps" cfg={range.steps} /></div>
        <div className="grid g2" style={{ marginTop: "var(--gap)" }}>
        <div className="card"><div className="chart-title"><h3><Hint k="azm">Active Zone Minutes</Hint></h3></div>
          <Legend items={[["Fat burn", "var(--ink-3)"], ["Cardio", "var(--ink-2)"], ["Peak", "var(--ink)"]]} /><Chart id="c-azm" cfg={range.azm} /></div>
        <div className="card"><div className="chart-title"><h3><Hint k="active_min">Active minutes</Hint></h3></div>
          <Legend items={[["Light", "var(--ink-3)"], ["Moderate", "var(--ink-2)"], ["Vigorous", "var(--ink)"]]} /><Chart id="c-act" cfg={range.act} /></div>
        <ChartBox id="c-sed" title={<Hint k="sedentary">Sitting time</Hint>} cfg={range.sed} />
        <ChartBox id="c-floors" title="Floors" cfg={range.floors} />
      </div></section>
      <section><h2>Weeks</h2>
        <Paged head={<tr><th>Week</th><th className="num">Steps / day</th><th className="num"><Hint k="azm">AZM</Hint></th><th className="num"><Hint k="active_min">Active min</Hint></th><th className="num">km</th><th className="num">Floors</th></tr>}
          rows={wk.map(([m, w]) => (
            <tr key={m}><td>{fWeek(m)}</td><td className="num">{n0(w.steps / w.days)}</td><td className="num">{n0(w.azm)}</td><td className="num">{n0(w.active)}</td><td className="num">{n1(w.km)}</td><td className="num">{n0(w.floors)}</td></tr>
          ))} />
      </section>
    </>
  );
}
