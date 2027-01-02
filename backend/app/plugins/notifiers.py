from __future__ import annotations

import re
import threading
import urllib.parse
from collections import deque
from typing import Any

import httpx

from app.harness.models import AlertPayload, NotifierConfig
from app.plugins import validate_http_url
from app.storage.base import Storage

NOTIFIERS_SETTINGS_KEY = "plugins.notifiers"


def _split_targets(raw: str) -> list[str]:
    return [item.strip() for item in re.split(r"[,;\n]+", raw or "") if item.strip()]

DEFAULT_NOTIFIERS: list[NotifierConfig] = [
    NotifierConfig(
        notifier_id="macos_native",
        name="macOS 原生桌面通知",
        enabled=True,
        min_impact=7,
        push_on_collision=True,
        push_on_macro=True,
        push_on_price_trigger=True,
        config={},
    ),
    NotifierConfig(
        notifier_id="bark",
        name="Bark (iPhone / Apple Watch 零代码推送)",
        enabled=False,
        min_impact=8,
        push_on_collision=True,
        push_on_macro=True,
        push_on_price_trigger=True,
        config={"server_url": "https://api.day.app", "device_key": ""},
    ),
    NotifierConfig(
        notifier_id="telegram",
        name="Telegram Bot",
        enabled=False,
        min_impact=8,
        config={"bot_token": "", "chat_id": ""},
    ),
    NotifierConfig(
        notifier_id="feishu",
        name="飞书机器人 Webhook",
        enabled=False,
        min_impact=8,
        config={"webhook_url": ""},
    ),
    NotifierConfig(
        notifier_id="dingtalk",
        name="钉钉机器人 Webhook",
        enabled=False,
        min_impact=8,
        config={"webhook_url": ""},
    ),
    NotifierConfig(
        notifier_id="discord",
        name="Discord Webhook",
        enabled=False,
        min_impact=8,
        config={"webhook_url": ""},
    ),
    NotifierConfig(
        notifier_id="generic_webhook",
        name="通用 JSON Webhook",
        enabled=False,
        min_impact=8,
        config={"webhook_url": ""},
    ),
]


