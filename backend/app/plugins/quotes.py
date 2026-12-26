from __future__ import annotations

import asyncio
import importlib.util
import inspect
import logging
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

import httpx
from pydantic import BaseModel, Field

from app.harness.models import utc_now_iso
from app.storage.base import Storage

logger = logging.getLogger(__name__)

QUOTES_SETTINGS_KEY = "plugins.quotes"
_NY_TZ = ZoneInfo("America/New_York")


class QuoteTick(BaseModel):
    symbol: str
    price: float
    prev_close: float | None = None
    intraday_change_pct: float = 0.0
    market_state: str = "UNKNOWN"  # PRE | REGULAR | POST | CLOSED | UNKNOWN
    source: str = "yahoo"
    updated_at: str = Field(default_factory=utc_now_iso)


def us_equity_market_state(now_utc: datetime | None = None) -> str:
    """Return US equity trading session state using America/New_York timezone."""
    dt_utc = now_utc or datetime.now(timezone.utc)
    if dt_utc.tzinfo is None:
        dt_utc = dt_utc.replace(tzinfo=timezone.utc)
    ny = dt_utc.astimezone(_NY_TZ)
    if ny.weekday() >= 5:
        return "CLOSED"
    mins = ny.hour * 60 + ny.minute
    if 4 * 60 <= mins < 9 * 60 + 30:
        return "PRE"
    if 9 * 60 + 30 <= mins < 16 * 60:
        return "REGULAR"
    if 16 * 60 <= mins < 20 * 60:
        return "POST"
    return "CLOSED"


def _is_valid_price(val: Any) -> bool:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        return False
    return math.isfinite(val) and val > 0


def _compute_pct(price: float, prev_close: float | None) -> float:
    if prev_close is not None and prev_close > 0:
        return round(((price - prev_close) / prev_close) * 100.0, 2)
    return 0.0


def parse_yahoo_chart_payload(symbol: str, data: dict[str, Any], *, now_ts: float | None = None) -> QuoteTick | None:
    """Parse Yahoo v8 chart JSON (with pre/post support) into a QuoteTick."""
    results = data.get("chart", {}).get("result") or []
    if not results:
        return None
    item = results[0]
    meta = item.get("meta") or {}
    reg_price = meta.get("regularMarketPrice")
    prev_close = meta.get("chartPreviousClose") or meta.get("previousClose") or reg_price
    if not _is_valid_price(reg_price):
        return None

    now = now_ts if now_ts is not None else time.time()
    periods = meta.get("currentTradingPeriod") or {}
    market_state = "CLOSED"
    for key, label in (("pre", "PRE"), ("regular", "REGULAR"), ("post", "POST")):
        p = periods.get(key) or {}
        start = p.get("start")
        end = p.get("end")
        if isinstance(start, (int, float)) and isinstance(end, (int, float)) and start <= now < end:
            market_state = label
            break

    price = float(reg_price)
    # In pre-market or after-hours, use the latest non-null 1m candle if available
    if market_state in {"PRE", "POST"}:
        timestamps = item.get("timestamp") or []
        quotes_arr = (item.get("indicators") or {}).get("quote") or []
        closes = quotes_arr[0].get("close") if quotes_arr else []
        reg_time = meta.get("regularMarketTime") or 0
        if timestamps and closes:
            for ts, c in zip(reversed(timestamps), reversed(closes)):
                if _is_valid_price(c) and (market_state == "PRE" or ts >= reg_time):
                    price = float(c)
                    break

    prev_val = float(prev_close) if _is_valid_price(prev_close) else price
    return QuoteTick(
        symbol=symbol.upper().strip(),
        price=round(price, 2),
        prev_close=round(prev_val, 2),
        intraday_change_pct=_compute_pct(price, prev_val),
        market_state=market_state,
        source="yahoo",
        updated_at=utc_now_iso(),
    )


