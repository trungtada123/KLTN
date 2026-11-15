# Frontend

React/Vite application. `src/api/` is the only layer that knows HTTP endpoints. Each `src/features/<name>/` owns its route-level view, hooks and feature state. Reusable visual primitives belong in `src/components/`; do not put domain calculations in UI code.

Local development uses the Vite proxy in `vite.config.ts`: `/api/v1` is forwarded to the backend at `http://127.0.0.1:8000`. Open `http://localhost:5173` after starting both services. `VITE_API_BASE_URL` can override the relative API base for a separately hosted backend.
