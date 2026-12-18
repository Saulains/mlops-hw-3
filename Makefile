COMPOSE := docker compose
ENV_FILE := .env

.PHONY: env up health down clean test seed search chat stream confirm dialogs history remember forget eval-up eval-prepare eval-baseline eval-candidate eval-load

env:
	@test -f $(ENV_FILE) || cp .env.example $(ENV_FILE)
	@echo "Файл $(ENV_FILE) готов."

up: env
	$(COMPOSE) up -d --build
	@$(COMPOSE) ps

health:
	@echo "=== postgres ==="
	@$(COMPOSE) exec -T postgres pg_isready -U nimbus -d nimbusdesk
	@echo "=== nimbusdesk ==="
	@curl -sf http://127.0.0.1:$${NIMBUSDESK_PORT:-8001}/health | python3 -m json.tool
	@echo "=== app ==="
	@curl -sf http://127.0.0.1:$${APP_PORT:-8000}/health | python3 -m json.tool
	@echo "=== pgvector ==="
	@ver=$$($(COMPOSE) exec -T postgres psql -U nimbus -d nimbusdesk -tAc "SELECT extversion FROM pg_extension WHERE extname = 'vector'"); \
		if [ -z "$$ver" ]; then echo "pgvector extension missing"; exit 1; fi; \
		echo "vector $$ver"

down:
	$(COMPOSE) down

clean:
	$(COMPOSE) down -v --rmi local
	@echo "Том nimbusdesk_hw3_pgdata удалён."

test:
	$(COMPOSE) run --rm app pytest -q

seed:
	$(COMPOSE) run --rm app python -m app.seed

search:
	@test -n "$(Q)" || (echo 'usage: make search Q="..."'; exit 1)
	$(COMPOSE) run --rm app python -m app.search_cli "$(Q)"

# Пример: make chat MSG='Какой у меня тариф?' TOKEN=tok_alice [DIALOG=dlg_...]
chat:
	@test -n "$(MSG)" || (echo 'usage: make chat MSG="..." [TOKEN=tok_alice] [DIALOG=...]'; exit 1)
	$(COMPOSE) run --rm -e TOKEN_ALICE=$${TOKEN:-tok_alice} app \
		python -m app.client chat --token $${TOKEN:-tok_alice} --base http://app:8000 \
		$$(test -n "$(DIALOG)" && echo --dialog "$(DIALOG)") "$(MSG)"

stream:
	@test -n "$(MSG)" || (echo 'usage: make stream MSG="..." [TOKEN=tok_alice] [DIALOG=...]'; exit 1)
	$(COMPOSE) run --rm -e TOKEN_ALICE=$${TOKEN:-tok_alice} app \
		python -m app.client stream --token $${TOKEN:-tok_alice} --base http://app:8000 \
		$$(test -n "$(DIALOG)" && echo --dialog "$(DIALOG)") "$(MSG)"

# Пример: make confirm PROPOSAL=prop_xxx KEY=demo-1 TOKEN=tok_alice
confirm:
	@test -n "$(PROPOSAL)" || (echo 'usage: make confirm PROPOSAL=prop_... [KEY=...]'; exit 1)
	$(COMPOSE) run --rm app \
		python -m app.client confirm --token $${TOKEN:-tok_alice} --base http://app:8000 \
		--key $${KEY:-demo-confirm} "$(PROPOSAL)"

dialogs:
	$(COMPOSE) run --rm app \
		python -m app.client dialogs --token $${TOKEN:-tok_alice} --base http://app:8000

history:
	@test -n "$(DIALOG)" || (echo 'usage: make history DIALOG=dlg_...'; exit 1)
	$(COMPOSE) run --rm app \
		python -m app.client history --token $${TOKEN:-tok_alice} --base http://app:8000 --dialog "$(DIALOG)"

remember:
	@test -n "$(KEY)" -a -n "$(VALUE)" || (echo 'usage: make remember KEY=... VALUE="..."'; exit 1)
	$(COMPOSE) run --rm app \
		python -m app.client remember --token $${TOKEN:-tok_alice} --base http://app:8000 "$(KEY)" "$(VALUE)"

