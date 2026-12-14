import react from "@vitejs/plugin-react";
import { defineConfig } from "vite";

// The built app is served by the FastAPI process (console/api/app.py) from ./dist.
// In dev, Vite proxies /api to it. Nothing is loaded from a CDN: the console works offline.
export default defineConfig({
  plugins: [react()],
  server: { host: "127.0.0.1", port: 5173, proxy: { "/api": "http://127.0.0.1:8787" } },
  build: { outDir: "dist", emptyOutDir: true, sourcemap: false, chunkSizeWarningLimit: 900 },
});
