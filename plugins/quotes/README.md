# Custom Quote Provider Plugins

Drop any `.py` file into `data/plugins/quotes/` (e.g. `data/plugins/quotes/polygon.py` or `futu.py`) and restart or reload quote providers.

## Minimal Polling Provider (1 function)

```python
PROVIDER_ID = "my_quotes"
PROVIDER_NAME = "My Custom Quote Feed"
PROVIDER_DESCRIPTION = "Pulls live quotes from my preferred market data API."
DEFAULT_CONFIG = {"api_key": "", "poll_interval_seconds": 15}
CONFIG_FIELDS = [
    {"key": "api_key", "label": "API Key", "type": "password", "placeholder": "key"},
    {"key": "poll_interval_seconds", "label": "Poll Interval (sec)", "type": "number", "placeholder": "15"},
]

async def fetch_quotes(symbols: list[str], config: dict) -> dict[str, dict]:
    # Return {symbol: {"price": 135.2, "prev_close": 132.0, "market_state": "REGULAR"}}
    return {}
```

## Real-Time Streaming Provider (Optional)

Define `class Provider(BaseQuoteProvider)` and implement `async def stream_quotes(self, symbols, config, on_tick, stop_event)` to push ticks over WebSocket or socket APIs.
