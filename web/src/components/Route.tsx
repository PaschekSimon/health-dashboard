// The route map of a workout. Leaflet is a third of the app's JavaScript and
// only this map uses it, so it is fetched when the first map is drawn.

import { useLayoutEffect, useRef } from "react";
import { route } from "../lib/charts.js";

// sets window.L; when that fails, route() draws the plain outline
const leaflet = () => Promise.all([
  // @ts-expect-error plain JavaScript without types
  import("../vendor/leaflet/leaflet.js"),
  import("../vendor/leaflet/leaflet.css"),
]).catch(e => console.error(e));

// Leaflet keeps state on its container, so each route gets a fresh one.
// pts: [lat, lon] pairs
export function Route({ pts }: { pts: number[][] }) {
  const ref = useRef<HTMLDivElement>(null);
  useLayoutEffect(() => {
    const box = document.createElement("div");
    box.className = "map";   // holds the map's place until it is drawn
    ref.current!.appendChild(box);
    let gone = false;
    leaflet().then(() => {
      if (gone) return;
      box.className = "";
      route(box, pts as [number, number][]);
    });
    return () => { gone = true; box.remove(); };
  }, [pts]);
  return <div id="c-route" ref={ref} />;
}
