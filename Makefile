PYTHON ?= python3
PYINSTALLER ?= $(PYTHON) -m PyInstaller

.PHONY: update diff test check lint typecheck coverage install-tools bundle-linux clean lock lock-check env-docs

update:
	@transwarp -D specification -I templates/python/ -L templates/lib -O libflagship -u
	@transwarp -D specification -I templates/js/     -L templates/lib -O static/js/core -u

diff:
	@transwarp -D specification -I templates/python/ -L templates/lib -O libflagship -d
	@transwarp -D specification -I templates/js/     -L templates/lib -O static/js/core -d

test:
	@$(PYTHON) -m pytest

check:
	@$(PYTHON) -m compileall ankerctl.py cli libflagship web tests
	@$(PYTHON) -m pytest

# ruff (pinned in requirements-dev.txt; configured in pyproject.toml) over the whole tree. CI
# runs this as a blocking gate: no findings, nothing to reformat.
lint:
	@$(PYTHON) -m ruff check .
	@$(PYTHON) -m ruff format --check .

# mypy (pinned in requirements-dev.txt; scope and settings in [tool.mypy] in pyproject.toml) over
# ankerctl.py's CLI commands and the annotated interfaces of cli/, libflagship/ and web/ (Flask views
# included). CI runs it as a blocking gate.
typecheck:
	@$(PYTHON) -m mypy

# Statement coverage of ankerctl.py, cli/, libflagship/ and web/ ([tool.coverage.run] in
# pyproject.toml). CI fails below COVERAGE_FLOOR: the total measured when the floor was set,
# rounded down. Raise it when coverage rises; never lower it to make a change pass.
COVERAGE_FLOOR ?= 83

coverage:
	@$(PYTHON) -m coverage run -m pytest -q
	@$(PYTHON) -m coverage report --fail-under=$(COVERAGE_FLOOR)

# The environment-variable reference (docs/agents/configuration.md) and the README table are
# generated from cli/env_registry.py; tests/test_env_registry.py fails when they are stale.
# .env.example: python3 scripts/gen_env_docs.py --write-env-example
env-docs:
	@$(PYTHON) scripts/gen_env_docs.py

bundle-linux:
	@$(PYINSTALLER) --noconfirm --clean packaging/pyinstaller/ankerctl.spec
	@tar -C dist -czf dist/ankerctl-linux-amd64.tar.gz ankerctl

# requirements.lock pins every runtime package (transitive ones too) for CI, Docker, release
# bundles and the Pi, with the sha256 of every file PyPI has for it plus the piwheels wheels the
# Pi installs (scripts/lock_hashes.py): installs use `pip install --require-hashes`.
# Regenerate it after editing requirements.txt; CI fails when it is stale.
UV ?= uv
LOCK_ARGS = pip compile requirements.txt --universal --python-version 3.13 --annotation-style line \
	--generate-hashes --custom-compile-command "make lock" --quiet

lock:
	$(UV) $(LOCK_ARGS) -o requirements.lock
	$(PYTHON) scripts/lock_hashes.py requirements.lock

lock-check:
	@UV="$(UV)" $(PYTHON) scripts/lock_check.py

install-tools:
	git submodule update --init
	$(PYTHON) -m pip install -r requirements-codegen.txt

clean:
	@find -name '*~' -o -name '__pycache__' -print0 | xargs -0 rm -rfv
