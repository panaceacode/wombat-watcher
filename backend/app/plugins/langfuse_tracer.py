from __future__ import annotations

import inspect
import os
import re
import threading
import time
import uuid
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from typing import Any, Callable

from app.plugins import validate_http_url
from app.storage.base import Storage

LANGFUSE_SETTINGS_KEY = "plugins.langfuse"
DEFAULT_LANGFUSE_HOST = "https://cloud.langfuse.com"

try:
    import langfuse as _langfuse_pkg
    from langfuse import Langfuse as _LangfuseClient
    from langfuse import propagate_attributes as _propagate_attributes
except Exception:  # pragma: no cover - optional import guard
    _langfuse_pkg = None
    _LangfuseClient = None
    _propagate_attributes = None

_SECRET_DICT_KEYS = frozenset(
    {
        "api_key",
        "apikey",
        "secret_key",
        "secretkey",
        "authorization",
        "password",
        "token",
        "access_token",
        "refresh_token",
    }
)

_TOKEN_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bBearer\s+[A-Za-z0-9._\-]{8,}", re.IGNORECASE), "Bearer [REDACTED]"),
    (re.compile(r"\b(?:pk-lf|sk-lf)-[A-Za-z0-9_\-]{8,}"), "[REDACTED_LANGFUSE_KEY]"),
    (re.compile(r"\bsk-[A-Za-z0-9_\-]{8,}"), "[REDACTED_API_KEY]"),
)


def _sdk_version() -> str:
    if _langfuse_pkg is None:
        return ""
    return str(getattr(_langfuse_pkg, "__version__", "unknown"))


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 6:
        return "***"
    return f"{value[:3]}...{value[-3:]}"


def _is_masked(value: str) -> bool:
    return value == "***" or "..." in value


def sanitize_for_trace(value: Any, *, max_str_len: int = 4000) -> Any:
    """Redact API keys/tokens and truncate oversized payloads before sending to Langfuse."""
    if value is None or isinstance(value, (bool, int, float)):
        return value
    if isinstance(value, str):
        masked = value
        for pattern, replacement in _TOKEN_PATTERNS:
            masked = pattern.sub(replacement, masked)
        if max_str_len > 0 and len(masked) > max_str_len:
            omitted = len(masked) - max_str_len
            return f"{masked[:max_str_len]}...[truncated {omitted} chars]"
        return masked
    if isinstance(value, dict):
        cleaned: dict[str, Any] = {}
        for raw_k, raw_v in value.items():
            key_str = str(raw_k)
            if key_str.strip().lower().replace("-", "_") in _SECRET_DICT_KEYS:
                cleaned[key_str] = "[REDACTED]"
            else:
                cleaned[key_str] = sanitize_for_trace(raw_v, max_str_len=max_str_len)
        return cleaned
    if isinstance(value, (list, tuple)):
        return [sanitize_for_trace(item, max_str_len=max_str_len) for item in value]
    return sanitize_for_trace(str(value), max_str_len=max_str_len)


@dataclass(frozen=True, slots=True)
class LangfuseConfig:
    enabled: bool = False
    public_key: str = ""
    secret_key: str = ""
    host: str = DEFAULT_LANGFUSE_HOST
    environment: str = "local"
    sample_rate: float = 1.0

    @property
    def is_configured(self) -> bool:
        return bool(
            self.enabled
            and self.public_key.strip()
            and self.secret_key.strip()
            and self.host.strip()
        )

    @classmethod
    def from_env(cls) -> LangfuseConfig:
        pub = os.getenv("LANGFUSE_PUBLIC_KEY", "").strip()
        sec = os.getenv("LANGFUSE_SECRET_KEY", "").strip()
        host = (
            os.getenv("LANGFUSE_BASE_URL", "").strip()
            or os.getenv("LANGFUSE_HOST", "").strip()
            or DEFAULT_LANGFUSE_HOST
        )
        env_name = os.getenv("LANGFUSE_ENVIRONMENT", "local").strip() or "local"
        enabled_raw = os.getenv("LANGFUSE_ENABLED", "").strip().lower()
        if enabled_raw in ("1", "true", "yes", "on"):
            enabled = True
        elif enabled_raw in ("0", "false", "no", "off"):
            enabled = False
        else:
            enabled = bool(pub and sec)
        try:
            sr = float(os.getenv("LANGFUSE_SAMPLE_RATE", "1.0") or "1.0")
        except ValueError:
            sr = 1.0
        return cls(
            enabled=enabled,
            public_key=pub,
            secret_key=sec,
            host=host.rstrip("/"),
            environment=env_name,
            sample_rate=max(0.0, min(1.0, sr)),
        )

    @classmethod
    def from_dict(cls, data: dict[str, Any] | None) -> LangfuseConfig:
        d = data or {}
        host = str(d.get("host") or d.get("base_url") or DEFAULT_LANGFUSE_HOST).strip() or DEFAULT_LANGFUSE_HOST
        env_name = str(d.get("environment") or "local").strip() or "local"
        try:
            sr = float(d.get("sample_rate", 1.0) if d.get("sample_rate") is not None else 1.0)
        except (TypeError, ValueError):
            sr = 1.0
        return cls(
            enabled=bool(d.get("enabled", False)),
            public_key=str(d.get("public_key") or "").strip(),
            secret_key=str(d.get("secret_key") or "").strip(),
            host=host.rstrip("/"),
            environment=env_name,
            sample_rate=max(0.0, min(1.0, sr)),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "public_key": self.public_key,
            "secret_key": self.secret_key,
            "host": self.host,
            "environment": self.environment,
            "sample_rate": self.sample_rate,
        }


