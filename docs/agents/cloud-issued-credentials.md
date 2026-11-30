# Cloud-issued credentials: what the config holds and what LAN operation needs

Anker has stopped making 3D printers. Today `config login` and `config import` are the only
ways ankerctl gets a printer's keys, and both call the AnkerMake cloud. This page lists every
field of `~/.config/ankerctl/default.json` (classes `Account` and `Printer` in `cli/model.py`),
where it comes from, and which features need it. Field names and purpose only: no values belong
in this page, in an issue, or in a log.

Short version: back up `default.json` (`ankerctl config export`). Five values cannot be recovered from the cloud once it
is gone: **`mqtt_key`**, **`p2p_key`**, **`sn`**, **`p2p_duid`** and **`user_id`** (`sn` and
`p2p_duid` can also be read from the printer itself).
`ankerctl config manual` rebuilds a working config from them without any cloud call.

## How the cloud fills the config

| Cloud call | When | Fields it supplies |
|---|---|---|
| `POST /v2/passport/login` (or a slicer `login.json`) | `config login`, `config import` | `auth_token`, region (from `ab_code`) |
| `GET /v1/passport/profile` | same | `user_id`, `email`, `country` |
| `POST /v1/app/query_fdm_list` | same | every `Printer` field except `p2p_key` |
| `POST /v1/app/equipment/get_dsk_keys` | same | `p2p_key` |

Nothing else calls the cloud's HTTP API at runtime. The one runtime exception is the outdated-
config refresh (`attempt_config_upgrade`), which reuses `auth_token`. The MQTT broker is the
cloud's too (see the last section).

## `Account`

| Field | Cloud source | Used for | LAN operation needs it? |
|---|---|---|---|
| `auth_token` | login | Cloud HTTP calls only (config fetch, outdated-config refresh). Never used by MQTT, PPPP or the web UI at runtime | **No** (cloud only). Empty in a manual config |
| `region` | login (`ab_code`) / country | Selects the cloud API host and the MQTT broker host (`make-mqtt` or `make-mqtt-eu`) | Only to pick the broker hostname, which a local broker answers via DNS |
| `user_id` | profile | MQTT username `eufy_<user_id>` on Anker's broker; `accountId` in the PPPP `START_LIVE` command (camera) | **Yes, for the camera**; for MQTT only while Anker's broker is used |
| `email` | profile | MQTT password on Anker's broker; shown in the Setup tab | Only while Anker's broker is used |
| `country` | profile | Region guess for the login form | No |

## `Printer`

| Field | Cloud source (`query_fdm_list` key) | Used for | LAN operation needs it? | Recoverable without the cloud? |
|---|---|---|---|---|
| `sn` | `station_sn` | MQTT topic path (`/device/maker/<sn>/...`) and the MQTT client's printer identity | **Yes** (all MQTT: telemetry, control, GCode) | Printed on the printer's label; also in `default.json` |
| `mqtt_key` | `secret_key` (hex) | AES key of every MQTT payload, end to end between ankerctl and the printer | **Yes** (all MQTT) | **No.** Server-issued random secret, no local derivation |
| `p2p_duid` (alias `p2p_did`) | `p2p_did` | PPPP device ID for the LAN handshake (upload, start print, camera) | **Yes** (all PPPP) | Yes: the printer reports it in its LAN-search reply (`pppp lan-search`) |
| `p2p_key` | `dsk_key` (from `get_dsk_keys`) | `encryptkey` of the PPPP `START_LIVE` command | **Yes, for the camera** only (uploads and prints work without it) | **No** |
| `ip_addr` | `ip_addr` | PPPP target address | **Yes** (all PPPP) | Yes: LAN search fills it in; a DHCP reservation keeps it stable |
| `model` | `station_model` (`V8111` M5, `V8110` M5C) | Camera support, hotend temperature ceiling, product name | Yes, but it is public knowledge | Yes |
| `name` | `station_name` | Display only | No | Any name works |
| `id` | `station_id` | Printer ordering at import | No | Not needed |
| `create_time`, `update_time` | same | Display only | No | Not needed |
| `wifi_mac` | `wifi_mac` | Display only (`config show`) | No | On the printer / router |
| `api_hosts`, `p2p_hosts` | `app_conn`, `p2p_conn` (decoded init strings) | PPPP WAN rendezvous servers; the LAN path never uses them | No | Not needed |

## Local state that never came from the cloud

These live next to `default.json` and are not secrets issued by Anker, but losing them loses
user data or settings:

- `default.json` preference sections: `upload_rate_mbps`, `notifications`, `timelapse`,
  `home_assistant`, `filament_service`, `camera`, `active_printer_index`.
- `history.db` (print history) and `filament.db` (filament profiles): SQLite in WAL mode, so a
  plain file copy of a live database can be inconsistent. `config export` takes them with the
  SQLite online backup API.
- `api_key.json` (web UI key) and the session/camera-token secret files: local and regenerable.

## What still needs the cloud

- **Cloud login / config fetch** (`config login`, `config import <login.json>`, the Setup tab's
  "Fetch Config From AnkerMake Server" and slicer import): these exist to talk to the cloud.
- **Outdated-config refresh**: needs `auth_token` and the cloud; a config without a cloud
  account (`auth_token` empty, as `config manual` writes it) says "requires the AnkerMake
  cloud" instead of calling it.

When the cloud cannot be reached, the login and login-file import say so ("requires the
AnkerMake cloud, which cannot be reached") and point at Offline / manual setup and backup
restore. The Setup tab shows a notice for a config without a cloud account; `config show`
prints "(none: no cloud account)". A missing `user_id`/`email` is reported as a warning when
MQTT connects to Anker's broker, and a missing `user_id` when live video starts.
- **The MQTT broker**: ankerctl and the printer both connect to Anker's broker. If it goes away,
  telemetry and MQTT control need a local broker that the printer is redirected to (phase 8 of
  the roadmap); `sn` and `mqtt_key` are what keep the payloads readable then.
- ankerctl has no firmware-update or remote-access (WAN PPPP) feature, so nothing else depends
  on the cloud.

Background: `documentation/offline-feasibility.md` (what works with and without the cloud).
