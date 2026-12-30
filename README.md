# Rinnai ECO ONE ECHONET Lite Monitor & Agent API

Zero-dependency Python 3.14 server for monitoring, historical data collection, read-only dashboard visualization, and loopback-only Agent API / command-queue control for a Rinnai ECO ONE hybrid water heater via ECHONET Lite.

## Features
- **Zero-dependency ECHONET Lite client** (`src/rinai_el/`):
  - Supports `Get`, `SetC`, property maps, Rinnai vendor meter history decoders (`0xF3`–`0xF8` hourly/daily/monthly), and strict `SAFE_SET_WHITELIST` enforcement (`02A601`: `0xB0/0xB6/0xB8/0xB9`, `027201`: `0x80/0x90/0x91/0xE3/0xE4`).
  - Handles ECO ONE's fixed UDP 3610 reply destination behavior and supports `RINAI_BIND_IP` to coexist cleanly with `nichicon-ess.service`.
- **Telemetry & History Collection** (`src/rinai_app/db.py`, `controller.py`):
  - Polls every 60s into SQLite (WAL mode), computing deltas and logging state transitions (`boiling`, `supplying`, gas `burner`, `bath_status`, faults).
  - Syncs built-in Rinnai meter histories (2 years monthly, 2 months daily, 2 days hourly) every 15m.
  - Optionally attaches live `nichicon` PV/grid/SOC context (`RINAI_NICHICON_API_URL`) for future Phase 3 low-cost boiling optimization.
  - Includes **away-mode keeper** (re-enforces `02A601:0xB0 = 0x43` if ECO ONE reverts during an active trip).
- **Read-Only Web UI** (`http://<HOST>:8101/`):
  - Self-contained responsive dark dashboard (no external CDNs, no control buttons).
  - Tank level, boiling/supply/bath/gas status, 24h SVG timeline, hourly/daily/monthly SVG energy charts, queue & event logs, and raw EPC diagnostics + CSV exports.
- **Loopback-Only Agent API & Command Queue**:
  - All mutating endpoints (`POST`/`DELETE`) strictly reject non-loopback clients with HTTP 403.
  - Persistent SQLite command queue supporting `not_before`, `expires_at`, and AND conditions.
  - Zero-dependency CLI (`scripts/ecoone_cmd.py`) and Antigravity skill (`ecoone-cmd`).

## Setup & Run
See [docs/systemd-setup.md](docs/systemd-setup.md) for dedicated secondary IP configuration on `vlan10` and systemd deployment.

```bash
cp .env.example .env
PYTHONPATH=src python3 -m rinai_app
```

## Tests
```bash
PYTHONPATH=src python3 -m unittest discover -s tests -v
```

## Docs
- [docs/discovery_report.md](docs/discovery_report.md)
- [docs/systemd-setup.md](docs/systemd-setup.md)
