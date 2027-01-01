// Long-term: Healthspan age, VO2 max, weight, monthly averages, events
// (annotations you can add, confirm and delete), ECGs and assessments.
// #/longterm/vo2max and #/longterm/healthspan open the VO2 max and Healthspan
// age histories.

import { useEffect, useMemo, useState, type FormEvent } from "react";
import { get, send } from "../api/client";
import type { AnnotationResult, Ecg, LongtermResponse, Meta } from "../api/types";
import { Paged, Table } from "../components/bits";
import type { ChartConfig } from "../lib/charts.js";
import { Chart } from "../components/Chart";
import { AgeScale, Factors } from "../components/fields";
import { Hint } from "../components/Hint";
import { PushSetup } from "../components/PushSetup";
import { LogoutButton } from "../auth";
import { followRun, refresh } from "../sync";
import { addDays, byKey, dateList, eventName, fClock, fDay, fMonth, fShort, isEvent, n0, n1, shades, today } from "../lib/format";
import { rangeDates, useUi, type Ui } from "../ui";

const MONTHLY: [string, string, (v: number) => string][] = [["recovery", "Recovery %", n0], ["hrv_ms", "HRV ms", n1], ["rhr", "Resting HR", n1],
  ["sleep_h", "Sleep h", n1], ["nap_min", "Naps min / day", n0], ["sleep_performance", "Sleep Performance", n0], ["strain", "Strain", n1], ["steps", "Steps / day", n0],
  ["vo2max", "VO2 max", n1], ["weight", "Weight kg", n1]];
const MONTHLY_HINT: Record<string, string> = { nap_min: "naps", recovery: "recovery", hrv_ms: "hrv", rhr: "rhr", sleep_performance: "sleep_perf", strain: "strain", vo2max: "vo2max" };
export const VN: Record<string, string> = { all: "All days", excl_illness: "Without illness", last30: "Last 30 days", last30_excl_illness: "Last 30, without illness" };
export const lower = (s: string | null | undefined) => (s || "").replace(/_/g, " ").toLowerCase();

export async function loadLongterm(args: string[], _q: URLSearchParams, ui: Ui) {
  if (args[0] === "vo2max" || args[0] === "healthspan") {
    // the history screens are their own download, fetched together with the data
    const [{ Vo2, HsHistory }, lt] = await Promise.all([import("./History"), get<LongtermResponse>("/longterm")]);
    const History = args[0] === "vo2max" ? Vo2 : HsHistory;
    return <History lt={lt} range={rangeDates(ui)} />;
  }
  // annotation kinds come from the backend's fixed list
  const [lt, m] = await Promise.all([get<LongtermResponse>("/longterm"), get<Meta>("/meta").catch(() => null)]);
  return <Longterm lt={lt} kinds={(m?.annotation.kinds || ["note"]).filter(k => isEvent({ kind: k }))} />;
}

