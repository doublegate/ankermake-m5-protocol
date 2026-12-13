"""Packaging hardening (OPS-12, OPS-14, OPS-19 security parts)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def test_container_bind_address_comes_from_flask_host():
    for name in ("Dockerfile", "docker-compose_offline.yaml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert '"--host", "0.0.0.0"' not in text, f"{name} overrides FLASK_HOST"


def test_addon_secrets_are_password_fields_and_watchdog_follows_the_port():
    text = (ROOT / "hassio-addon" / "config.yaml").read_text(encoding="utf-8")
    for field in ("flask_secret_key", "ankerctl_api_key", "apprise_key", "ha_mqtt_password"):
        assert f"  {field}: password?" in text
    assert "[PORT:4470]" in text


def test_offline_broker_keys_are_private_and_logging_is_quiet():
    certs = (ROOT / "offline" / "setup-certs.sh").read_text(encoding="utf-8")
    assert "chmod 644 server-cert.pem server-key.pem" not in certs
    assert "chmod 600 ca-key.pem" in certs
    assert "chmod 640 server-key.pem" in certs
    assert "umask 077" in certs
    conf = (ROOT / "offline" / "mosquitto" / "config" / "mosquitto.conf").read_text(encoding="utf-8")
    assert "log_type all" not in conf
    assert "log_dest file" not in conf  # unrotated (OPS-06); the container runtime rotates stdout


def _directives(path):
    lines = (ROOT / path).read_text(encoding="utf-8").splitlines()
    return [line.split() for line in lines if line.strip() and not line.lstrip().startswith("#")]


def test_offline_broker_is_tls_only_and_authenticated():
    """OPS-19: no anonymous clients, accounts from a password file, topics limited by an ACL,
    and the only listener speaks TLS (1.2 at least)."""
    conf = _directives("offline/mosquitto/config/mosquitto.conf")
    settings = {words[0]: words[1:] for words in conf}
    assert [words for words in conf if words[0] == "listener"] == [["listener", "8789"]]
    assert settings["allow_anonymous"] == ["false"]
    # copies owned by Mosquitto's user, made by offline/mosquitto/entrypoint.sh (T-08.2-09)
    assert settings["password_file"] == ["/mosquitto/auth/passwd"]
    assert settings["acl_file"] == ["/mosquitto/auth/acl"]
    assert settings["tls_version"] == ["tlsv1.2"]
    for key in ("certfile", "keyfile", "cafile"):
        assert key in settings
    # The shipped ACL is the deny-by-default fallback: the health check's uptime read and
    # nothing else; the per-printer rules are generated (acl.generated, T-08.2-09).
    acl = _directives("offline/mosquitto/config/acl")
    assert acl == [["user", "healthcheck"], ["topic", "read", "$SYS/broker/uptime"]]
    # Connection notices stay in the log, and the levels are named explicitly.
    assert [words[1] for words in conf if words[0] == "log_type"] == ["error", "warning", "notice"]
    assert settings["connection_messages"] == ["true"]


def test_offline_broker_gets_its_accounts_through_the_entrypoint():
    """T-08.2-09: the container hands the password file and ACL to Mosquitto's user (0600) at
    start, so the host files stay the operator's and need no chgrp/sudo."""
    text = (ROOT / "docker-compose_offline.yaml").read_text(encoding="utf-8")
    service = text[text.index("  mosquitto-anker:") : text.index("  ankerctl:")]
    assert 'entrypoint: ["/bin/sh", "/usr/local/bin/ankerctl-mosquitto-entrypoint"]' in service
    assert 'command: ["/usr/sbin/mosquitto", "-c", "/mosquitto/config/mosquitto.conf"]' in service
    assert "./offline/mosquitto/entrypoint.sh:/usr/local/bin/ankerctl-mosquitto-entrypoint:ro" in service
    assert "- /mosquitto/auth" in service
    assert "./offline/mosquitto/config:/mosquitto/config:ro" in service
    script = (ROOT / "offline" / "mosquitto" / "entrypoint.sh").read_text(encoding="utf-8")
    assert "MOSQUITTO_UID=${MOSQUITTO_UID:-1883}" in script
    assert 'chmod 600 "$DST/passwd" "$DST/acl"' in script
    assert 'ACL="$SRC/acl.generated"' in script
    assert script.rstrip().endswith('exec /docker-entrypoint.sh "$@"')
    users = (ROOT / "offline" / "setup-users.sh").read_text(encoding="utf-8")
    assert "chgrp" not in users


