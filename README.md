# NimbusDesk · ДЗ 3 по ML Ops

Агент поддержки отвечает по актуальным общедоступным документам, проверяет динамические данные через HTTP API NimbusDesk, запоминает явно заданные пользовательские предпочтения и создаёт обращения после отдельного подтверждения. Ответы отдаются через SSE. [Условие](ASSIGNMENT.md). [Отчет](reports/REPORT.md).

```text
клиент → app:8000 (/v1/chat, /v1/chat/stream SSE, /v1/dialogs, /v1/memory, confirm)
           ├─ tools → nimbusdesk:8001
           ├─ RAG / память → postgres + pgvector
           └─ трассы → results/traces/*.jsonl
Эксперименты → app-eval:8002 + БД nimbusdesk_eval
LLM: Ollama qwen3:4b + bge-m3; think=false + /no_think
```

## Запуск из клона

Нужны Docker Compose v2, Make, Python 3, curl и Ollama на хосте с OpenAI-совместимым API.

```bash
ollama pull qwen3:4b
ollama pull bge-m3
```

```bash
cp .env.example .env   # опционально LLM_*; учебные токены заданы по умолчанию
make up                # значения по умолчанию в compose
make health && make seed && make test
```

**Linux / Ollama на хосте:** в `docker-compose.yml` задано `extra_hosts: host.docker.internal:host-gateway`. Ollama должна слушать адрес, доступный из контейнера (обычно `0.0.0.0:11434`).

```bash
make chat MSG='Какой у моей организации тариф?' TOKEN=tok_alice
make stream MSG='Какой лимит файла на тарифе Team?' TOKEN=tok_alice
make remember KEY=answer_style VALUE='инструкции для Linux'
make chat MSG='Подготовь обращение: поиск не находит файл report.csv.' TOKEN=tok_alice
```

Для подтверждения обращения используйте идентификатор `proposal_id`, полученный на предыдущем шаге.

```bash
make confirm PROPOSAL=prop_XXXXXXXXXXXX KEY=demo-1
```

| Сервис | URL |
|---|---|
| Агент | http://127.0.0.1:8000/health |
| NimbusDesk | http://127.0.0.1:8001/health |
| Eval-агент | http://127.0.0.1:8002/health |
| Postgres | localhost:5433 |

## Эксперименты (§7–8)

Гипотеза и список сценариев: `conf/experiments/experiment.json`.  
Промпты: `conf/prompts/baseline.txt`, `conf/prompts/candidate.txt`.

```bash
# сначала создается БД nimbusdesk_eval, затем сервисы eval
make eval-up
make eval-prepare

# 12 сценариев × настоящая модель (по одному прогону)
make eval-baseline
make eval-candidate

# нагрузка: app-eval переключается на VERSION и проверяется через /health
VERSION=baseline make eval-load

# регрессии без LLM-провайдера
make regression
```

`make regression` сохраняет результаты в `results/regression_checks.json`.

Результаты: `reports/evidence/eval_*_results.json`, `load_baseline.json`, `regression_checks.json`, трассы; отчет `reports/REPORT.md`.

## Поведение (кратко)

- Prompt version: `AGENT_PROMPT_VERSION=baseline|candidate` (файл в `conf/prompts/`).
- SSE: `status` / `tool` / `text` / `done`.
- Lost-write: `X-Simulate-Lost-Response` / `--simulate-lost` на confirm.
- Трассы: `results/traces/` и `results/traces_eval/` (эксперимент).
