// The morning check-in: on a night whose recovery markers are off, the
// Dashboard asks how you feel and what was going on. One tap per answer; the
// reasons come in the order the night's numbers suggest (core/checkin.py).
// The answer is saved as annotations, so "Drank" or "Getting sick" leaves the
// night out of the baselines like any other event.

import { useState } from "react";
import { send } from "../api/client";
import type { CheckinCard, CheckinResult } from "../api/types";
import { followRun, refresh } from "../sync";
import { fDay } from "../lib/format";
import { Hint } from "./Hint";

const FEEL = ["Awful", "Bad", "Okay", "Good", "Great"];
const MAX_MARKERS = 3;

// "HRV is 42% lower than your baseline." (sleep reads shorter/longer)
function markerHint(m: CheckinCard["markers"][number]) {
  if (!m.text || m.delta == null) return `${m.label} is off from your baseline.`;
  const amount = m.text.replace(/^[+−-]\s*/, "");
  const sleep = m.key.startsWith("sleep");
  const word = m.delta < 0 ? (sleep ? "shorter" : "lower") : (sleep ? "longer" : "higher");
  return `${m.label} is ${amount} ${word} than your baseline.`;
}

export function Checkin({ c }: { c: CheckinCard }) {
  const ans = c.answer;
  const prevReasons = ((ans?.attrs.reasons as string[] | undefined) ?? []);
  const followup = c.mode === "followup" || (ans?.attrs.still_ill ?? null) !== null;
  const [editing, setEditing] = useState(false);
  const [feel, setFeel] = useState<number | null>((ans?.attrs.feel as number | undefined) ?? null);
  const [picked, setPicked] = useState<string[]>(prevReasons);
  const [ill, setIll] = useState<boolean | null>((ans?.attrs.still_ill as boolean | undefined) ?? null);
  const [note, setNote] = useState(ans?.note ?? "");
  const [noteOpen, setNoteOpen] = useState(!!ans?.note);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [allMarkers, setAllMarkers] = useState(false);

  if (c.mode === "recovered") {
    return (
      <div className="checkin done">
        <b>Back inside your baseline</b>
        <span className="note">after {c.flagged_nights} flagged night{c.flagged_nights === 1 ? "" : "s"}.</span>
      </div>
    );
  }

  // One tile per marker, the furthest off first (the API sorts them); past
  // MAX_MARKERS the rest wait behind "+N more" so a bad night isn't a wall of numbers.
  const shown = allMarkers ? c.markers : c.markers.slice(0, MAX_MARKERS);
  const hidden = c.markers.length - shown.length;
  const markers = c.markers.length ? (
    <div className="ci-markers">
      {shown.map(m => (
        <Hint key={m.key} text={markerHint(m)}>
          <span className={"ci-marker" + (m.z >= 2.5 ? " far" : "")}>
            <span className="ci-m-label">{m.label}</span>
            <span className="ci-m-val">{m.text ?? "off"}</span>
          </span>
        </Hint>
      ))}
      {hidden > 0 ? <button className="ci-marker more" onClick={() => setAllMarkers(true)}>+{hidden} more</button> : null}
    </div>
  ) : null;

  const save = async (skip = false) => {
    setBusy(true); setErr("");
    const body = skip ? { night: c.night, reasons: [] } : {
      night: c.night, feel, reasons: picked, note: note.trim() || null, ...(followup ? { still_ill: ill } : {}),
    };
    try {
      const r = await send<CheckinResult>("POST", "/checkin", body);
      if (r.recompute) followRun(r.recompute);
      setEditing(false);
      refresh();
    } catch (e) { setErr((e as Error).message); } finally { setBusy(false); }
  };

  if (c.mode === "answered" && !editing && ans) {
    const label = (k: string) => c.reasons.find(r => r.key === k)?.label ?? k;
    const bits = [
      ...(ans.attrs.still_ill === true ? ["Still ill"] : ans.attrs.still_ill === false ? ["Feeling better"] : []),
      ...prevReasons.map(label),
      ...(ans.attrs.feel ? [`feel ${ans.attrs.feel}/5`] : []),
    ];
    return (
      <div className="checkin done">
        <b>Checked in</b>
        <span className="note">{bits.length ? bits.join(" · ") : "Skipped"}{ans.note ? ` · “${ans.note}”` : ""}</span>
        <span className="spacer" />
        <button className="btn small" onClick={() => setEditing(true)}>Change</button>
      </div>
    );
  }

  const toggle = (k: string) => setPicked(p =>
    k === "nothing" ? (p.includes(k) ? [] : [k]) : p.includes(k) ? p.filter(x => x !== k) : [...p.filter(x => x !== "nothing"), k]);
  const ready = followup ? ill !== null : feel !== null || picked.length > 0;

  return (
    <div className={"checkin" + (c.flag === "RED" ? " red" : c.flag === "AMBER" ? "" : " calm")}>
      <div className="ci-head">
        <b>{followup ? "Still feeling ill?" : c.flag === "RED" ? "Second rough night in a row" : "Rough night?"}</b>
        {followup && c.ill_since ? <span className="note">ill since {fDay(c.ill_since)}</span>
          : c.markers.length ? <span className="note">{c.markers.length === 1 ? "1 marker" : `${c.markers.length} markers`} off your baseline</span> : null}
      </div>
      {followup ? null : markers}
      {followup ? (
        <div className="ci-row">
          <div className="seg" role="radiogroup" aria-label="Still ill">
            <button className={ill === true ? "on" : ""} onClick={() => setIll(true)}>Yes, still ill</button>
            <button className={ill === false ? "on" : ""} onClick={() => setIll(false)}>No, better</button>
          </div>
        </div>
      ) : null}
      <div className="ci-row">
        <span className="ci-q">How do you feel?</span>
        <div className="seg ci-feel" role="radiogroup" aria-label="How do you feel">
          {FEEL.map((f, i) => (
            <button key={f} className={feel === i + 1 ? "on" : ""} title={f} onClick={() => setFeel(feel === i + 1 ? null : i + 1)}>{i + 1}</button>
          ))}
        </div>
        {feel ? <span className="note">{FEEL[feel - 1]}</span> : null}
      </div>
      {!followup && c.reasons.length ? (
        <div className="ci-row">
          <span className="ci-q">Anything going on?</span>
          <div className="ci-chips">
            {c.reasons.map(r => (
              <button key={r.key} className={"chip" + (picked.includes(r.key) ? " on" : "")} onClick={() => toggle(r.key)}
                aria-pressed={picked.includes(r.key)}>
                <Hint text={r.why} delay={700}>{r.label}</Hint>
              </button>
            ))}
          </div>
        </div>
      ) : null}
      {noteOpen ? (
        <textarea className="ci-note" rows={2} placeholder="Anything else?"
          value={note} onChange={e => setNote(e.target.value)} />
      ) : null}
      <div className="ci-row ci-actions">
        {!noteOpen ? <button className="btn small" onClick={() => setNoteOpen(true)}>+ Note</button> : null}
        <span className="spacer" />
        {err ? <span className="note err">{err}</span> : null}
        {c.mode === "answered" ? <button className="btn small" disabled={busy} onClick={() => setEditing(false)}>Cancel</button>
          : <button className="btn small" disabled={busy} onClick={() => save(true)}>Skip</button>}
        <button className="btn small primary" disabled={busy || !ready} onClick={() => save()}>Save</button>
      </div>
    </div>
  );
}
