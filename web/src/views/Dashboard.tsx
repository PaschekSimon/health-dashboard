// Today: how last night was, how the day is going, what is behind Recovery,
// the last run and the healthspan age. #/dashboard/<date>, today by default.

import { get, prefetch } from "../api/client";
import type { ActivityResponse, DashboardResponse, DayDetail, ExplainSleep, LongtermResponse, RunsResponse, WorkoutSeries } from "../api/types";
import { DateNav } from "../components/bits";
import { Checkin } from "../components/Checkin";
import { AgeScale, DayHeart, Facts, HS, NightField, RunField, Scale, Signals, StepFacts, hsParts } from "../components/fields";
import { Hint } from "../components/Hint";
import { STEP_GOAL, addDays, daysAgo, eventName, fDay, fHM, isEvent, mondayOf, n0, n1, pct, sgn, today } from "../lib/format";
import type { Ui } from "../ui";

const ZN: Record<string, string> = { rhr: "resting HR", ln_rmssd: "HRV", nrem_hr: "non-REM HR", breathing: "breathing rate",
  skin_temp: "skin temperature", sleep_min: "sleep time", steps: "steps" };

const TONE: Record<string, string | undefined> = { green: "good", yellow: "mid", red: "bad" };

const quiet = <T,>(p: Promise<T>) => p.catch(() => null);   // a missing extra leaves its panel out, not the page

export async function loadDashboard(args: string[], _q: URLSearchParams, ui: Ui) {
  const d = args[0] || today();
  const runsPath = `/runs?from=${addDays(today(), -365)}&to=${today()}`;
  const mon = mondayOf(d);
  const lastRun = quiet(get<RunsResponse>(runsPath)).then(async rs => {
    const run = rs?.runs.filter(r => r.type === "RUNNING" && r.date <= d).pop() ?? null;
    // the run's own card only in its week; after that the week's card takes the place
    return { run, series: run && run.date >= mon ? await quiet(get<WorkoutSeries>(`/workout-series/${run.id}`)) : null };
  });
  const week = Promise.all([quiet(get<ActivityResponse>(`/activity?from=${mon}&to=${d}`)),
    quiet(get<RunsResponse>(`/runs?from=${mon}&to=${d}&all_types=true`))]).then(([ac, rs]) => ({ days: ac?.days ?? [], workouts: rs?.runs ?? [] }));
  const [dash, night, day, run, lt, wk] = await Promise.all([get<DashboardResponse>(`/dashboard?date=${d}`),
    quiet(get<ExplainSleep>(`/explain/sleep?date=${d}`)), quiet(get<DayDetail>(`/day/${d}`)), lastRun, quiet(get<LongtermResponse>("/longterm")), week]);
  const near = [addDays(d, -1), ...(d < today() ? [addDays(d, 1)] : [])];
  prefetch(...near.flatMap(x => [`/dashboard?date=${x}`, `/explain/sleep?date=${x}`, `/day/${x}`]));
  return <Dashboard d={d} dash={dash} night={night} day={day} run={run} week={wk} lt={lt} variant={ui.hsVariant} />;
}

type Props = { d: string; dash: DashboardResponse; night: ExplainSleep | null; day: DayDetail | null;
  run: { run: RunsResponse["runs"][number] | null; series: WorkoutSeries | null }; week: Week; lt: LongtermResponse | null; variant: string };
type Week = { days: ActivityResponse["days"]; workouts: RunsResponse["runs"] };

