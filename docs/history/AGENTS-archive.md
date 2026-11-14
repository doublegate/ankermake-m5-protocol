# History archive for AGENTS.md

## Archived from AGENTS.md on 2026-10-07

<!-- source lines 390-569 -->
### General Endpoints

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `GET` | `/` | No | Render main UI page |
| `GET` | `/api/health` | No | Liveness probe — always returns `{"status": "ok"}` |
| `GET` | `/api/version` | No | OctoPrint-compatible version info |
| `GET` | `/video` | No | Raw H.264 video stream (use `?for_timelapse=1` to bypass the `video_enabled` gate for the local timelapse client) |
| `GET` | `/api/console/logs` | Yes | In-memory rolling console log buffer; `?limit=` (default 200, max 1000), `?after=` (id cursor); size set by `ANKERCTL_CONSOLE_BUFFER_LINES` |

### Configuration Endpoints

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `POST` | `/api/ankerctl/config/upload` | Yes | Upload `login.json` file. No special setup-time exemption (see Authentication Rules) — required whenever a key is configured, even before any printer is set up. |
| `POST` | `/api/ankerctl/config/import-slicer` | Yes | Auto-detect and import the local slicer/eufyMake Studio login cache |
| `POST` | `/api/ankerctl/config/login` | Yes | Email/password login (incl. CAPTCHA flow) |
| `GET` | `/api/ankerctl/server/reload` | Yes | Reload config + restart all services |
| `POST` | `/api/ankerctl/config/upload-rate` | Yes | Set upload rate; form field `upload_rate_mbps` (choices: 5, 10, 25, 50, 100) |

### Printer Selection Endpoints

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `GET` | `/api/printers` | Yes | List configured printers + `active_index` + `locked` flag |
| `POST` | `/api/printers/lan-search` | Yes | Broadcast LAN search, persist matching printer IPs, return discovery results |
| `POST` | `/api/printers/active` | Yes | Switch active printer; JSON body `{"index": N}`. Returns 403 if `PRINTER_INDEX` env var is set (locked) or the target printer's model is in `UNSUPPORTED_PRINTERS`; 400 if index is out of range. **Not** blocked by an in-progress print — per-printer MQTT/video/PPPP services stay attached to their own printer index, so switching the active/UI printer does not interrupt a running print or its timelapse. |

### Files / Slicer Integration Endpoints

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `POST` | `/api/files/local` | Yes | OctoPrint-compatible upload; form fields `file` (GCode), `print` (bool). Upload-only requests are allowed while printing; requests that would start a new print return 409 if a print is already active/pending. |
| `GET` | `/api/files/printer` | No | Browse files on printer/USB storage; `?source=onboard\|usb`, `?value=` (raw storage-source int, overrides `source`) |
| `GET` | `/api/files/printer/thumbnail` | Yes | Proxy a stored file's thumbnail; `?path=`, `?source=` |
| `POST` | `/api/files/printer/print` | Yes | Start a print from a file already on printer/USB storage |

### Printer Control Endpoints

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `POST` | `/api/printer/gcode` | Yes | Send GCode; JSON body `{"gcode": "G28"}`. Motion/mesh-disabling commands (`G0/G1/G2/G3/G28/G29/G90/G91/G92/M18/M84`, `M420 S0`) blocked while printing (409). |
| `POST` | `/api/printer/home` | Yes | Home an axis; JSON body `{"axis": "all"\|"xy"\|"z"}`; blocked while printing (409) |
| `POST` | `/api/printer/control` | Yes | Print state control; JSON body `{"value": N}` — see Print Control Values below. `value=0` (restart) additionally 409s if there is no active/pending print to restart. |
| `POST` | `/api/printer/autolevel` | Yes | Start auto-leveling (G29); blocked while printing (409) |
| `POST` | `/api/mqtt/reconnect` | Yes | Cancel the MQTT reconnect back-off and attempt to reconnect immediately |
| `GET` | `/api/printer/z-offset` | Yes | Current Z-offset state; auto-refreshes via a live MQTT read if the cached value is stale |
| `POST` | `/api/printer/z-offset/refresh` | Yes | Force a live Z-offset read via MQTT (ct=1021) |
| `POST` | `/api/printer/z-offset` | Yes | Set absolute Z-offset; JSON body `{"target_mm": N}`. Clamped to ±2.0mm (`Z_OFFSET_MIN_MM`/`_MAX_MM` — no documented safe range exists from Anker, this is a conservative bound chosen to prevent bed crashes) |
| `POST` | `/api/printer/z-offset/nudge` | Yes | Relative Z-offset adjustment; JSON body `{"delta_mm": N}`; same ±2.0mm clamp |
| `GET` | `/api/printer/bed-leveling` | Yes | Read 7×7 bed level grid via M420 V (takes ~15s); blocked while printing (409) |
| `GET` | `/api/printer/settings-summary` | Yes | Dump of misc. printer settings (best-effort GCode queries); blocked while printing (409) |
| `GET` | `/api/printer/runtime-state` | Yes | Consolidated live state payload (used by the timelapse-current-print controls) |
| `GET` | `/api/printer/alerts` | No | Polled in-memory alert ring buffer; `?limit=` (default 20), `?after=` (id cursor); size set by `ANKERCTL_PRINTER_ALERT_BUFFER_SIZE` |
| `GET` | `/api/printer/bed-leveling/last` | Yes | Most recently saved `.bed` grid from `ANKERCTL_LOG_DIR/bed_leveling/` |
| `GET` | `/api/snapshot` | Yes | Capture a JPEG snapshot via ffmpeg from the active camera; also archives to timelapse manual snapshots; returns file download |

