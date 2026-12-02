/// <reference types="vitest/config" />
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Dev server proxies /api and /ws to Django so the SPA and the API share one origin (cookies, CSRF).
export default defineConfig({
  plugins: [react(), tailwindcss()],
  server: {
    host: true,
    port: 5173,
    proxy: {
      "/api": { target: process.env.VITE_API_BASE ?? "http://localhost:8000", changeOrigin: true },
      "/ws": { target: (process.env.VITE_API_BASE ?? "http://localhost:8000").replace("http", "ws"), ws: true },
    },
  },
  test: {
    environment: "jsdom",
    globals: true,
    setupFiles: ["./src/test/setup.ts"],
  },
});
