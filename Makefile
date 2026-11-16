.PHONY: help install test lint format check run deploy deploy-down deploy-logs

COMPOSE_FILE := deploy/docker-compose.yml

help: ## Show available make targets
	@grep -E '^[a-zA-Z_-]+:.*?## .*$$' $(MAKEFILE_LIST) | awk 'BEGIN {FS = ":.*?## "}; {printf "  \033[36m%-13s\033[0m %s\n", $$1, $$2}'

install: ## Install dependencies with uv
	uv sync

test: ## Run pytest suite
	uv run pytest

lint: ## Run ruff and mypy
	uv run ruff check src tests
	uv run mypy src

format: ## Format code with ruff
	uv run ruff format src tests
	uv run ruff check --fix src tests

check: lint test ## Run all linters, type checks, and tests

run: ## Start go2rtc + FastAPI dev server on :8000 (macOS local)
	@chmod +x scripts/dev.sh
	@./scripts/dev.sh

deploy: ## Build and start Docker container (Raspberry Pi 5)
	docker compose -f $(COMPOSE_FILE) up -d --build

deploy-down: ## Stop and remove Docker container
	docker compose -f $(COMPOSE_FILE) down

deploy-logs: ## Tail Docker container logs
	docker compose -f $(COMPOSE_FILE) logs -f
