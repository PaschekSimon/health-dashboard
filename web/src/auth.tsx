// Password login. On the PC without a password the backend says mode "open"
// and the app shows straight away. Where a password is set (Vercel), the app
// waits for GET /session and shows the login page until POST /login has set
// the session cookie (httpOnly, so the page never sees it). Any 401 later on
// (cookie expired, password changed) brings the login page back.

import { useEffect, useState, useSyncExternalStore, type FormEvent, type ReactNode } from "react";
import { api, clearCache, LOGIN_NEEDED } from "./api/client";
import type { Session } from "./api/types";

type State = Session["mode"] | "checking" | "error";

let mode: State = "checking";
let loggedIn = false;
const listeners = new Set<() => void>();
const set = (m: State, inn: boolean) => { mode = m; loggedIn = inn; listeners.forEach(l => l()); };
const subscribe = (l: () => void) => { listeners.add(l); return () => listeners.delete(l); };

async function check() {
  try {
    const r = await fetch(api("/session"), { cache: "no-store" });
    if (!r.ok) throw new Error(String(r.status));
    const s = await r.json() as Session;
    set(s.mode, s.logged_in);
  } catch { set("error", false); }
}

addEventListener(LOGIN_NEEDED, () => { if (mode !== "open") set(mode === "checking" ? mode : "login", false); });

export const useLoginMode = () => useSyncExternalStore(subscribe, () => mode);

export function Gate({ children }: { children: ReactNode }) {
  const m = useLoginMode();
  const inn = useSyncExternalStore(subscribe, () => loggedIn);
  useEffect(() => { check(); }, []);
  if (m === "checking") return null;
  if (m === "open" || (m === "login" && inn)) return <>{children}</>;
  return <Login mode={m} />;
}

function Login({ mode: m }: { mode: State }) {
  const [password, setPassword] = useState("");
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (!password || busy) return;
    setBusy(true); setMsg("");
    try {
      const r = await fetch(api("/login"), {
        method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ password }),
      });
      if (r.ok) { clearCache(); setPassword(""); await check(); return; }
      const detail = (await r.json().catch(() => null))?.detail;
      setMsg(r.status === 401 ? "Wrong password." : r.status === 429 ? `Too many wrong passwords. ${cap(detail || "Try again later.")}` :
        detail || `Login failed (${r.status}).`);
    } catch { setMsg("The server isn't reachable."); } finally { setBusy(false); }
  };

  return (
    <div className="login">
      <form className="login-card" onSubmit={submit}>
        <span className="brand">Health</span>
        {m === "closed" ? <p className="note">Login isn't set up on this server yet: it needs APP_PASSWORD and SESSION_SECRET.</p>
          : m === "error" ? <><p className="note">The server isn't reachable.</p>
            <button type="button" className="btn" onClick={() => { set("checking", false); check(); }}>Try again</button></>
          : <>
            {/* a fixed user name, so password managers save and fill the password */}
            <input type="text" name="username" autoComplete="username" value="health" readOnly hidden />
            <label htmlFor="pw">Password</label>
            <input id="pw" type="password" name="password" autoComplete="current-password" autoFocus required
              value={password} onChange={e => setPassword(e.target.value)} aria-invalid={!!msg} aria-describedby="login-msg" />
            <button className="btn primary" type="submit" disabled={busy || !password}>{busy ? "Logging in…" : "Log in"}</button>
            <p className="note login-msg" id="login-msg" role="alert">{msg}</p>
          </>}
      </form>
    </div>
  );
}

const cap = (s: string) => s.charAt(0).toUpperCase() + s.slice(1).replace(/([^.])$/, "$1.");

export async function logout() {
  await fetch(api("/logout"), { method: "POST" }).catch(() => {});
  clearCache();
  await check();
}

/** "Log out" for the settings area; nothing when the app has no login. */
export function LogoutButton() {
  const m = useLoginMode();
  if (m !== "login") return null;
  return <button className="btn" onClick={() => { logout(); }}>Log out on this device</button>;
}
