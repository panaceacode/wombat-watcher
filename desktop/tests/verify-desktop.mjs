import test from "node:test";
import assert from "node:assert/strict";
import http from "node:http";
import path from "node:path";
import { EventEmitter } from "node:events";
import { createRequire } from "node:module";
import {
  parseFiniteNumber,
  parseNumberWithFallback,
  parseParamsJson,
  parsePositiveNumber,
} from "../src/utils/validation.ts";
import {
  DEFAULT_LOCALE,
  MESSAGES,
  formatMessage,
  localizeMacro,
  localizeNotifierName,
  localizeSourceName,
  localizeStrategy,
} from "../src/i18n/messages.ts";
import {
  applyLiveQuoteToTickers,
  computePortfolioSummary,
  formatPct,
  formatShares,
  formatUsd,
} from "../src/utils/portfolio.ts";
import {
  countFoldedNoise,
  dedupeSignalsForDisplay,
  filterSignals,
  normalizeSignalTitle,
} from "../src/utils/signals.ts";
import {
  formatLocalDate,
  formatLocalDateTime,
  formatLocalMonthDay,
} from "../src/utils/time.ts";

const require = createRequire(import.meta.url);
const {
  httpGetJson,
  httpPostJson,
  resolveIconPath,
  createInFlightGuard,
  sendIpcWhenReady,
  terminateChild,
} = require("../electron/helpers.cjs");

function startMockServer(handler) {
  return new Promise((resolve) => {
    const server = http.createServer(handler);
    server.listen(0, "127.0.0.1", () => {
      const addr = server.address();
      resolve({
        server,
        base: `http://127.0.0.1:${addr.port}`,
        close: () => new Promise((r) => server.close(r)),
      });
    });
  });
}

test("httpGetJson & httpPostJson handle 2xx, empty 200, non-2xx, and timeout", async () => {
  const srv = await startMockServer((req, res) => {
    if (req.url === "/ok") {
      res.writeHead(200, { "Content-Type": "application/json" });
      res.end(JSON.stringify({ status: "ok" }));
      return;
    }
    if (req.url === "/empty") {
      res.writeHead(200);
      res.end("");
      return;
    }
    if (req.url === "/fail") {
      res.writeHead(500, { "Content-Type": "text/plain" });
      res.end("boom");
      return;
    }
    if (req.url === "/slow") {
      setTimeout(() => {
        if (!res.writableEnded) {
          res.writeHead(200);
          res.end("{}");
        }
      }, 250);
      return;
    }
    res.writeHead(404);
    res.end("not found");
  });

  try {
    assert.deepEqual(await httpGetJson(srv.base, "/ok", 500), { status: "ok" });
    assert.deepEqual(await httpPostJson(srv.base, "/empty", { a: 1 }, 500), {});
    await assert.rejects(() => httpPostJson(srv.base, "/fail", {}, 500), /HTTP 500: boom/);
    await assert.rejects(() => httpGetJson(srv.base, "/missing", 500), /HTTP 404/);
    await assert.rejects(() => httpPostJson(srv.base, "/slow", {}, 50), /timeout/);
  } finally {
    await srv.close();
  }
});

test("resolveIconPath prefers png over jpg and public/ over dist/, or returns null", () => {
  const electronDir = "/app/desktop/electron";
  const pubPng = path.resolve(electronDir, "..", "public", "wombat-icon.png");
  const distPng = path.resolve(electronDir, "..", "dist", "wombat-icon.png");
  const pubJpg = path.resolve(electronDir, "..", "public", "wombat-icon.jpg");
  const distJpg = path.resolve(electronDir, "..", "dist", "wombat-icon.jpg");

  assert.equal(resolveIconPath(electronDir, (p) => [pubPng, distPng, pubJpg, distJpg].includes(p)), pubPng);
  assert.equal(resolveIconPath(electronDir, (p) => [distPng, pubJpg, distJpg].includes(p)), distPng);
  assert.equal(resolveIconPath(electronDir, (p) => [pubJpg, distJpg].includes(p)), pubJpg);
  assert.equal(resolveIconPath(electronDir, (p) => p === distJpg), distJpg);
  assert.equal(resolveIconPath(electronDir, () => false), null);
});

