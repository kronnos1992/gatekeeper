from __future__ import annotations

import ipaddress
import os
import socket
import sys
from pathlib import Path
from urllib.parse import urlsplit

import yaml
from pydantic import BaseModel, Field

from app.Models.domain import ExtraCheck


class AuthConfig(BaseModel):
    login_url: str = ""
    username_field: str = "input[name=username]"
    password_field: str = "input[name=password]"
    submit_selector: str = "button[type=submit]"
    success_selector: str = ""
    totp_field: str = ""
    post_login_url: str = ""
    authenticated_selector: str = ""
    token_keys: list[str] = Field(default_factory=list)
    token_json_fields: list[str] = Field(default_factory=lambda: ["token", "accessToken"])


class SystemConfig(BaseModel):
    name: str = "target"
    base_url: str = ""
    api_base: str = ""
    auth: AuthConfig = Field(default_factory=AuthConfig)
    crawl: bool = False
    max_pages: int = 60
    nfr_max_seconds: float = 3.0
    auth_probe_path: str = ""
    not_implemented_markers: list[str] = Field(
        default_factory=lambda: ["em breve", "coming soon", "under construction", "em construção"]
    )
    api_path_markers: list[str] = Field(default_factory=lambda: ["/api/", "/graphql"])
    agentic: bool = True
    allow_mutations: bool = True
    agent_max_steps: int = 22
    agent_max_cases: int = 25
    extra_checks: list[ExtraCheck] = Field(default_factory=list)


class AppEnv(BaseModel):
    config_path: str
    web_dist: str
    runs_dir: str
    port: int
    max_upload_mb: int = 20
    max_concurrent_runs: int = 2
    max_runs: int = 0
    allow_private_targets: bool = False
    llm_api_key: str = ""
    llm_model: str = "gpt-4o-mini"
    llm_base_url: str = "https://api.openai.com/v1"


def project_root() -> Path:
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    return Path(__file__).resolve().parents[2]


def config_dir() -> Path:
    return project_root() / "config"


def allowed_config_names() -> list[str]:
    directory = config_dir()
    if not directory.exists():
        return []
    return sorted(p.name for p in directory.glob("*.y*ml") if p.is_file())


def load_named_config(name: str) -> SystemConfig:
    """Carrega uma configuração pelo nome, impedindo caminhos arbitrários."""
    if not name:
        return load_system_config()
    candidate = Path(name)
    if candidate.name != name or "/" in name or "\\" in name or ".." in name:
        raise ValueError("Nome de configuração inválido")
    if name not in allowed_config_names():
        raise ValueError("Configuração desconhecida")
    return load_system_config(config_dir() / name)


def default_config_path() -> Path:
    configured = os.environ.get("GATEKEEPER_CONFIG")
    if configured:
        return Path(configured)
    target = config_dir() / "system.yaml"
    if target.exists():
        return target
    return config_dir() / "system.example.yaml"


def load_system_config(path: str | Path | None = None) -> SystemConfig:
    target = Path(path) if path else default_config_path()
    if not target.exists():
        return SystemConfig()
    data = yaml.safe_load(target.read_text(encoding="utf-8")) or {}
    return SystemConfig.model_validate(data)


def _is_private_ip(value: str) -> bool:
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    if mapped is not None:
        address = mapped
    return (
        address.is_private
        or address.is_loopback
        or address.is_link_local
        or address.is_reserved
        or address.is_multicast
        or address.is_unspecified
    )


def url_origin(url: str) -> str:
    """Normaliza esquema, host e porta de uma URL para comparação de origem."""
    parts = urlsplit((url or "").strip())
    if parts.scheme not in ("http", "https") or not parts.hostname:
        return ""
    default_port = 443 if parts.scheme == "https" else 80
    port = parts.port or default_port
    return f"{parts.scheme.lower()}://{parts.hostname.lower().rstrip('.')}:{port}"


def allowed_origins(config: SystemConfig) -> set[str]:
    origins: set[str] = set()
    for candidate in (
        config.base_url,
        config.api_base,
        config.auth.login_url,
        config.auth.post_login_url,
    ):
        origin = url_origin(candidate)
        if origin:
            origins.add(origin)
    return origins


