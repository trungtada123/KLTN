import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // The workspace uses plain CSS; do not inherit PostCSS plugins from a parent folder.
  css: { postcss: { plugins: [] } },
  // A removable/external drive may deny writes inside node_modules. Keep
  // generated files in a writable, checkout-specific temp directory instead.
  cacheDir: join(tmpdir(), "finagent-vite", createHash("sha256").update(import.meta.url).digest("hex").slice(0, 12)),
  server: {
    port: 5173,
    allowedHosts: ["app.trungai.io.vn", ".ngrok-free.app", ".ngrok.app"],
    proxy: {
      "/api/v1": {
        target: process.env.FINAGENT_BACKEND_URL || "http://127.0.0.1:8000",
        changeOrigin: true,
      },
    },
  },
});
