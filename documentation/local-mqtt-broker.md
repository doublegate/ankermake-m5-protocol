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
- **Finding the printer:** a printer on a separate access point is on a different network from
  the host's default route. The LAN search ("Find Printer on LAN" on the Setup tab,
  `pppp lan-search`) sends to `255.255.255.255`, which Linux sends out of the default-route
  interface only, and, on Linux, also to the directed broadcast address of every interface that
  is up and broadcast-capable (loopback and point-to-point links such as Tailscale excluded), so
  it reaches a printer on a Pi-hosted access point too. Interface names are read from
  `/sys/class/net`, which works inside the packaged unit's `RestrictAddressFamilies` sandbox. Where the search still cannot reach the
  printer (another platform, a routed network, a firewall), set its IP by hand: **Setup ->
  Refresh Printer IP -> Save IP** (or `config manual --ip`), then **Reload Services**.
- **TLS:** the broker presents a certificate from a local CA that names Anker's MQTT hosts (for
  the printer) and `localhost`, `127.0.0.1` and `::1` (for ankerctl). ankerctl verifies it
  against that CA, host name included. In the printer session (firmware V8111) the printer's
  TLS client checked the host name in the broker certificate, which is why the certificate from
  the local CA carries Anker's MQTT host names.
- **Accounts:** no anonymous clients. ankerctl, the printer and the container health check each
  have an account in Mosquitto's password file. The printer signs in as `eufy_fdm_<serial>`.