def validate_system_config_urls(config: SystemConfig, allow_private: bool = False) -> None:
    """Valida todas as URLs configuradas no SystemConfig contra SSRF."""
    for candidate in (
        config.base_url,
        config.api_base,
        config.auth.login_url,
        config.auth.post_login_url,
    ):
        if candidate and candidate.strip():
            validate_target_url(candidate, allow_private=allow_private)


def validate_target_url(url: str, allow_private: bool = False) -> str:
    """Rejeita URLs não-HTTP e alvos internos (SSRF), salvo autorização explícita."""
    cleaned = url.strip()
    if not cleaned:
        return ""
    parts = urlsplit(cleaned)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("A URL do sistema deve começar por http:// ou https://")
    if parts.username or parts.password:
        raise ValueError("A URL não deve incluir credenciais")
    if allow_private:
        return cleaned
    host = parts.hostname.lower().rstrip(".")
    if host in ("localhost", "metadata.google.internal") or host.endswith((".localhost", ".local", ".internal")):
        raise ValueError("Não é permitido apontar o validador para um host local ou interno")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        try:
            infos = socket.getaddrinfo(host, parts.port or (443 if parts.scheme == "https" else 80))
        except OSError:
            # Sem resolução (ambiente offline): permite seguir para não bloquear nomes de teste.
            return cleaned
        for info in infos:
            if _is_private_ip(info[4][0]):
                raise ValueError("Não é permitido apontar o validador para um endereço privado")
    else:
        if _is_private_ip(str(address)):
            raise ValueError("Não é permitido apontar o validador para um endereço privado")
    return cleaned


def _load_dotenv(root: Path) -> None:
    """Carrega variáveis de .env sem sobrescrever as já definidas no ambiente."""
    env_file = root / ".env"
    if not env_file.is_file():
        return
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


def load_env(config_path: str | Path | None = None) -> AppEnv:
    root = project_root()
    _load_dotenv(root)
    web_dist = os.environ.get("GATEKEEPER_WEB_DIST", str(root / "app" / "Views" / "dist"))
    default_runs = Path.home() / ".gatekeeper" / "runs" if getattr(sys, "frozen", False) else root / "runs"
    runs_dir = os.environ.get("GATEKEEPER_RUNS_DIR", str(default_runs))
    port = int(os.environ.get("GATEKEEPER_PORT", "0"))

    explicit_key = os.environ.get("GATEKEEPER_LLM_API_KEY", "").strip()
    gemini_key = os.environ.get("GEMINI_API_KEY", "").strip()
    openai_key = os.environ.get("OPENAI_API_KEY", "").strip()

    if explicit_key:
        api_key = explicit_key
        default_base = (
            "https://generativelanguage.googleapis.com/v1beta/openai"
            if gemini_key and not openai_key
            else "https://api.openai.com/v1"
        )
    elif gemini_key:
        api_key = gemini_key
        default_base = "https://generativelanguage.googleapis.com/v1beta/openai"
    else:
        api_key = openai_key
        default_base = "https://api.openai.com/v1"

    base_url = os.environ.get("GATEKEEPER_LLM_BASE_URL", default_base)
    default_model = (
        "gemini-3.5-flash-lite"
        if "generativelanguage.googleapis.com" in base_url
        else "gpt-4o-mini"
    )
    return AppEnv(
        config_path=str(config_path or default_config_path()),
        web_dist=web_dist,
        runs_dir=runs_dir,
        port=port,
        max_upload_mb=int(os.environ.get("GATEKEEPER_MAX_UPLOAD_MB", "20")),
        max_concurrent_runs=max(1, int(os.environ.get("GATEKEEPER_MAX_CONCURRENT_RUNS", "2"))),
        max_runs=max(0, int(os.environ.get("GATEKEEPER_MAX_RUNS", "0"))),
        allow_private_targets=os.environ.get("GATEKEEPER_ALLOW_PRIVATE_TARGETS", "").lower()
        in ("1", "true", "yes"),
        llm_api_key=api_key,
        llm_model=os.environ.get("GATEKEEPER_LLM_MODEL", default_model),
        llm_base_url=base_url,
    )