class BaseQuoteProvider:
    """Minimal pluggable quote provider contract.

    Custom providers only need to implement `fetch_quotes(...)` for polling,
    or optionally override `stream_quotes(...)` for push / socket / WebSocket feeds.
    """

    provider_id: str = "custom"
    name: str = "Custom Quote Provider"
    description: str = ""
    supports_streaming: bool = False
    is_custom: bool = False
    default_config: dict[str, Any] = {}
    config_fields: list[dict[str, Any]] = []

    async def fetch_quotes(
        self, symbols: list[str], config: dict[str, Any]
    ) -> tuple[dict[str, QuoteTick], list[str]]:
        raise NotImplementedError

    async def stream_quotes(
        self,
        symbols: list[str],
        config: dict[str, Any],
        on_tick: Callable[[QuoteTick], Awaitable[None]],
        stop_event: asyncio.Event,
    ) -> None:
        """Default streaming loop wraps `fetch_quotes` with configurable polling interval."""
        interval = max(5, int(config.get("poll_interval_seconds", 20)))
        while not stop_event.is_set():
            ticks, warnings = await self.fetch_quotes(symbols, config)
            for tick in ticks.values():
                if stop_event.is_set():
                    break
                await on_tick(tick)
            if warnings and not ticks:
                raise RuntimeError("; ".join(warnings[:2]))
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=float(interval))
            except asyncio.TimeoutError:
                continue

    async def test_connection(self, config: dict[str, Any]) -> dict[str, Any]:
        ticks, warnings = await self.fetch_quotes(["NVDA"], config)
        if "NVDA" in ticks:
            t = ticks["NVDA"]
            return {
                "ok": True,
                "provider_id": self.provider_id,
                "message": f"Connected ({self.name}): NVDA ${t.price:.2f} [{t.market_state}]",
                "sample": t.model_dump(),
            }
        detail = warnings[0] if warnings else "No quote returned"
        return {
            "ok": False,
            "provider_id": self.provider_id,
            "message": f"Connection failed: {detail}",
        }


class YahooQuoteProvider(BaseQuoteProvider):
    """Zero-key Yahoo Finance quote provider with pre-market & after-hours support."""

    provider_id = "yahoo"
    name = "Yahoo Finance (Free, Pre/Post Market)"
    description = "Free HTTP quote polling with pre-market and after-hours prices."
    supports_streaming = False
    default_config = {"poll_interval_seconds": 20}
    config_fields = [
        {"key": "poll_interval_seconds", "label": "Poll Interval (sec)", "type": "number", "placeholder": "20"},
    ]

    async def fetch_quotes(
        self, symbols: list[str], config: dict[str, Any]
    ) -> tuple[dict[str, QuoteTick], list[str]]:
        ticks: dict[str, QuoteTick] = {}
        warnings: list[str] = []
        timeout = float(config.get("timeout_seconds", 8.0))
        async with httpx.AsyncClient(
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 WombatWatcher/0.1"},
        ) as client:
            for raw_sym in symbols:
                sym = raw_sym.upper().strip()
                if not sym:
                    continue
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1m&range=1d&includePrePost=true"
                try:
                    resp = await client.get(url)
                    resp.raise_for_status()
                    tick = parse_yahoo_chart_payload(sym, resp.json())
                    if tick is not None:
                        ticks[sym] = tick
                    else:
                        warnings.append(f"Quote {sym}: empty payload")
                except Exception as exc:
                    warnings.append(f"Quote {sym}: {type(exc).__name__}")
        return ticks, warnings


async def _connect_ib_with_fallback(
    IB_cls: Any,
    host: str,
    port: int,
    candidate_ids: list[int],
    timeout: float = 5.0,
) -> tuple[Any, int]:
    """Connect read-only to IB Gateway/TWS, advancing to the next clientId on Error 326 collisions."""
    last_exc: Exception | None = None
    for cid in candidate_ids:
        ib = IB_cls()
        err326 = False

        def _on_error(req_id: Any, error_code: Any, error_string: Any, contract: Any = None) -> None:
            nonlocal err326
            if error_code == 326 or "already in use" in str(error_string or "").lower():
                err326 = True

        has_error_event = hasattr(ib, "errorEvent")
        if has_error_event:
            ib.errorEvent += _on_error
        try:
            await ib.connectAsync(host, port, clientId=cid, readonly=True, timeout=timeout)
            if not err326 and ib.isConnected():
                return ib, cid
            last_exc = RuntimeError(f"Error 326: client id {cid} is already in use")
        except Exception as exc:
            last_exc = exc
            msg = str(exc).lower()
            is_retryable = (
                err326
                or "326" in msg
                or "already in use" in msg
                or isinstance(exc, (TimeoutError, asyncio.TimeoutError))
            )
            if not is_retryable:
                raise
        finally:
            if has_error_event:
                try:
                    ib.errorEvent -= _on_error
                except Exception:
                    pass
        if ib.isConnected():
            try:
                ib.disconnect()
            except Exception:
                pass
    raise last_exc or RuntimeError(f"Unable to connect to IB Gateway ({host}:{port}) with candidate client IDs")


