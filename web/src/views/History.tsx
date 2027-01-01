// The histories behind Long-term: VO2 max (#/longterm/vo2max) and Healthspan
// age (#/longterm/healthspan). Loaded on demand by Longterm.tsx.

import { useMemo, type ReactNode } from "react";
import type { LongtermResponse } from "../api/types";
import { EventNote, Paged, RangeSeg, Totals } from "../components/bits";
import { Chart } from "../components/Chart";
import { Hint } from "../components/Hint";
import { Icon } from "../components/icons";
import { byKey, fDay, fShort, fitY, n0, n1, n2, pick, sgn, shades, xDates } from "../lib/format";
import { useUi } from "../ui";
import { VN, lower } from "./Longterm";

// VO2 max detail: one source only, Google's daily value (cardio_fitness), so
// current, lowest and highest always agree with the chart. Run estimates stay
// on the Long-term card; Healthspan averages the same daily values.
export function Vo2({ lt, range: [fr, to] }: { lt: LongtermResponse; range: [string, string] }) {
  const [ui] = useUi();
  const week = ui.range === 7;
  const all = lt.vo2max.filter((r): r is typeof r & { vo2_max: number } => r.vo2_max != null);
  const rows = all.filter(r => r.date >= fr && r.date <= to);
  const last = all[all.length - 1], first = rows[0];
  const ext = (cmp: (a: number, b: number) => boolean) => rows.reduce<typeof rows[number] | null>((b, r) => b && !cmp(r.vo2_max, b.vo2_max) ? b : r, null);   // first day reaching it
  const lo = ext((a, b) => a < b), hi = ext((a, b) => a > b);
  const changes = all.map((r, i) => ({ ...r, d: i ? r.vo2_max - all[i - 1].vo2_max : null }))
    .filter((r, i) => r.date >= fr && (i === 0 || Math.abs(r.d!) >= 0.005)).reverse();
  const hsv = lt.healthspan.variants, v = hsv[ui.hsVariant] ? ui.hsVariant : Object.keys(hsv)[0];
  const hs = (hsv[v] || []).find(r => r.metric === "vo2max");
  const stat = (label: ReactNode, r: { vo2_max: number } | null | undefined, sub: ReactNode) =>
    [label, r ? n1(r.vo2_max) : "–", sub] as [ReactNode, ReactNode, ReactNode];
  const cfg = useMemo(() => {
    const xs = xDates(fr, to, rows), map = byKey(rows), data = pick(xs, map, r => r.vo2_max);
    return { x: xs, height: 220, y: fitY(data, week), xfmt: fShort, tipx: fDay, shades: shades(lt.annotations),
      series: [{ name: "VO2 max", type: "line" as const, connect: true, noDots: true, data, fmt: n2 }] };
  }, [lt, fr, to, week]);   // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <>
      <a href="#/longterm" className="back"><Icon n="prev" />Back to Long-term</a>
      <div className="head"><h1>VO2 max</h1><span className="sub"><Hint k="vo2_source">Google daily estimate</Hint>, ml/kg/min</span><span className="spacer" /><RangeSeg /></div>
      <Totals items={[
        stat(<Hint k="vo2max">Current</Hint>, last, last ? <>{fShort(last.date)}{last.cardio_fitness_level ? <>, <Hint k="vo2_level">{lower(last.cardio_fitness_level)}</Hint></> : null}</> : ""),
        stat(<Hint k="vo2_range">Lowest</Hint>, lo, lo ? fShort(lo.date) : ""),
        stat(<Hint k="vo2_range">Highest</Hint>, hi, hi ? fShort(hi.date) : "")]} />
      <section><div className="card"><div className="chart-title"><h3>History</h3><EventNote anns={lt.annotations} fr={fr} to={to} />
        <span className="now">{first && last && rows.length > 1 ? sgn(last.vo2_max - first.vo2_max, 1) : ""}</span></div>
        <div className="note csub">{rows.length ? `${rows.length} days since ${fShort(first.date)}; the change on the right is first day to today.` : ""}</div>
        <Chart id="c-vo2d" cfg={cfg} /></div></section>
      <section><h2>Changes</h2><p className="note">Days the value moved.</p>
        <Paged head={<tr><th>Day</th><th className="num">VO2 max</th><th className="num">Change</th><th><Hint k="vo2_level">Level</Hint></th></tr>}
          rows={changes.length ? changes.map(r => (
            <tr key={r.date}><td>{fDay(r.date)}</td><td className="num">{n2(r.vo2_max)}</td><td className="num">{r.d == null ? "first" : sgn(r.d)}</td><td>{lower(r.cardio_fitness_level)}</td></tr>
          )) : [<tr key="none"><td colSpan={4} className="note">No values in this range.</td></tr>]} />
        <p className="note">{hs ? <><Hint k="healthspan">Healthspan</Hint> uses the average of these daily values ({n1(hs.value)} for "{v.replace(/_/g, " ")}"), target {hs.referent}. </> : null}Run-by-run estimates are on the Long-term tab.</p></section>
    </>
  );
}

