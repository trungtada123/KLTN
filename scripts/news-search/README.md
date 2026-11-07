# Isolated local news search helper

This optional helper runs the same official SearxNG commit as the existing
`2026.9.14-ef05645f0` Compose image, without starting or changing Docker.
It is independent of the API, GPU worker, database and application environment.

From PowerShell in the repository:

```powershell
.\scripts\news-search\Start.ps1 -Bootstrap
.\scripts\news-search\Start.ps1
.\scripts\news-search\Stop.ps1
```

The first command installs and starts the helper. Later starts reuse the installed
venv. The default WSL distro is `FinAgentFinalV1`; pass `-Distribution` explicitly
to use another distro with Python 3.12 and git. These commands do not open a new
window, register a system service, enable automatic restarts or change system packages.

All runtime files stay under `/root/.local/kltn-news-search-20261107` in that distro:

- `source/`: detached official Git source at the commit in `source-pin.json`.
- `venv/`: dedicated Python environment; official `requirements.txt` stays unchanged.
- `config/`: private settings and a generated secret, readable only by root.
- `logs/`: installation and server logs.
- `receipts/`: source/configuration/bootstrap digests, pip download reports and freeze,
  plus the most recent local health receipt.
- `process.json`: PID, process group, command and Linux start-time identity.

`Stop.ps1` signals only that recorded process group after checking its live
identity. Start refuses an occupied port. No process is killed by name or port.
Stopping the helper retains the isolated installation and receipts.

The runtime settings copy `infra/searxng/settings.yml` and change only the local
server settings: `127.0.0.1:8888`, debug disabled and a generated private secret.
Only DuckDuckGo, Google and Google News remain enabled; JSON stays enabled.
TLS verification and search-engine defaults remain intact. The server uses the
upstream local Flask runner, suitable for this loopback-only helper.

Installation follows the upstream [isolated virtualenv workflow](https://docs.searxng.org/admin/installation-searxng.html).
On WSL installations without `ensurepip`, the manager uses the official
[PyPA get-pip bootstrap](https://pip.pypa.io/en/stable/installation/#get-pip-py)
inside this venv. All requirements must have binary wheels; a missing wheel or
dependency fails installation and leaves details in `logs/bootstrap.log` rather
than installing system packages or substituting another source.

Read-only local status, without performing a search:

```powershell
wsl.exe -d FinAgentFinalV1 -u root -- /usr/bin/python3 /mnt/d/KLTN/scripts/news-search/manage.py status
Invoke-RestMethod http://127.0.0.1:8888/healthz
```

Start checks only `/healthz` and `/config`. It does not issue search queries,
fetch articles or call a language model. External engine availability still
requires a separate, explicitly budgeted discovery check.