function Dashboard({ d, dash, night, day, run, week, lt, variant }: Props) {
  const rec = dash.recovery, sp = dash.sleep.performance, sg = dash.sleep.google;
  const st = dash.strain.today, tgt = dash.strain.target, act = dash.google_daily_activity;
  const rw = dash.running_week, dc = dash.daily_check;
  const isToday = d === today();

  const off = dc ? Object.entries(dc.z).filter(([, v]) => v > 1.5).map(([k]) => ZN[k] || k) : [];
  const warn = dc && dc.warning ? (
    <div className={"warn" + (dc.flag === "AMBER" ? " amber" : "")}>
      <b>{dc.flag === "RED" ? "Several recovery markers are off" : "Some recovery markers are off"}.</b> Worse than your baseline: {off.join(", ") || "several signals"}
      {dc.excluded_event ? " (event night, left out of your baseline)" : ""}. <a href="#/recovery">Details</a>
    </div>
  ) : null;

  // the headline: Recovery and the hours slept, in one sentence
  const asleep = sp?.asleep_min ?? sg?.total_minutes;
  const tone = TONE[rec?.band ?? ""];
  const headline = rec?.recovery != null
    ? <><span className={tone}>{Math.round(rec.recovery)}% recovered</span>{asleep != null ? ` after ${fHM(asleep)} of sleep` : ""}</>
    : asleep != null ? `${fHM(asleep)} of sleep` : isToday ? "Nothing from last night yet" : "No data for this day";

  const s = st?.strain ?? null, whose = isToday ? "today’s" : "the day’s";
  const range = tgt ? `${tgt.low}–${tgt.high}` : "";
  const strainLine = !tgt ? "The target needs a Recovery score." : s == null || s < tgt.low ? `below ${whose} target of ${range}`
    : s <= tgt.high ? `inside ${whose} target of ${range}` : `above ${whose} target of ${range}`;

  const ann = dash.annotations.filter(isEvent);
  return (
    <>
      <div className="head answer">
        <div><h1>{headline}</h1>{rec?.provisional ? <div className="sub" style={{ marginTop: 8 }}>Provisional: baseline still short</div> : null}</div>
        <DateNav day={d} go={x => { location.hash = `#/dashboard/${x}`; }} onToday={() => { location.hash = "#/dashboard"; }} />
      </div>
      {dash.checkin ? <Checkin key={`${dash.checkin.night}-${dash.checkin.mode}-${dash.checkin.answer?.id ?? ""}`} c={dash.checkin} /> : warn}

      <div className="daynight">
        <NightField title={isToday ? "Last night" : "The night before"} night={dash.sleep} explain={night} href={asleep != null ? `#/sleep/${d}` : "#/sleep"} />
        <a className="field day" href={`#/activity/${d}`}>
          <div className="f-head"><h2>{isToday ? "Your day so far" : "The day"}</h2></div>
          <div className="figure">{n1(s)}<small><Hint k="strain">Strain</Hint></small></div>
          <p className="f-line">{strainLine}{tgt ? <>, <Hint k="strain_target">{tgt.label}</Hint></> : null}</p>
          <Scale value={s} max={21} target={tgt} />
          {day?.hr_5min.length ? <><p className="note">Heart rate</p><DayHeart dd={day} day={d} fromWake height={150} /></> : null}
          <div className="f-foot" style={{ paddingTop: 16 }}><StepFacts steps={dash.steps} km={act?.distance_km} floors={act?.floors} /></div>
        </a>
      </div>

      <div className="home">
        <a className="card" href="#/recovery">
          <div className="f-head"><h2>Behind your <Hint k="recovery">Recovery</Hint></h2></div>
          {rec ? <Signals rows={[
            { key: "hrv", label: <Hint k="hrv">HRV</Hint>, value: <>{n0(rec.google_rmssd ?? rec.hrv_ms)} <small>ms</small></>, z: rec.z_hrv },
            { key: "rhr", label: <Hint k="rhr">Resting HR</Hint>, value: <>{n0(rec.rhr)} <small>bpm</small></>, z: rec.z_rhr },
            { key: "sleep", label: <Hint k="sleep_perf">Sleep</Hint>, value: pct(rec.sleep_performance), z: rec.z_sleep },
            { key: "resp", label: <Hint k="breathing">Breathing</Hint>, value: <>{n1(rec.breathing)} <small>/min</small></>, z: rec.z_resp }]} noKey />
            : <p className="note">No score for this day yet.</p>}
        </a>
        {run.run && run.run.date >= mondayOf(d) ? <RunField run={run.run} series={run.series} foot={<>{isToday ? "This week" : "That week"}: {rw.runs} {rw.runs === 1 ? "run" : "runs"}{rw.runs ? <>, {n1(rw.km)} km in {fHM(rw.minutes)}{rw.easy_pct != null ? <>, {pct(rw.easy_pct)} <Hint k="easy">easy</Hint></> : null}</> : null}</>} />
          : <WeekField d={d} week={week} lastRun={run.run} />}
        {lt ? <Age lt={lt} d={d} variant={variant} /> : null}
      </div>

      {ann.length ? <p className="note">Events: {ann.map(a => `${eventName(a.kind)}${a.note ? ", " + a.note : ""}`).join("; ")}</p> : null}
    </>
  );
}

