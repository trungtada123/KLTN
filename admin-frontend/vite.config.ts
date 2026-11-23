import {defineConfig} from "vite";
import react from "@vitejs/plugin-react";
import {fileURLToPath} from "node:url";
import {tmpdir} from "node:os";
import {join} from "node:path";

export default defineConfig({
  plugins:[react(),{name:"admin-api-boundary",configureServer(server){server.middlewares.use((req,res,next)=>{const p=(req.url||"").split("?")[0]||"";if(p.startsWith("/api/")&&!/^\/api\/v1\/admin(?:\/|$)/.test(p)){res.statusCode=404;res.end("Not found");return;}next();});},configurePreviewServer(server){server.middlewares.use((req,res,next)=>{const p=(req.url||"").split("?")[0]||"";if(p.startsWith("/api/")&&!/^\/api\/v1\/admin(?:\/|$)/.test(p)){res.statusCode=404;res.end("Not found");return;}next();});}}],
  css:{postcss:{plugins:[]}},
  publicDir:fileURLToPath(new URL("../frontend/public",import.meta.url)),
  cacheDir:join(tmpdir(),"finagent-admin-vite"),
  server:{host:"127.0.0.1",port:5174,strictPort:true,proxy:{"/api/v1/admin":{target:process.env.FINAGENT_ADMIN_BACKEND_URL||"http://127.0.0.1:8001",changeOrigin:true}}},
});
