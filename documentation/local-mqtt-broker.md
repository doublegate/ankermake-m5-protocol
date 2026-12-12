# Local MQTT broker (opt-in)

The printer and ankerctl normally meet on Anker's cloud MQTT broker. With a local broker, both
talk to a Mosquitto you run instead, and the cloud is out of the MQTT path. This is **opt-in**:
without the settings below, ankerctl behaves exactly as before (Anker's broker for the account's
region, the bundled certificate, `-k` as an explicit opt-out).

What is known and what is not (see [Open questions](#open-questions-printer-session)): one M5
firmware (V8111) connected to a local broker with a certificate from a local CA
([offline-feasibility.md](offline-feasibility.md), task T1). Whether other firmware versions
check the issuer, the host name or the dates, and which credentials the printer sends, is still
to be confirmed on a printer.

## How it fits together

```text
printer ──DNS: make-mqtt[-eu].ankermake.com = this host──► Mosquitto :8789 (TLS) ◄── ankerctl
          (signs in with its own account)                   accounts + ACL           (127.0.0.1, CA-verified,
                                                                                       its own account)
```

- **DNS:** the printer must resolve Anker's MQTT names to the broker host: a DNS rewrite on the
  router or a resolver (AdGuard, Pi-hole, dnsmasq), or a separate access point for the printer.
  ankerctl does not use those names in local mode, so the rewrite does not have to reach it.
- **TLS:** the broker presents a certificate from a local CA that names Anker's MQTT hosts (for
  the printer) and `localhost`, `127.0.0.1` and `::1` (for ankerctl). ankerctl verifies it
  against that CA, host name included.
- **Accounts:** no anonymous clients. ankerctl, the printer and the container health check each
  have an account in Mosquitto's password file; the ACL limits every account to the printer
  topic trees (`/phone/maker/#`, `/device/maker/#`, `/smart/maker/#`, `/server/maker/#`).
- **Payloads:** unchanged. Printer and ankerctl encrypt with the printer's MQTT key; the broker
  forwards ciphertext and needs no key.

## ankerctl settings

All environment variables (reference: [docs/agents/configuration.md](../docs/agents/configuration.md)).

| Variable | Default | Meaning |
|---|---|---|
| `ANKERCTL_MQTT_BROKER` | `cloud` | `cloud` or `local`. Anything else means `cloud`, with a warning. |
| `ANKERCTL_MQTT_LOCAL_HOST` | `127.0.0.1` | Broker host. Loopback only (`localhost`, 127.0.0.0/8, `::1`) unless `ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE=true`. Must be a name in the broker certificate. |
| `ANKERCTL_MQTT_LOCAL_PORT` | `8789` | Broker TLS port. |
| `ANKERCTL_MQTT_LOCAL_ALLOW_REMOTE` | `false` | Allow a broker on another machine (it receives ankerctl's broker password). |
| `ANKERCTL_MQTT_LOCAL_CA_CERT` | unset | The local CA certificate (`ca-cert.pem`). Required; falls back to `--mqtt-ca-cert` / `ANKERCTL_MQTT_CA_CERT`. The bundled Anker certificate is never used for the local broker. |
| `ANKERCTL_MQTT_LOCAL_USERNAME` | `ankerctl` | ankerctl's broker account (not the Anker account). |
| `ANKERCTL_MQTT_LOCAL_PASSWORD_FILE` | unset | File with that account's password, one line, mode 0600. Required. |

Rules that hold in local mode:

- The certificate is always verified, host name included. `-k/--insecure` does not apply to the
  local broker (ankerctl logs that it ignores it there); it still applies to Anker's cloud.
- A missing or refused setting stops the MQTT connection with a message naming the variable
  (the service retries with its usual back-off); nothing falls back to the cloud silently.
- No Anker account is needed for MQTT (a `config manual` setup works); the printer's MQTT key
  from the configuration still decrypts the messages.
- On every connect ankerctl logs the certificate the broker presented (subject, names, expiry)
  and warns 30 days before it expires.

**Switching back to the cloud** is one setting: `ANKERCTL_MQTT_BROKER=cloud` (or remove it) and
restart ankerctl. The local settings can stay in place. Point the printer's DNS back at the
real resolver as well, or the printer keeps looking for the local broker.

## Status in the web UI and the API

*Setup → Printer → Printer MQTT Broker* shows the broker in use (cloud, or the local host, port
and CA file), whether ankerctl is connected to it (or which setting is missing), and whether the
printer is talking to it: "Connected" when its last message is less than 60 s old.

The same data is in `GET /api/health/details` (API key required):

```json
"mqtt_broker": {"mode": "local", "host": "127.0.0.1", "port": 8789, "ca_cert": "/mqtt-certs/ca-cert.pem", "error": null},
"printers": {"0": {"mqtt": "Running", "last_message_age_sec": 2.1, "online": true, ...}}
```

## The offline Docker stack

`docker-compose_offline.yaml` runs Mosquitto (`offline/mosquitto/config/mosquitto.conf`,
`offline/mosquitto/config/acl`) and ankerctl in local mode on the host network.

1. **Certificates:** `bash offline/setup-certs.sh` writes into `offline/mosquitto/certs/`:
   `ca-key.pem` (0600; keep it off the machine once the broker certificate exists),
   `ca-cert.pem` (0644, what ankerctl trusts), `server-key.pem` (0640, group 1883 for the
   Mosquitto container) and `server-cert.pem`. Add names with `--san DNS:<name>` or
   `--san IP:<address>` (repeatable), for example when ankerctl connects from another host.
2. **Accounts:** `bash offline/setup-users.sh` generates random passwords for `ankerctl` and
   `healthcheck` into `offline/mosquitto/secrets/` (0600, never printed) and adds their hashes to
   `offline/mosquitto/config/passwd`. `ankerctl.password` is given to UID 1000, the ankerctl
   container's user (`ANKERCTL_UID=<uid>` for an image built with another UID); the password
   file keeps group 1883 for Mosquitto, also when the probe adds the printer's account later.
3. **The printer's account** (see below).
4. **DNS:** rewrite `make-mqtt.ankermake.com` and `make-mqtt-eu.ankermake.com` to this host.
5. `docker compose -f docker-compose_offline.yaml up -d`, then check the Setup tab.

The Mosquitto health check is a real TLS check: `mosquitto_sub` with the CA file, the host name
`localhost` (verified) and the `healthcheck` account. Mosquitto logs connections at notice level
to stdout (`docker logs mosquitto-anker`), one line per client with its client id and username.

### The printer's account

The broker admits no anonymous client, so the printer needs an account made from what it sends.
With Mosquitto stopped (port 8789 free) and the printer's DNS pointing at this host:

```bash
python3 scripts/mqtt_broker_tool.py probe \
    --cert offline/mosquitto/certs/server-cert.pem --key offline/mosquitto/certs/server-key.pem \
    --bind <address the printer reaches> --allow-ip <printer IP> \
    --passwd offline/mosquitto/config/passwd --printer-sn <printer serial>
```

Then restart the printer (it looks the broker up at boot). The probe accepts one connection
and prints what it saw: whether the TLS handshake completed, the server name the printer asked
for, the TLS version and cipher, and the MQTT CONNECT (protocol level, client id, keepalive,
username, and whether a password was sent, with its length). It stores the username and a hash
of the password in the password file, shows neither the password nor its hash, and refuses the
connection, so the printer retries. It stores only the account it was told to expect
(`--printer-sn` gives `eufy_fdm_<serial>`, the name an M5 was seen to send; `--expect-user`
names another), never `ankerctl` or `healthcheck`, and does not replace an existing entry
unless `--replace` is given; any other client is reported and nothing is written. Without
`--passwd` it only reports. Start Mosquitto again; the printer now signs in with its own
account. `--count N` watches several connection attempts; `--timeout` sets how long it waits.

If the printer sends no password, Mosquitto cannot admit it with a password file; this is one
of the open questions below.

### Certificate lifetime and renewal

The CA is valid for 10 years, the broker certificate for 825 days.
`bash offline/setup-certs.sh --check` exits 1 when the broker certificate expires within 30 days
(`--warn-days N`); `bash offline/setup-certs.sh --renew` issues a new one from the same CA (pass
the same `--san` options again) and Mosquitto needs a restart to load it. ankerctl trusts the
CA, so nothing changes on its side. Certificates made before v1.18.0 do not name `127.0.0.1`;
renew them before switching ankerctl to local mode.

## Open questions (printer session)

To be answered with the printer present (OctoPrint-RPi sprint 8.1, T-08.1-01). The probe and
the broker's own log answer each one; ankerctl's side is already verified by the tests below.

| Question | How to answer it |
|---|---|
| Which host name does the printer resolve for MQTT? | The DNS server's query log (the printer looks it up at boot), and the probe's "Server name asked for (SNI)". Add any other name to the certificate with `--san`. |
| Does it accept a certificate from a local CA? | Probe: "TLS handshake: completed". A failed handshake prints the TLS alert (for example `unknown ca` or `bad certificate`). |
| Does it check the host name? | Probe with a certificate from `setup-certs.sh --dir <scratch> --without-anker-names`: a completed handshake means it does not. |
| Does it check the dates? | Probe with a certificate from `setup-certs.sh --dir <scratch> --days 0`, which has already expired: a completed handshake means it does not. |
| Does it check the issuer at all? | Probe with a self-signed certificate (`openssl req -x509 -newkey rsa:2048 -nodes -subj /CN=make-mqtt.ankermake.com ...`) rather than one from the local CA. |
| Which TLS versions and ciphers? | Probe: "TLS:" line. Lower `tls_version` in `mosquitto.conf` only if it cannot do TLS 1.2. |
| What does it send in CONNECT? | Probe: protocol level, client id, keepalive, username, and whether a password was sent (stored as a hash with `--passwd`). An earlier M5 log showed MQTT 3.1.1, keepalive 40 and the username `eufy_fdm_<serial>`. |
| Is the password stable across reboots? | Run the probe twice (`--count 2`, rebooting in between): the second run replaces the first entry; if Mosquitto then refuses the printer after a later reboot, the password changes. |
| Does it need anything else at boot (time, other hosts)? | The DNS query log of a full boot; the printer was seen asking NTP names (`time.nist.gov`, `pool.ntp.org`) and polling `make-app*.ankermake.com`. With the clock wrong, certificate dates may fail. |
| Which topics does it publish and subscribe to? | Mosquitto with `log_type subscribe` added for the session, or `mosquitto_sub -t '/phone/maker/#' -v` with the `ankerctl` account. |

## What the tests prove

`tests/test_local_broker_integration.py` starts a real Mosquitto with this configuration (the
system `mosquitto`, or the `eclipse-mosquitto:2` image) and shows that ankerctl connects with the
configured CA and host-name verification, refuses a certificate from another CA and a host the
certificate does not name (also with `-k`), that the broker refuses anonymous clients and wrong
passwords and keeps accounts to the printer topics, that a simulated printer and ankerctl
exchange encrypted messages, and that `ANKERCTL_MQTT_BROKER=cloud` goes back to the cloud
settings. `tests/test_mqtt_broker_tool.py` covers the password file format (checked against
`mosquitto_passwd`) and the probe.
