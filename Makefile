PYTHON ?= python3
COMPOSE := docker compose

.PHONY: help
help:
	@echo "afk-mode Make targets"
	@echo "  make env          - copy .env.example to .env"
	@echo "  make build        - docker compose build"
	@echo "  make up           - docker compose up -d"
	@echo "  make logs         - docker compose logs -f"
	@echo "  make down         - docker compose down"
	@echo "  make smoke-voice  - send a test ask_human to the bridge (CI-only)"
	@echo "  make test-unit    - run bridge unit tests"

.PHONY: env
env:
	@if [ ! -f .env ]; then cp .env.example .env; echo "Created .env from .env.example. Edit it before running."; else echo ".env already exists."; fi

.PHONY: build
build:
	$(COMPOSE) build

.PHONY: up
up:
	$(COMPOSE) up -d

.PHONY: down
down:
	$(COMPOSE) down

.PHONY: logs
logs:
	$(COMPOSE) logs -f

.PHONY: smoke-voice
smoke-voice:
	@./scripts/smoke_voice.sh

.PHONY: test-unit
test-unit:
	cd bridge && $(PYTHON) -m pytest tests/ -v