**Print Control Values (ZZ_MQTT_CMD_PRINT_CONTROL, empirically verified):**

| Value | Action |
|-------|--------|
| `2` | Pause print |
| `3` | Resume paused print |
| `4` | Stop/cancel print |
| `0` | Restart print from beginning (409 if nothing is printing/pending) |

### Camera Endpoints

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `GET` | `/api/settings/camera` | Yes | Resolve camera config + effective stream/snapshot source for the requested printer |
| `POST` | `/api/settings/camera` | Yes | Update per-printer camera settings (source, external URL, etc.); URLs validated against an `http`/`https`/`rtsp`/`rtmp` allowlist |
| `POST` | `/api/settings/launcher-bat` | Yes | Generate a downloadable Windows launcher `.bat`; JSON body `{"install_dir": "..."}` |
| `GET` | `/api/camera/frame` | Yes | Single JPEG frame via ffmpeg from the selected camera source |
| `GET` | `/api/camera/stream` | Yes | Persistent MJPEG multipart preview stream; `?fps=`, `?quality=`, `?source=` |

### Notification Endpoints

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `GET` | `/api/notifications/settings` | Yes | Return current Apprise config (contains API keys) |
| `POST` | `/api/notifications/settings` | Yes | Update Apprise config; JSON body `{"apprise": {...}}` |
| `POST` | `/api/notifications/test` | Yes | Send test notification; optionally pass `{"apprise": {...}}` to override settings |

### Settings Endpoints

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `GET` | `/api/settings/timelapse` | Yes | Return current per-printer timelapse config |
| `POST` | `/api/settings/timelapse` | Yes | Update timelapse config; JSON body `{"timelapse": {...}}`; auto-reloads service |
| `GET` | `/api/settings/mqtt` | Yes | Return current Home Assistant MQTT config (contains broker password) |
| `POST` | `/api/settings/mqtt` | Yes | Update HA MQTT config; JSON body `{"home_assistant": {...}}`; auto-reloads service |
| `GET` | `/api/settings/filament-service` | Yes | Filament Service tuning config, including the per-printer `all_metal_hotend` flag (see Filament Profiles feature note) |
| `POST` | `/api/settings/filament-service` | Yes | Update Filament Service tuning config, including `all_metal_hotend` |
| `GET` | `/api/settings/filament-service/advanced` | Yes | Read advanced local JSON filament-swap GCode command overrides (creates the file with defaults on first read) |
| `POST` | `/api/settings/filament-service/advanced/open` | Yes | Open the advanced config file with the OS's default application (`os.startfile` on Windows, `xdg-open`/`open` elsewhere) so a local operator can hand-edit it. Path is server-fixed (not user-supplied), so this is a local-editing convenience, not an arbitrary-file-open vector — but it does mean a POST to this route spawns a GUI application on the host, which only makes sense for a local single-user deployment. |

### Print History Endpoints

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `GET` | `/api/history` | Yes | Paginated history; `?limit=` (default 50, max 500), `?offset=`, `?filter=active\|all\|<printer_index>` (default `active`). Returns `{"entries": [...], "total": N}` |
| `DELETE` | `/api/history` | Yes | Clear history within the `?filter=` scope; 409 if an entry in scope is still in progress |
| `POST` | `/api/history/delete` | Yes | Bulk-delete by id list; JSON body `{"ids": [...]}`; blocks deleting an in-progress entry |
| `GET` | `/api/history/<id>/thumbnail` | Yes | Entry thumbnail (local archive or proxied `preview_url`) |
| `POST` | `/api/history/<id>/reprint` | Yes | Re-upload the archived GCode for a history entry and start a print |

### Filament Profile Endpoints

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `GET` | `/api/filaments` | Yes | List all filament profiles |
| `POST` | `/api/filaments` | Yes | Create a profile; JSON body with profile fields |
| `PUT` | `/api/filaments/<id>` | Yes | Update a profile; JSON body with fields to change |
| `DELETE` | `/api/filaments/<id>` | Yes | Delete a profile |
| `POST` | `/api/filaments/<id>/apply` | Yes | Send M104/M140 to printer with profile temperatures; nozzle target clamped to the active hotend's max (see Filament Profiles feature note) |
| `POST` | `/api/filaments/<id>/duplicate` | Yes | Duplicate profile (appends " (copy)" to name) |
| `GET` | `/api/filaments/service/swap` | Yes | Current filament-swap-wizard state for the requested printer |
| `POST` | `/api/filaments/service/preheat` | Yes | Preheat nozzle to a profile's temperature; JSON body `{"profile_id": N}` |
| `POST` | `/api/filaments/service/move` | Yes | Quick extrude/retract move with auto-heat-wait |
| `POST` | `/api/filaments/service/swap/start` | Yes | Begin a guided (automatic) or manual filament swap; 409 if a swap is already in progress |
| `POST` | `/api/filaments/service/swap/confirm` | Yes | Advance the swap to its load/purge phase; requires a matching swap token |
| `POST` | `/api/filaments/service/swap/cancel` | Yes | Abort the in-progress swap and cool the nozzle |

