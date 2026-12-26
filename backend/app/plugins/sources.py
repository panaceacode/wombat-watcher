from __future__ import annotations

import hashlib
import html
import re
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

from app.config import Settings
from app.harness.models import RawEvent, SourceConfig, utc_now_iso
from app.plugins import validate_http_url
from app.storage.base import Storage

SOURCES_SETTINGS_KEY = "plugins.sources"

# Official SEC CIKs (10-digit zero-padded) for the 6 default US tickers
KNOWN_CIKS: dict[str, str] = {
    "NVDA": "0001045810",
    "GOOGL": "0001652044",
    "MSFT": "0000789019",
    "INTC": "0000050863",
    "SOFI": "0001818874",
    "BULL": "0001866364",
}

DEFAULT_SOURCES: list[SourceConfig] = [
    SourceConfig(
        source_id="rss_yahoo",
        name="Yahoo Finance 标的 RSS",
        source_type="rss",
        enabled=True,
        poll_interval_seconds=180,
        config={"builtin_mode": "yahoo_tickers"},
    ),
    SourceConfig(
        source_id="rss_google_news",
        name="Google News 标的聚合 RSS",
        source_type="rss",
        enabled=True,
        poll_interval_seconds=180,
        config={"builtin_mode": "google_news_tickers"},
    ),
    SourceConfig(
        source_id="rss_seeking_alpha",
        name="Seeking Alpha 标的研报与快讯 RSS",
        source_type="rss",
        enabled=True,
        poll_interval_seconds=300,
        config={"builtin_mode": "seeking_alpha_tickers"},
    ),
    SourceConfig(
        source_id="rss_cnbc",
        name="CNBC 市场与科技快讯 RSS",
        source_type="rss",
        enabled=True,
        poll_interval_seconds=180,
        config={"builtin_mode": "cnbc_markets"},
    ),
    SourceConfig(
        source_id="rss_marketwatch",
        name="MarketWatch 头条快讯 RSS",
        source_type="rss",
        enabled=False,
        poll_interval_seconds=300,
        config={"builtin_mode": "marketwatch_top"},
    ),
    SourceConfig(
        source_id="sec_edgar",
        name="SEC EDGAR 官方公告 (8-K / 10-Q / 10-K / Form 4)",
        source_type="sec_edgar",
        enabled=True,
        poll_interval_seconds=1800,
        config={"forms": ["8-K", "10-Q", "10-K", "4"]},
    ),
    SourceConfig(
        source_id="us_macro_calendar",
        name="美股宏观日历与 FRED 公共数据",
        source_type="macro_calendar",
        enabled=True,
        poll_interval_seconds=1800,
        config={"fred_enabled": True},
    ),
    SourceConfig(
        source_id="quote_poller",
        name="Yahoo 实时报价盯盘轮询",
        source_type="quote_poller",
        enabled=True,
        poll_interval_seconds=60,
        config={},
    ),
    SourceConfig(
        source_id="finnhub",
        name="Finnhub 公司新闻与财务指标 (免费 API Key)",
        source_type="finnhub",
        enabled=False,
        poll_interval_seconds=1800,
        config={"api_key": ""},
    ),
]


def _mask_secret(value: str) -> str:
    if not value:
        return ""
    if len(value) <= 6:
        return "***"
    return f"{value[:3]}...{value[-3:]}"


_TRACKING_PARAM_PREFIXES = ("utm_", "guce_")
_TRACKING_PARAM_EXACT = {"guccounter", "ocid", "ref", "src", "ncid", "mod", ".tsrc", "si"}
_PUBLISHER_SUFFIX_RE = re.compile(
    r"\s*[-|–—]\s*("
    r"reuters|bloomberg|cnbc|yahoo finance|seeking alpha|marketwatch|"
    r"the motley fool|motley fool|barron'?s|wsj|wall street journal|"
    r"investor'?s business daily|tipranks|zacks|benzinga|financial times|"
    r"associated press|ap news|investopedia|business insider|forbes|"
    r"thestreet|barchart|investing\.com|guru ?focus|simply wall st|"
    r"24/7 wall st\.?"
    r")\s*$",
    re.IGNORECASE,
)
_TITLE_STOPWORDS = frozenset(
    {
        "the", "to", "of", "in", "for", "on", "is", "are", "and", "or",
        "a", "an", "with", "at", "by", "from", "as", "this", "that",
        "why", "how", "stock", "stocks", "shares", "inc", "corp",
        "what", "you", "need", "know",
    }
)


def canonicalize_url(url: str) -> str:
    """Normalize article URLs for cross-source deduplication (strips tracking params & fragments)."""
    raw = (url or "").strip()
    if not raw:
        return ""
    try:
        parsed = urlparse(raw)
    except ValueError:
        return raw.rstrip("/").lower()
    if not parsed.scheme or not parsed.netloc:
        return raw.rstrip("/").lower()
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    kept = [
        (k, v)
        for k, v in parse_qsl(parsed.query, keep_blank_values=False)
        if k.lower() not in _TRACKING_PARAM_EXACT
        and not any(k.lower().startswith(p) for p in _TRACKING_PARAM_PREFIXES)
    ]
    kept.sort()
    path = parsed.path.rstrip("/")
    query = urlencode(kept)
    return urlunparse((parsed.scheme.lower(), host, path, "", query, ""))


