import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// The app is served at /app/: by the backend on the PC (web/dist), and by
// Vercel's CDN (built to public/app, see vercel.json). Asset paths are
// relative, so the build doesn't depend on that prefix. The app calls the API
// under /api (api/client.ts).

export default defineConfig({
  base: "./",
  plugins: [react()],
  server: {
    port: 5173,
    // `npm run dev` talks to the running backend (`health serve`)
    proxy: { "/api": "http://127.0.0.1:8765" },
  },
  build: { outDir: "dist", emptyOutDir: true },
});