### Timelapse Endpoints

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `GET` | `/api/timelapses` | Yes | List assembled MP4 videos; returns `{"videos": [{filename, size_bytes, created_at}], "enabled": bool}` |
| `GET` | `/api/timelapse-snapshots` | Yes | List manual/timelapse snapshot collections |
| `POST` | `/api/timelapse/current/start` | Yes | Start timelapse capture for the print currently in progress |
| `POST` | `/api/timelapse/current/dismiss` | Yes | Dismiss the "start timelapse?" offer for the current print |
| `POST` | `/api/timelapse/current/pause` | Yes | Pause timelapse capture for the current print |
| `POST` | `/api/timelapse/current/resume` | Yes | Resume a paused capture for the current print |
| `POST` | `/api/timelapse/current/stop` | Yes | Stop and finalize capture for the current print |
| `GET` | `/api/timelapse/<filename>` | Yes | Download a video file (MP4) — auth required for GET too, see Authentication Rules |
| `DELETE` | `/api/timelapse/<filename>` | Yes | Delete a video |
| `GET` | `/api/timelapse-snapshot/<collection>/<filename>` | Yes | Download/preview a single snapshot JPEG |
| `DELETE` | `/api/timelapse-snapshot/<collection>` | Yes | Delete an entire snapshot collection (or discard a resumable pause) |
| `DELETE` | `/api/timelapse-snapshot/<collection>/<filename>` | Yes | Delete a single snapshot JPEG |

### WebSocket Endpoints

| Path | Direction | Description |
|------|-----------|-------------|
| `/ws/mqtt` | Server → Client | Raw MQTT message stream (JSON objects from MqttQueue) |
| `/ws/video` | Server → Client | Raw H.264 video frame stream; ref-counts viewer connect/disconnect |
| `/ws/pppp-state` | Server → Client | PPPP connection status (`{"status": "dormant"\|"connected"\|"disconnected", "source": "service"\|"probe"\|"none"}`) |
| `/ws/upload` | Server → Client | File upload progress events from FileTransferService |
| `/ws/ctrl` | Bidirectional | Light control (`{"light": bool}`), video quality (`{"video_profile": "sd"\|"hd"\|"fhd"}`), video enable/disable (`{"video_enabled": bool}`) |

All five routes enforce auth inline via `_validate_ws_auth()` when `ANKERCTL_API_KEY` is set — see Authentication Rules above.

### Debug Endpoints (ANKERCTL_DEV_MODE=true only)

| Method | Path | Auth Required | Description |
|--------|------|--------------|-------------|
| `GET` | `/api/debug/state` | Yes | MqttQueue internal state JSON |
| `POST` | `/api/debug/config` | Yes | Set debug logging; JSON body `{"debug_logging": bool}` |
| `POST` | `/api/debug/simulate` | Yes | Fire simulated event; JSON body `{"type": "...", "payload": {...}}`; 409 if a real print is currently in progress |
| `GET` | `/api/debug/services` | Yes | Service health summary (state, refs, type) |
| `POST` | `/api/debug/services/<name>/restart` | Yes | Restart a named service asynchronously |
| `POST` | `/api/debug/services/<name>/test` | Yes | Run a PPPP connectivity probe for a `pppp:<idx>` service |
| `GET` | `/api/debug/logs` | Yes | List log files in `ANKERCTL_LOG_DIR` |
| `GET` | `/api/debug/logs/<filename>` | Yes | Tail log file; query param `?lines=N` (default 500) |
| `GET` | `/api/debug/bed-leveling` | Yes | Same as `/api/printer/bed-leveling` (debug alias); blocked while printing (409) |
| `GET` | `/api/debug/printer-report/<name>` | Yes | Read a named printer diagnostic report; blocked while printing (409) |

**Simulation event types** (`POST /api/debug/simulate`):

| type | payload fields | Description |
|------|---------------|-------------|
| `start` | `filename` | Simulate print start |
| `finish` | `filename` | Simulate print finish |
| `fail` | `filename` | Simulate print failure |
| `progress` | `progress` (0-100), `filename`, `elapsed`, `remaining` | Emit fake progress |
| `temperature` | `temp_type` (`nozzle`/`bed`), `current`, `target` (1/100 °C units) | Emit fake temperature |
| `speed` | `speed` (mm/s) | Emit fake speed |
| `layer` | `current_layer`, `total_layers` | Emit fake layer notification |

