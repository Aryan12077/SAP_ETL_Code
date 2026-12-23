import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

// In live mode the Python API runs separately (default http://127.0.0.1:8010 — port 8000 is taken by another service on this PC; set PORTAL_API_PORT to change it; 127.0.0.1 avoids Windows resolving localhost to IPv6).
// The dev server proxies /api to it so the browser never talks to PostgreSQL or SAP directly.
// `npm run dev:live` (vite --mode live) switches the UI to the live API without needing an env file.
export default defineConfig(({ mode }) => ({
  plugins: [react()],
  define: mode === "live" ? { "import.meta.env.VITE_API_MODE": JSON.stringify("http") } : {},
  server: {
    port: 5173,
    proxy: {
      "/api": {
        target: process.env.PORTAL_API_TARGET ?? `http://127.0.0.1:${process.env.PORTAL_API_PORT ?? "8010"}`,
        changeOrigin: true,
        // pass the browser's IP on as X-Forwarded-For so the activity log records the real user IP
        xfwd: true,
      },
    },
  },
  test: { environment: "node" },
}) as any);
