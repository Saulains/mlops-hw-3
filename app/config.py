"""Настройки приложения: defaults из conf/config.yaml, секреты и оверрайды из env."""

from functools import lru_cache
from pathlib import Path
from urllib.parse import urlparse

import yaml
from pydantic_settings import BaseSettings, SettingsConfigDict

_LOCAL_LLM_HOSTS = frozenset(
    {
        "localhost",
        "127.0.0.1",
        "::1",
        "host.docker.internal",
        "ollama",
    }
)

_CONFIG_PATH = Path(__file__).resolve().parent.parent / "conf" / "config.yaml"
_ROOT = _CONFIG_PATH.parent.parent


def load_yaml_config() -> dict:
    with _CONFIG_PATH.open(encoding="utf-8") as fh:
        return yaml.safe_load(fh) or {}


_CFG = load_yaml_config()
_APP = _CFG.get("app", {})
_NIMBUS = _CFG.get("nimbusdesk", {})
_DB = _CFG.get("database", {})
_LLM = _CFG.get("llm", {})
_RET = _CFG.get("retrieval", {})
_AGENT = _CFG.get("agent", {})
_MEM = _CFG.get("memory", {})
_TRACE = _CFG.get("tracing", {})


class Settings(BaseSettings):
    """LLM_API_KEY необязателен (Ollama). Env перекрывает значения из YAML."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = _APP.get("name", "nimbusdesk-agent")
    database_url: str = _DB.get("url", "postgresql://nimbus:nimbus@postgres:5432/nimbusdesk")
    nimbusdesk_url: str = _NIMBUS.get("url", "http://nimbusdesk:8001")

    llm_api_key: str = str(_LLM.get("api_key") or "")
    llm_base_url: str = _LLM.get("base_url", "http://host.docker.internal:11434/v1")
    llm_model: str = _LLM.get("model", "qwen3:4b")
    embedding_model: str = _LLM.get("embedding_model", "bge-m3")
    llm_disable_thinking: bool = bool(_LLM.get("disable_thinking", True))

    knowledge_path: str = _RET.get("knowledge_path", "data/knowledge.jsonl")
    service_state_path: str = _RET.get("service_state_path", "data/service_state.json")
    chunk_size: int = int(_RET.get("chunk_size", 400))
    chunk_overlap: int = int(_RET.get("chunk_overlap", 80))
    top_k: int = int(_RET.get("top_k", 5))
    embedding_dim: int = int(_RET.get("embedding_dim", 1024))

    agent_max_steps: int = int(_AGENT.get("max_steps", 6))
    agent_max_repeat_tool_calls: int = int(_AGENT.get("max_repeat_tool_calls", 2))
    agent_request_timeout_sec: float = float(_AGENT.get("request_timeout_sec", 180))
    agent_dependency_timeout_sec: float = float(
        _AGENT.get("dependency_timeout_sec", 45)
    )
    agent_prompt_version: str = str(_AGENT.get("prompt_version", "baseline"))

    memory_top_k: int = int(_MEM.get("top_k", 3))

    tracing_enabled: bool = bool(_TRACE.get("enabled", True))
    tracing_dir: str = _TRACE.get("dir", "results/traces")
    config_version: str = str(_TRACE.get("config_version", "0.5.0"))

    @property
    def llm_configured(self) -> bool:
        if not (self.llm_model or "").strip() or not (self.llm_base_url or "").strip():
            return False
        if (self.llm_api_key or "").strip():
            return True
        host = (urlparse(self.llm_base_url).hostname or "").lower()
        return host in _LOCAL_LLM_HOSTS

    def resolve_path(self, value: str) -> Path:
        path = Path(value)
        return path if path.is_absolute() else _ROOT / path

    def resolve_knowledge_path(self) -> Path:
        return self.resolve_path(self.knowledge_path)

    def resolve_service_state_path(self) -> Path:
        return self.resolve_path(self.service_state_path)


@lru_cache
def get_settings() -> Settings:
    return Settings()