// In place of the last run once its week is over: the week's training so far,
// Active Zone Minutes against the weekly 150 and the workouts done.
const AZM_WEEK = 150;

function WeekField({ d, week, lastRun }: { d: string; week: Week; lastRun: RunsResponse["runs"][number] | null }) {
  const isToday = d === today();
  const azm = week.days.reduce((a, r) => a + (r.azm ?? 0), 0);
  const stepDays = week.days.filter(r => r.steps != null && (r.date < today() || week.days.length === 1));
  const steps = stepDays.length ? stepDays.reduce((a, r) => a + (r.steps ?? 0), 0) / stepDays.length : null;
  const left = Math.max(0, AZM_WEEK - azm), daysLeft = 7 - week.days.length + 1;
  const line = azm >= AZM_WEEK ? "the weekly 150 reached" : `${n0(left)} to go for the weekly 150` + (daysLeft > 1 ? `, about ${n0(left / daysLeft)} a day` : "");
  const w = week.workouts;
  return (
    <a className="field run" href={`#/activity/${d}`}>
      <div className="f-head"><h2>{isToday ? "This week" : "That week"}</h2><span>since {fDay(mondayOf(d))}</span></div>
      <div className="figure">{n0(azm)}<small><Hint k="azm">Active Zone Minutes</Hint></small></div>
      <p className="f-line">{line}</p>
      <Scale value={Math.min(azm, AZM_WEEK * 1.4)} max={AZM_WEEK * 1.4} target={{ low: AZM_WEEK, high: AZM_WEEK * 1.4 }} />
      <div style={{ marginTop: 10 }}><Facts items={[
        ["Workouts", w.length ? <>{w.length} <small>{[...new Set(w.map(x => x.name))].join(", ")}</small></> : "none yet"],
        steps != null && ["Steps", <>{n0(steps)} <small>a day, goal {n0(STEP_GOAL)}</small></>]]} /></div>
      <div className="f-foot">{lastRun ? <>Last run {fDay(lastRun.date)}, {daysAgo(lastRun.date)}{lastRun.km ? `, ${n1(lastRun.km)} km` : ""}</> : "No runs recorded yet."}</div>
    </a>
  );
}

function Age({ lt, d, variant }: { lt: LongtermResponse; d: string; variant: string }) {
  const hs = lt.healthspan, v = hs.variants[variant] ? variant : Object.keys(hs.variants)[0];
  const rows = hs.variants[v] || [], now = rows.find(r => r.metric === "healthspan_age");
  const then = d < today() ? hs.history.filter(r => r.variant === v && r.value != null && r.computed_on <= d).pop()?.value : now?.value;
  if (then == null || now?.referent == null) return null;
  const actual = +now.referent, diff = then - actual;
  // the factors are only known for today's figure
  const adds = d < today() ? [] : hsParts(rows).filter(r => (r.years_adjusted ?? 0) >= 0.05).slice(0, 3);
  return (
    <a className="field age" href="#/longterm">
      <div className="f-head"><h2><Hint k="healthspan">Healthspan age</Hint></h2></div>
      <div className="cols2">
        <div><div className="figure">{n1(then)}</div>
          <p className="f-line">{Math.abs(diff) < 0.05 ? "the same as your actual age" : <><b>{n1(Math.abs(diff))} years {diff > 0 ? "older" : "younger"}</b> than you are</>}</p></div>
        <AgeScale age={then} actual={actual} />
      </div>
      {adds.length ? <p className="f-line" style={{ marginTop: 18, maxWidth: "none" }}>Adding the most: {adds.map((r, i) => <span key={r.metric}>{i ? ", " : ""}{HS[r.metric]} <b>{sgn(r.years_adjusted, 1)}</b></span>)}</p> : null}
    </a>
  );
}
