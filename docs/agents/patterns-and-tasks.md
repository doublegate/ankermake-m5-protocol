# Code patterns, protocol quick reference and common tasks

Idioms (Click, env object, MQTT, PPPP, WebSocket, logging), protocol quick reference and step-by-step common tasks, moved verbatim from AGENTS.md. The always-needed summary stays in `AGENTS.md`.

## Key Patterns and Idioms

### Click CLI Structure

```python
@main.group("groupname", help="Group description")
@pass_env
def groupname(env):
    env.load_config()


@groupname.command("subcommand")
@click.argument("arg", required=True)
@click.option("--flag", "-f", is_flag=True, help="Description")
@pass_env
def groupname_subcommand(env, arg, flag):
    """Docstring becomes help text."""
    # Implementation
```

### Environment Object Pattern

Commands use `@pass_env` decorator to access shared state:

```python
env.config  # Configuration manager
env.printer_index  # Selected printer (0-based)
env.insecure  # TLS verification flag
env.pppp_dump  # PPPP debug log path
env.mqtt_ca_cert  # CA cert path for local MQTT TLS verification (--mqtt-ca-cert / ANKERCTL_MQTT_CA_CERT)
```

### MQTT Command Pattern

```python
client = cli.mqtt.mqtt_open(env.config, env.printer_index, env.insecure, env.mqtt_ca_cert)
cmd = {
    "commandType": MqttMsgType.ZZ_MQTT_CMD_GCODE_COMMAND.value,
    "cmdData": "G28",
    "cmdLen": 3,
}
client.command(cmd)
response = client.await_response(MqttMsgType.ZZ_MQTT_CMD_GCODE_COMMAND)
```

### GCode Dump Pattern (for long responses)

```python
# Collects all response packets within a time window
msgs = cli.mqtt.mqtt_gcode_dump(client, "M420 V", collect_window=4.0)
combined = "\n".join(msg.get("resData", "") for msg in msgs)
```

### PPPP File Transfer Pattern

```python
api = cli.pppp.pppp_open(env.config, env.printer_index, dumpfile=env.pppp_dump)
fui = FileUploadInfo.from_data(data, filename, user_name="ankerctl", ...)
cli.pppp.pppp_send_file(api, fui, data, rate_limit_mbps=rate_limit_mbps)
api.aabb_request(b"", frametype=FileTransfer.END)  # Start print
api.stop()
```

### WebSocket Stream Pattern

```python
# Frontend: AutoWebSocket class with auto-reconnect in static/js/core/websocket.js
# Backend: service.notify() → ServiceManager.stream() → WebSocket
@sock.route("/ws/mqtt", bp=bp)  # web/routes/ws.py: routes live on blueprint `ws`
def mqtt_ws(sock):
    for data in app.svc.stream("mqttqueue"):
        sock.send(json.dumps(data))
```

`ServiceManager.stream()` uses a `Queue` tapped into `service.handlers`. It yields
items with a 1-second timeout to avoid blocking when the service stops.

### MQTT Message Flow (WebSocket to Frontend)

1. Printer sends message on MQTT topic `/phone/maker/{SN}/notice`.
2. `MqttQueue.worker_run()` → `client.fetch()` decrypts and returns payload dicts.
3. For ct=1052, `total_layer` is overridden with `_gcode_layer_count` if set.
4. `self.notify(obj)` sends raw dict to all handlers → WebSocket stream → frontend.
5. `self._forward_to_ha(obj)` processes same payload for Home Assistant updates: one reader per
   `commandType` (`_HA_READERS`: `_ha_nozzle_temp`, `_ha_bed_temp`, `_ha_fan_speed`, `_ha_print_speed`,
   `_ha_layer`, `_ha_print_schedule`).
6. `self._handle_notification(obj)` processes for Apprise, print history, and timelapse. It dispatches by
   `commandType`: `_handle_preview_update` (1044), `_handle_stop_confirmation` (1057 reply 0 after a stop),
   `_handle_printer_state` (1000; one `_on_state_*` method per value) and `_handle_print_schedule` (1001).
   A completed print always goes through `_record_completed_print()`. Its behaviour is pinned by the golden
   trace in `tests/test_mqtt_notification_trace.py` (`tests/data/mqtt_notification_trace.json`).

**Frontend** receives raw JSON and dispatches by `commandType`. No normalization of the
0-1000 `progress` scale is done server-side for WebSocket; the frontend handles display.

### Logging Convention

```python
import logging

log = logging.getLogger(__name__)  # preferred
# Named loggers with explicit names are also acceptable:
log = logging.getLogger("mqtt")  # produces mqtt.log when ANKERCTL_LOG_DIR is set
```

