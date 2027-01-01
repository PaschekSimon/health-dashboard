// Recovery: the daily score, the signals behind it against your normal range,
// and every night in a table. Click a day for its breakdown.

import { useEffect, useMemo, useRef, useState, type ReactElement } from "react";
import { get } from "../api/client";
import type { ExplainRecovery, RecoveryDay, RecoveryResponse, TrendPoint, TrendResponse } from "../api/types";
import { BandDot, EventNote, Kv, Paged, RangeSeg } from "../components/bits";
import { Chart, ChartBox } from "../components/Chart";
import { Signals } from "../components/fields";
import { Hint } from "../components/Hint";
import { COLORS, addDays, byKey, fDay, fShort, mean, n0, n1, pct, pick, sd, sgn, shades, xDates } from "../lib/format";
import { rangeDates, type Ui } from "../ui";

export async function loadRecovery(_args: string[], _q: URLSearchParams, ui: Ui) {
  const [fr, to] = rangeDates(ui);
  const base = addDays(to, -59) < fr ? addDays(to, -59) : fr;   // 60 days for the normal ranges
  const [rec, nrem] = await Promise.all([get<RecoveryResponse>(`/recovery?from=${base}&to=${to}`),
    get<TrendResponse>(`/trend/nrem_hr?from=${base}&to=${to}`)]);
  return <Recovery fr={fr} to={to} rec={rec} nrem={nrem} />;
}

type Row = RecoveryDay | TrendPoint;
type Sig = [key: string, title: ReactElement, f: (r: Row) => number | null | undefined, unit: string, sub: string, src: Row[]];

// normal = last 30 days with a value and no event, mean ± 1 SD
const normal = (rows: Row[], f: Sig[2]) => {
  const v = rows.filter(r => !(r.annotation_ids || []).length).slice(-30).map(f).filter((x): x is number => x != null);
  const m = mean(v), s = sd(v);
  return m == null || s == null ? null : { lo: m - s, hi: m + s, m };
};

const WORD: Record<string, string | undefined> = { green: "Well recovered", yellow: "Partly recovered", red: "Under strain" };
const HRV_SRC: Record<string, string> = { google_night: "Google night average", last_deep: "last deep-sleep phase",
  deep_median: "median of deep sleep", sleep_median: "median of sleep" };