function Longterm({ lt, kinds }: { lt: LongtermResponse; kinds: string[] }) {
  const [ui, setUi] = useUi();
  const [ecg, setEcg] = useState<string | null>(null);
  const [msg, setMsg] = useState("");
  const hs = lt.healthspan, variants = Object.keys(hs.variants);
  const v = variants.includes(ui.hsVariant) ? ui.hsVariant : variants[0];
  const rows = hs.variants[v] || [];
  const age = rows.find(r => r.metric === "healthspan_age"), poa = rows.find(r => r.metric === "pace_of_aging");
  const monthN: Record<string, number> = {};
  Object.values(lt.monthly).flat().forEach(r => { monthN[r.month] = Math.max(monthN[r.month] || 0, r.n); });
  const months = Object.keys(monthN).filter(m => monthN[m] >= 3).sort();   // drop months with a stray day or two
  const vo2 = lt.vo2max, wt = lt.weight;

  const cfg = useMemo(() => {
    const vx = vo2.map(r => r.date), rv = byKey(lt.run_vo2max);
    const target = rows.find(r => r.metric === "vo2max")?.referent;
    const wx = wt.length ? dateList(wt[0].date, today()) : [];
    const wm = byKey(wt);
    return {
      vo2: { x: vx, height: 180, xfmt: fShort, tipx: fDay, shades: shades(lt.annotations),
        refs: target ? [{ y: +target, label: "target " + target }] : [],
        series: [{ name: "Google", type: "line" as const, noDots: true, data: vo2.map(r => r.vo2_max), fmt: n1 },
          { name: "Run", type: "dot" as const, color: "var(--ink-2)", r: 3, data: vx.map(d => rv[d]?.vo2max ?? null), fmt: n1 }] },
      wt: { x: wx, height: 180, xfmt: fShort, tipx: fDay,
        series: [{ name: "kg", type: "line" as const, connect: true, noDots: true, color: "var(--ink-3)", data: wx.map(d => wm[d]?.weight_kg ?? null), noTip: true },
          { name: "kg", type: "dot" as const, r: 3.5, data: wx.map(d => wm[d]?.weight_kg ?? null), fmt: n1 }] },
    };
  }, [lt, v]);   // eslint-disable-line react-hooks/exhaustive-deps

  const act = async (action: "confirm" | "reject" | "delete", id: number) => {
    if (action === "delete" && !confirm("Delete this event?")) return;
    const r = action === "delete" ? await send<AnnotationResult>("DELETE", `/annotations/${id}`) : await send<AnnotationResult>("POST", `/annotations/${id}/${action}`);
    if (r.recompute) followRun(r.recompute);
    refresh();
  };
  const add = async (e: FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    const f = Object.fromEntries(new FormData(e.currentTarget)) as Record<string, string>;
    const body: Record<string, unknown> = { kind: f.kind, start: f.start, end: f.end || null, note: f.note || null, status: "confirmed", source: "user" };
    if (f.kind === "alcohol") { body.end = addDays(f.start, 1); body.target = "night:" + addDays(f.start, 1); }
    try {
      const r = await send<AnnotationResult>("POST", "/annotations", body);
      if (r.recompute) followRun(r.recompute);
      refresh();
    } catch (err) { setMsg((err as Error).message); }
  };

  return (
    <>
      <div className="head"><h1>Long-term</h1></div>
      <div className="field age">
        <a className="f-open" href="#/longterm/healthspan" style={{ textDecoration: "none" }}>
          <div className="f-head"><h2><Hint k="healthspan">Healthspan age</Hint></h2><span>{(age?.note || "").replace(/(\d{4}-\d\d-\d\d)\.\.(\d{4}-\d\d-\d\d)/, (_, a, b) => `${fShort(a)} – ${fShort(b)}`)}</span></div>
          <div className="figure">{age ? n1(age.value) : "–"}</div>
          {age?.value != null && age.referent != null ? <p className="f-line"><b>{n1(Math.abs(age.value - +age.referent))} years {age.value >= +age.referent ? "older" : "younger"}</b> than you are.
            {poa?.value != null ? <> <Hint k="pace_of_aging">Pace of aging</Hint> <b>{n1(poa.value).replace("-", "−")}×</b>, {poa.note}.</> : null}</p> : null}
        </a>
        {age?.value != null && age.referent != null ? <div style={{ marginTop: 22 }}><AgeScale age={age.value} actual={+age.referent} /></div> : null}
        <h3 style={{ margin: "26px 0 6px" }}>What moves it</h3>
        <Factors rows={rows} />
        <div className="seg" id="hsv" style={{ marginTop: 22, alignSelf: "flex-start" }}>
          {variants.map(x => <button key={x} className={x === v ? "on" : ""} aria-pressed={x === v} onClick={() => setUi({ hsVariant: x })}>{VN[x] || x}</button>)}
        </div>
        <p className="note">Computed {fDay(hs.computed_on)}. Averages lag behind today’s values: VO2 max today is {vo2.length ? n1(vo2[vo2.length - 1].vo2_max) : "–"}.</p>
      </div>
      <section><div className="grid g2">
        <a className="card" href="#/longterm/vo2max"><div className="chart-title"><h3><Hint k="vo2max">VO2 max</Hint></h3>
          <span className="note">Line: Google daily. Dots: run estimates. Dashed: target.</span>
          <span className="now">{vo2.length ? n1(vo2[vo2.length - 1].vo2_max) : ""}</span></div><Chart id="c-vo2" cfg={cfg.vo2} /></a>
        <div className="card"><div className="chart-title"><h3>Weight</h3>{lt.height_cm ? <span className="note">height {lt.height_cm} cm</span> : null}
          <span className="now">{wt.length ? n1(wt[wt.length - 1].weight_kg) + " kg" : ""}</span></div><Chart id="c-wt" cfg={cfg.wt} /></div>
      </div></section>
      <section><h2>Monthly averages</h2>
        <Table><tr><th />{months.map(m => <th key={m} className="num">{fMonth(m)}</th>)}</tr>
          {MONTHLY.map(([k, l, f]) => {
            const mm = byKey(lt.monthly[k] || [], "month");
            return <tr key={k}><td>{MONTHLY_HINT[k] ? <Hint k={MONTHLY_HINT[k]}>{l}</Hint> : l}</td>
              {months.map(m => <td key={m} className="num" title={mm[m] ? mm[m].n + " days" : ""}>{mm[m] ? f(mm[m].mean) : ""}</td>)}</tr>;
          })}
        </Table><p className="note">Hover a value for the number of days behind it. Months with only a few days of data are less reliable.</p></section>
      <section><h2>Morning check-in</h2><p className="note">On a morning after a flagged night, a notification asks how you feel and opens the check-in on the Dashboard. At most one a day.</p>
        <div className="card"><PushSetup /></div>
        <div className="logout"><LogoutButton /></div></section>
      <section><h2>Events</h2><p className="note">Context the watch can't know. Confirmed illness and alcohol nights are left out of your baselines (scores recompute automatically).</p>
        <Paged head={<tr><th>Kind</th><th>From</th><th>To</th><th>Status</th><th>Note</th><th /></tr>}
          rows={lt.annotations.some(isEvent) ? lt.annotations.filter(isEvent).map(a => (
            <tr key={a.id}><td>{eventName(a.kind)}</td><td>{fDay(a.start.slice(0, 10))}</td><td>{a.end ? fDay(a.end.slice(0, 10)) : ""}</td><td>{a.status}</td>
              <td style={{ whiteSpace: "normal" }}>{a.note || ""}</td>
              <td>{a.status !== "confirmed" ? <><button className="btn small" onClick={() => act("confirm", a.id)}>Confirm</button> </> : null}
                {a.status === "suggested" ? <><button className="btn small" onClick={() => act("reject", a.id)}>Reject</button> </> : null}
                <button className="btn small" onClick={() => act("delete", a.id)}>Delete</button></td></tr>
          )) : [<tr key="none"><td colSpan={6} className="note">No events.</td></tr>]} />
        <form className="form" id="addev" style={{ marginTop: 12 }} onSubmit={add}>
          <label>Kind<select name="kind">{kinds.map(k => <option key={k} value={k}>{eventName(k)}</option>)}</select></label>
          <label>From<input type="date" name="start" required max={today()} /></label>
          <label>To (optional)<input type="date" name="end" /></label>
          <label>Note<input name="note" placeholder="what happened" /></label>
          <button className="btn primary">Add event</button>
          <span className="note" id="addmsg">{msg}</span>
        </form><p className="note">Alcohol: pick the evening you drank; the night after it is the one left out.</p></section>
      <section><h2>ECG recordings</h2>
        <Paged head={<tr><th>Date</th><th>Time</th><th className="num">Avg HR</th><th>Result</th><th className="num">Length</th></tr>}
          rows={lt.ecg.length ? lt.ecg.map(e => {
            const id = e.reading_id.split("/").pop()!;
            return <tr key={e.reading_id} className="click" data-ecg={id} onClick={() => setEcg(id)}><td>{fDay(e.date)}</td><td>{fClock(e.start_time)}</td>
              <td className="num">{e.avg_bpm}</td><td>{lower(e.classification)}</td><td className="num">{n0(e.duration_sec)} s</td></tr>;
          }) : [<tr key="none"><td colSpan={5} className="note">No ECGs.</td></tr>]} />
        <div id="ecg" style={{ marginTop: 12 }}>{ecg ? <EcgStrips key={ecg} id={ecg} /> : null}</div></section>
      {lt.assessments.length ? <section><h2>Google assessments</h2><p className="note">From Takeout.</p>
        <Paged head={<tr><th>Date</th><th>Assessment</th><th>Result</th></tr>}
          rows={lt.assessments.map((a, i) => <tr key={i}><td>{fDay(a.date)}</td><td>{a.kind.replace(/_/g, " ")}</td><td>{lower(a.classification)}</td></tr>)} />
      </section> : null}
    </>
  );
}