class IbkrGatewayQuoteProvider(BaseQuoteProvider):
    """Read-only IBKR IB Gateway / TWS real-time market data provider (quotes only, zero account/trading calls)."""

    provider_id = "ibkr_gateway"
    name = "IBKR IB Gateway (Read-Only Real-Time)"
    description = "Streams real-time quotes directly from local IB Gateway/TWS (read-only; never accesses positions or orders)."
    supports_streaming = True
    _snapshot_seq: int = 0
    default_config = {
        "host": "127.0.0.1",
        "port": 4001,
        "client_id": 27,
        "market_data_type": 1,
    }
    config_fields = [
        {"key": "host", "label": "Gateway Host", "type": "text", "placeholder": "127.0.0.1"},
        {"key": "port", "label": "Port (4001 Live / 4002 Paper / 7496 TWS)", "type": "number", "placeholder": "4001"},
        {"key": "client_id", "label": "Client ID", "type": "number", "placeholder": "27"},
        {"key": "market_data_type", "label": "Market Data Type (1=Live, 3=Delayed, 4=Delayed-Frozen)", "type": "number", "placeholder": "1"},
    ]

    @staticmethod
    def _import_ib_async() -> tuple[Any, Any]:
        try:
            from ib_async import IB, Stock
        except ImportError as exc:
            raise RuntimeError(
                "ib_async is not installed. Run `.venv/bin/pip install ib_async` in backend/."
            ) from exc
        return IB, Stock

    @staticmethod
    def _ticker_to_quote(symbol: str, ib_ticker: Any) -> QuoteTick | None:
        raw_last = getattr(ib_ticker, "last", None)
        raw_close = getattr(ib_ticker, "close", None)
        raw_mkt = None
        if callable(getattr(ib_ticker, "marketPrice", None)):
            try:
                raw_mkt = ib_ticker.marketPrice()
            except Exception:
                raw_mkt = None
        bid = getattr(ib_ticker, "bid", None)
        ask = getattr(ib_ticker, "ask", None)
        mid = (float(bid) + float(ask)) / 2.0 if _is_valid_price(bid) and _is_valid_price(ask) else None

        price = None
        for candidate in (raw_last, raw_mkt, mid, raw_close):
            if _is_valid_price(candidate):
                price = float(candidate)
                break
        if price is None:
            return None

        prev_close = float(raw_close) if _is_valid_price(raw_close) else None
        return QuoteTick(
            symbol=symbol.upper().strip(),
            price=round(price, 2),
            prev_close=round(prev_close, 2) if prev_close is not None else None,
            intraday_change_pct=_compute_pct(price, prev_close),
            market_state=us_equity_market_state(),
            source="ibkr_gateway",
            updated_at=utc_now_iso(),
        )

    async def fetch_quotes(
        self, symbols: list[str], config: dict[str, Any]
    ) -> tuple[dict[str, QuoteTick], list[str]]:
        IB, Stock = self._import_ib_async()
        host = str(config.get("host") or "127.0.0.1").strip()
        port = int(config.get("port") or 4001)
        base_id = int(config.get("client_id") or 27)
        offset = type(self)._snapshot_seq % 50
        type(self)._snapshot_seq = (offset + 1) % 50
        snap_base = base_id + 100 + offset
        candidate_ids = [snap_base + i for i in range(4)]
        mkt_type = int(config.get("market_data_type") or 1)

        ib: Any = None
        ticks: dict[str, QuoteTick] = {}
        warnings: list[str] = []
        try:
            ib, _ = await _connect_ib_with_fallback(IB, host, port, candidate_ids, timeout=5.0)
            ib.reqMarketDataType(mkt_type)
            contracts = [Stock(s.upper().strip(), "SMART", "USD") for s in symbols if s.strip()]
            if not contracts:
                return ticks, warnings
            qualified = await ib.qualifyContractsAsync(*contracts)
            req_pairs = [(c.symbol.upper(), ib.reqMktData(c, "", True, False)) for c in qualified if getattr(c, "conId", 0)]
            deadline = time.monotonic() + 3.0
            while time.monotonic() < deadline:
                all_ready = True
                for sym, tk in req_pairs:
                    q = self._ticker_to_quote(sym, tk)
                    if q is not None:
                        ticks[sym] = q
                    else:
                        all_ready = False
                if all_ready and req_pairs:
                    break
                await asyncio.sleep(0.2)
            for sym, _ in req_pairs:
                if sym not in ticks:
                    warnings.append(f"IBKR {sym}: no snapshot price returned")
        except Exception as exc:
            warnings.append(f"IBKR Gateway ({host}:{port}): {exc}")
        finally:
            if ib is not None and ib.isConnected():
                ib.disconnect()
        return ticks, warnings

    async def stream_quotes(
        self,
        symbols: list[str],
        config: dict[str, Any],
        on_tick: Callable[[QuoteTick], Awaitable[None]],
        stop_event: asyncio.Event,
    ) -> None:
        IB, Stock = self._import_ib_async()
        host = str(config.get("host") or "127.0.0.1").strip()
        port = int(config.get("port") or 4001)
        client_id = int(config.get("client_id") or 27)
        candidate_ids = [client_id + i for i in range(5)]
        mkt_type = int(config.get("market_data_type") or 1)

        ib: Any = None
        subscribed_contracts: list[Any] = []
        last_sent: dict[str, tuple[float, float]] = {}  # symbol -> (price, monotonic_ts)
        pending_tasks: set[asyncio.Task[Any]] = set()

        def _handle_pending(tickers: Any) -> None:
            now_m = time.monotonic()
            for tk in tickers:
                contract = getattr(tk, "contract", None)
                sym = str(getattr(contract, "symbol", "") or "").upper().strip()
                if not sym:
                    continue
                q = self._ticker_to_quote(sym, tk)
                if q is None:
                    continue
                prev = last_sent.get(sym)
                # Throttle rapid duplicate ticks while pushing price changes promptly
                if prev is not None and prev[0] == q.price and (now_m - prev[1]) < 15.0:
                    continue
                if prev is not None and (now_m - prev[1]) < 0.35:
                    continue
                last_sent[sym] = (q.price, now_m)
                task = asyncio.create_task(on_tick(q))
                pending_tasks.add(task)
                task.add_done_callback(pending_tasks.discard)

        try:
            ib, active_cid = await _connect_ib_with_fallback(IB, host, port, candidate_ids, timeout=5.0)
            if active_cid != client_id:
                logger.info(
                    "IBKR clientId %d was in use; automatically connected with clientId %d",
                    client_id,
                    active_cid,
                )
            ib.reqMarketDataType(mkt_type)
            contracts = [Stock(s.upper().strip(), "SMART", "USD") for s in symbols if s.strip()]
            if contracts:
                qualified = await ib.qualifyContractsAsync(*contracts)
                for c in qualified:
                    if getattr(c, "conId", 0):
                        ib.reqMktData(c, "", False, False)
                        subscribed_contracts.append(c)
            ib.pendingTickersEvent += _handle_pending
            # Emit any initial snapshot/close values immediately (helpful during closed/extended sessions)
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=1.0)
            except asyncio.TimeoutError:
                _handle_pending(ib.tickers())

            while not stop_event.is_set():
                if not ib.isConnected():
                    raise ConnectionError(f"Disconnected from IB Gateway ({host}:{port})")
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=2.0)
                except asyncio.TimeoutError:
                    continue
        finally:
            if ib is not None:
                try:
                    ib.pendingTickersEvent -= _handle_pending
                except Exception:
                    pass
                if ib.isConnected():
                    for c in subscribed_contracts:
                        try:
                            ib.cancelMktData(c)
                        except Exception:
                            pass
                    ib.disconnect()
            for task in list(pending_tasks):
                task.cancel()


