// One night (#/sleep/<wake date>): the hypnogram first, then Sleep Performance
// and its parts, then the stages against the 30 nights before. Loaded on
// demand by Sleep.tsx.

import { useEffect } from "react";
import { prefetch } from "../api/client";
import type { ExplainSleep, Night as NightRow, SleepResponse } from "../api/types";
import { Kv } from "../components/bits";
import { NightField } from "../components/fields";
import { Hint } from "../components/Hint";
import { Icon } from "../components/icons";
import { eventName, fDay, fHM, isEvent, mean, n1, pct } from "../lib/format";
import { STAGES, nightPaths, type StageKey } from "./Sleep";

// the explanation, or only its error when the request itself failed
export type Ex = Partial<ExplainSleep> & { error: string | null };

export function Night({ d, sl, e }: { d: string; sl: SleepResponse; e: Ex }) {
  const i = sl.nights.findIndex(r => r.night === d);
  const r = sl.nights[i], g = r?.google || {} as Partial<NonNullable<NightRow["google"]>>, p = r?.performance || {} as Partial<NonNullable<NightRow["performance"]>>;
  const ok = !e.error ? e : null, N = ok?.need;
  const prev = i > 0 ? sl.nights[i - 1].night : (i < 0 ? sl.nights.filter(x => x.night < d).pop()?.night : null);
  const next = i >= 0 ? sl.nights[i + 1]?.night : sl.nights.find(x => x.night > d)?.night;
  const before = sl.nights.filter(x => x.night < d && x.google);
  const avg = (k: StageKey | "total_minutes") => before.length ? mean(before.map(x => x.google![k]).filter(v => v != null)) : null;
  const inBed = STAGES.reduce((t, [, k]) => t + (g[k] || 0), 0);
  const asleep = p.asleep_min ?? g.total_minutes;
  // the night an annotation lands on (alcohol: the night after the evening)
  const anns = sl.annotations.filter(a => a.status !== "rejected" && isEvent(a) && (a.target === `night:${d}` || (!a.target && (a.excludes_nights || [] as string[]).includes(d))));
  const go = (n: string | null | undefined) => { if (n) location.hash = `#/sleep/${n}`; };
  useEffect(() => { prefetch(...[prev, next].filter((n): n is string => !!n).flatMap(nightPaths)); }, [prev, next]);
  return (
    <>
      <a href="#/sleep" className="back"><Icon n="prev" />Back to Sleep</a>
      <div className="head"><h1>{fDay(d)}</h1>
        <div className="datenav">
          <button className="btn" id="prev" aria-label="Previous night" disabled={!prev} onClick={() => go(prev)}><Icon n="prev" /></button>
          <button className="btn" id="next" aria-label="Next night" disabled={!next} onClick={() => go(next)}><Icon n="next" /></button>
        </div>
      </div>
      <NightField title="The night" night={r} explain={ok} full />
      {r && !ok?.hypnogram ? <p className="note">No stage data for this night.</p> : null}
      <section><div className="grid g2"><div className="card"><h3>What made the <Hint k="sleep_perf">score</Hint></h3>{!ok ? <p className="note">{e.error}</p> : (
        <div className="cols">
          <div style={{ flex: 1, minWidth: 240 }}><div className="tablewrap"><table><tbody>
            <tr><th>Part</th><th className="num">Score</th><th className="num">Points</th></tr>
            {Object.entries(ok.components || {}).map(([k, c]) => (
              <tr key={k}><td><Hint k={k}>{k[0].toUpperCase() + k.slice(1)}</Hint></td><td className="num">{n1(c.value)}</td><td className="num">{n1(c.contribution)}</td></tr>
            ))}
          </tbody></table></div></div>
        </div>
      )}</div>
      <div className="card"><h3>How much you <Hint k="need">needed</Hint></h3>
        <Kv k="Your baseline">{fHM(N?.baseline_min)}</Kv><Kv k="After strain">{"+" + fHM(N?.from_strain_min)}</Kv>
        <Kv k="Sleep debt">{"+" + fHM(N?.from_sleep_debt_min)}</Kv><Kv k="Naps">{"−" + fHM(N?.minus_naps_min)}</Kv>
        <Kv k={<b>Need</b>}><b>{fHM(N?.total_min)}</b></Kv><Kv k={<b>Asleep</b>}><b>{fHM(asleep)}</b></Kv></div>
      </div></section>
      <section><h2><Hint k="stages">Stages</Hint></h2><div className="tablewrap"><table><tbody>
        <tr><th>Stage</th><th className="num">Time</th><th className="num">Share</th><th className="num">Usual</th></tr>
        {STAGES.map(([n, k, c]) => (
          <tr key={k}><td><span className="band" style={{ background: c }} />{n}</td><td className="num">{fHM(g[k])}</td>
            <td className="num">{inBed && g[k] != null ? pct(g[k]! / inBed * 100) : "–"}</td><td className="num">{fHM(avg(k))}</td></tr>
        ))}
        <tr><td><b>Asleep</b></td><td className="num"><b>{fHM(asleep)}</b></td><td className="num">{inBed && asleep != null ? pct(asleep / inBed * 100) : "–"}</td><td className="num">{fHM(avg("total_minutes"))}</td></tr>
      </tbody></table></div><p className="note">Share of the time in bed. Usual is the average of the {before.length} nights before this one.</p></section>
      {anns.length ? <section><h2>Notes</h2>{anns.map(x => <p key={x.id} className="note">{eventName(x.kind)} ({x.status}): {x.note || ""}</p>)}</section> : null}
    </>
  );
}