test("createInFlightGuard skips overlapping invocations and resets on error", async () => {
  let calls = 0;
  let release;
  const run = createInFlightGuard(async (shouldThrow) => {
    calls += 1;
    await new Promise((r) => {
      release = r;
    });
    if (shouldThrow) throw new Error("fail");
    return "ok";
  });

  const p1 = run(false);
  const p2 = await run(false);
  assert.deepEqual(p2, { skipped: true });
  release();
  assert.deepEqual(await p1, { skipped: false, value: "ok" });
  assert.equal(calls, 1);

  const p3 = run(true);
  const rejectPromise = assert.rejects(() => p3, /fail/);
  release();
  await rejectPromise;

  const p4 = run(false);
  release();
  assert.deepEqual(await p4, { skipped: false, value: "ok" });
  assert.equal(calls, 3);
});

test("sendIpcWhenReady sends immediately, defers while loading, and ignores destroyed window", () => {
  const sent = [];
  const winReady = {
    isDestroyed: () => false,
    webContents: {
      isLoading: () => false,
      send: (ch, payload) => sent.push([ch, payload]),
      once: () => {},
    },
  };
  assert.equal(sendIpcWhenReady(winReady, "wombat:focus-symbol", "NVDA"), true);
  assert.deepEqual(sent, [["wombat:focus-symbol", "NVDA"]]);

  const listeners = new Map();
  const winLoading = {
    isDestroyed: () => false,
    webContents: {
      isLoading: () => true,
      send: (ch, payload) => sent.push([ch, payload]),
      once: (evt, cb) => listeners.set(evt, cb),
    },
  };
  assert.equal(sendIpcWhenReady(winLoading, "wombat:toggle-quick-capture"), true);
  assert.equal(sent.length, 1);
  listeners.get("did-finish-load")();
  assert.deepEqual(sent[1], ["wombat:toggle-quick-capture", undefined]);

  const winDead = { isDestroyed: () => true, webContents: { isLoading: () => false, send: () => sent.push(["bad"]) } };
  assert.equal(sendIpcWhenReady(winDead, "wombat:focus-symbol", "AAPL"), false);
  assert.equal(sent.length, 2);
});

test("terminateChild escalates SIGTERM to SIGKILL and cancels escalation on early exit", async () => {
  const signals1 = [];
  const proc1 = new EventEmitter();
  proc1.kill = (sig) => signals1.push(sig);
  terminateChild(proc1, { forceAfterMs: 30 });
  assert.deepEqual(signals1, ["SIGTERM"]);
  await new Promise((r) => setTimeout(r, 60));
  assert.deepEqual(signals1, ["SIGTERM", "SIGKILL"]);

  const signals2 = [];
  const proc2 = new EventEmitter();
  proc2.kill = (sig) => {
    signals2.push(sig);
    if (sig === "SIGTERM") setTimeout(() => proc2.emit("exit", 0), 5);
  };
  terminateChild(proc2, { forceAfterMs: 40 });
  await new Promise((r) => setTimeout(r, 70));
  assert.deepEqual(signals2, ["SIGTERM"]);
});

test("validation helpers preserve 0 and reject invalid numbers / JSON", () => {
  assert.equal(parseFiniteNumber("0"), 0);
  assert.equal(parseFiniteNumber(" -15.5 "), -15.5);
  assert.equal(parseFiniteNumber(""), null);
  assert.equal(parseFiniteNumber("abc"), null);
  assert.equal(parseFiniteNumber("Infinity"), null);

  assert.equal(parsePositiveNumber("0"), null);
  assert.equal(parsePositiveNumber("-1"), null);
  assert.equal(parsePositiveNumber("12.3"), 12.3);

  assert.equal(parseNumberWithFallback("0", 20), 0);
  assert.equal(parseNumberWithFallback("0", -15), 0);
  assert.equal(parseNumberWithFallback("", 20), 20);
  assert.equal(parseNumberWithFallback("bad", -15), -15);

  assert.deepEqual(parseParamsJson('{"target_pe": 24, "zero": 0}'), {
    ok: true,
    value: { target_pe: 24, zero: 0 },
  });
  assert.equal(parseParamsJson("{bad").ok, false);
  assert.equal(parseParamsJson("[1, 2]").ok, false);
  assert.equal(parseParamsJson('"str"').ok, false);
  assert.equal(parseParamsJson('{"target_pe": "24"}').ok, false);
});

