import { createRoot } from "react-dom/client";
// vendored fonts (no CDN), then the stylesheet; the map library loads with the first map (Route.tsx)
import "./vendor/fonts/fonts.css";
import "./style.css";
import { App } from "./App";
import { Gate } from "./auth";
import { UiProvider } from "./ui";

// Screens loaded on demand have a new file name after each deploy, and the old
// files are gone. An app left open since before the deploy reloads to get the
// new ones, at most once a minute so a real outage can't loop.
addEventListener("vite:preloadError", () => {
  const last = +(sessionStorage.getItem("reloaded") || 0);
  if (!navigator.onLine || Date.now() - last < 60000) return;
  sessionStorage.setItem("reloaded", String(Date.now()));
  location.reload();
});

createRoot(document.getElementById("root")!).render(<UiProvider><Gate><App /></Gate></UiProvider>);