def normalize_news_title(title: str) -> str:
    """Strip trailing publisher attribution, smart quotes, punctuation, and extra spaces."""
    s = (title or "").strip()
    if not s:
        return ""
    # Strip trailing publisher suffixes (handle nested ones like " - Yahoo Finance - Reuters")
    for _ in range(2):
        s_next = _PUBLISHER_SUFFIX_RE.sub("", s).strip()
        if s_next == s:
            break
        s = s_next
    s = s.lower()
    s = re.sub(r"[\u2018\u2019\u201c\u201d]", "'", s)
    s = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def title_tokens(norm_title: str) -> set[str]:
    """Return meaningful tokens of length >= 2 excluding common English news stopwords."""
    if not norm_title:
        return set()
    return {
        tok
        for tok in norm_title.split()
        if len(tok) >= 2 and tok not in _TITLE_STOPWORDS
    }


def is_duplicate_event(candidate: RawEvent, existing: list[RawEvent]) -> RawEvent | None:
    """Return matching existing event if candidate is a URL, title, or near-duplicate headline."""
    cand_url = canonicalize_url(candidate.url)
    cand_title = normalize_news_title(candidate.title)
    cand_tokens = title_tokens(cand_title)
    skip_fuzzy = candidate.event_type in {"filing", "price_trigger"}

    for ex in existing:
        if cand_url:
            ex_url = canonicalize_url(ex.url)
            if ex_url and cand_url == ex_url:
                return ex
        ex_title = normalize_news_title(ex.title)
        if cand_title and ex_title and len(cand_title) >= 10 and cand_title == ex_title:
            return ex
        if not skip_fuzzy and ex.event_type not in {"filing", "price_trigger"} and len(cand_tokens) >= 4:
            ex_tokens = title_tokens(ex_title)
            if len(ex_tokens) >= 4:
                inter = len(cand_tokens & ex_tokens)
                if inter >= 4:
                    union = len(cand_tokens | ex_tokens)
                    if union > 0 and (inter / union) >= 0.72:
                        return ex
    return None


def _make_key(prefix: str, unique_part: str) -> str:
    return f"{prefix}:{hashlib.sha1(unique_part.encode('utf-8')).hexdigest()[:16]}"


def _strip_ns(tag: str) -> str:
    if "}" in tag:
        return tag.split("}", 1)[1]
    return tag


def _normalize_pub_date(raw: str) -> str:
    text = (raw or "").strip()
    if not text:
        return utc_now_iso()
    try:
        dt = parsedate_to_datetime(text)
    except (TypeError, ValueError):
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return utc_now_iso()
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc).replace(microsecond=0).isoformat()


_HTML_TAG_RE = re.compile(r"<[^>]+>")
_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
_OCC_OPTION_RE = re.compile(r"\b[A-Z]{1,5}\d{6}[CP]\d{8}\b")
_GENERIC_NAME_WORDS: frozenset[str] = frozenset(
    {
        "THE",
        "TARGET",
        "UNITED",
        "AMERICAN",
        "GENERAL",
        "GLOBAL",
        "NATIONAL",
        "FIRST",
        "STANDARD",
        "GROUP",
        "HOLDINGS",
        "TRUST",
        "FUND",
        "INC",
        "CORP",
        "CORPORATION",
        "COMPANY",
        "BANK",
        "CAPITAL",
        "FINANCIAL",
        "ENERGY",
        "HEALTH",
        "TECH",
        "DIGITAL",
        "INTERACTIVE",
        "VANGUARD",
        "INVESCO",
        "ISHARES",
        "SPDR",
        "SELECT",
        "INDEX",
        "PROSHARES",
        "DIREXION",
        "BULL",
    }
)


def strip_html_to_text(raw: str) -> str:
    """Strip HTML tags/entities from RSS titles & descriptions into clean plain text."""
    if not raw:
        return ""
    unescaped = html.unescape(raw)
    no_tags = _HTML_TAG_RE.sub(" ", unescaped)
    return re.sub(r"\s+", " ", no_tags).strip()


def _token_in_text_case_sensitive(token: str, text: str) -> bool:
    cleaned = (token or "").strip()
    if not cleaned:
        return False
    return re.search(rf"(?<![A-Za-z0-9]){re.escape(cleaned)}(?![A-Za-z0-9])", text) is not None


def _token_in_text(token: str, upper_text: str) -> bool:
    cleaned = (token or "").strip().upper()
    if not cleaned:
        return False
    if cleaned.isascii():
        return re.search(rf"\b{re.escape(cleaned)}\b", upper_text) is not None
    return cleaned in upper_text


def parse_fred_csv(csv_text: str) -> tuple[str | None, str | None, str | None]:
    """Parse FRED public graph CSV and return (latest_val, prev_val, latest_date)."""
    obs: list[tuple[str, str]] = []
    for ln in (csv_text or "").splitlines():
        s = ln.strip()
        if not s or s.startswith("observation_date") or s.startswith("DATE"):
            continue
        parts = s.split(",")
        if len(parts) == 2 and parts[1] not in {"", "."}:
            obs.append((parts[0].strip(), parts[1].strip()))
    if not obs:
        return None, None, None
    latest_date, latest_val = obs[-1]
    prev_val = obs[-2][1] if len(obs) >= 2 else None
    return latest_val, prev_val, latest_date


def parse_fred_series(csv_text: str) -> list[tuple[str, float]]:
    """Parse all valid (YYYY-MM-DD, float) observations from FRED public CSV."""
    series: list[tuple[str, float]] = []
    for ln in (csv_text or "").splitlines():
        s = ln.strip()
        if not s or s.startswith("observation_date") or s.startswith("DATE"):
            continue
        parts = s.split(",")
        if len(parts) != 2 or parts[1] in {"", "."}:
            continue
        try:
            series.append((parts[0].strip(), float(parts[1].strip())))
        except ValueError:
            continue
    return series


