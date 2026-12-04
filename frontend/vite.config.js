import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig(({ command }) => ({
  plugins: [react()],
  // The dev server uses normal root paths. The production build is served by FastAPI at /static.
  base: command === "build" ? "/static/" : "/",
  server: {
    host: "127.0.0.1",
    port: 5173,
    strictPort: true,
    proxy: {
      "/api": "http://127.0.0.1:8000",
    },
  },
  build: {
    outDir: "../backend/static",
    emptyOutDir: true,
  },
}));