class _ObservationHandle:
    def __init__(self, obs: Any = None, *, trace_id: str = "") -> None:
        self._obs = obs
        self.trace_id = trace_id

    def set_output(
        self,
        output: Any,
        *,
        metadata: dict[str, Any] | None = None,
        error: str = "",
    ) -> None:
        if self._obs is None:
            return
        try:
            kwargs: dict[str, Any] = {"output": sanitize_for_trace(output)}
            if metadata:
                kwargs["metadata"] = sanitize_for_trace(metadata)
            if error:
                kwargs["level"] = "ERROR"
                kwargs["status_message"] = sanitize_for_trace(error, max_str_len=1000)
            self._obs.update(**kwargs)
        except Exception:
            pass


class _GenerationHandle:
    def __init__(self, obs: Any = None, *, trace_id: str = "") -> None:
        self._obs = obs
        self.trace_id = trace_id

    def complete(
        self,
        *,
        output: Any = "",
        thinking: str = "",
        tool_calls: Sequence[dict[str, Any]] = (),
        usage: dict[str, Any] | None = None,
        error: str = "",
    ) -> None:
        if self._obs is None:
            return
        try:
            formatted_output: dict[str, Any] = {"content": sanitize_for_trace(output)}
            if thinking:
                formatted_output["thinking"] = sanitize_for_trace(thinking, max_str_len=1500)
            if tool_calls:
                formatted_output["tool_calls"] = sanitize_for_trace(list(tool_calls))
            kwargs: dict[str, Any] = {"output": formatted_output}
            if isinstance(usage, dict) and usage:
                in_tok = int(usage.get("prompt_tokens", usage.get("input_tokens", usage.get("input", 0))) or 0)
                out_tok = int(usage.get("completion_tokens", usage.get("output_tokens", usage.get("output", 0))) or 0)
                tot_tok = int(usage.get("total_tokens", in_tok + out_tok) or (in_tok + out_tok))
                if in_tok or out_tok or tot_tok:
                    kwargs["usage_details"] = {"input": in_tok, "output": out_tok, "total": tot_tok}
            if error:
                kwargs["level"] = "ERROR"
                kwargs["status_message"] = sanitize_for_trace(error, max_str_len=1000)
            self._obs.update(**kwargs)
        except Exception:
            pass


def _build_default_client(config: LangfuseConfig) -> Any:
    if _LangfuseClient is None:
        raise RuntimeError("langfuse package is not installed")
    sig = inspect.signature(_LangfuseClient.__init__)
    params = sig.parameters
    kwargs: dict[str, Any] = {
        "public_key": config.public_key,
        "secret_key": config.secret_key,
    }
    if "base_url" in params:
        kwargs["base_url"] = config.host
    elif "host" in params:
        kwargs["host"] = config.host
    if "environment" in params:
        kwargs["environment"] = config.environment
    if "sample_rate" in params:
        kwargs["sample_rate"] = config.sample_rate
    return _LangfuseClient(**kwargs)


def _new_trace_id() -> str:
    if _LangfuseClient is not None and hasattr(_LangfuseClient, "create_trace_id"):
        return str(_LangfuseClient.create_trace_id())
    return uuid.uuid4().hex


def _resolve_trace_id(client: Any, obs: Any) -> str:
    tid = getattr(obs, "trace_id", "") or ""
    if not tid and client is not None and hasattr(client, "get_current_trace_id"):
        try:
            tid = client.get_current_trace_id() or ""
        except Exception:
            tid = ""
    return str(tid)