def test_offline_healthcheck_verifies_tls_and_signs_in():
    """FORK-03: the health check verifies the certificate (no --insecure) and the host name."""
    text = (ROOT / "docker-compose_offline.yaml").read_text(encoding="utf-8")
    check = text[text.index("healthcheck:") : text.index("interval:")]
    assert "--insecure" not in check
    assert "--cafile /mosquitto/certs/ca-cert.pem" in check
    assert "-h localhost" in check and "-u healthcheck" in check
    assert "ANKERCTL_MQTT_BROKER: local" in text
    assert "ANKERCTL_MQTT_LOCAL_CA_CERT: /mqtt-certs/ca-cert.pem" in text
    # the CA key never reaches the ankerctl container: only the CA certificate is mounted
    assert "./offline/mosquitto/certs:/mqtt-certs" not in text


def test_docker_import_verifies_tls_and_cleans_up():
    text = (ROOT / "docker-import.sh").read_text(encoding="utf-8")
    assert " -k " not in text and "rm -f" in text and "-u ankerctl" in text


def _code(name):
    """The file without comment lines (comments may name what the code no longer does)."""
    text = (ROOT / name).read_text(encoding="utf-8")
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def _version():
    import tomllib

    return tomllib.loads((ROOT / "pyproject.toml").read_text())["project"]["version"]


def test_image_starts_as_ankerctl_with_owned_data_dirs():
    """T-07.3-06: USER ankerctl before the entrypoint; the data dirs exist in the image, owned
    by ankerctl, so a new named volume starts out writable without the root chown path."""
    text = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    assert text.index("USER ankerctl") < text.index("ENTRYPOINT")
    assert "mkdir -p /home/ankerctl/.config/ankerctl /captures /logs" in text
    assert "chown -R ankerctl:ankerctl /home/ankerctl /captures /logs" in text


def test_entrypoint_root_path_is_a_fallback_that_only_fixes_mismatches():
    text = (ROOT / "entrypoint.sh").read_text(encoding="utf-8")
    assert "chown -R ankerctl" not in text
    assert "! -user ankerctl -o ! -group ankerctl" in text
    assert "exec gosu ankerctl" in text
    assert "start the container as root once" in text  # the non-root path explains the way out


def test_compose_files_grant_no_capabilities():
    for name in ("docker-compose.yaml", "docker-compose_offline.yaml"):
        text = (ROOT / name).read_text(encoding="utf-8")
        assert "cap_add:" not in text.split("# gives the volumes")[-1], name
        assert "- ALL" in text and "no-new-privileges:true" in text, name


def test_docker_import_needs_neither_root_nor_chown():
    text = _code("docker-import.sh")
    assert "docker cp" not in text and "chown" not in text
    assert "-it" not in text  # works without a terminal


def test_addon_has_least_privilege():
    """OPS-14: no full_access, no extra capabilities, host networking for broadcast discovery."""
    text = (ROOT / "hassio-addon" / "config.yaml").read_text(encoding="utf-8")
    keys = {line.split(":", 1)[0] for line in text.splitlines() if line and not line.startswith((" ", "#", "-"))}
    assert "full_access" not in keys and "privileged" not in keys and "devices" not in keys
    assert "host_network: true" in text
    assert "image: ghcr.io/doublegate/ankermake-m5-protocol-ha\n" in text  # generic name, no {arch}


def test_addon_start_does_not_chown_recursively():
    text = (ROOT / "hassio-addon" / "run.sh").read_text(encoding="utf-8")
    assert "chown -R" not in text
    assert "! -path /data/options.json" in text


def test_addon_image_is_pinned_and_labelled():
    """SEC-15 residual (T-07.3-05): the default BUILD_FROM is a released version, not :latest,
    and moves with the project version; the io.hass labels are set explicitly (BuildKit build)."""
    text = _code("hassio-addon/Dockerfile")
    # The image tag the release publishes: SemVer, as display_version spells the git tag
    # (1.19.0rc1 -> 1.19.0-rc.1; a final 1.19.0 stays 1.19.0), never the PEP 440 string.
    from cli.version import display_version

    version = display_version(_version()).removeprefix("v")
    assert f"ARG BUILD_FROM=ghcr.io/doublegate/ankermake-m5-protocol:{version}\n" in text
    assert f"ARG BUILD_VERSION={version}\n" in text
    assert ":latest" not in text
    for label in ("io.hass.type", "io.hass.name", "io.hass.description", "io.hass.url"):
        assert label in text
    assert text.index("USER root") < text.index("ENTRYPOINT")
