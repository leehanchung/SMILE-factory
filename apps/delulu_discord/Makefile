.PHONY: help sync sync-dev lint fmt check test image restart deploy logs stop shell

# Override IMAGE for a standalone build or to restart from a specific local image.
BOT_NAME   ?= disco
IMAGE      ?=
ENV_FILE   ?= /root/disco.env
MODAL_TOML ?= /root/.modal.toml
# Named Docker volume for the bot's persistent state (currently the
# SQLite session DB at /data/sessions.db inside the container).
# Survives `docker rm` so /setrepo bindings + thread sessions stick
# across deploys. Created automatically by Docker on first run.
DATA_VOLUME ?= disco-data

help:
	@echo "Targets (VPS deploy):"
	@echo "  make sync          uv sync runtime deps"
	@echo "  make sync-dev      uv sync runtime + dev deps"
	@echo "  make check         ruff check + format --check"
	@echo "  make test          pytest"
	@echo "  make lint          ruff check --fix"
	@echo "  make fmt           ruff format"
	@echo "  make image         build and tag a standalone image (default delulu-discord)"
	@echo "  make restart       reload config with the current image or IMAGE=..."
	@echo "  make deploy        build and replace the bot after Discord startup checks"
	@echo "  make logs          tail bot container logs"
	@echo "  make stop          stop the bot and keep its image for restart"
	@echo "  make shell         exec a shell inside the running container"

sync:
	uv sync

sync-dev:
	uv sync --extra dev

check: sync-dev
	uv run ruff check .
	uv run ruff format --check .

lint: sync-dev
	uv run ruff check --fix .

fmt: sync-dev
	uv run ruff format .

test: sync-dev
	uv run pytest

# One transaction even with make -j. The VPS provides flock via util-linux.
export BOT_NAME IMAGE ENV_FILE MODAL_TOML DATA_VOLUME
image:
	@sh ./deploy.sh image

restart deploy:
	@flock -n . sh ./deploy.sh $@

# `journalctl -f` tails new lines and also makes historical queries
# possible (`journalctl CONTAINER_NAME=disco --since "1 hour ago"`).
# `docker logs` still works for the current container's lifetime under
# the journald driver, but loses everything on `docker rm`.
logs:
	journalctl -f CONTAINER_NAME=$(BOT_NAME)

stop:
	@flock -n . docker stop "$(BOT_NAME)"

shell:
	docker exec -it $(BOT_NAME) /bin/sh