class LangfuseTracer:
    """Optional, fail-silent Langfuse observability manager persisted in SQLite settings."""

    def __init__(
        self,
        store: Storage,
        *,
        client_factory: Callable[[LangfuseConfig], Any] | None = None,
    ) -> None:
        self._store = store
        self._lock = threading.RLock()
        self._client_factory = client_factory or _build_default_client
        self._config = self._load_initial_config()
        self._client: Any = None
        self._traces_emitted = 0
        self._last_error = ""
        self.configure(self._config)

    def _load_initial_config(self) -> LangfuseConfig:
        saved = self._store.get_setting(LANGFUSE_SETTINGS_KEY)
        if isinstance(saved, dict):
            return LangfuseConfig.from_dict(saved)
        return LangfuseConfig.from_env()

    @property
    def active(self) -> bool:
        with self._lock:
            return self._client is not None and self._config.is_configured

    @property
    def config(self) -> LangfuseConfig:
        with self._lock:
            return self._config

    def _safe_shutdown_client(self, client: Any) -> None:
        if client is None:
            return
        try:
            if hasattr(client, "flush"):
                client.flush()
        except Exception:
            pass
        try:
            if hasattr(client, "shutdown"):
                client.shutdown()
        except Exception:
            pass

    def configure(self, config: LangfuseConfig) -> dict[str, Any]:
        with self._lock:
            old_client = self._client
            self._client = None
            self._config = config
            self._last_error = ""
            if old_client is not None:
                self._safe_shutdown_client(old_client)
            if config.is_configured:
                try:
                    self._client = self._client_factory(config)
                except Exception as exc:
                    self._client = None
                    self._last_error = f"{type(exc).__name__}: {exc}"
            return self.status()

    def status(self) -> dict[str, Any]:
        with self._lock:
            cfg = self._config
            is_active = self._client is not None and cfg.is_configured
            return {
                "enabled": cfg.enabled,
                "configured": cfg.is_configured,
                "active": is_active,
                "sdk_installed": _LangfuseClient is not None or self._client_factory is not _build_default_client,
                "sdk_version": _sdk_version(),
                "host": cfg.host,
                "environment": cfg.environment,
                "mode": "langfuse-live" if is_active else "disabled",
                "traces_emitted": self._traces_emitted,
                "last_error": self._last_error,
            }

    def get_public_config(self) -> dict[str, Any]:
        with self._lock:
            cfg = self._config
            return {
                "enabled": cfg.enabled,
                "public_key": cfg.public_key,
                "secret_key": _mask_secret(cfg.secret_key),
                "secret_key_configured": bool(cfg.secret_key.strip()),
                "host": cfg.host,
                "environment": cfg.environment,
                "sample_rate": cfg.sample_rate,
                "status": self.status(),
            }

    def _merge_payload(self, payload: dict[str, Any] | None) -> LangfuseConfig:
        base = self.config.to_dict()
        incoming = dict(payload or {})
        incoming.pop("status", None)
        incoming.pop("secret_key_configured", None)
        if "secret_key" in incoming and _is_masked(str(incoming["secret_key"] or "")):
            incoming["secret_key"] = base["secret_key"]
        merged = {**base, **incoming}
        host_raw = str(merged.get("host") or DEFAULT_LANGFUSE_HOST).strip()
        if not host_raw:
            host_raw = DEFAULT_LANGFUSE_HOST
        merged["host"] = validate_http_url(host_raw, allow_private=True).rstrip("/")
        return LangfuseConfig.from_dict(merged)

    def update_config(self, payload: dict[str, Any]) -> dict[str, Any]:
        cfg = self._merge_payload(payload)
        self._store.set_setting(LANGFUSE_SETTINGS_KEY, cfg.to_dict())
        self.configure(cfg)
        return self.get_public_config()

    def auth_check(self, override_payload: dict[str, Any] | None = None) -> dict[str, Any]:
        target_cfg = self._merge_payload(override_payload) if override_payload else self.config
        if not target_cfg.public_key.strip() or not target_cfg.secret_key.strip() or not target_cfg.host.strip():
            return {
                "ok": False,
                "host": target_cfg.host,
                "latency_ms": 0.0,
                "error": "Please enter Langfuse Public Key, Secret Key, and Host.",
            }
        t0 = time.perf_counter()
        temp_client: Any = None
        try:
            check_cfg = LangfuseConfig(
                enabled=True,
                public_key=target_cfg.public_key.strip(),
                secret_key=target_cfg.secret_key.strip(),
                host=target_cfg.host.strip().rstrip("/"),
                environment=target_cfg.environment or "local",
                sample_rate=target_cfg.sample_rate,
            )
            temp_client = self._client_factory(check_cfg)
            ok = bool(temp_client.auth_check()) if hasattr(temp_client, "auth_check") else False
            ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": ok,
                "host": check_cfg.host,
                "latency_ms": ms,
                "error": "" if ok else "Langfuse authentication failed. Check Public Key, Secret Key, and Host.",
            }
        except Exception as exc:
            ms = round((time.perf_counter() - t0) * 1000.0, 2)
            return {
                "ok": False,
                "host": target_cfg.host,
                "latency_ms": ms,
                "error": f"{type(exc).__name__}: {exc}",
            }
        finally:
            self._safe_shutdown_client(temp_client)

    def _current_client(self) -> Any | None:
        with self._lock:
            return self._client if self._config.is_configured else None

    def _record_emit_error(self, exc: Exception) -> None:
        with self._lock:
            self._last_error = f"{type(exc).__name__}: {exc}"

    @contextmanager
    def trace_run(
        self,
        *,
        name: str,
        session_id: str = "",
        tags: Sequence[str] = ("wombat-watcher",),
        input_data: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[_ObservationHandle]:
        client = self._current_client()
        if client is None:
            yield _ObservationHandle()
            return
        sanitized_meta = sanitize_for_trace(metadata or {})
        stack = ExitStack()
        handle = _ObservationHandle()
        try:
            fresh_trace_id = _new_trace_id()
            obs = stack.enter_context(
                client.start_as_current_observation(
                    name=name,
                    as_type="agent",
                    trace_context={"trace_id": fresh_trace_id},
                    input=sanitize_for_trace(input_data) if input_data is not None else None,
                    metadata=sanitized_meta,
                )
            )
            if _propagate_attributes is not None and self._client_factory is _build_default_client:
                stack.enter_context(
                    _propagate_attributes(
                        trace_name=name,
                        session_id=session_id or None,
                        tags=list(tags),
                        metadata={k: str(v) for k, v in sanitized_meta.items() if v is not None},
                    )
                )
            elif hasattr(obs, "update_trace"):
                obs.update_trace(
                    name=name,
                    session_id=session_id or None,
                    tags=list(tags),
                    metadata=sanitized_meta,
                )
            trace_id = _resolve_trace_id(client, obs)
            with self._lock:
                self._traces_emitted += 1
            handle = _ObservationHandle(obs, trace_id=trace_id)
        except Exception as exc:
            self._record_emit_error(exc)
            stack.close()
            yield _ObservationHandle()
            return

        try:
            yield handle
        finally:
            try:
                stack.close()
            except Exception as exc:
                self._record_emit_error(exc)

    @contextmanager
    def observe_generation(
        self,
        *,
        name: str,
        model: str,
        input_messages: Sequence[dict[str, Any]],
        tools: Sequence[dict[str, Any]] = (),
        step: int = 1,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[_GenerationHandle]:
        client = self._current_client()
        if client is None:
            yield _GenerationHandle()
            return
        tool_names = []
        for t in tools:
            if isinstance(t, dict):
                fn = t.get("function")
                tool_names.append(str(fn.get("name") if isinstance(fn, dict) else t.get("name", "")))
        payload_input: dict[str, Any] = {
            "messages": sanitize_for_trace(list(input_messages)),
            "tools": tool_names,
        }
        meta = {"step": step, "tools_count": len(tool_names), **(metadata or {})}
        stack = ExitStack()
        try:
            obs = stack.enter_context(
                client.start_as_current_observation(
                    name=name,
                    as_type="generation",
                    model=model or "unknown",
                    input=payload_input,
                    metadata=sanitize_for_trace(meta),
                )
            )
            handle = _GenerationHandle(obs, trace_id=_resolve_trace_id(client, obs))
        except Exception as exc:
            self._record_emit_error(exc)
            stack.close()
            yield _GenerationHandle()
            return

        try:
            yield handle
        finally:
            try:
                stack.close()
            except Exception as exc:
                self._record_emit_error(exc)

    @contextmanager
    def observe_span(
        self,
        *,
        name: str,
        as_type: str = "span",
        input_data: Any = None,
        metadata: dict[str, Any] | None = None,
    ) -> Iterator[_ObservationHandle]:
        client = self._current_client()
        if client is None:
            yield _ObservationHandle()
            return
        stack = ExitStack()
        try:
            obs = stack.enter_context(
                client.start_as_current_observation(
                    name=name,
                    as_type=as_type,  # type: ignore[arg-type]
                    input=sanitize_for_trace(input_data) if input_data is not None else None,
                    metadata=sanitize_for_trace(metadata) if metadata else None,
                )
            )
            handle = _ObservationHandle(obs, trace_id=_resolve_trace_id(client, obs))
        except Exception as exc:
            self._record_emit_error(exc)
            stack.close()
            yield _ObservationHandle()
            return

        try:
            yield handle
        finally:
            try:
                stack.close()
            except Exception as exc:
                self._record_emit_error(exc)

    def flush(self) -> None:
        client = self._current_client()
        if client is None:
            return
        try:
            if hasattr(client, "flush"):
                client.flush()
        except Exception as exc:
            self._record_emit_error(exc)

    def shutdown(self) -> None:
        with self._lock:
            client = self._client
            self._client = None
        self._safe_shutdown_client(client)