test("i18n defaults to en, has 100% en/zh key & placeholder parity, and maps built-in labels", () => {
  assert.equal(DEFAULT_LOCALE, "en");
  const enKeys = Object.keys(MESSAGES.en).sort();
  const zhKeys = Object.keys(MESSAGES.zh).sort();
  assert.deepEqual(enKeys, zhKeys);

  const extractPlaceholders = (s) => (s.match(/\{\w+\}/g) || []).sort();
  for (const k of enKeys) {
    assert.ok(MESSAGES.en[k].length > 0, `empty en value for ${k}`);
    assert.ok(MESSAGES.zh[k].length > 0, `empty zh value for ${k}`);
    assert.deepEqual(
      extractPlaceholders(MESSAGES.en[k]),
      extractPlaceholders(MESSAGES.zh[k]),
      `placeholder mismatch on ${k}`
    );
  }

  assert.equal(formatMessage("en", "wb.impactBadge", { score: 8 }), "Impact 8/10");
  assert.equal(formatMessage("zh", "wb.impactBadge", { score: 8 }), "影响 8/10");

  // Built-in Option B display mappers work in en and preserve raw text in zh / for custom IDs
  const fomcEn = localizeMacro("en", {
    macro_id: "fomc_decision",
    name: "FOMC 议息会议决议",
    frequency: "每年 8 次",
    notes: "备注",
  });
  assert.match(fomcEn.name, /FOMC Rate Decision/);
  const fomcZh = localizeMacro("zh", {
    macro_id: "fomc_decision",
    name: "FOMC 议息会议决议",
    frequency: "每年 8 次",
    notes: "备注",
  });
  assert.equal(fomcZh.name, "FOMC 议息会议决议");
  assert.equal(
    localizeMacro("zh", {
      macro_id: "cpi",
      name: "美国 CPI / 核心 CPI 同比",
      frequency: "每月",
      notes: "",
    }).shortName,
    "CPI 同比"
  );

  assert.equal(
    localizeStrategy("en", { id: "fundamental-core", name: "基本面核心视角", description: "x" }).name,
    "Fundamental Core"
  );
  assert.equal(
    localizeStrategy("en", { id: "my-custom", name: "我的自定义策略", description: "x" }).name,
    "我的自定义策略"
  );
  assert.equal(localizeNotifierName("en", "bark", "Bark 中文"), "Bark (iPhone / Apple Watch Push)");
  assert.equal(localizeSourceName("en", "sec_edgar", "SEC 中文"), "SEC EDGAR Filings (8-K / 10-Q / 10-K / Form 4)");
  assert.equal(localizeSourceName("en", "finnhub", "Finnhub 中文"), "Finnhub Company News & Financial Metrics (Free API Key)");
});

