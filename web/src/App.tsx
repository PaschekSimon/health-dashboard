// The shell: navigation (a side rail, on a phone a bottom bar), the sync state
// and the routed view.
// Routes are hash URLs, the same as the old app's: #/<tab>/<args>?<query>.

import { cloneElement, useEffect, useLayoutEffect, useRef, useState, useSyncExternalStore, type ReactElement } from "react";
import { clearCache } from "./api/client";
import { HintBox, hideHint } from "./components/Hint";
import { Icon } from "./components/icons";
import { initSync, setRefresh, startSync, useSyncView } from "./sync";
import { useUi, type Ui } from "./ui";
import { VIEWS } from "./views";

export const TABS: [string, string][] = [["dashboard", "Today"], ["recovery", "Recovery"], ["sleep", "Sleep"],
  ["activity", "Activity"], ["training", "Training"], ["longterm", "Long-term"]];

export type Loader = (args: string[], q: URLSearchParams, ui: Ui) => Promise<ReactElement>;

const LEAVE = 130;   // ms the old view takes to fade out; the new one's fade in is main.enter in style.css
const calm = () => matchMedia("(prefers-reduced-motion: reduce)").matches;

const hash = () => location.hash;
const onHash = (l: () => void) => { addEventListener("hashchange", l); return () => removeEventListener("hashchange", l); };

function parse(h: string) {
  const [path, query] = h.replace(/^#\/?/, "").split("?");
  const parts = path.split("/").filter(Boolean).map(decodeURIComponent);
  return { tab: parts[0] || "dashboard", args: parts.slice(1), q: new URLSearchParams(query || "") };
}

interface Shown { tab: string; args: string; el: ReactElement; key: number; inPage: boolean; y: number; focus?: string }

export function App() {
  const h = useSyncExternalStore(onHash, hash);
  const { tab, args, q } = parse(h);
  const [ui] = useUi();
  const [shown, setShown] = useState<Shown | null>(null);
  const [tick, setTick] = useState(0);
  const main = useRef<HTMLElement>(null);
  const last = useRef<Shown | null>(null);
  const seq = useRef(0);
  const keepScroll = useRef(false);
  const leaving = useRef<Animation | null>(null);

  // refresh after new data: cache dropped, scroll kept
  useEffect(() => setRefresh(() => { keepScroll.current = true; setTick(t => t + 1); }), []);
  useEffect(initSync, []);

  // A navigation keeps the current view on screen until the next one has its
  // data. For a new tab or page it then fades out and the next one fades in
  // from the top, rising slightly; a change within the page (another day, range or filter)
  // swaps in place: same scroll position, no fade, focus kept. Only a slow load
  // dims the old view; only the very first load shows "Loading…".
  useEffect(() => {
    const refreshing = keepScroll.current;
    keepScroll.current = false;
    const my = ++seq.current;
    if (refreshing) clearCache();
    const prev = last.current, argKey = args.join("/");
    const inPage = !!prev && prev.tab === tab && (tab === "dashboard" || tab === "activity" ||
      prev.args === argKey || (tab === "sleep" && args.length > 0 && !!prev.args));
    const slow = setTimeout(() => main.current?.classList.add("busy"), inPage ? 400 : 250);
    const swap = async (el: ReactElement) => {
      if (my !== seq.current) return;   // a newer navigation won
      clearTimeout(slow);
      if (!inPage && prev && main.current && !calm()) {
        leaving.current = main.current.animate({ opacity: 0 }, { duration: LEAVE, easing: "ease-out", fill: "forwards" });
        await new Promise(done => setTimeout(done, LEAVE));   // a timer: animations stand still in a hidden window
        if (my !== seq.current) return;
      }
      hideHint();
      const next = { tab, args: argKey, el, inPage, key: (prev?.key ?? 0) + (inPage ? 0 : 1),
        y: window.scrollY, focus: document.activeElement?.id };
      last.current = next;
      setShown(next);
    };
    (VIEWS[tab] || VIEWS.dashboard)(args, q, ui).then(swap, (e: Error) => {
      swap(<div className="err-box">Couldn't load this view.<br /><span className="note">{e.message}</span></div>);
      console.error(e);
    });
    return () => {
      clearTimeout(slow);
      leaving.current?.reverse();   // left again while fading out: the old view comes back until the newer one is ready
    };
  }, [h, ui.range, tick]);   // eslint-disable-line react-hooks/exhaustive-deps

  useLayoutEffect(() => {
    const m = main.current;
    if (!shown || !m) return;
    m.classList.remove("busy", "enter");
    leaving.current?.cancel();
    leaving.current = null;
    if (shown.inPage) {
      window.scrollTo(0, shown.y);
      if (shown.focus && document.activeElement?.id !== shown.focus) document.getElementById(shown.focus)?.focus({ preventScroll: true });
      return;
    }
    window.scrollTo(0, 0);
    void m.offsetWidth;   // restart the fade
    m.classList.add("enter");
  }, [shown]);

  return (
    <div className="shell">
      <header className="rail">
        <a className="brand" href="#/dashboard">Health</a>
        <nav id="tabs" aria-label="Sections">
          {TABS.map(([k, l]) => (
            <a key={k} href={`#/${k}`} data-tab={k} className={k === tab ? "on" : undefined} aria-current={k === tab ? "page" : undefined}><Icon n={k} />{l}</a>
          ))}
        </nav>
        <SyncBox />
      </header>
      <main id="view" ref={main} data-tab={shown?.tab}>
        {shown ? cloneElement(shown.el, { key: shown.key }) : <div className="empty">Loading…</div>}
      </main>
      <HintBox />
    </div>
  );
}

function SyncBox() {
  const s = useSyncView();
  return (
    <div className={"sync" + (s.cls ? " " + s.cls : "")} id="sync">
      <span className="dot" /><span className="txt" id="sync-text" title={s.title}>{s.text}</span>
      <button className="btn" id="sync-btn" aria-label="Sync now" title="Fetch new data from Google Health now" disabled={s.disabled}
        onClick={() => startSync("button")}><Icon n="sync" />Sync now</button>
    </div>
  );
}
