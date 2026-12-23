Third-party files served with the dashboard, so it loads without any CDN.

- `leaflet/`: Leaflet 1.9.4 (`dist/` of the npm package, same file hashes as
  the unpkg build), BSD-2-Clause, see `leaflet/LICENSE`. Map tiles still come
  from openstreetmap.org; offline, the route falls back to a plain SVG line.
- `fonts/`: the Familjen Grotesk variable font (latin subset) from
  `@fontsource-variable/familjen-grotesk` 5.3.1, SIL Open Font License 1.1,
  see `fonts/LICENSE`.