class NotifierRegistry:
    """Severity-routed pluggable push channel dispatcher."""

    def __init__(self, store: Storage) -> None:
        self._store = store
        self._lock = threading.Lock()
        self._desktop_queue: deque[AlertPayload] = deque(maxlen=100)

    def list_configs(self) -> list[NotifierConfig]:
        saved = self._store.get_setting(NOTIFIERS_SETTINGS_KEY)
        if not isinstance(saved, list) or not saved:
            return [n.model_copy(deep=True) for n in DEFAULT_NOTIFIERS]
        by_id: dict[str, NotifierConfig] = {}
        for raw in saved:
            try:
                cfg = NotifierConfig(**raw)
                by_id[cfg.notifier_id] = cfg
            except Exception:
                continue
        result: list[NotifierConfig] = []
        for d in DEFAULT_NOTIFIERS:
            result.append(by_id.get(d.notifier_id, d.model_copy(deep=True)))
        return result

    def save_configs(self, configs: list[NotifierConfig]) -> list[NotifierConfig]:
        self._store.set_setting(NOTIFIERS_SETTINGS_KEY, [c.model_dump() for c in configs])
        return configs

    def update_config(self, notifier_id: str, patch: dict[str, Any]) -> NotifierConfig:
        configs = self.list_configs()
        for i, cfg in enumerate(configs):
            if cfg.notifier_id == notifier_id:
                if "notifier_id" in patch and patch["notifier_id"] != notifier_id:
                    raise ValueError("notifier_id cannot be modified")
                merged_cfg = dict(cfg.config)
                if "config" in patch and isinstance(patch["config"], dict):
                    merged_cfg.update(patch["config"])
                merged = cfg.model_dump()
                for k, v in patch.items():
                    if k != "config":
                        merged[k] = v
                merged["config"] = merged_cfg
                if notifier_id == "bark" and str(merged_cfg.get("server_url") or "").strip():
                    merged_cfg["server_url"] = validate_http_url(
                        str(merged_cfg["server_url"]), allow_private=False
                    )
                if notifier_id in {"feishu", "dingtalk", "discord", "generic_webhook"} and str(
                    merged_cfg.get("webhook_url") or ""
                ).strip():
                    raw_urls = _split_targets(str(merged_cfg["webhook_url"]))
                    if not raw_urls:
                        raise ValueError("webhook_url cannot be empty")
                    validated_urls = [validate_http_url(u, allow_private=False) for u in raw_urls]
                    merged_cfg["webhook_url"] = ", ".join(validated_urls)
                updated = NotifierConfig.model_validate(merged)
                if not (1 <= updated.min_impact <= 10):
                    raise ValueError("min_impact must be between 1 and 10")
                configs[i] = updated
                self.save_configs(configs)
                return updated
        raise KeyError(f"Notifier not found: {notifier_id}")

    def drain_desktop_alerts(self) -> list[AlertPayload]:
        with self._lock:
            items = list(self._desktop_queue)
            self._desktop_queue.clear()
            return items

    def should_route(self, cfg: NotifierConfig, alert: AlertPayload, event_kind: str = "signal") -> bool:
        if not cfg.enabled:
            return False
        if alert.thesis_collision and cfg.push_on_collision:
            return True
        if event_kind == "macro" and cfg.push_on_macro:
            return True
        if event_kind == "price_trigger" and cfg.push_on_price_trigger:
            return True
        return alert.impact_score >= cfg.min_impact

    async def dispatch(self, alert: AlertPayload, event_kind: str = "signal") -> list[dict[str, Any]]:
        results: list[dict[str, Any]] = []
        for cfg in self.list_configs():
            if not self.should_route(cfg, alert, event_kind=event_kind):
                continue
            res = await self._send_one(cfg, alert, event_kind=event_kind)
            results.append(res)
        return results

    async def test_notifier(self, notifier_id: str) -> dict[str, Any]:
        cfg = next((c for c in self.list_configs() if c.notifier_id == notifier_id), None)
        if not cfg:
            raise KeyError(f"Notifier not found: {notifier_id}")
        alert = AlertPayload(
            alert_id="test_alert",
            severity="info",
            title="Wombat Watcher 测试推送",
            body="如果你收到这条消息，说明当前推送渠道已成功打通！（仅作研究提醒，不执行交易）",
            symbol="NVDA",
            impact_score=8,
        )
        return await self._send_one(cfg, alert, event_kind="signal")

    async def _send_one(
        self, cfg: NotifierConfig, alert: AlertPayload, event_kind: str = "signal"
    ) -> dict[str, Any]:
        nid = cfg.notifier_id
        if nid == "macos_native":
            with self._lock:
                self._desktop_queue.append(alert)
            return {"notifier_id": nid, "ok": True, "detail": "queued for macOS Notification"}

        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                if nid == "bark":
                    server = validate_http_url(
                        str(cfg.config.get("server_url") or "https://api.day.app"),
                        allow_private=False,
                    ).rstrip("/")
                    raw_keys = str(cfg.config.get("device_key") or "")
                    keys = _split_targets(raw_keys)
                    if not keys:
                        return {"notifier_id": nid, "ok": False, "detail": "缺少 Bark device_key"}
                    title = urllib.parse.quote(alert.title, safe="")
                    body_text = alert.body[:520]
                    if alert.url and str(alert.url).startswith(("http://", "https://")):
                        body_text = f"{body_text}\n{alert.url}"
                    body = urllib.parse.quote(body_text, safe="")
                    params: dict[str, str] = {
                        "group": "WombatWatcher",
                        "isArchive": "1",
                        "level": (
                            "timeSensitive"
                            if (
                                alert.severity == "critical"
                                or alert.thesis_collision
                                or event_kind == "price_trigger"
                            )
                            else "active"
                        ),
                    }
                    qs = urllib.parse.urlencode(params)
                    ok_count = 0
                    errors: list[str] = []
                    for key in keys:
                        safe_key = urllib.parse.quote(key, safe="")
                        url = f"{server}/{safe_key}/{title}/{body}?{qs}"
                        try:
                            resp = await client.get(url)
                            resp.raise_for_status()
                            ok_count += 1
                        except Exception as exc:
                            errors.append(str(exc))
                    if ok_count == 0:
                        return {"notifier_id": nid, "ok": False, "detail": "; ".join(errors)}
                    detail = "Bark sent" if len(keys) == 1 else f"Bark sent ({ok_count}/{len(keys)})"
                    return {"notifier_id": nid, "ok": True, "detail": detail}

                if nid == "telegram":
                    token = str(cfg.config.get("bot_token") or "").strip()
                    chat_ids = _split_targets(str(cfg.config.get("chat_id") or ""))
                    if not token or not chat_ids:
                        return {"notifier_id": nid, "ok": False, "detail": "缺少 Telegram bot_token 或 chat_id"}
                    url = f"https://api.telegram.org/bot{token}/sendMessage"
                    ok_count = 0
                    errors: list[str] = []
                    for chat_id in chat_ids:
                        try:
                            resp = await client.post(
                                url,
                                json={"chat_id": chat_id, "text": f"{alert.title}\n\n{alert.body[:1500]}"},
                            )
                            resp.raise_for_status()
                            ok_count += 1
                        except Exception as exc:
                            errors.append(str(exc))
                    if ok_count == 0:
                        return {"notifier_id": nid, "ok": False, "detail": "; ".join(errors)}
                    detail = "Telegram sent" if len(chat_ids) == 1 else f"Telegram sent ({ok_count}/{len(chat_ids)})"
                    return {"notifier_id": nid, "ok": True, "detail": detail}

                webhook_specs: dict[str, tuple[str, str, dict[str, Any]]] = {
                    "feishu": (
                        "Feishu",
                        "缺少飞书 webhook_url",
                        {"msg_type": "text", "content": {"text": f"{alert.title}\n\n{alert.body[:1500]}"}},
                    ),
                    "dingtalk": (
                        "DingTalk",
                        "缺少钉钉 webhook_url",
                        {"msgtype": "text", "text": {"content": f"{alert.title}\n\n{alert.body[:1500]}"}},
                    ),
                    "discord": (
                        "Discord",
                        "缺少 Discord webhook_url",
                        {"content": f"**{alert.title}**\n{alert.body[:1500]}"},
                    ),
                    "generic_webhook": (
                        "Webhook",
                        "缺少通用 webhook_url",
                        alert.model_dump(),
                    ),
                }
                if nid in webhook_specs:
                    label, missing_msg, body_json = webhook_specs[nid]
                    hooks = _split_targets(str(cfg.config.get("webhook_url") or ""))
                    if not hooks:
                        return {"notifier_id": nid, "ok": False, "detail": missing_msg}
                    ok_count = 0
                    errors = []
                    for raw_hook in hooks:
                        try:
                            webhook = validate_http_url(raw_hook, allow_private=False)
                            resp = await client.post(webhook, json=body_json)
                            resp.raise_for_status()
                            ok_count += 1
                        except Exception as exc:
                            errors.append(str(exc))
                    if ok_count == 0:
                        return {"notifier_id": nid, "ok": False, "detail": "; ".join(errors)}
                    detail = f"{label} sent" if len(hooks) == 1 else f"{label} sent ({ok_count}/{len(hooks)})"
                    return {"notifier_id": nid, "ok": True, "detail": detail}

            return {"notifier_id": nid, "ok": False, "detail": f"Unknown notifier: {nid}"}
        except Exception as exc:
            return {"notifier_id": nid, "ok": False, "detail": str(exc)}