function Recovery({ fr, to, rec, nrem }: { fr: string; to: string; rec: RecoveryResponse; nrem: TrendResponse }) {
  const [day, setDay] = useState<{ d: string; n: number } | null>(null);
  const box = useRef<HTMLDivElement>(null);
  const show = (d: string) => setDay(x => ({ d, n: (x?.n ?? 0) + 1 }));
  useEffect(() => { if (day) box.current?.scrollIntoView({ block: "nearest", behavior: matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth" }); }, [day]);

  const all = rec.days, shown = all.filter(r => r.date >= fr);
  const last = shown[shown.length - 1];
  const chosen = shown.find(r => r.date === day?.d) ?? last;
  const sig: Sig[] = [
    ["hrv", <Hint k="hrv">HRV</Hint>, r => (r as RecoveryDay).google_rmssd ?? (r as RecoveryDay).hrv_ms, "ms", "dashed: deep-sleep HRV", all],
    ["rhr", <Hint k="rhr">Resting heart rate</Hint>, r => (r as RecoveryDay).rhr, "bpm", "", all],
    ["nrem", <Hint k="nrem_hr">Non-REM heart rate</Hint>, r => (r as TrendPoint).value, "bpm", "", nrem.points],
    ["resp", <Hint k="breathing">Breathing rate</Hint>, r => (r as RecoveryDay).breathing, "/min", "", all],
    ["spo2", <Hint k="spo2">SpO2</Hint>, r => (r as RecoveryDay).spo2, "%", "", all],
    ["skin", <Hint k="skin_temp">Skin temperature</Hint>, r => (r as RecoveryDay).skin_rel, "°C", "", all],
  ];

  const charts = useMemo(() => {
    const map = byKey(all), nmap = byKey(nrem.points);
    const xs = xDates(fr, to, shown);
    const sh = shades(rec.annotations);
    const recCfg = {
      x: xs, height: 210, selected: chosen && xs.includes(chosen.date) ? xs.indexOf(chosen.date) : null, y: { min: 0, max: 100, ticks: [0, 33, 66, 100], fmt: (v: number) => v + "%" }, shades: sh, xfmt: fShort, tipx: fDay,
      series: [{ name: "Recovery", type: "bar" as const, data: pick(xs, map, r => r.recovery), colors: xs.map(d => map[d]?.band ? COLORS[map[d].band!] : null), fmt: pct }],
      onClick: (i: number) => { if (map[xs[i]]) show(xs[i]); },
    };
    const sigCfg = Object.fromEntries(sig.map(([k, , f, u, , src]) => {
      const m: Record<string, Row> = k === "nrem" ? nmap : map;
      return [k, {
        x: xs, height: 140, band: normal(src, f), shades: sh, xfmt: fShort, tipx: fDay,
        series: [{ name: k === "hrv" ? "Google" : u, type: "line" as const, data: pick(xs, m, f), fmt: k === "skin" ? ((v: number | null) => sgn(v)) : n1 },
          ...(k === "hrv" ? [{ name: "Deep sleep", type: "line" as const, dash: true, noDots: true, color: "var(--ink-2)", data: pick(xs, map, r => r.deep_hrv_ms), fmt: n1 }] : [])],
      }];
    }));
    return { recCfg, sigCfg };
  }, [rec, nrem, fr, to, chosen?.date]);   // eslint-disable-line react-hooks/exhaustive-deps

  const rows = shown.slice().reverse();
  return (
    <>
      <div className="head"><h1>Recovery</h1></div>
      <div id="explain" ref={box}>{chosen ? <Explain row={chosen} /> : <div className="empty">No Recovery in this range.</div>}</div>
      <section><div className="head"><h2>Over time</h2><RangeSeg /></div>
      <div className="card">
        <div className="chart-title"><h3><Hint k="recovery">Recovery</Hint></h3><span className="note">Pick a day to see what was behind it. </span><EventNote anns={rec.annotations} fr={fr} to={to} /></div>
        <Chart id="c-rec" cfg={charts.recCfg} />
      </div></section>
      <section><h2>Signals against your normal range</h2>
        <p className="note">The band is your normal: mean ± 1 SD of the last 30 nights without illness or alcohol.</p>
        <div className="grid g3">{sig.map(([k, t, f, u, sub, src]) => {
          const lv = src.filter(r => r.date >= fr).slice(-1)[0], v = lv ? f(lv) : null;
          return <ChartBox key={k} id={"c-" + k} title={t} now={v != null ? `${k === "skin" ? sgn(v) : n1(v)} ${u}` : ""} sub={sub} cfg={charts.sigCfg[k]} />;
        })}</div>
      </section>
      <section><h2>Days</h2>
        <Paged head={<tr><th>Night</th><th className="num"><Hint k="recovery">Recovery</Hint></th><th className="num"><Hint k="hrv">HRV</Hint></th>
          <th className="num"><Hint k="deep_hrv">Deep HRV</Hint></th><th className="num"><Hint k="rhr">RHR</Hint></th><th className="num"><Hint k="breathing">Breathing</Hint></th>
          <th className="num"><Hint k="spo2">SpO2</Hint></th><th className="num"><Hint k="skin_temp">Skin °C</Hint></th><th className="num"><Hint k="sleep_perf">Sleep perf.</Hint></th>
          <th><Hint k="check">Check</Hint></th><th><Hint k="hrv_status">HRV status</Hint></th></tr>}
          rows={rows.map(r => (
            <tr key={r.date} className={"click" + (r.date === chosen?.date ? " sel" : "")} data-d={r.date} onClick={() => show(r.date)}>
              <td>{fDay(r.date)}</td><td className="num"><BandDot band={r.band} />{pct(r.recovery)}</td><td className="num">{n1(r.google_rmssd ?? r.hrv_ms)}</td>
              <td className="num">{n1(r.deep_hrv_ms)}</td><td className="num">{n0(r.rhr)}</td><td className="num">{n1(r.breathing)}</td><td className="num">{n1(r.spo2)}</td>
              <td className="num">{sgn(r.skin_rel)}</td><td className="num">{pct(r.sleep_performance)}</td><td>{r.daily_check_flag || ""}</td><td>{r.hrv_status || ""}</td>
            </tr>
          ))} />
      </section>
    </>
  );
}

// one day's Recovery and the signals behind it; the row is there at once, the
// weights follow from /explain and the last ones stay until then
function Explain({ row }: { row: RecoveryDay }) {
  const [e, setE] = useState<ExplainRecovery | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const date = row.date;
  useEffect(() => {
    let on = true;
    setErr(null);
    get<ExplainRecovery>(`/explain/recovery?date=${date}`).then(x => { if (on) setE(x); }, x => { if (on) setErr(x.message); });
    return () => { on = false; };
  }, [date]);
  const x = e?.date === date && !e.error ? e : null, raw = x?.raw || {};
  const num = (k: string) => { const v = raw[k]; return typeof v === "number" ? v : null; };
  const part = (k: string, z: number | null | undefined) => {
    const c = x?.components?.[k];
    return { z: c?.z ?? z, extra: c?.contribution != null ? sgn(c.contribution) : "–" };
  };
  const word = WORD[row.band ?? ""];
  return (
    <div className={`field rec ${row.band ?? ""}`}>
      <div className="grid lead2">
        <div>
          <div className="f-head"><h2>{fDay(date)}</h2></div>
          <Signals rows={[
            { key: "hrv", label: <Hint k="hrv">HRV</Hint>, value: <>{n0(num("hrv_ms") ?? row.google_rmssd ?? row.hrv_ms)} <small>ms</small></>, ...part("hrv", row.z_hrv) },
            { key: "rhr", label: <Hint k="rhr">Resting HR</Hint>, value: <>{n0(row.rhr)} <small>bpm</small></>, ...part("rhr", row.z_rhr) },
            { key: "sleep", label: <Hint k="sleep_perf">Sleep</Hint>, value: pct(row.sleep_performance), ...part("sleep", row.z_sleep) },
            { key: "resp", label: <Hint k="breathing">Breathing</Hint>, value: <>{n1(row.breathing)} <small>/min</small></>, ...part("resp", row.z_resp) }]} />
          <p className="note">The figure at the end is what each signal <Hint k="contribution">contributed</Hint>. Your normal comes from the last {n0(x?.baseline_n ?? row.baseline_n)} nights, without illness and alcohol.</p>
        </div>
        <div className="rec-score">
          <div className="figure"><b>{row.recovery != null ? Math.round(row.recovery) : "–"}</b><small>%</small></div>
          <p className="f-line">{word}</p>
          <div style={{ marginTop: 14 }}>
            <Kv k={<Hint k="spo2">SpO2</Hint>}>{n1(row.spo2)}%</Kv>
            <Kv k={<Hint k="skin_temp">Skin temperature</Hint>}>{sgn(row.skin_rel)} °C</Kv>
            <Kv k={<Hint k="deep_hrv">Deep-sleep HRV</Hint>}>{n1(row.deep_hrv_ms)} ms</Kv>
            {raw.hrv_source ? <Kv k="HRV used">{HRV_SRC[String(raw.hrv_source)] || String(raw.hrv_source)}</Kv> : null}
            {x?.penalty ? <Kv k="Penalty">{x.penalty}{x.flags ? `, ${x.flags}` : ""}</Kv> : null}
          </div>
        </div>
      </div>
      {err || e?.error && e.date === date ? <p className="note">{err || e?.error}</p> : null}
      {x?.provisional ? <p className="note">Provisional: the baseline is still short.</p> : null}
      {x?.excluded_event_night ? <p className="note">Event night: not used in future baselines.</p> : null}
    </div>
  );
}