function EcgStrips({ id }: { id: string }) {
  const [e, setE] = useState<Ecg | null>(null);
  useEffect(() => { get<Ecg>(`/ecg/${id}`).then(setE); }, [id]);
  const strips = useMemo(() => {
    if (!e) return [];
    const hz = e.sampling_hz || 250, wf = e.waveform, per = hz * 10;
    const lo = Math.min(...wf), hi = Math.max(...wf), out: ChartConfig<number>[] = [];
    for (let i = 0; i < wf.length; i += per) {
      const s = wf.slice(i, i + per), k = out.length;
      out.push({ x: s.map((_, j) => k * 10 + j / hz), numeric: true, height: 110, y: { min: lo, max: hi, ticks: [], fmt: () => "" },
        xfmt: (v: number) => v.toFixed(0) + " s", series: [{ name: "", type: "line" as const, width: 1, data: s, noTip: true }] });
    }
    return out;
  }, [e]);
  if (!e) return <div className="note">Loading…</div>;
  return (
    <div className="card"><h3>ECG {fDay(e.date)} {fClock(e.start_time)} · {e.avg_bpm} bpm · {lower(e.classification)}</h3>
      {strips.map((cfg, i) => <Chart key={i} id={`ecg-${i}`} cfg={cfg} />)}<p className="note">Three 10-second strips, {e.sampling_hz || 250} Hz.</p></div>
  );
}
