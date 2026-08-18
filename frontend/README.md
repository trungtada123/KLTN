# Frontend

React/Vite application. `src/api/` is the only layer that knows HTTP endpoints. Each `src/features/<name>/` owns its route-level view, hooks and feature state. Reusable visual primitives belong in `src/components/`; do not put domain calculations in UI code.
