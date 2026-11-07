# Scripts

Scripts are deterministic entry points for bootstrap, ingest, benchmark, backtest and evaluation. They call application services; they must not become a second domain implementation.

For the main web application with **financial report R2 enabled** on the prepared Windows/WSL machine, use [financial-r2/Start.ps1](financial-r2/README.md). It serves this repository at `http://127.0.0.1:5173/chat` and keeps market/news settings. Its Stop/Rollback scripts manage only their own processes. The general launcher below has different worker/Telegram/tunnel behavior and does not enable R2 automatically.

## Local startup diagnostics

Run `powershell -NoProfile -ExecutionPolicy Bypass -File .\scripts\start-finagent.ps1` from the repository root. Installed frontend dependencies are launched directly with Node; daily startup does not invoke Corepack or download pnpm. Install dependencies with `pnpm install` when they are missing.

Startup writes service stdout/stderr to `.runtime/startup-{api,web,tunnel}.{stdout,stderr}.log` and saves process IDs in `.runtime/launch-{api,web,tunnel}.pid`. A process that exits during its health check fails startup with its exit code and log location. Backend health and frontend/public API proxy checks require JSON with `status: ok`.

`-SkipTunnel` works without cloudflared or Cloudflare account files. `-BackendPort` sets the new frontend process's `FINAGENT_BACKEND_URL` and the backend's `API_PORT`; `-FrontendPort` also controls the tunnel origin. Restart an existing frontend/tunnel before changing ports, because an already running process keeps its previous configuration.

For an existing default tunnel, the tunnel launcher reads the saved tunnel ID and credential, writes its runtime configuration to `.runtime/cloudflared.yml`, and avoids listing tunnels or updating DNS on every launch. First-time setup or a changed hostname still requires Cloudflare account access.

`WinError 10013`, DNS access denial and Docker pipe permission errors are host/session permission failures. The launcher reports network denial immediately; it does not modify Windows firewall, permissions, or switch to fixture data. Run the stack in a session with network and Docker access before verifying it with `scripts/check-public-safety.ps1`.
