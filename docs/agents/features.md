# Feature notes

Per-feature architectural notes (Apprise, history, timelapse, Home Assistant, filament profiles and hotend bounds, printer selector, debug tab, bed level map), moved verbatim from AGENTS.md. The always-needed summary stays in `AGENTS.md`.

## Feature Notes

Feature details (service locations, behavior, API endpoints) are documented in the Web API Reference
and Web Services Reference sections above. Brief architectural notes per feature:

### Apprise Notifications
- Client: `libflagship/notifications/apprise_client.py`; Notifier: `web/notifications.py` (`AppriseNotifier`)
- Events: print started/finished/failed, GCode uploaded, progress (every 25% by default)
- Snapshots: live camera via ffmpeg (optional light control with `APPRISE_SNAPSHOT_LIGHT`); falls back to GCode preview image
- Config: Setup → Notifications tab or `APPRISE_*` env vars; stored in `default.json` under `notifications.apprise`

### Print History
- `web/service/history.py` (`PrintHistory`), SQLite at `~/.config/ankerctl/history.db`
- Config: `PRINT_HISTORY_RETENTION_DAYS` (default 90), `PRINT_HISTORY_MAX_ENTRIES` (default 500)

### Timelapse
- `web/service/timelapse.py` (`TimelapseService`), UI: `static/tabs/timelapse.html`, requires `ffmpeg`
- Light control: `TIMELAPSE_LIGHT=snapshot` (per-frame) or `session` (whole capture)

### Home Assistant Integration
- `web/service/homeassistant.py` (`HomeAssistantService`); started by `MqttQueue`
- Config: `HA_MQTT_*` env vars or Setup tab

### Filament Profiles
- `web/service/filament.py` (`FilamentStore`), SQLite at `~/.config/ankerctl/filament.db`
- Preheat sends `M104 S<nozzle_temp_other_layer>` and `M140 S<bed_temp_other_layer>` via MQTT
- UI tab: `static/tabs/filaments.html` (between History and Timelapse in navbar)
- **Nozzle temperature bounds:** the effective max nozzle temperature is 260°C on the stock hotend
  or 300°C with the **All-Metal Hotend** setting enabled, and always 300°C on an M5C (`V8110`,
  listed in `ALL_METAL_HOTEND_MODELS` in `cli/model.py`, which ships with an all-metal hotend).
  `Printer.model` is the hardware code (`V8111` = M5, `V8110` = M5C), never the product name;
  `cli.model.printer_model_name()` maps it. Bed max is always 100°C (`HOTEND_BED_MAX_C`
  in `cli/model.py`). This is a **per-printer** setting, toggled at **Setup tab → Printer → Hotend**
  (checkbox "All-Metal Hotend (raises nozzle limit to 300°C)") — not in the Filaments tab, despite
  living conceptually next to filament temperature settings; it shipped there first and was moved.
  Backend: `GET/POST /api/settings/filament-service` carries an independent `all_metal_hotend`
  field and the resulting `nozzle_max_temp` (which the Home tab's nozzle input uses as its `max`)
  alongside the rest of that endpoint's tuning payload; resolved server-side by
  `_hotend_all_metal_enabled()` / `_hotend_nozzle_max_c()` in `web/filament_swap.py`, backed by
  `HOTEND_STANDARD_NOZZLE_MAX_C = 260` / `HOTEND_ALL_METAL_NOZZLE_MAX_C = 300` in `cli/model.py`.
  Every server-side code path that sets a nozzle target — raw GCode temperature commands are not
  intercepted, but filament-profile apply, Filament Service preheat, and manual-swap preheat all
  are — clamps through `_hotend_nozzle_max_c()`, and unresolvable config always falls back to the
  lower/safer 260°C ceiling. Known side effect: existing manual preheat values above 260°C on a
  stock-hotend printer get silently clamped down the next time they're saved.
- **Filament Service (swap wizard):** guided (automatic) or manual filament-swap flow — homes,
  raises Z, parks, heats, unloads, prompts, loads, purges, cools. Endpoints under
  `/api/filaments/service/*` and `/api/settings/filament-service*` (see Web API Reference).
  Tuning defaults come from the `FILAMENT_*` env vars (see Environment Variables) and are also
  editable per-deployment via the local JSON file at `/api/settings/filament-service/advanced`.

### Printer Selector
- Navbar dropdown when multiple printers configured; persisted as `active_printer_index` in `default.json`
- `PRINTER_INDEX` env var locks selection (`POST /api/printers/active` returns 403)
- Switching printers is **not** blocked by an in-progress print: `MqttQueue`/`PPPPService`/`VideoQueue`
  are per-printer instances (see Web Services Reference), so a print or timelapse running on a
  non-active printer keeps running when the UI switches to a different one. Switching to a model in
  `UNSUPPORTED_PRINTERS` (currently just the eufyMake E1 UV printer, `V8260`) is rejected with 403.

### Printer Address (LAN search and manual IP)
- Setup -> Refresh Printer IP: "Find Printer on LAN" (`POST /api/printers/lan-search`) searches
  every local network the host is on (on Linux, each interface's directed broadcast as well as
  `255.255.255.255`; `libflagship/lanbroadcast.py`); "Save IP" (`POST /api/printers/ip`) sets the
  active printer's IPv4 address by hand. Reload Services afterwards. CLI: `pppp lan-search`,
  `config manual --ip`.

### MQTT Broker (cloud or local, opt-in)
- `ANKERCTL_MQTT_BROKER=cloud` (default) or `local`; `cli/broker.py` resolves and validates the
  local settings, `cli/mqtt.py` connects (`_mqtt_open_local`: CA-verified, host name included,
  `-k` ignored, its own broker account). Setup -> Printer MQTT Broker shows the broker, ankerctl's
  connection and whether the printer is talking to it (`/api/health/details`). Broker tooling:
  `offline/` (Mosquitto stack, `setup-certs.sh`, `setup-users.sh`) and
  `scripts/mqtt_broker_tool.py` (`passwd`, `acl`, `probe`). User docs:
  `documentation/local-mqtt-broker.md`.

### Debug Tab (`ANKERCTL_DEV_MODE=true`)
- 7 sub-tabs (`static/tabs/debug.html`): Inspector (`/api/debug/state`), Reports
  (`/api/debug/printer-report/<name>`), Controls (debug logging toggle), Simulation (fake events),
  Services (health panel + restart + PPPP connectivity test), Logs (log viewer), Browser
  (client-side clipboard/camera capability self-tests, no backend calls)
- All `/api/debug/*` endpoints require auth; see Debug Endpoints table in Web API Reference

### Bed Level Map
- `GET /api/printer/bed-leveling` — sends `M420 V`, parses `BL-Grid-*` lines (~15s, do not call during print)
- Returns: `{"grid": [[...], ...], "min": float, "max": float, "rows": 7, "cols": 7}`
- `GET /api/printer/bed-leveling/last` — most recent saved grid from `ANKERCTL_LOG_DIR/bed_leveling/YYYYMMDD_HHMMSS_p<printer index>.bed` (older files without the `_p` suffix are still read)
- Frontend: Setup tab heatmap (blue=low, red=high), before/after comparison via `localStorage` snapshots
- ct=1007 during G29: `value` = current probe index (50 total: 1 center + 7×7)
