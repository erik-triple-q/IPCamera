.PHONY: help install install-yamnet install-vad install-yolo test test-js lint format check run probe-audio deploy deploy-down deploy-logs sync-pi update-pi deploy-pi logs-pi clean tailscale tailscale-off tailscale-status

COMPOSE_FILE := deploy/docker-compose.yml
# Deployment target is read from .env (PI_HOST / PI_DIR) so hostnames stay out of git;
# a command-line or environment value still takes precedence.
PI_HOST ?= $(or $(shell awk -F= '/^PI_HOST=/{print $$2}' .env 2>/dev/null),pi@raspberrypi.local)
PI_DIR ?= $(or $(shell awk -F= '/^PI_DIR=/{print $$2}' .env 2>/dev/null),~/IPCamera)
PORT := $(shell awk -F= '/^IPCAM_PORT=/{print $$2}' .env 2>/dev/null)
ifeq ($(PORT),)
PORT := 7000
endif

help: ## Show available make targets
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-16s\033[0m %s\n", $$1, $$2}'

install: ## Install dependencies with uv
	uv sync

install-yamnet: ## Download YAMNet ONNX model (~15 MB) into models/
	@chmod +x scripts/install_yamnet.sh
	@./scripts/install_yamnet.sh

install-vad: ## Download Silero VAD v5 ONNX model (~2.2 MB) into models/
	@chmod +x scripts/install_silero_vad.sh
	@./scripts/install_silero_vad.sh

install-yolo: ## Download YOLO11n ONNX vision model (~10 MB) into models/
	@chmod +x scripts/install_yolo.sh
	@./scripts/install_yolo.sh

test: ## Run pytest suite
	uv run pytest

lint: ## Run ruff and mypy
	uv run ruff check src tests
	uv run mypy src

format: ## Format code with ruff
	uv run ruff format src tests
	uv run ruff check --fix src tests

test-js: ## Run JavaScript syntax checks and node --test unit tests
	node --check src/ipcamera/delivery/static/*.js
	node --test tests/frontend/*.mjs

check: lint test test-js ## Run all linters, type checks, and tests

run: ## Start go2rtc + FastAPI dev server on :7000 (macOS local)
	@chmod +x scripts/dev.sh
	@./scripts/dev.sh

probe-audio: ## Probe audio codec/sample-rate of enabled cameras via go2rtc
	uv run python scripts/probe_audio.py

deploy: ## Build and start Docker container (Raspberry Pi 5) and prune dangling images
	docker compose -f $(COMPOSE_FILE) up -d --build --remove-orphans
	docker image prune -f

deploy-down: ## Stop and remove Docker container
	docker compose -f $(COMPOSE_FILE) down --remove-orphans

deploy-logs: ## Tail Docker container logs
	docker compose -f $(COMPOSE_FILE) logs -f

sync-pi: ## Sync project code to Raspberry Pi (excludes .env, data, recordings, .venv, bin)
	rsync -avz --delete --exclude='.git' --exclude-from=.gitignore ./ $(PI_HOST):$(PI_DIR)/

update-pi: sync-pi ## Sync code and restart Pi container in ~2s (no image rebuild)
	ssh $(PI_HOST) "cd $(PI_DIR) && docker compose -f $(COMPOSE_FILE) restart"

deploy-pi: sync-pi ## Sync code to Raspberry Pi and rebuild/start Docker container
	ssh $(PI_HOST) "cd $(PI_DIR) && make deploy"

logs-pi: ## Tail Docker container logs on the Raspberry Pi over SSH
	ssh $(PI_HOST) "cd $(PI_DIR) && docker compose -f $(COMPOSE_FILE) logs -f --tail=50"

clean: ## Remove local Python/test caches
	rm -rf .pytest_cache .mypy_cache .ruff_cache
	find src tests -type d -name __pycache__ -exec rm -rf {} +

tailscale: ## Expose app over HTTPS via Tailscale Serve
	sudo tailscale serve --bg $(PORT)
	tailscale serve status

tailscale-off: ## Disable Tailscale Serve
	sudo tailscale serve reset

tailscale-status: ## Show Tailscale Serve status and HTTPS URL
	tailscale serve status