def _find_year_ago_value(series: list[tuple[str, float]], idx: int) -> float | None:
    """Find observation ~1 year prior to series[idx] (within 330..400 days), preferring closest date."""
    try:
        cur_dt = datetime.fromisoformat(series[idx][0])
    except ValueError:
        return series[idx - 12][1] if idx >= 12 else None
    best_val: float | None = None
    best_diff = 999
    for j in range(idx - 1, -1, -1):
        try:
            prev_dt = datetime.fromisoformat(series[j][0])
        except ValueError:
            continue
        delta_days = (cur_dt - prev_dt).days
        if delta_days > 400:
            break
        if 330 <= delta_days <= 400:
            diff = abs(delta_days - 365)
            if diff < best_diff:
                best_diff = diff
                best_val = series[j][1]
    if best_val is not None:
        return best_val
    return series[idx - 12][1] if idx >= 12 else None


def compute_fred_display_pair(
    macro_id: str, series: list[tuple[str, float]]
) -> tuple[str | None, str | None, str | None]:
    """Transform raw FRED series into investor-readable (latest, previous, latest_date)."""
    if not series:
        return None, None, None
    last_idx = len(series) - 1
    latest_date = series[last_idx][0]

    if macro_id in {"cpi", "pce", "ppi"}:
        yr_cur = _find_year_ago_value(series, last_idx)
        cur_val = f"{((series[last_idx][1] / yr_cur) - 1.0) * 100.0:.2f}" if yr_cur and yr_cur > 0 else None
        prev_val: str | None = None
        if last_idx >= 1:
            yr_prev = _find_year_ago_value(series, last_idx - 1)
            if yr_prev and yr_prev > 0:
                prev_val = f"{((series[last_idx - 1][1] / yr_prev) - 1.0) * 100.0:.2f}"
        if cur_val is not None:
            return cur_val, prev_val, latest_date
        return f"{series[last_idx][1]:.2f}", f"{series[last_idx - 1][1]:.2f}" if last_idx >= 1 else None, latest_date

    if macro_id == "nfp":
        if last_idx >= 1:
            diff_cur = series[last_idx][1] - series[last_idx - 1][1]
            diff_prev = (series[last_idx - 1][1] - series[last_idx - 2][1]) if last_idx >= 2 else None
            return f"{diff_cur:+.0f}", f"{diff_prev:+.0f}" if diff_prev is not None else None, latest_date
        return f"{series[last_idx][1]:.0f}", None, latest_date

    if macro_id == "us_gdp":
        if last_idx >= 1 and series[last_idx - 1][1] > 0:
            q_cur = ((series[last_idx][1] / series[last_idx - 1][1]) ** 4 - 1.0) * 100.0
            q_prev = (
                ((series[last_idx - 1][1] / series[last_idx - 2][1]) ** 4 - 1.0) * 100.0
                if last_idx >= 2 and series[last_idx - 2][1] > 0
                else None
            )
            return f"{q_cur:.1f}", f"{q_prev:.1f}" if q_prev is not None else None, latest_date
        return f"{series[last_idx][1]:.1f}", None, latest_date

    if macro_id == "retail_sales":
        if last_idx >= 1 and series[last_idx - 1][1] > 0:
            m_cur = ((series[last_idx][1] / series[last_idx - 1][1]) - 1.0) * 100.0
            m_prev = (
                ((series[last_idx - 1][1] / series[last_idx - 2][1]) - 1.0) * 100.0
                if last_idx >= 2 and series[last_idx - 2][1] > 0
                else None
            )
            return f"{m_cur:+.2f}", f"{m_prev:+.2f}" if m_prev is not None else None, latest_date
        return f"{series[last_idx][1]:.2f}", None, latest_date

    if macro_id == "initial_jobless_claims":
        cur_v = series[last_idx][1]
        cur_k = cur_v / 1000.0 if abs(cur_v) >= 1000 else cur_v
        prev_str: str | None = None
        if last_idx >= 1:
            pv = series[last_idx - 1][1]
            pk = pv / 1000.0 if abs(pv) >= 1000 else pv
            prev_str = f"{pk:.0f}"
        return f"{cur_k:.0f}", prev_str, latest_date

    if macro_id == "jolts_adp":
        return f"{series[last_idx][1]:.0f}", f"{series[last_idx - 1][1]:.0f}" if last_idx >= 1 else None, latest_date

    return f"{series[last_idx][1]:.2f}", f"{series[last_idx - 1][1]:.2f}" if last_idx >= 1 else None, latest_date


def match_calendar_event_to_macro_id(title: str) -> str | None:
    """Map economic calendar event title to built-in macro_id."""
    low = (title or "").lower()
    if "fomc meeting minutes" in low:
        return "fomc_minutes"
    if "fomc statement" in low or "federal funds rate" in low:
        return "fomc_decision"
    if "fed chair" in low or "powell" in low or "fomc member" in low:
        return "fed_speeches"
    if "cpi" in low:
        return "cpi"
    if "core pce" in low or "pce price" in low:
        return "pce"
    if "ppi" in low:
        return "ppi"
    if "adp non-farm" in low or "jolts" in low:
        return "jolts_adp"
    if "non-farm" in low or "nonfarm" in low:
        return "nfp"
    if "unemployment claims" in low or "jobless claims" in low:
        return "initial_jobless_claims"
    if "gdp" in low:
        return "us_gdp"
    if "ism manufacturing" in low or "ism services" in low:
        return "ism_pmi"
    if "retail sales" in low:
        return "retail_sales"
    if "michigan" in low or "uom consumer" in low:
        return "umich_sentiment"
    return None


