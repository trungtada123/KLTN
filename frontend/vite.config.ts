import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";

export default defineConfig({
  plugins: [react()],
  // A removable/external drive may deny writes inside node_modules. Keep
  // Vite's generated config cache in the user temp directory instead.
  cacheDir: "C:/Users/Trung/AppData/Local/Temp/finagent-vite",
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