test("portfolio summary aggregates market value, unrealized P&L, closed realized P&L, and formatting", () => {
  const summary = computePortfolioSummary([
    {
      symbol: "NVDA",
      shares: 50,
      cost_basis: 100,
      last_price: 120,
      realized_pnl: 400,
      position_stats: { market_value: 6000, cost_value: 5000, unrealized_pnl: 1000, return_pct: 20 },
    },
    {
      symbol: "GOOGL",
      shares: 10,
      cost_basis: 200,
      last_price: null, // unpriced holding falls back to cost value
      realized_pnl: 0,
      position_stats: { market_value: null, cost_value: 2000, unrealized_pnl: null, return_pct: null },
    },
    {
      symbol: "INTC",
      shares: 0,
      cost_basis: null,
      last_price: 25,
      realized_pnl: -150.25, // closed position realized loss still included in total realized
      position_stats: { market_value: null, cost_value: null, unrealized_pnl: null, return_pct: null },
    },
  ]);

  assert.equal(summary.holdingCount, 2);
  assert.equal(summary.pricedHoldingCount, 1);
  assert.equal(summary.totalPositionValue, 8000);
  assert.equal(summary.totalCostValue, 7000);
  assert.equal(summary.unrealizedPnl, 1000);
  assert.equal(summary.unrealizedReturnPct, 20);
  assert.equal(summary.realizedPnl, 249.75);
  assert.equal(summary.totalPnl, 1249.75);

  assert.equal(formatUsd(1234.5, true), "+$1,234.50");
  assert.equal(formatUsd(-320.5, true), "-$320.50");
  assert.equal(formatUsd(0, true), "$0.00");
  assert.equal(formatPct(12.345, true), "+12.35%");
  assert.equal(formatShares(50), "50");
  assert.equal(formatShares(12.5), "12.5");

  // Live SSE tick updates price, unrealized P&L, and recalculates portfolio weights across holdings
  const updated = applyLiveQuoteToTickers(
    [
      {
        symbol: "NVDA",
        shares: 50,
        cost_basis: 100,
        last_price: 120,
        realized_pnl: 400,
        position_stats: { market_value: 6000, cost_value: 5000, unrealized_pnl: 1000, return_pct: 20, weight_pct: 75 },
      },
      {
        symbol: "GOOGL",
        shares: 10,
        cost_basis: 200,
        last_price: 200,
        realized_pnl: 0,
        position_stats: { market_value: 2000, cost_value: 2000, unrealized_pnl: 0, return_pct: 0, weight_pct: 25 },
      },
    ],
    {
      symbol: "NVDA",
      price: 160,
      prev_close: 120,
      intraday_change_pct: 33.33,
      market_state: "REGULAR",
      source: "ibkr_gateway",
      updated_at: "2026-12-27T14:30:00+00:00",
    }
  );
  assert.equal(updated[0].last_price, 160);
  assert.equal(updated[0].position_stats.market_value, 8000);
  assert.equal(updated[0].position_stats.unrealized_pnl, 3000);
  assert.equal(updated[0].position_stats.return_pct, 60);

  // Live SSE tick updates valuation/metrics when present and preserves existing valuation when omitted
  const withVal = applyLiveQuoteToTickers(
    [
      {
        symbol: "NVDA",
        shares: 50,
        cost_basis: 100,
        last_price: 120,
        realized_pnl: 0,
        metrics: { fcf_per_share: 22.89 },
        valuation: { fair_value: 640.86, margin_of_safety_pct: 81.28, zone: "undervalued" },
        position_stats: { market_value: 6000, cost_value: 5000, unrealized_pnl: 1000, return_pct: 20, weight_pct: 100 },
      },
    ],
    {
      symbol: "NVDA",
      price: 140,
      prev_close: 142,
      intraday_change_pct: -1.41,
      market_state: "REGULAR",
      source: "ibkr_gateway",
      updated_at: "2026-12-28T01:36:00+00:00",
      metrics: { fcf_per_share: 6.13 },
      valuation: { fair_value: 171.64, margin_of_safety_pct: 18.43, zone: "fair" },
    }
  );
  assert.equal(withVal[0].valuation.fair_value, 171.64);
  assert.equal(withVal[0].valuation.margin_of_safety_pct, 18.43);
  assert.equal(withVal[0].metrics.fcf_per_share, 6.13);

  const withoutVal = applyLiveQuoteToTickers(withVal, {
    symbol: "NVDA",
    price: 141,
    prev_close: 142,
    intraday_change_pct: -0.7,
    market_state: "REGULAR",
    source: "ibkr_gateway",
    updated_at: "2026-12-28T01:36:05+00:00",
  });
  assert.equal(withoutVal[0].valuation.fair_value, 171.64);
  assert.equal(withoutVal[0].metrics.fcf_per_share, 6.13);
  assert.equal(updated[0].position_stats.weight_pct, 80);
  assert.equal(updated[1].position_stats.weight_pct, 20);
});