- **ACL, per printer:** each printer account may use only its own serial's four topic trees
  (`/phone/maker/<serial>/#`, `/device/maker/<serial>/#`, `/smart/maker/<serial>/#`,
  `/server/maker/<serial>/#`); ankerctl's account those of every printer; the health check
  only reads `$SYS/broker/uptime`. Everything else is denied. The printer publishes
  `/phone/maker/<serial>/notice` and subscribes to `/device/maker/<serial>/command`,
  `/device/maker/<serial>/query`, `/smart/maker/<serial>/command` and
  `/server/maker/<serial>/command`. See [The ACL](#the-acl).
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

`docker-compose_offline.yaml` runs Mosquitto (`offline/mosquitto/config/mosquitto.conf`, the
password file and the generated ACL) and ankerctl in local mode on the host network.

1. **Certificates:** `bash offline/setup-certs.sh` writes into `offline/mosquitto/certs/`:
   `ca-key.pem` (0600; keep it off the machine once the broker certificate exists),
   `ca-cert.pem` (0644, what ankerctl trusts), `server-key.pem` (0640, group 1883 for the
   Mosquitto container) and `server-cert.pem`. Add names with `--san DNS:<name>` or
   `--san IP:<address>` (repeatable), for example when ankerctl connects from another host.
2. **Accounts:** `bash offline/setup-users.sh` generates random passwords for `ankerctl` and
   `healthcheck` into `offline/mosquitto/secrets/` (0600, never printed) and adds their hashes to
   `offline/mosquitto/config/passwd`. `ankerctl.password` is given to UID 1000, the ankerctl
   container's user (`ANKERCTL_UID=<uid>` for an image built with another UID). It then writes
   the ACL, `offline/mosquitto/config/acl.generated`, from the printer accounts in the password
   file (see [The ACL](#the-acl)). Both files stay yours, mode 0600 (see
   [File ownership](#file-ownership)).
3. **The printer's account** (see below), then `bash offline/setup-users.sh` once more: it keeps
   the existing accounts and adds the printer's topics to the ACL.
4. **DNS:** rewrite `make-mqtt.ankermake.com` and `make-mqtt-eu.ankermake.com` to this host.
5. `docker compose -f docker-compose_offline.yaml up -d`, then check the Setup tab.

The Mosquitto health check is a real TLS check: `mosquitto_sub` with the CA file, the host name
`localhost` (verified) and the `healthcheck` account. Mosquitto logs connections at notice level
to stdout (`docker logs mosquitto-anker`), one line per client with its client id and username.
`mosquitto.conf` names its log levels explicitly (`error`, `warning`, `notice`) with
`connection_messages true`: those connection lines stay, the per-message lines of `all` do not.

### File ownership

Mosquitto (2.0.16 and later) checks its password file and ACL when it loads them: it warns when
either is readable by others, or is not owned by the user and group it runs as, and says future
versions will refuse such files. In the `eclipse-mosquitto` image that user and group are
`mosquitto`, 1883:1883.

The stack does not ask you to give host files to UID 1883 (which needs root on the host, and
maps to a different user under rootless Podman). Instead:

- `offline/mosquitto/config/passwd` and `acl.generated` stay yours, mode 0600, as
  `setup-users.sh` and the probe write them.
- The Mosquitto container starts with `offline/mosquitto/entrypoint.sh`. As root inside the
  container, before Mosquitto drops to its user, it copies both files into `/mosquitto/auth` (a
  tmpfs), owned by 1883:1883 with mode 0600, and then starts Mosquitto as the image would.
  `mosquitto.conf` reads them from there (`password_file /mosquitto/auth/passwd`,
  `acl_file /mosquitto/auth/acl`). `MOSQUITTO_UID`/`MOSQUITTO_GID` override 1883 for an image
  with another user.
- Every container start copies them again, so after changing either file, restart Mosquitto:
  `docker compose -f docker-compose_offline.yaml restart mosquitto-anker`.

Without a password file the container stops with a message naming `setup-users.sh`. Without
`acl.generated` it warns and uses the shipped `offline/mosquitto/config/acl`, which grants
nothing but the health check's uptime read: the broker runs, but neither the printer nor
ankerctl can use a topic until the ACL is generated.

If you run Mosquitto outside the container with these files, make them owned by the user and
group Mosquitto runs as, mode 0600 (or 0640).

### The ACL

`setup-users.sh` (through `scripts/mqtt_broker_tool.py acl PASSWD_FILE ACL_FILE`) writes
`acl.generated` from the accounts in the password file. For every printer account
`eufy_fdm_<serial>` it writes a `user` block with `readwrite` on that serial's four topic trees;
the `ankerctl` account gets the trees of every printer in the file (`--client <name>` for
another account name), and `healthcheck` reads `$SYS/broker/uptime`. There are no global or
`pattern` rules: Mosquitto's `%u` substitution would give the whole user name
(`eufy_fdm_<serial>`), not the serial the topics use, so the rules are written out per printer.
A serial must be 1 to 64 ASCII letters and digits; anything else (a `/`, `+`, `#`, `%` or a line
break could widen a rule) is refused and nothing is written. The probe applies the same check to
`--printer-sn`.

Regenerate it whenever the printer accounts change (a printer added, replaced or removed from the
password file): `bash offline/setup-users.sh`, then restart Mosquitto. A printer whose account is
not in the ACL connects but can neither publish nor receive; Mosquitto drops those messages
silently.

### After joining the printer to a network with the Anker app

Joining the printer to a network through the Anker app binds it to the account again, and the
printer gets a new MQTT key. ankerctl's configuration still holds the old key, so it can no
longer decrypt the printer's messages (or the printer its commands). Re-fetch the
configuration afterwards on the Setup tab (or `./ankerctl.py config login` again). The
printer's broker password may change with it: if Mosquitto now refuses the printer, run the
probe again with `--replace`, then `setup-users.sh`.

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
`--passwd` it only reports. Run `bash offline/setup-users.sh` (it adds the printer's topics to
the ACL) and start Mosquitto again; the printer now signs in with its own account. `--count N` watches several connection attempts; `--timeout` sets how long it waits.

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
| Which topics does it publish and subscribe to? | Answered for V8111: it publishes `/phone/maker/<serial>/notice` and subscribes to `/device/maker/<serial>/command` and `/query`, `/smart/maker/<serial>/command` and `/server/maker/<serial>/command` (the ACL above). For other firmware: Mosquitto with `log_type subscribe` added for the session. |

## What the tests prove

`tests/test_local_broker_integration.py` starts a real Mosquitto with this configuration (the
system `mosquitto`, or the `eclipse-mosquitto:2` image) and shows that ankerctl connects with the
configured CA and host-name verification, refuses a certificate from another CA and a host the
certificate does not name (also with `-k`), that the broker refuses anonymous clients and wrong
passwords, loads its password file and ACL without permission warnings (also through the
container entrypoint), keeps accounts to the printer topics and each printer to its own, that a
simulated printer and ankerctl exchange encrypted messages, and that `ANKERCTL_MQTT_BROKER=cloud`
goes back to the cloud settings. `tests/test_mqtt_broker_tool.py` covers the password file format (checked against
`mosquitto_passwd`), the generated ACL, `setup-users.sh` and the probe.