Named loggers that write to separate files: `mqtt`, `web`, `history`, `timelapse`, `homeassistant`
(and their children: `web.lib.service` also reaches `web.log`).
Every record propagates to the root logger's handlers: `ankerctl.log`, stdout and the web console
buffer (`web/logbuffers.py`), at the root logger's level (`-q`/`-v`). Never log through the root
logger itself (`import logging as log`, `logging.info(...)`): ruff `LOG015` and
`tests/test_module_loggers.py` reject it. Do not set a level on a module logger.

`cli/logfmt.py` is the single source of truth for logging setup. Call `setup_logging(level, log_dir)`.

## Protocol Reference

See `documentation/MQTT_COMMANDS.md` for the full MQTT command type reference, topic structure, encryption details, payload examples, and notification type table.

**Key topics (quick reference):**
- **To Printer:** `/device/maker/{SN}/command`, `/device/maker/{SN}/query`
- **From Printer:** `/phone/maker/{SN}/notice`, `/phone/maker/{SN}/command/reply`

**Most-used command types:** `ZZ_MQTT_CMD_GCODE_COMMAND` (0x0413, ct=1043), `ZZ_MQTT_CMD_PRINT_CONTROL` (0x03f0, ct=1008: 2=pause, 3=resume, 4=stop), `ZZ_MQTT_CMD_AUTO_LEVELING` (0x03ef).

**Key notification types:** ct=1000 (state: 0=idle, 1=printing, 2=paused, 8=aborted), ct=1001 (progress 0-10000 scale + time remaining/elapsed + filename + realSpeed), ct=1003/1004 (nozzle/bed temp in 1/100 °C), ct=1005 (`ZZ_MQTT_CMD_FAN_SPEED`, part cooling fan speed as a percent, forwarded to HA as `fan_speed`), ct=1007 (auto-level probe progress), ct=1044 (file path at print start), ct=1052 (layer counts — not used for % progress, use ct=1001 instead).

## Common Tasks

### Adding a New CLI Command

1. Add command function in appropriate module (`cli/mqtt.py`, `cli/pppp.py`, etc.)
2. Register with Click decorator (`@group.command()`)
3. Use `@pass_env` for environment access
4. Follow existing patterns for consistency

### Adding a New MQTT Command Type

1. Check if type exists in `libflagship/mqtt.py` (MqttMsgType enum)
2. If new type needed, add to `specification/mqtt.stf` and run `make update` (regenerates
   `libflagship/mqtt.py` and `static/js/core/mqtt-msg-type.js`)
3. Implement handler following existing patterns, comparing `commandType` against the enum name
   (`MqttMsgType.ZZ_MQTT_CMD_...`), never against a bare number

### Adding a New Web Route

1. Add the route to the blueprint for its area in `web/routes/` (`@bp.get(...)`, `@bp.post(...)`);
   a new area gets a new module there, registered in `web/__init__.py`
2. If it modifies state, make it POST/PUT/DELETE (auth enforced automatically)
3. If it's a GET that should require auth, add path to `_PROTECTED_GET_PATHS` (`web/auth.py`)
4. If it's a debug-only route, define the view at module level in `web/routes/debug.py` and add
   it to `_DEV_ROUTES`, which `create_blueprint()` registers only with `ANKERCTL_DEV_MODE=true`
5. Do not open MQTT connections in a handler: use the per-printer `MqttQueue`
   (`runtime.borrow_mqtt()`) or a one-shot query in `web/printer_ops.py`
   (`tests/test_service_layer_boundary.py` enforces this)
6. Regenerate `tests/data/route_inventory.json` (see `docs/agents/development.md`)

### Adding a New Web Service

1. Create `web/service/<name>.py` inheriting from `Service` (from `web/lib/service.py`)
2. Implement `worker_init()`, `worker_start()`, `worker_run(timeout)`, `worker_stop()`
3. Register via `app.svc.register("<name>", MyService())` in `register_services()` in `web/lifecycle.py`
4. Access from Flask routes using `with app.svc.borrow("<name>") as svc:`

### Adding a Debug API Endpoint

Define the view at module level in `web/routes/debug.py` and add `(rule, methods, view)` to
`_DEV_ROUTES`; `create_blueprint()` registers that table only when `ANKERCTL_DEV_MODE=true`
(endpoint names are the view's name with the `debug.` prefix). Every `/api/` GET needs auth by
default (SEC-05) unless it is in `_PUBLIC_API_GET_PATHS`, and writes always do (`_check_api_key()`).

### Modifying Protocol Definitions

1. Edit specification files in `specification/*.stf`
2. Modify templates in `templates/` if structural changes needed
3. Run `make diff` to preview changes
4. Run `make update` to regenerate code
5. Test with CLI and web UI