class _FunctionQuoteProviderAdapter(BaseQuoteProvider):
    """Wraps a drop-in module exposing `fetch_quotes(symbols, config)` into a BaseQuoteProvider."""

    def __init__(
        self,
        *,
        provider_id: str,
        name: str,
        description: str,
        default_config: dict[str, Any],
        config_fields: list[dict[str, Any]],
        fetch_fn: Callable[..., Any],
        stream_fn: Callable[..., Any] | None = None,
    ) -> None:
        self.provider_id = provider_id
        self.name = name
        self.description = description
        self.default_config = dict(default_config)
        self.config_fields = list(config_fields)
        self.supports_streaming = stream_fn is not None
        self.is_custom = True
        self._fetch_fn = fetch_fn
        self._stream_fn = stream_fn

    async def fetch_quotes(
        self, symbols: list[str], config: dict[str, Any]
    ) -> tuple[dict[str, QuoteTick], list[str]]:
        res = self._fetch_fn(symbols, config)
        if inspect.isawaitable(res):
            res = await res
        warnings: list[str] = []
        raw_map: dict[str, Any]
        if isinstance(res, tuple) and len(res) == 2:
            raw_map, warnings = res
        elif isinstance(res, dict):
            raw_map = res
        else:
            return {}, [f"Custom provider {self.provider_id} returned unsupported type"]

        out: dict[str, QuoteTick] = {}
        for sym, item in raw_map.items():
            s = str(sym).upper().strip()
            if isinstance(item, QuoteTick):
                out[s] = item
            elif isinstance(item, dict) and _is_valid_price(item.get("price")):
                px = float(item["price"])
                prev = float(item["prev_close"]) if _is_valid_price(item.get("prev_close")) else None
                out[s] = QuoteTick(
                    symbol=s,
                    price=round(px, 2),
                    prev_close=round(prev, 2) if prev is not None else None,
                    intraday_change_pct=float(item.get("intraday_change_pct", _compute_pct(px, prev))),
                    market_state=str(item.get("market_state") or us_equity_market_state()),
                    source=self.provider_id,
                    updated_at=str(item.get("updated_at") or utc_now_iso()),
                )
        return out, list(warnings)

    async def stream_quotes(
        self,
        symbols: list[str],
        config: dict[str, Any],
        on_tick: Callable[[QuoteTick], Awaitable[None]],
        stop_event: asyncio.Event,
    ) -> None:
        if self._stream_fn is not None:
            await self._stream_fn(symbols, config, on_tick, stop_event)
            return
        await super().stream_quotes(symbols, config, on_tick, stop_event)