// Healthspan age history: the value each day's run computed (past days the
// scores didn't run are backfilled by the backend), for the chosen variant.
export function HsHistory({ lt, range: [fr, to] }: { lt: LongtermResponse; range: [string, string] }) {
  const [ui, setUi] = useUi();
  const week = ui.range === 7, hs = lt.healthspan, variants = Object.keys(hs.variants);
  const v = variants.includes(ui.hsVariant) ? ui.hsVariant : variants[0];
  const all = hs.history.filter((r): r is typeof r & { value: number } => r.variant === v && r.value != null)
    .map(r => ({ date: r.computed_on, value: r.value }));
  const rows = all.filter(r => r.date >= fr && r.date <= to);
  const last = all[all.length - 1], first = rows[0];
  const ext = (cmp: (a: number, b: number) => boolean) => rows.reduce<typeof rows[number] | null>((b, r) => b && !cmp(r.value, b.value) ? b : r, null);
  const lo = ext((a, b) => a < b), hi = ext((a, b) => a > b);
  const changes = all.map((r, i) => ({ ...r, d: i ? r.value - all[i - 1].value : null })).filter(r => r.date >= fr).reverse();
  const actual = (hs.variants[v] || []).find(r => r.metric === "healthspan_age")?.referent;
  const stat = (label: ReactNode, r: { value: number } | null | undefined, sub: ReactNode) =>
    [label, r ? n1(r.value) : "–", sub] as [ReactNode, ReactNode, ReactNode];
  const cfg = useMemo(() => {
    const xs = xDates(fr, to, rows), map = byKey(rows), data = pick(xs, map, r => r.value);
    return { x: xs, height: 220, y: fitY(data, week), xfmt: fShort, tipx: fDay, shades: shades(lt.annotations),
      series: [{ name: "Healthspan age", type: "line" as const, connect: true, noDots: true, data, fmt: n2 }] };
  }, [lt, fr, to, v, week]);   // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <>
      <a href="#/longterm" className="back"><Icon n="prev" />Back to Long-term</a>
      <div className="head"><h1>Healthspan age</h1><span className="sub"><Hint k="hs_history">Computed daily</Hint>, in years</span><span className="spacer" /><RangeSeg /></div>
      <Totals items={[
        stat(<Hint k="healthspan">Current</Hint>, last, last ? <>{fShort(last.date)}{actual != null ? `, you are ${n0(+actual)}` : ""}</> : ""),
        stat(<Hint k="hs_range">Youngest</Hint>, lo, lo ? fShort(lo.date) : ""),
        stat(<Hint k="hs_range">Oldest</Hint>, hi, hi ? fShort(hi.date) : "")]} />
      <section><div className="card"><div className="chart-title"><h3>History</h3><EventNote anns={lt.annotations} fr={fr} to={to} />
        <span className="now">{first && last && rows.length > 1 ? sgn(last.value - first.value, 2) : ""}</span></div>
        <div className="note csub">{rows.length ? `${rows.length} days since ${fShort(first.date)}; the change on the right is first day to today, in years.` : ""}</div>
        <div className="seg hs-variants">
          {variants.map(x => <button key={x} className={x === v ? "on" : ""} onClick={() => setUi({ hsVariant: x })}>{VN[x] || x}</button>)}
        </div>
        <Chart id="c-hsd" cfg={cfg} /></div></section>
      <section><h2>Days</h2>
        <Paged head={<tr><th>Day</th><th className="num">Healthspan age</th><th className="num">Change</th></tr>}
          rows={changes.length ? changes.map(r => (
            <tr key={r.date}><td>{fDay(r.date)}</td><td className="num">{n2(r.value)}</td><td className="num">{r.d == null ? "first" : sgn(r.d)}</td></tr>
          )) : [<tr key="none"><td colSpan={3} className="note">No values in this range.</td></tr>]} /></section>
    </>
  );
}
