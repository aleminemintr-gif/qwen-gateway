"""Configuration loading and validation.

A config is a JSON object, optionally overridden by environment variables so a
container can be pointed at a different database or port without editing files.
"""
import json
import os
from dataclasses import dataclass, field


class ConfigError(Exception):
    pass


@dataclass
class Limits:
    requests_per_day: int = 200
    tokens_per_day: int = 400000
    requests_per_minute: int = 20
    max_concurrent: int = 4


@dataclass
class Backend:
    name: str
    base_url: str
    api_key: str = ""
    model: str = ""
    timeout_s: float = 180.0
    dead_seconds: float = 30.0


@dataclass
class Config:
    host: str = "127.0.0.1"
    port: int = 8080
    admin_token: str = ""
    db_path: str = "state/gateway.db"
    default_model: str = "qwen-demo"
    limits: Limits = field(default_factory=Limits)
    backends: list = field(default_factory=list)
    demo_backend: bool = True

    def public_dict(self):
        return {
            "host": self.host,
            "port": self.port,
            "db_path": self.db_path,
            "default_model": self.default_model,
            "limits": self.limits.__dict__,
            "backends": [
                {"name": b.name, "base_url": b.base_url, "model": b.model, "has_key": bool(b.api_key)}
                for b in self.backends
            ],
            "demo_backend": self.demo_backend,
        }


def _int(value, name, minimum=0):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ConfigError(f"{name} must be an integer")
    if number < minimum:
        raise ConfigError(f"{name} must be >= {minimum}")
    return number


def load_config(path=None, env=None):
    env = os.environ if env is None else env
    raw = {}
    path = path or env.get("GATEWAY_CONFIG")
    if path:
        if not os.path.exists(path):
            raise ConfigError(f"config file not found: {path}")
        try:
            with open(path, "r", encoding="utf-8") as handle:
                raw = json.load(handle)
        except json.JSONDecodeError as exc:
            raise ConfigError(f"cannot parse {path}: {exc}")

    cfg = Config()
    cfg.host = raw.get("host", cfg.host)
    cfg.port = _int(raw.get("port", cfg.port), "port")
    cfg.admin_token = raw.get("admin_token", "")
    cfg.db_path = raw.get("db_path", cfg.db_path)
    cfg.default_model = raw.get("default_model", cfg.default_model)

    limits = raw.get("limits") or {}
    cfg.limits = Limits(
        requests_per_day=_int(limits.get("requests_per_day", 200), "limits.requests_per_day"),
        tokens_per_day=_int(limits.get("tokens_per_day", 400000), "limits.tokens_per_day"),
        requests_per_minute=_int(limits.get("requests_per_minute", 20), "limits.requests_per_minute"),
        max_concurrent=_int(limits.get("max_concurrent", 4), "limits.max_concurrent", 1),
    )

    backends = raw.get("backends") or []
    if not isinstance(backends, list):
        raise ConfigError("backends must be a list")
    seen = set()
    for item in backends:
        if not isinstance(item, dict) or not item.get("base_url"):
            raise ConfigError("every backend needs a base_url")
        name = item.get("name") or item["base_url"]
        if name in seen:
            raise ConfigError(f"duplicate backend name: {name}")
        seen.add(name)
        cfg.backends.append(
            Backend(
                name=name,
                base_url=item["base_url"].rstrip("/"),
                api_key=item.get("api_key", ""),
                model=item.get("model", ""),
                timeout_s=float(item.get("timeout_s", 180)),
                dead_seconds=float(item.get("dead_seconds", 30)),
            )
        )

    # Environment overrides, highest priority.
    if env.get("HOST"):
        cfg.host = env["HOST"]
    if env.get("PORT"):
        cfg.port = _int(env["PORT"], "PORT")
    if env.get("ADMIN_TOKEN"):
        cfg.admin_token = env["ADMIN_TOKEN"]
    if env.get("DB_PATH"):
        cfg.db_path = env["DB_PATH"]
    if env.get("DEFAULT_MODEL"):
        cfg.default_model = env["DEFAULT_MODEL"]
    if env.get("GATEWAY_DISABLE_DEMO") == "1":
        cfg.demo_backend = False

    if not cfg.admin_token:
        raise ConfigError("admin_token is required (config or ADMIN_TOKEN); it guards /admin")
    if len(cfg.admin_token) < 16:
        raise ConfigError("admin_token must be at least 16 characters")
    if not cfg.backends and not cfg.demo_backend:
        raise ConfigError("no backends configured and the demo backend is disabled")

    return cfg
