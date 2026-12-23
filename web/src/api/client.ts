// Talking to the API. Every route lives under /api: on Vercel that is the
// Python function, on the PC the same FastAPI process strips the prefix.
// A 401 means the login cookie is missing or expired: the login page takes
// over (auth.tsx listens for this event).

export const LOGIN_NEEDED = "health:login-needed";

/** The URL of an API route such as "/dashboard". */
export const api = (path: string) => `/api${path}`;

function checkAuth(r: Response) {
  if (r.status === 401) dispatchEvent(new Event(LOGIN_NEEDED));
}

export async function fetchJson<T>(path: string): Promise<T> {
  const r = await fetch(api(path), { cache: "no-store" });
  checkAuth(r);
  if (!r.ok) throw new Error(`${path} → ${r.status} ${await r.text()}`);
  return r.json() as Promise<T>;
}

// Reads are kept for two minutes so stepping through days (and back) answers
// at once; a sync, recompute or edit clears them (refresh → clearCache).
const cache = new Map<string, { t: number; p: Promise<unknown> }>();

export function get<T>(path: string): Promise<T> {
  const hit = cache.get(path);
  if (hit && Date.now() - hit.t < 120000) return hit.p as Promise<T>;
  const p = fetchJson<T>(path);
  cache.set(path, { t: Date.now(), p });
  p.catch(() => cache.delete(path));
  return p;
}

export const clearCache = () => cache.clear();

export const prefetch = (...paths: string[]) =>
  setTimeout(() => paths.forEach(p => get(p).catch(() => {})), 300);

export async function send<T>(method: string, path: string, body?: unknown): Promise<T> {
  const r = await fetch(api(path), {
    method, headers: { "Content-Type": "application/json" }, body: body ? JSON.stringify(body) : undefined,
  });
  checkAuth(r);
  if (!r.ok) throw new Error(`${method} ${path} → ${r.status} ${await r.text()}`);
  return r.json() as Promise<T>;
}
