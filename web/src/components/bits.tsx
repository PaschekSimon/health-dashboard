// Small building blocks shared by the views.

import { useState, type CSSProperties, type ReactNode } from "react";
import type { Annotation } from "../api/types";
import { addDays, eventName, shades, today } from "../lib/format";
import { useUi } from "../ui";
import { Icon } from "./icons";

export const Kv = ({ k, children }: { k: ReactNode; children?: ReactNode }) =>
  <div className="kv"><span>{k}</span><span>{children}</span></div>;

export const BandDot = ({ band }: { band?: string | null }) => <span className={`band ${band || ""}`} />;

// step through days; the date field opens the calendar
export function DateNav({ day, go, onToday }: { day: string; go: (d: string) => void; onToday?: () => void }) {
  return (
    <div className="datenav">
      {/* left of the arrows and only hidden on today, so the arrows stay put while you step through days */}
      {onToday ? <button className="btn" id="tod" onClick={onToday} style={day < today() ? undefined : { visibility: "hidden" }}
        aria-hidden={day < today() ? undefined : true} tabIndex={day < today() ? undefined : -1}>Today</button> : null}
      <button className="btn" id="prev" aria-label="Day before" onClick={() => go(addDays(day, -1))}><Icon n="prev" /></button>
      <input type="date" id="day" aria-label="Day" value={day} max={today()} onChange={e => e.target.value && go(e.target.value)} />
      <button className="btn" id="next" aria-label="Day after" disabled={day >= today()} onClick={() => go(addDays(day, 1))}><Icon n="next" /></button>
    </div>
  );
}

// open totals of the range
export const Totals = ({ items }: { items: ([ReactNode, ReactNode, ReactNode?] | null | false)[] }) => (
  <dl className="totals">{items.map((x, i) => x ? <div key={i}><dt>{x[0]}</dt><dd>{x[1]}</dd>{x[2] ? <dd className="note" style={{ fontSize: 14, fontWeight: 400 }}>{x[2]}</dd> : null}</div> : null)}</dl>
);

const RANGES: [number, string][] = [[7, "7 days"], [30, "30 days"], [90, "90 days"], [0, "All"]];

export function RangeSeg() {
  const [ui, setUi] = useUi();
  return (
    <div className="seg" id="range">
      {RANGES.map(([v, l]) => <button key={v} className={ui.range === v ? "on" : ""} aria-pressed={ui.range === v} onClick={() => setUi({ range: v })}>{l}</button>)}
    </div>
  );
}

// A list table: its newest 10 rows, arrows below to page to older ones. The
// page is kept while you stay on the view (the view keeps its state).
const PAGE = 10;

export function Paged({ head, rows, style }: { head: ReactNode; rows: ReactNode[]; style?: CSSProperties }) {
  const [want, setPage] = useState(0);
  const n = Math.ceil(rows.length / PAGE);
  const p = Math.max(0, Math.min(n - 1, want));
  const paged = rows.length > PAGE;
  const shown = paged ? rows.slice(p * PAGE, (p + 1) * PAGE) : rows;
  return (
    <>
      <div className="tablewrap" style={style}>
        <table><tbody>{head}{shown}</tbody></table>
      </div>
      {paged ? (
        <div className="pager">
          <span className="note">{p * PAGE + 1}–{Math.min(rows.length, (p + 1) * PAGE)} of {rows.length}</span>
          <button className="btn" aria-label="Newer entries" disabled={p === 0} onClick={() => setPage(p - 1)}><Icon n="prev" /></button>
          <button className="btn" aria-label="Older entries" disabled={p === n - 1} onClick={() => setPage(p + 1)}><Icon n="next" /></button>
        </div>
      ) : null}
    </>
  );
}

export const Table = ({ children, className, style }: { children: ReactNode; className?: string; style?: CSSProperties }) =>
  <div className="tablewrap" style={style}><table className={className}><tbody>{children}</tbody></table></div>;

// "Shaded: illness, alcohol" next to a chart title, for the events the chart from fr to to really shows
export function EventNote({ anns, fr, to }: { anns: Annotation[] | undefined; fr: string; to: string }) {
  const kinds = [...new Set((anns || []).filter(a => shades([a]).some(s => s.to >= fr && s.from <= to)).map(a => eventName(a.kind)))];
  return kinds.length ? <span className="note">Shaded: {kinds.join(", ")}</span> : null;
}
