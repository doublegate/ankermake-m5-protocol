# The Home Assistant app (add-on) image: the ankerctl image plus run.sh. The release workflow
# passes BUILD_FROM as the same release's versioned image; the default is pinned to a released
# version too (never :latest), so a local build is reproducible. Bump it with pyproject.toml and
# config.yaml (tests/test_release_manifests.py).
ARG BUILD_FROM=ghcr.io/doublegate/ankermake-m5-protocol:1.19.0-rc.1
FROM ${BUILD_FROM}

ARG BUILD_VERSION=1.19.0-rc.1
ARG GIT_COMMIT=unknown

# The legacy Home Assistant builder added the io.hass.* labels itself; a plain BuildKit build must
# set them (https://contributors.home-assistant.io/blog/2026/04/02/builder-migration/).
LABEL \
    io.hass.type="addon" \
    io.hass.name="ankerctl" \
    io.hass.description="Web UI and control interface for AnkerMake M5 3D printers" \
    io.hass.url="https://github.com/doublegate/ankermake-m5-protocol" \
    io.hass.version="${BUILD_VERSION}" \
    org.opencontainers.image.title="ankerctl Home Assistant app" \
    org.opencontainers.image.source="https://github.com/doublegate/ankermake-m5-protocol" \
    org.opencontainers.image.licenses="GPL-3.0-only" \
    org.opencontainers.image.revision="${GIT_COMMIT}"

# The base image starts as ankerctl. The Supervisor's /data volume belongs to root, so run.sh
# starts as root, gives ankerctl what it needs under /data, then drops to it with gosu.
USER root

# HA Supervisor passes app options via /data/options.json.
# run.sh reads them, exports env vars, then launches the app.
COPY run.sh /app/run.sh
RUN chmod +x /app/run.sh

ENTRYPOINT ["/app/run.sh"]
