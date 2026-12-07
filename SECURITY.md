# Security policy

## Reporting a vulnerability

Please report security problems **privately**, not in a public issue: use **GitHub private
vulnerability reporting** (the "Report a vulnerability" button on this repository's
[Security tab](https://github.com/doublegate/ankermake-m5-protocol/security)).

Include what you found, how to reproduce it, the version or commit, and the impact you expect.
You should get an acknowledgement within seven days. Fixes are developed privately and released
before details are published; reporters are credited unless they ask otherwise.

A problem that also affects the upstream project,
[`Django1982/ankermake-m5-protocol`](https://github.com/Django1982/ankermake-m5-protocol), is
reported there privately as well, with the fix offered, before anything is published.

## Supported versions

Only the latest release receives security fixes (see
[Releases](https://github.com/doublegate/ankermake-m5-protocol/releases)). Releases are paired
with the [OctoPrint-RPi](https://github.com/doublegate/OctoPrint-RPi) deployment, whose
[security policy](https://github.com/doublegate/OctoPrint-RPi/blob/main/SECURITY.md) covers the
Raspberry Pi side (provisioning, Caddy, systemd) and the current coordinated-disclosure schedule.

## Running it safely

- Set `ANKERCTL_API_KEY`: without it the web server is open to anyone who can reach it.
- Keep the web server on a trusted network or behind an authenticating reverse proxy; do not
  expose it to the internet directly.
- The configuration directory (`~/.config/ankerctl`) holds the printer keys and your Anker
  account token: keep it private and out of version control (`.gitignore` already excludes the
  files it contains).