class QuoteRegistry:
    """Manages built-in (Yahoo, IB Gateway) and drop-in custom quote providers (`data/plugins/quotes/*.py`)."""

    def __init__(self, store: Storage, user_plugins_dir: Path) -> None:
        self._store = store
        self._custom_dir = Path(user_plugins_dir) / "quotes"
        self._custom_dir.mkdir(parents=True, exist_ok=True)
        self._providers: dict[str, BaseQuoteProvider] = {}
        self.reload()

    def reload(self) -> None:
        providers: dict[str, BaseQuoteProvider] = {
            YahooQuoteProvider.provider_id: YahooQuoteProvider(),
            IbkrGatewayQuoteProvider.provider_id: IbkrGatewayQuoteProvider(),
        }
        if self._custom_dir.is_dir():
            for py_file in sorted(self._custom_dir.glob("*.py")):
                if py_file.name.startswith("_"):
                    continue
                loaded = self._load_custom_file(py_file)
                if loaded is not None:
                    providers[loaded.provider_id] = loaded
        self._providers = providers

    def _load_custom_file(self, py_file: Path) -> BaseQuoteProvider | None:
        try:
            spec = importlib.util.spec_from_file_location(f"wombat_quote_{py_file.stem}", str(py_file))
            if spec is None or spec.loader is None:
                return None
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)

            # Style A: subclass of BaseQuoteProvider named Provider or QuoteProvider
            for attr_name in ("Provider", "QuoteProvider"):
                cls = getattr(module, attr_name, None)
                if inspect.isclass(cls) and issubclass(cls, BaseQuoteProvider) and cls is not BaseQuoteProvider:
                    inst = cls()
                    inst.is_custom = True
                    return inst

            # Style B: simple module function `fetch_quotes(symbols, config)`
            fetch_fn = getattr(module, "fetch_quotes", None)
            if callable(fetch_fn):
                pid = str(getattr(module, "PROVIDER_ID", py_file.stem)).strip() or py_file.stem
                pname = str(getattr(module, "PROVIDER_NAME", pid))
                pdesc = str(getattr(module, "PROVIDER_DESCRIPTION", f"Custom quote plugin from {py_file.name}"))
                dcfg = getattr(module, "DEFAULT_CONFIG", {"poll_interval_seconds": 15})
                cfields = getattr(module, "CONFIG_FIELDS", [])
                stream_fn = getattr(module, "stream_quotes", None)
                return _FunctionQuoteProviderAdapter(
                    provider_id=pid,
                    name=pname,
                    description=pdesc,
                    default_config=dcfg if isinstance(dcfg, dict) else {},
                    config_fields=cfields if isinstance(cfields, list) else [],
                    fetch_fn=fetch_fn,
                    stream_fn=stream_fn if callable(stream_fn) else None,
                )
        except Exception as exc:
            logger.warning("Failed to load custom quote plugin %s: %s", py_file.name, exc)
        return None

    def get_settings(self) -> dict[str, Any]:
        saved = self._store.get_setting(QUOTES_SETTINGS_KEY)
        active = "yahoo"
        configs: dict[str, dict[str, Any]] = {}
        if isinstance(saved, dict):
            if isinstance(saved.get("active_provider"), str) and saved["active_provider"] in self._providers:
                active = saved["active_provider"]
            if isinstance(saved.get("configs"), dict):
                configs = {str(k): dict(v) for k, v in saved["configs"].items() if isinstance(v, dict)}
        merged_configs: dict[str, dict[str, Any]] = {}
        for pid, prov in self._providers.items():
            cfg = dict(prov.default_config)
            cfg.update(configs.get(pid, {}))
            merged_configs[pid] = cfg
        return {"active_provider": active, "configs": merged_configs}

    def get_active(self) -> tuple[BaseQuoteProvider, dict[str, Any]]:
        st = self.get_settings()
        pid = st["active_provider"]
        prov = self._providers.get(pid) or self._providers["yahoo"]
        return prov, st["configs"].get(prov.provider_id, dict(prov.default_config))

    def get_provider(self, provider_id: str) -> tuple[BaseQuoteProvider, dict[str, Any]]:
        if provider_id not in self._providers:
            raise KeyError(f"Quote provider not found: {provider_id}")
        st = self.get_settings()
        prov = self._providers[provider_id]
        return prov, st["configs"].get(provider_id, dict(prov.default_config))

    def list_public(self) -> dict[str, Any]:
        st = self.get_settings()
        items: list[dict[str, Any]] = []
        for pid, prov in self._providers.items():
            items.append(
                {
                    "provider_id": pid,
                    "name": prov.name,
                    "description": prov.description,
                    "supports_streaming": prov.supports_streaming,
                    "is_custom": prov.is_custom,
                    "config_fields": prov.config_fields,
                    "config": st["configs"].get(pid, dict(prov.default_config)),
                }
            )
        return {
            "active_provider": st["active_provider"],
            "custom_plugins_dir": str(self._custom_dir),
            "providers": items,
        }

    def update_settings(self, payload: dict[str, Any]) -> dict[str, Any]:
        st = self.get_settings()
        if "active_provider" in payload and payload["active_provider"] is not None:
            target = str(payload["active_provider"]).strip()
            if target not in self._providers:
                raise ValueError(f"Unknown quote provider: {target}")
            st["active_provider"] = target
        if "configs" in payload and isinstance(payload["configs"], dict):
            for pid, patch_cfg in payload["configs"].items():
                if pid not in self._providers or not isinstance(patch_cfg, dict):
                    continue
                merged = dict(st["configs"].get(pid, {}))
                merged.update(patch_cfg)
                if pid == "ibkr_gateway":
                    port = int(merged.get("port", 4001))
                    if port < 1 or port > 65535:
                        raise ValueError("IBKR port must be between 1 and 65535")
                    merged["port"] = port
                    merged["client_id"] = max(0, int(merged.get("client_id", 27)))
                    merged["market_data_type"] = int(merged.get("market_data_type", 1))
                elif "poll_interval_seconds" in merged:
                    merged["poll_interval_seconds"] = max(5, int(merged["poll_interval_seconds"]))
                st["configs"][pid] = merged
        self._store.set_setting(QUOTES_SETTINGS_KEY, st)
        return self.list_public()