test("signal multi-select ticker and tag filters work together accurately", () => {
  const sample = [
    { signal_id: "s1", symbol: "NVDA", impact_score: 9, direction: "bullish", thesis_collision: false },
    { signal_id: "s2", symbol: "GOOG", impact_score: 8, direction: "bearish", thesis_collision: true },
    { signal_id: "s3", symbol: "MSFT", impact_score: 5, direction: "bullish", thesis_collision: false },
    { signal_id: "s4", symbol: "NVDA", impact_score: 2, direction: "neutral", thesis_collision: false },
    { signal_id: "s5", symbol: "SOFI", impact_score: 3, direction: "bearish", thesis_collision: false },
  ];

  // ALL (empty selectedSymbols) excludes noise (<4) by default
  assert.deepEqual(
    filterSignals(sample, {
      selectedSymbols: [],
      highImpactOnly: false,
      collisionOnly: false,
      direction: null,
      showNoise: false,
    }).map((s) => s.signal_id),
    ["s1", "s2", "s3"]
  );

  // Multi-select NVDA + GOOG
  assert.deepEqual(
    filterSignals(sample, {
      selectedSymbols: ["NVDA", "GOOG"],
      highImpactOnly: false,
      collisionOnly: false,
      direction: null,
      showNoise: false,
    }).map((s) => s.signal_id),
    ["s1", "s2"]
  );

  // Combine multi-select + highImpactOnly + collisionOnly + direction
  assert.deepEqual(
    filterSignals(sample, {
      selectedSymbols: ["NVDA", "GOOG"],
      highImpactOnly: true,
      collisionOnly: true,
      direction: "bearish",
      showNoise: false,
    }).map((s) => s.signal_id),
    ["s2"]
  );

  // showNoise includes low-score signals for selected symbols
  assert.deepEqual(
    filterSignals(sample, {
      selectedSymbols: ["NVDA"],
      highImpactOnly: false,
      collisionOnly: false,
      direction: null,
      showNoise: true,
    }).map((s) => s.signal_id),
    ["s1", "s4"]
  );

  // countFoldedNoise respects selectedSymbols
  assert.equal(countFoldedNoise(sample, []), 2);
  assert.equal(countFoldedNoise(sample, ["NVDA"]), 1);
  assert.equal(countFoldedNoise(sample, ["GOOG"]), 0);
});

