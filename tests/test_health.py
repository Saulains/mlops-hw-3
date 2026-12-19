"""Контрактные проверки healthcheck."""

from fastapi.testclient import TestClient

from app.config import get_settings, load_yaml_config
from app.main import app as agent_app
from nimbusdesk.main import app as domain_app


def test_yaml_config_is_readable():
    cfg = load_yaml_config()
    assert cfg["llm"]["model"] == "qwen3:4b"
    assert cfg["llm"]["embedding_model"] == "bge-m3"
    assert "11434" in cfg["llm"]["base_url"]


def test_agent_health_uses_yaml_defaults(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.delenv("LLM_BASE_URL", raising=False)
    monkeypatch.delenv("LLM_MODEL", raising=False)
    get_settings.cache_clear()
    client = TestClient(agent_app)
    body = client.get("/health").json()
    assert body["status"] == "ok"
    assert body["service"] == "nimbusdesk-agent"
    assert body["llm_configured"] is True
    assert body["llm_model"] == "qwen3:4b"
    assert body["embedding_model"] == "bge-m3"
    assert "host.docker.internal" in body["llm_base_url"]
    get_settings.cache_clear()


def test_agent_health_env_overrides_yaml(monkeypatch):
    monkeypatch.setenv("LLM_API_KEY", "test-key")
    monkeypatch.setenv("LLM_MODEL", "external-model")
    monkeypatch.setenv("LLM_BASE_URL", "https://api.example.com/v1")
    get_settings.cache_clear()
    body = TestClient(agent_app).get("/health").json()
    assert body["llm_configured"] is True
    assert body["llm_model"] == "external-model"
    assert body["llm_base_url"] == "https://api.example.com/v1"
    get_settings.cache_clear()


def test_agent_health_external_requires_key(monkeypatch):
    monkeypatch.delenv("LLM_API_KEY", raising=False)
    monkeypatch.setenv("LLM_BASE_URL", "https://api.openai.com/v1")
    monkeypatch.setenv("LLM_MODEL", "gpt-4o-mini")
    get_settings.cache_clear()
    body = TestClient(agent_app).get("/health").json()
    assert body["llm_configured"] is False
    get_settings.cache_clear()


def test_nimbusdesk_health_ok():
    response = TestClient(domain_app).get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "nimbusdesk"}
