# First stage: build environment
# Base images pinned by digest (multi-arch index); Dependabot updates them.
FROM python:3.13-trixie@sha256:80f8a540be36b8fb1251fea043e42ce01539c45232e5d7b032d79f9b0dcb3efc AS build-env

COPY .docker-os-detect /tmp/docker-os-detect
RUN sh /tmp/docker-os-detect

# Copy the lock file: every runtime package at the version CI tested, with the sha256 of each
# file it may install; pip refuses anything else (--require-hashes, SEC-15)
COPY requirements.lock .

# Disable warning about running as "root"
ENV PIP_ROOT_USER_ACTION=ignore

# Disable caching - we just want the output
ENV PIP_NO_CACHE_DIR=1

# Install the dependencies into a clean virtualenv: the runtime image then gets exactly the
# locked packages, without the base image's own pip/setuptools left beside them.
RUN python3 -m venv /opt/venv && \
    /opt/venv/bin/pip install --require-hashes -r requirements.lock && \
    /opt/venv/bin/python -m pip uninstall -y -q setuptools pip
# pip and setuptools are install-time tools (pinned in the lock for CI and the Pi); ankerctl never
# imports them, so the runtime image ships without them and without the code they vendor.

# Second stage: runtime environment
FROM python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7

# Set the working directory to /app
WORKDIR /app

# Configurable UID/GID for the non-root user (override with --build-arg)
ARG UID=1000
ARG GID=1000
ARG GIT_COMMIT=unknown

LABEL org.opencontainers.image.revision=$GIT_COMMIT

# Create non-root user for running the application. The data directories exist in the image,
# owned by ankerctl, so a new named volume mounted there starts out owned by ankerctl too.
RUN groupadd -g ${GID} ankerctl && \
    useradd -u ${UID} -g ${GID} -m -s /bin/bash ankerctl && \
    mkdir -p /home/ankerctl/.config/ankerctl /captures /logs && \
    chown -R ankerctl:ankerctl /home/ankerctl /captures /logs

# Security updates on top of the pinned base, then the two runtime packages.
RUN apt-get update && \
    apt-get upgrade -y --no-install-recommends && \
    apt-get install -y --no-install-recommends ffmpeg gosu && \
    rm -rf /var/lib/apt/lists/*

COPY entrypoint.sh /app/entrypoint.sh
RUN chmod +x /app/entrypoint.sh

# Copy the script and libraries
COPY --chown=ankerctl:ankerctl ankerctl.py /app/
COPY --chown=ankerctl:ankerctl web /app/web/
COPY --chown=ankerctl:ankerctl ssl /app/ssl/
COPY --chown=ankerctl:ankerctl static /app/static/
COPY --chown=ankerctl:ankerctl libflagship /app/libflagship/
COPY --chown=ankerctl:ankerctl cli /app/cli/

# The base image's own pip is never used at runtime, and the libraries it vendors (urllib3,
# msgpack, an old setuptools) only add scanner findings: remove it.
RUN /usr/local/bin/python3 -m pip uninstall -y -q pip

# The virtualenv from the build stage; its python3 comes first on PATH
COPY --from=build-env /opt/venv /opt/venv
ENV PATH="/opt/venv/bin:$PATH"

STOPSIGNAL SIGINT

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD python3 -c "import urllib.request, os; h=os.getenv('FLASK_HOST','127.0.0.1'); h='127.0.0.1' if h in ('0.0.0.0','::','') else h; urllib.request.urlopen('http://'+h+':'+os.getenv('FLASK_PORT','4470')+'/api/health',timeout=4)" 2>/dev/null || exit 1

# Start as ankerctl (T-07.3-06). Volumes owned by another UID: start once as root (`--user 0`);
# the entrypoint then gives them to ankerctl and drops to it with gosu.
USER ankerctl

ENTRYPOINT ["/app/entrypoint.sh"]
# The bind address comes from FLASK_HOST, so `-e FLASK_HOST=127.0.0.1` (behind a reverse proxy)
# is honoured; a --host argument here used to override it silently (OPS-12).
ENV FLASK_HOST=0.0.0.0
CMD ["/app/ankerctl.py", "webserver", "run"]