test("dedupeSignalsForDisplay merges same event_id and cross-source normalized titles", () => {
  assert.equal(
    normalizeSignalTitle("Webull stock rises after adding real-time X posts - Reuters"),
    normalizeSignalTitle("Webull stock rises after adding real-time X posts | Yahoo Finance")
  );

  const rawSignals = [
    {
      signal_id: "sig_bull",
      event_id: "evt_shared",
      symbol: "BULL",
      impact_score: 6,
      created_at: "2026-12-27T12:00:00+00:00",
      event_title: "Webull stock rises after adding real-time X posts - Yahoo Finance",
      summary: "Webull update",
    },
    {
      signal_id: "sig_sofi",
      event_id: "evt_shared",
      symbol: "SOFI",
      impact_score: 8,
      created_at: "2026-12-27T12:01:00+00:00",
      event_title: "Webull stock rises after adding real-time X posts - Yahoo Finance",
      summary: "SOFI peer impact",
    },
    {
      signal_id: "sig_cnbc",
      event_id: "evt_other_id",
      symbol: "BULL",
      impact_score: 5,
      created_at: "2026-12-27T12:05:00+00:00",
      event_title: "Webull stock rises after adding real-time X posts - CNBC",
      summary: "Cross-source duplicate",
    },
    {
      signal_id: "sig_nvda",
      event_id: "evt_nvda",
      symbol: "NVDA",
      impact_score: 9,
      created_at: "2026-12-27T12:10:00+00:00",
      event_title: "Nvidia Blackwell Ultra demand surges",
      summary: "NVDA update",
    },
  ];

  const deduped = dedupeSignalsForDisplay(rawSignals);
  assert.equal(deduped.length, 2);
  assert.equal(deduped[0].signal_id, "sig_sofi"); // highest impact (8) chosen as primary
  assert.deepEqual(deduped[0].relatedSymbols, ["SOFI", "BULL"]);
  assert.equal(deduped[0].duplicateCount, 3);
  assert.equal(deduped[1].signal_id, "sig_nvda");
  assert.deepEqual(deduped[1].relatedSymbols, ["NVDA"]);
  assert.equal(deduped[1].duplicateCount, 1);

  // Real AI-analyzed signal (lower score 6) must always beat older local placeholder (higher score 8)
  const mixed = dedupeSignalsForDisplay([
    {
      signal_id: "sig_placeholder",
      event_id: "evt_ai",
      symbol: "NVDA",
      impact_score: 8,
      created_at: "2026-12-28T13:30:00+00:00",
      event_title: "Nvidia earnings recap",
      summary: "Heuristic summary",
      analysis_md: "AI analysis is manual-only. Click AI Analyze on this card to run deep analysis.",
    },
    {
      signal_id: "sig_real_ai",
      event_id: "evt_ai",
      symbol: "NVDA",
      impact_score: 6,
      created_at: "2026-12-28T13:34:00+00:00",
      event_title: "Nvidia earnings recap",
      summary: "Deep AI summary",
      analysis_md: "### Deep Analysis\n- Revenue beat consensus.",
    },
  ]);
  assert.equal(mixed.length, 1);
  assert.equal(mixed[0].signal_id, "sig_real_ai");
  assert.equal(mixed[0].summary, "Deep AI summary");

  // Deduping BEFORE filtering + alwaysKeepSignalId keeps a 2/10 AI result visible when expanded
  const noiseAiDeduped = dedupeSignalsForDisplay([
    {
      signal_id: "sig_orcl_placeholder",
      event_id: "evt_orcl_snow",
      symbol: "ORCL",
      impact_score: 5,
      created_at: "2026-12-28T14:19:08+00:00",
      event_title: "The Dates That Matter Most For Snowflake Stock",
      summary: "Placeholder",
      analysis_md: "AI analysis is manual-only. Click AI Analyze on this card to run deep analysis.",
    },
    {
      signal_id: "sig_orcl_ai_2",
      event_id: "evt_orcl_snow",
      symbol: "ORCL",
      impact_score: 2,
      created_at: "2026-12-28T14:20:08+00:00",
      event_title: "The Dates That Matter Most For Snowflake Stock",
      summary: "Noise: article is about SNOW, not ORCL",
      analysis_md: "### 结论速览\n- 噪音事件。",
    },
  ]);
  const kept = filterSignals(
    noiseAiDeduped,
    { selectedSymbols: [], highImpactOnly: false, collisionOnly: false, direction: null, showNoise: false },
    "sig_orcl_ai_2"
  );
  assert.equal(kept.length, 1);
  assert.equal(kept[0].signal_id, "sig_orcl_ai_2");
  assert.equal(kept[0].impact_score, 2);
});

test("time formatters convert UTC ISO timestamps to local timezone safely", () => {
  const iso = "2026-12-28T03:05:00+00:00";
  const d = new Date(iso);
  const pad = (n) => String(n).padStart(2, "0");
  const expectedDate = `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const expectedMd = `${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
  const expectedDt = `${expectedMd} ${pad(d.getHours())}:${pad(d.getMinutes())}`;

  assert.equal(formatLocalDate(iso), expectedDate);
  assert.equal(formatLocalMonthDay(iso), expectedMd);
  assert.equal(formatLocalDateTime(iso), expectedDt);

  assert.equal(formatLocalDateTime(""), "");
  assert.equal(formatLocalDateTime(null), "");
  assert.equal(formatLocalMonthDay("not-a-date"), "-date");
});
