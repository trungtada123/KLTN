import { createHash } from "node:crypto";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react(), {
    name: "public-site-boundary",
    configureServer(server) { server.middlewares.use((req,res,next)=>{ const pathname=(req.url||"").split("?")[0]; if(/^\/(?:admin(?:\/|$)|api\/v1\/admin(?:\/|$))/.test(pathname||"")){res.statusCode=404;res.end("Not found");return;}next(); }); },
    configurePreviewServer(server) { server.middlewares.use((req,res,next)=>{ const pathname=(req.url||"").split("?")[0]; if(/^\/(?:admin(?:\/|$)|api\/v1\/admin(?:\/|$))/.test(pathname||"")){res.statusCode=404;res.end("Not found");return;}next(); }); },
  }],
  // The workspace uses plain CSS; do not inherit PostCSS plugins from a parent folder.
  css: { postcss: { plugins: [] } },
  // A removable/external drive may deny writes inside node_modules. Keep
  // generated files in a writable, checkout-specific temp directory instead.
  cacheDir: join(tmpdir(), "finagent-vite", createHash("sha256").update(import.meta.url).digest("hex").slice(0, 12)),
  server: {
    fs: {deny:[".env", ".env.*", "*.{crt,pem}", "**/.git/**", "**/admin-frontend/**"]},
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