forget:
	@test -n "$(KEY)" || (echo 'usage: make forget KEY=...'; exit 1)
	$(COMPOSE) run --rm app \
		python -m app.client forget --token $${TOKEN:-tok_alice} --base http://app:8000 "$(KEY)"

EVAL_COMPOSE := docker compose -f docker-compose.yml -f docker-compose.eval.yml

eval-up:
	$(EVAL_COMPOSE) up -d postgres
	@until $(EVAL_COMPOSE) exec -T postgres pg_isready -U nimbus -d nimbusdesk >/dev/null 2>&1; do sleep 1; done
	@$(EVAL_COMPOSE) exec -T postgres psql -U nimbus -d nimbusdesk -tc \
		"SELECT 1 FROM pg_database WHERE datname='nimbusdesk_eval'" | grep -q 1 \
		|| $(EVAL_COMPOSE) exec -T postgres psql -U nimbus -d nimbusdesk -c 'CREATE DATABASE nimbusdesk_eval'
	$(EVAL_COMPOSE) up -d --build nimbusdesk-eval app-eval
	@$(EVAL_COMPOSE) ps

eval-prepare:
	$(EVAL_COMPOSE) run --rm -e DATABASE_ADMIN_URL=postgresql://nimbus:nimbus@postgres:5432/nimbusdesk \
		-e DATABASE_URL=postgresql://nimbus:nimbus@postgres:5432/nimbusdesk_eval \
		app-eval python -m tools.eval_prepare

eval-baseline:
	AGENT_PROMPT_VERSION=baseline $(EVAL_COMPOSE) up -d --force-recreate --build app-eval
	@sleep 4
	@curl -sf http://127.0.0.1:$${EVAL_APP_PORT:-8002}/health | python3 -m json.tool
	$(EVAL_COMPOSE) exec -T \
		-e EVAL_AGENT_URL=http://127.0.0.1:8000 \
		-e DATABASE_URL=postgresql://nimbus:nimbus@postgres:5432/nimbusdesk_eval \
		-e EVAL_ALLOW_DOCKER_RESTART=0 \
		-e EVAL_COMPOSE='$(EVAL_COMPOSE)' \
		app-eval python -m tools.run_eval --version baseline

eval-candidate:
	AGENT_PROMPT_VERSION=candidate $(EVAL_COMPOSE) up -d --force-recreate app-eval
	@sleep 4
	@curl -sf http://127.0.0.1:$${EVAL_APP_PORT:-8002}/health | python3 -m json.tool
	$(EVAL_COMPOSE) exec -T \
		-e EVAL_AGENT_URL=http://127.0.0.1:8000 \
		-e DATABASE_URL=postgresql://nimbus:nimbus@postgres:5432/nimbusdesk_eval \
		-e EVAL_ALLOW_DOCKER_RESTART=0 \
		-e EVAL_COMPOSE='$(EVAL_COMPOSE)' \
		app-eval python -m tools.run_eval --version candidate

# VERSION задает и метку прогона, и AGENT_PROMPT_VERSION у app-eval (проверка через /health).
eval-load:
	AGENT_PROMPT_VERSION=$(or $(VERSION),baseline) $(EVAL_COMPOSE) up -d --force-recreate app-eval
	@sleep 4
	@pv=$$(curl -sf http://127.0.0.1:$${EVAL_APP_PORT:-8002}/health | python3 -c "import sys,json; print(json.load(sys.stdin).get('prompt_version',''))"); \
		echo "app-eval prompt_version=$$pv (ожидается $(or $(VERSION),baseline))"; \
		test "$$pv" = "$(or $(VERSION),baseline)"
	$(EVAL_COMPOSE) exec -T \
		-e EVAL_AGENT_URL=http://127.0.0.1:8000 \
		app-eval python -m tools.run_load --version $(or $(VERSION),baseline)
