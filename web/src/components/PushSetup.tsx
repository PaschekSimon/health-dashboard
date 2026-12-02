// "Morning check-in" notifications: subscribe this browser to the backend's
// web push (push.py). Needs HTTPS (tailscale serve) or localhost.

import { useEffect, useState } from "react";
import { fetchJson, send } from "../api/client";
import type { PushKey } from "../api/types";

const supported = () => window.isSecureContext && "serviceWorker" in navigator && "PushManager" in window;

function keyBytes(b64: string) {
  const s = atob((b64 + "=".repeat((4 - b64.length % 4) % 4)).replace(/-/g, "+").replace(/_/g, "/"));
  return Uint8Array.from(s, c => c.charCodeAt(0));
}

async function registration() {
  return navigator.serviceWorker.register("/app/sw.js", { scope: "/app/" });
}

export function PushSetup() {
  const [sub, setSub] = useState<PushSubscription | null>(null);
  const [devices, setDevices] = useState<number | null>(null);
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);

  useEffect(() => {
    if (!supported()) return;
    registration().then(r => r.pushManager.getSubscription()).then(setSub).catch(() => {});
    fetchJson<PushKey>("/push/key").then(k => setDevices(k.devices)).catch(() => {});
  }, []);

  if (!supported()) {
    return <p className="note">Notifications need the app on HTTPS (your Tailscale address) or on this PC at localhost.</p>;
  }

  const run = async (fn: () => Promise<void>) => {
    setBusy(true); setMsg("");
    try { await fn(); } catch (e) { setMsg((e as Error).message); } finally { setBusy(false); }
  };
  const on = () => run(async () => {
    if (await Notification.requestPermission() !== "granted") { setMsg("Notifications are blocked for this site in the browser settings."); return; }
    const { key } = await fetchJson<PushKey>("/push/key");
    const r = await registration();
    const s = await r.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: keyBytes(key) });
    setDevices((await send<PushKey>("POST", "/push/subscribe", s.toJSON())).devices);
    setSub(s);
  });
  const off = () => run(async () => {
    if (!sub) return;
    setDevices((await send<PushKey>("POST", "/push/unsubscribe", sub.toJSON())).devices);
    await sub.unsubscribe();
    setSub(null);
  });
  const test = () => run(async () => {
    const r = await send<{ delivered: number }>("POST", "/push/test");
    setMsg(r.delivered ? "Sent. It should show up in a few seconds." : "No device got it.");
  });

  return (
    <div className="push-setup">
      <span>{sub ? "On for this device" : "Off on this device"}{devices ? <span className="note"> · {devices} device{devices === 1 ? "" : "s"} subscribed</span> : null}</span>
      <span className="spacer" />
      {sub ? <><button className="btn small" disabled={busy} onClick={test}>Send test</button>
        <button className="btn small" disabled={busy} onClick={off}>Turn off</button></>
        : <button className="btn small primary" disabled={busy} onClick={on}>Notify me</button>}
      {msg ? <span className="note push-msg">{msg}</span> : null}
    </div>
  );
}