def parse_economic_calendar_events(raw_items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Filter public economic calendar items to relevant USD/high-impact releases and normalize timestamps."""
    seen: set[tuple[str, str]] = set()
    parsed: list[dict[str, Any]] = []
    for item in raw_items or []:
        if not isinstance(item, dict):
            continue
        country = str(item.get("country") or "").upper().strip()
        impact = str(item.get("impact") or "").strip()
        if country != "USD":
            continue
        title = str(item.get("title") or "").strip()
        if not title:
            continue
        macro_id = match_calendar_event_to_macro_id(title)
        if impact not in {"High", "Medium"} and macro_id is None:
            continue
        raw_date = str(item.get("date") or "").strip()
        release_at = _normalize_pub_date(raw_date) if raw_date else ""
        key = (title.lower(), release_at)
        if key in seen:
            continue
        seen.add(key)
        parsed.append(
            {
                "title": title,
                "country": country,
                "impact": impact,
                "release_at": release_at,
                "forecast": str(item.get("forecast") or "").strip(),
                "previous": str(item.get("previous") or "").strip(),
                "macro_id": macro_id,
            }
        )
    parsed.sort(key=lambda x: x.get("release_at") or "")
    return parsed


def parse_rss_xml(xml_text: str, source_id: str, default_symbols: list[str] | None = None) -> list[RawEvent]:
    """Parse RSS 2.0 or Atom XML cleanly via stdlib ElementTree."""
    events: list[RawEvent] = []
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError:
        return events

    items = [el for el in root.iter() if _strip_ns(el.tag).lower() in {"item", "entry"}]
    for el in items[:15]:
        title = ""
        link = ""
        summary = ""
        pub = utc_now_iso()
        for child in list(el):
            name = _strip_ns(child.tag).lower()
            text = (child.text or "").strip()
            if name == "title" and text:
                title = strip_html_to_text(text)
            elif name == "link":
                link = text or child.attrib.get("href", "")
            elif name in {"description", "summary", "content"} and text and not summary:
                summary = strip_html_to_text(text)[:600]
            elif name in {"pubdate", "published", "updated"} and text:
                pub = _normalize_pub_date(text)

        if not title:
            continue
        if "interactive stock chart" in title.lower() or _OCC_OPTION_RE.search(title):
            continue
        idem = _make_key(source_id, f"{title}|{link}")
        events.append(
            RawEvent(
                event_id=f"evt_{uuid.uuid4().hex[:12]}",
                source_id=source_id,
                event_type="ticker" if default_symbols else "industry",
                symbols=list(default_symbols or []),
                industries=[],
                title=title,
                summary=summary or title,
                body=summary or title,
                url=link,
                published_at=pub,
                raw_meta={"feed_source": source_id},
                idempotency_key=idem,
            )
        )
    return events


def parse_yahoo_symbol_lookup(symbol: str, payload: dict[str, Any]) -> dict[str, str]:
    """Extract company name & sector for an exact ticker match from Yahoo search JSON."""
    sym = symbol.upper().strip()
    quotes = payload.get("quotes") if isinstance(payload, dict) else None
    if not isinstance(quotes, list) or not sym:
        return {"name": "", "sector": ""}
    match = next(
        (
            q
            for q in quotes
            if isinstance(q, dict) and str(q.get("symbol") or "").upper().strip() == sym
        ),
        None,
    )
    if not match:
        return {"name": "", "sector": ""}
    name = str(match.get("longname") or match.get("shortname") or "").strip()
    sector = str(match.get("sectorDisp") or match.get("sector") or match.get("industryDisp") or match.get("industry") or "").strip()
    if not sector and str(match.get("quoteType") or "").upper() == "ETF":
        sector = "ETF"
    return {"name": name, "sector": sector}


def extract_finnhub_metrics(
    metric_dict: dict[str, Any],
    *,
    current_price: float | None = None,
) -> dict[str, float]:
    """Extract normalized valuation metrics from Finnhub /stock/metric response."""
    if not isinstance(metric_dict, dict):
        return {}
    mapping = {
        "eps": ("epsTTM", "epsBasicExclExtraItemsTTM"),
        "fcf_per_share": ("freeCashFlowPerShareTTM", "fcfPerShareTTM"),
        "bvps": ("bookValuePerShareQuarterly", "bookValuePerShareAnnual"),
        "pe": ("peTTM", "peBasicExclExtraTTM"),
        "roe": ("roeTTM", "roeRfy"),
        "revenue_growth": ("revenueGrowthTTMYoy", "revenueGrowthQuarterlyYoy"),
        "net_margin": ("netProfitMarginTTM", "netProfitMarginAnnual"),
    }
    pct_fields = {"roe", "revenue_growth", "net_margin"}
    out: dict[str, float] = {}
    for target, keys in mapping.items():
        for k in keys:
            raw = metric_dict.get(k)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool):
                val = float(raw)
                # Finnhub returns percentages like 28.5 for 28.5% (or 1.5 for 1.5%); normalize to decimal ratios
                if target in pct_fields:
                    val = val / 100.0
                out[target] = round(val, 4)
                break
    # pfcfShareTTM is a P/FCF multiple (not $/share); derive fcf_per_share from price / (P/FCF) only when missing.
    if "fcf_per_share" not in out and current_price is not None and current_price > 0:
        for k in ("pfcfShareTTM", "pfcfShareAnnual"):
            raw = metric_dict.get(k)
            if isinstance(raw, (int, float)) and not isinstance(raw, bool) and float(raw) > 0:
                out["fcf_per_share"] = round(float(current_price) / float(raw), 4)
                break
    return out


class SourceRegistry:
    """Manages pluggable news, filing, macro, quote, and Finnhub connectors."""

    def __init__(self, store: Storage, settings: Settings) -> None:
        self._store = store
        self._settings = settings

    def list_configs(self) -> list[SourceConfig]:
        saved = self._store.get_setting(SOURCES_SETTINGS_KEY)
        if not isinstance(saved, list) or not saved:
            return [s.model_copy(deep=True) for s in DEFAULT_SOURCES]
        items: list[SourceConfig] = []
        seen: set[str] = set()
        for raw in saved:
            try:
                cfg = SourceConfig(**raw)
                items.append(cfg)
                seen.add(cfg.source_id)
            except Exception:
                continue
        # Ensure newly added built-in defaults (e.g. finnhub) appear automatically
        for d in DEFAULT_SOURCES:
            if d.source_id not in seen:
                items.append(d.model_copy(deep=True))
        return items

    def list_public_configs(self) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for c in self.list_configs():
            d = c.model_dump()
            if isinstance(d.get("config"), dict) and "api_key" in d["config"]:
                raw_k = str(d["config"].get("api_key") or "")
                d["config"] = dict(d["config"])
                d["config"]["api_key"] = _mask_secret(raw_k)
            out.append(d)
        return out

    def save_configs(self, configs: list[SourceConfig]) -> list[SourceConfig]:
        self._store.set_setting(SOURCES_SETTINGS_KEY, [c.model_dump() for c in configs])
        return configs

    def update_config(self, source_id: str, patch: dict[str, Any]) -> SourceConfig:
        configs = self.list_configs()
        for i, cfg in enumerate(configs):
            if cfg.source_id == source_id:
                if "source_id" in patch and patch["source_id"] != source_id:
                    raise ValueError("source_id cannot be modified")
                merged = cfg.model_dump()
                for k, v in patch.items():
                    if k == "config" and isinstance(v, dict):
                        merged_cfg = dict(merged["config"])
                        for ck, cv in v.items():
                            if ck == "api_key" and ("..." in str(cv) or cv == "***"):
                                continue
                            merged_cfg[ck] = cv
                        merged["config"] = merged_cfg
                    else:
                        merged[k] = v
                if merged.get("source_type") == "rss" and merged.get("config", {}).get("url"):
                    merged["config"]["url"] = validate_http_url(
                        str(merged["config"]["url"]), allow_private=False
                    )
                updated = SourceConfig.model_validate(merged)
                if updated.poll_interval_seconds < 1:
                    raise ValueError("poll_interval_seconds must be >= 1")
                configs[i] = updated
                self.save_configs(configs)
                return updated
        raise KeyError(f"Source not found: {source_id}")

    def add_custom_rss(self, name: str, url: str, symbols: list[str] | None = None) -> SourceConfig:
        validated_url = validate_http_url(url, allow_private=False)
        configs = self.list_configs()
        sid = f"rss_custom_{uuid.uuid4().hex[:6]}"
        cfg = SourceConfig(
            source_id=sid,
            name=name.strip() or validated_url,
            source_type="rss",
            enabled=True,
            poll_interval_seconds=900,
            config={"url": validated_url, "symbols": [s.upper().strip() for s in (symbols or []) if s.strip()]},
        )
        configs.append(cfg)
        self.save_configs(configs)
        return cfg

    def delete_source(self, source_id: str) -> bool:
        if source_id in {d.source_id for d in DEFAULT_SOURCES}:
            return False
        configs = self.list_configs()
        filtered = [c for c in configs if c.source_id != source_id]
        if len(filtered) == len(configs):
            return False
        self.save_configs(filtered)
        return True

    def _news_tickers(self) -> list[Any]:
        return [t for t in self._store.list_tickers() if getattr(t, "news_enabled", True)]

    def _match_symbols_and_industries(self, text: str, seed_symbols: list[str]) -> tuple[list[str], list[str]]:
        tickers = self._news_tickers()
        enabled_syms = {t.symbol for t in tickers}
        links = self._store.list_entity_links()
        clean_text = _URL_RE.sub(" ", strip_html_to_text(text or ""))
        blob = clean_text.upper()
        matched: set[str] = {s.upper() for s in seed_symbols if s.upper() in enabled_syms}
        industries: set[str] = set()

        for t in tickers:
            name_no_article = re.sub(r"^(?:the|a|an)\s+", "", (t.name or "").strip(), flags=re.IGNORECASE)
            m_word = re.match(r"[A-Za-z0-9-]+", name_no_article)
            first_word = m_word.group(0) if m_word else ""
            sym_hit = _token_in_text_case_sensitive(t.symbol.upper(), clean_text)
            name_hit = (
                len(first_word) >= 4
                and first_word.upper() not in _GENERIC_NAME_WORDS
                and _token_in_text(first_word, blob)
            )
            if sym_hit or name_hit:
                matched.add(t.symbol)
                if t.sector:
                    industries.add(t.sector)

        for lnk in links:
            if lnk.source_symbol not in enabled_syms:
                continue
            target = (lnk.target_entity or "").strip()
            if not target:
                continue
            hit = (
                _token_in_text_case_sensitive(target, clean_text)
                if target.isascii() and target.isupper()
                else _token_in_text(target, blob)
            )
            if hit:
                matched.add(lnk.source_symbol)
        return sorted(matched), sorted(industries)

    async def fetch_rss_events(self, timeout: float = 10.0) -> tuple[list[RawEvent], list[str]]:
        events: list[RawEvent] = []
        warnings: list[str] = []
        tickers = self._news_tickers()

        async with httpx.AsyncClient(
            timeout=timeout,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0 WombatWatcher/0.1"},
        ) as client:
            for cfg in self.list_configs():
                if not cfg.enabled or cfg.source_type != "rss":
                    continue
                if cfg.config.get("builtin_mode") == "yahoo_tickers":
                    for t in tickers:
                        url = f"https://feeds.finance.yahoo.com/rss/2.0/headline?s={t.symbol}&region=US&lang=en-US"
                        try:
                            resp = await client.get(url)
                            resp.raise_for_status()
                            parsed = parse_rss_xml(resp.text, cfg.source_id, [t.symbol])
                            for ev in parsed[:5]:
                                syms, inds = self._match_symbols_and_industries(f"{ev.title} {ev.summary}", ev.symbols)
                                ev.symbols = syms
                                ev.industries = inds
                                events.append(ev)
                        except Exception as exc:
                            warnings.append(f"{t.symbol} RSS: {type(exc).__name__}")
                elif cfg.config.get("builtin_mode") == "google_news_tickers":
                    for t in tickers:
                        url = f"https://news.google.com/rss/search?q={t.symbol}+stock&hl=en-US&gl=US&ceid=US:en"
                        try:
                            resp = await client.get(url)
                            resp.raise_for_status()
                            parsed = parse_rss_xml(resp.text, cfg.source_id, [t.symbol])
                            for ev in parsed[:5]:
                                syms, inds = self._match_symbols_and_industries(f"{ev.title} {ev.summary}", ev.symbols)
                                ev.symbols = syms
                                ev.industries = inds
                                events.append(ev)
                        except Exception as exc:
                            warnings.append(f"{t.symbol} Google News: {type(exc).__name__}")
                elif cfg.config.get("builtin_mode") == "seeking_alpha_tickers":
                    for t in tickers:
                        url = f"https://seekingalpha.com/api/sa/combined/{t.symbol}.xml"
                        try:
                            resp = await client.get(url)
                            resp.raise_for_status()
                            parsed = parse_rss_xml(resp.text, cfg.source_id, [t.symbol])
                            for ev in parsed[:5]:
                                syms, inds = self._match_symbols_and_industries(f"{ev.title} {ev.summary}", ev.symbols)
                                ev.symbols = syms
                                ev.industries = inds
                                events.append(ev)
                        except Exception as exc:
                            warnings.append(f"{t.symbol} Seeking Alpha: {type(exc).__name__}")
                elif cfg.config.get("builtin_mode") == "cnbc_markets":
                    cnbc_feeds = [
                        ("Markets", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114"),
                        ("Tech", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910"),
                    ]
                    for label, url in cnbc_feeds:
                        try:
                            resp = await client.get(url)
                            resp.raise_for_status()
                            parsed = parse_rss_xml(resp.text, cfg.source_id, [])
                            for ev in parsed[:15]:
                                syms, inds = self._match_symbols_and_industries(f"{ev.title} {ev.summary}", [])
                                if not syms:
                                    continue
                                ev.event_type = "ticker"
                                ev.symbols = syms
                                ev.industries = inds
                                events.append(ev)
                        except Exception as exc:
                            warnings.append(f"CNBC {label}: {type(exc).__name__}")
                elif cfg.config.get("builtin_mode") == "marketwatch_top":
                    url = "https://feeds.content.dowjones.io/public/rss/mw_topstories"
                    try:
                        resp = await client.get(url)
                        resp.raise_for_status()
                        parsed = parse_rss_xml(resp.text, cfg.source_id, [])
                        for ev in parsed[:15]:
                            syms, inds = self._match_symbols_and_industries(f"{ev.title} {ev.summary}", [])
                            if not syms:
                                continue
                            ev.event_type = "ticker"
                            ev.symbols = syms
                            ev.industries = inds
                            events.append(ev)
                    except Exception as exc:
                        warnings.append(f"MarketWatch: {type(exc).__name__}")
                elif cfg.config.get("url"):
                    try:
                        url = validate_http_url(str(cfg.config["url"]), allow_private=False)
                        resp = await client.get(url, follow_redirects=False)
                        resp.raise_for_status()
                        parsed = parse_rss_xml(resp.text, cfg.source_id, cfg.config.get("symbols") or [])
                        for ev in parsed[:10]:
                            syms, inds = self._match_symbols_and_industries(f"{ev.title} {ev.summary}", ev.symbols)
                            ev.symbols = syms
                            ev.industries = inds
                            events.append(ev)
                    except Exception as exc:
                        warnings.append(f"{cfg.name}: {type(exc).__name__}")
        return events, warnings

    async def fetch_sec_edgar_events(self, timeout: float = 12.0) -> tuple[list[RawEvent], list[str]]:
        events: list[RawEvent] = []
        warnings: list[str] = []
        sec_cfg = next((c for c in self.list_configs() if c.source_id == "sec_edgar"), None)
        if not sec_cfg or not sec_cfg.enabled:
            return events, warnings

        wanted_forms = {str(f).upper() for f in (sec_cfg.config.get("forms") or ["8-K", "10-Q", "10-K", "4"])}
        tickers = self._news_tickers()
        headers = {"User-Agent": self._settings.sec_user_agent, "Accept-Encoding": "gzip, deflate"}

        async with httpx.AsyncClient(timeout=timeout, headers=headers) as client:
            for t in tickers:
                cik = KNOWN_CIKS.get(t.symbol)
                if not cik:
                    continue
                url = f"https://data.sec.gov/submissions/CIK{cik}.json"
                try:
                    resp = await client.get(url)
                    resp.raise_for_status()
                    data = resp.json()
                    recent = data.get("filings", {}).get("recent", {})
                    forms = recent.get("form", [])
                    dates = recent.get("filingDate", [])
                    acc_nums = recent.get("accessionNumber", [])
                    docs = recent.get("primaryDocument", [])
                    descs = recent.get("primaryDocDescription", [])
                    added = 0
                    for form, fdate, acc, doc, desc in zip(forms, dates, acc_nums, docs, descs):
                        if str(form).upper() not in wanted_forms:
                            continue
                        acc_clean = str(acc).replace("-", "")
                        cik_num = str(int(cik))
                        doc_url = f"https://www.sec.gov/Archives/edgar/data/{cik_num}/{acc_clean}/{doc}"
                        title = f"[SEC {form}] {t.symbol} filed {form} ({fdate})"
                        summary = f"{desc or form} · Filing Date {fdate}"
                        events.append(
                            RawEvent(
                                event_id=f"evt_{uuid.uuid4().hex[:12]}",
                                source_id="sec_edgar",
                                event_type="filing",
                                symbols=[t.symbol],
                                industries=[t.sector] if t.sector else [],
                                title=title,
                                summary=summary,
                                body=summary,
                                url=doc_url,
                                published_at=f"{fdate}T20:00:00+00:00",
                                raw_meta={"form": form, "accession": acc},
                                idempotency_key=_make_key("sec", f"{t.symbol}:{acc}"),
                            )
                        )
                        added += 1
                        if added >= 2:
                            break
                except Exception as exc:
                    warnings.append(f"SEC {t.symbol}: {type(exc).__name__}")
        return events, warnings

    async def fetch_finnhub_news_and_metrics(
        self, timeout: float = 10.0
    ) -> tuple[list[RawEvent], dict[str, dict[str, float]], list[str]]:
        """Optional Finnhub connector: fetches real company news + TTM valuation metrics."""
        events: list[RawEvent] = []
        metrics_by_sym: dict[str, dict[str, float]] = {}
        warnings: list[str] = []

        fh_cfg = next((c for c in self.list_configs() if c.source_id == "finnhub"), None)
        if not fh_cfg or not fh_cfg.enabled:
            return events, metrics_by_sym, warnings
        api_key = str(fh_cfg.config.get("api_key") or "").strip()
        if not api_key:
            return events, metrics_by_sym, ["Finnhub enabled but api_key is empty"]

        today = datetime.now(timezone.utc).date()
        since = (today - timedelta(days=3)).isoformat()
        until = today.isoformat()
        tickers = self._store.list_tickers()

        async with httpx.AsyncClient(timeout=timeout) as client:
            for t in tickers:
                # 1. Company news (skipped for muted tickers)
                if t.news_enabled:
                    try:
                        n_resp = await client.get(
                            "https://finnhub.io/api/v1/company-news",
                            params={"symbol": t.symbol, "from": since, "to": until, "token": api_key},
                        )
                        n_resp.raise_for_status()
                        news_items = n_resp.json()
                        if isinstance(news_items, list):
                            for item in news_items[:5]:
                                headline = str(item.get("headline") or "").strip()
                                if not headline:
                                    continue
                                summary = str(item.get("summary") or headline)[:600]
                                url = str(item.get("url") or "")
                                ts = item.get("datetime")
                                pub = (
                                    datetime.fromtimestamp(int(ts), tz=timezone.utc).replace(microsecond=0).isoformat()
                                    if isinstance(ts, (int, float)) and ts > 0
                                    else utc_now_iso()
                                )
                                syms, inds = self._match_symbols_and_industries(f"{headline} {summary}", [t.symbol])
                                events.append(
                                    RawEvent(
                                        event_id=f"evt_{uuid.uuid4().hex[:12]}",
                                        source_id="finnhub",
                                        event_type="ticker",
                                        symbols=syms,
                                        industries=inds,
                                        title=headline,
                                        summary=summary,
                                        body=summary,
                                        url=url,
                                        published_at=pub,
                                        raw_meta={"source": item.get("source"), "id": item.get("id")},
                                        idempotency_key=_make_key("finnhub", f"{t.symbol}:{item.get('id') or headline}"),
                                    )
                                )
                    except Exception as exc:
                        warnings.append(f"Finnhub news {t.symbol}: {type(exc).__name__}")

                # 2. Fundamental financial metrics
                try:
                    m_resp = await client.get(
                        "https://finnhub.io/api/v1/stock/metric",
                        params={"symbol": t.symbol, "metric": "all", "token": api_key},
                    )
                    m_resp.raise_for_status()
                    m_data = m_resp.json()
                    extracted = extract_finnhub_metrics(
                        m_data.get("metric") if isinstance(m_data, dict) else {},
                        current_price=t.last_price,
                    )
                    if extracted:
                        metrics_by_sym[t.symbol] = extracted
                except Exception as exc:
                    warnings.append(f"Finnhub metrics {t.symbol}: {type(exc).__name__}")

        return events, metrics_by_sym, warnings

    async def fetch_quotes(self, symbols: list[str] | None = None, timeout: float = 8.0) -> tuple[dict[str, dict[str, float]], list[str]]:
        """Fetch live/delayed US stock quotes from Yahoo Finance chart endpoint."""
        target_syms = symbols or [t.symbol for t in self._store.list_tickers()]
        quotes: dict[str, dict[str, float]] = {}
        warnings: list[str] = []

        async with httpx.AsyncClient(
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 WombatWatcher/0.1"},
        ) as client:
            for sym in target_syms:
                url = f"https://query1.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=2d"
                try:
                    resp = await client.get(url)
                    resp.raise_for_status()
                    data = resp.json()
                    meta = data["chart"]["result"][0]["meta"]
                    price = float(meta["regularMarketPrice"])
                    prev = float(meta.get("chartPreviousClose") or meta.get("previousClose") or price)
                    pct = ((price - prev) / prev) * 100.0 if prev > 0 else 0.0
                    quotes[sym] = {
                        "price": round(price, 2),
                        "prev_close": round(prev, 2),
                        "intraday_change_pct": round(pct, 2),
                    }
                except Exception as exc:
                    warnings.append(f"Quote {sym}: {type(exc).__name__}")
        return quotes, warnings

    async def fetch_fred_pair(self, series_id: str, timeout: float = 10.0) -> tuple[str | None, str | None, str | None]:
        """Fetch latest & previous observations from FRED public CSV (zero API key required)."""
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                return parse_fred_csv(resp.text)
        except Exception:
            return None, None, None

    async def fetch_fred_transformed(
        self, macro_id: str, series_id: str, timeout: float = 10.0
    ) -> tuple[str | None, str | None, str | None]:
        """Fetch FRED public CSV and transform into investor-readable display values (YoY/MoM/QoQ/k)."""
        url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}"
        try:
            async with httpx.AsyncClient(timeout=timeout) as client:
                resp = await client.get(url)
                resp.raise_for_status()
                return compute_fred_display_pair(macro_id, parse_fred_series(resp.text))
        except Exception:
            return None, None, None

    async def fetch_economic_calendar(
        self, timeout: float = 10.0
    ) -> tuple[list[dict[str, Any]], list[str]]:
        """Fetch upcoming macro releases (this week + next week) with forecasts from public JSON feed."""
        urls = [
            "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
            "https://nfs.faireconomy.media/ff_calendar_nextweek.json",
        ]
        raw_items: list[dict[str, Any]] = []
        warnings: list[str] = []
        async with httpx.AsyncClient(
            timeout=timeout,
            headers={"User-Agent": "Mozilla/5.0 WombatWatcher/0.1"},
        ) as client:
            for url in urls:
                try:
                    resp = await client.get(url)
                    resp.raise_for_status()
                    data = resp.json()
                    if isinstance(data, list):
                        raw_items.extend(data)
                except Exception as exc:
                    warnings.append(f"Calendar feed: {type(exc).__name__}")
        return parse_economic_calendar_events(raw_items), warnings

    async def fetch_fred_latest(self, series_id: str, timeout: float = 10.0) -> str | None:
        latest, _, _ = await self.fetch_fred_pair(series_id, timeout=timeout)
        return latest

    async def lookup_symbol_profile(self, symbol: str, timeout: float = 4.0) -> dict[str, Any]:
        """Look up company name and sector for a ticker symbol (Yahoo first, optional Finnhub fallback)."""
        sym = symbol.upper().strip()
        name = ""
        sector = ""
        source_used: str | None = None
        if not sym:
            return {"symbol": "", "name": "", "sector": "", "found": False, "source": None}

        try:
            async with httpx.AsyncClient(
                timeout=timeout,
                headers={"User-Agent": "Mozilla/5.0 WombatWatcher/0.1"},
            ) as client:
                resp = await client.get(
                    "https://query1.finance.yahoo.com/v1/finance/search",
                    params={"q": sym, "quotesCount": 6, "newsCount": 0},
                )
                resp.raise_for_status()
                parsed = parse_yahoo_symbol_lookup(sym, resp.json())
                if parsed["name"]:
                    name = parsed["name"]
                    source_used = "yahoo"
                if parsed["sector"]:
                    sector = parsed["sector"]
                    source_used = source_used or "yahoo"
        except Exception:
            pass

        if not name or not sector:
            fh_cfg = next((c for c in self.list_configs() if c.source_id == "finnhub"), None)
            api_key = str(fh_cfg.config.get("api_key") or "").strip() if fh_cfg else ""
            if api_key:
                try:
                    async with httpx.AsyncClient(timeout=timeout) as client:
                        resp = await client.get(
                            "https://finnhub.io/api/v1/stock/profile2",
                            params={"symbol": sym, "token": api_key},
                        )
                        resp.raise_for_status()
                        data = resp.json()
                        if isinstance(data, dict):
                            fh_name = str(data.get("name") or "").strip()
                            fh_sector = str(data.get("finnhubIndustry") or "").strip()
                            if not name and fh_name:
                                name = fh_name
                                source_used = source_used or "finnhub"
                            if not sector and fh_sector:
                                sector = fh_sector
                                source_used = source_used or "finnhub"
                except Exception:
                    pass

        return {
            "symbol": sym,
            "name": name,
            "sector": sector,
            "found": bool(name or sector),
            "source": source_used,
        }
