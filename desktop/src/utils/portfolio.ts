import type { LiveQuoteEvent, TickerProfile } from "../types";

export interface PortfolioSummary {
  holdingCount: number;
  pricedHoldingCount: number;
  totalPositionValue: number;
  totalCostValue: number;
  unrealizedPnl: number | null;
  unrealizedReturnPct: number | null;
  realizedPnl: number;
  totalPnl: number;
  totalReturnPct: number | null;
}

function round2(n: number): number {
  return Math.round((n + Number.EPSILON) * 100) / 100;
}

export function computePortfolioSummary(tickers: TickerProfile[]): PortfolioSummary {
  let holdingCount = 0;
  let pricedHoldingCount = 0;
  let totalPositionValue = 0;
  let totalCostValue = 0;
  let pricedCostValue = 0;
  let unrealizedAcc = 0;
  let hasUnrealized = false;
  let realizedPnl = 0;

  for (const tk of tickers) {
    const realized = Number(tk.realized_pnl ?? tk.position_stats?.realized_pnl ?? 0);
    if (Number.isFinite(realized)) {
      realizedPnl += realized;
    }

    const shares = tk.shares ?? 0;
    if (shares <= 0) continue;

    holdingCount += 1;
    const mv = tk.position_stats?.market_value ?? (tk.last_price != null && tk.last_price > 0 ? tk.last_price * shares : null);
    const cv = tk.position_stats?.cost_value ?? (tk.cost_basis != null && tk.cost_basis > 0 ? tk.cost_basis * shares : null);

    if (cv != null && cv > 0) {
      totalCostValue += cv;
    }
    if (mv != null && mv > 0) {
      pricedHoldingCount += 1;
      totalPositionValue += mv;
      if (cv != null && cv > 0) {
        pricedCostValue += cv;
        unrealizedAcc += mv - cv;
        hasUnrealized = true;
      }
    } else if (cv != null && cv > 0) {
      // Fallback to cost basis when live quote hasn't been fetched yet
      totalPositionValue += cv;
    }
  }

  const totalPosR = round2(totalPositionValue);
  const totalCostR = round2(totalCostValue);
  const realizedR = round2(realizedPnl);
  const unrealizedR = hasUnrealized ? round2(unrealizedAcc) : null;
  const unrealizedPct =
    hasUnrealized && pricedCostValue > 0 ? round2((unrealizedAcc / pricedCostValue) * 100) : null;
  const totalPnlR = round2((unrealizedR ?? 0) + realizedR);
  const totalReturnPct = totalCostValue > 0 ? round2((totalPnlR / totalCostValue) * 100) : null;

  return {
    holdingCount,
    pricedHoldingCount,
    totalPositionValue: totalPosR,
    totalCostValue: totalCostR,
    unrealizedPnl: unrealizedR,
    unrealizedReturnPct: unrealizedPct,
    realizedPnl: realizedR,
    totalPnl: totalPnlR,
    totalReturnPct,
  };
}

export function formatUsd(value: number | null | undefined, signed = false): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const abs = Math.abs(value).toLocaleString("en-US", {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  if (value < 0) return `-$${abs}`;
  if (signed && value > 0) return `+$${abs}`;
  return `$${abs}`;
}

export function formatPct(value: number | null | undefined, signed = false): string {
  if (value === null || value === undefined || !Number.isFinite(value)) return "—";
  const sign = signed && value > 0 ? "+" : "";
  return `${sign}${value.toFixed(2)}%`;
}

export function formatShares(shares: number | null | undefined): string {
  if (shares === null || shares === undefined || !Number.isFinite(shares)) return "0";
  return Number.isInteger(shares) ? String(shares) : shares.toFixed(4).replace(/\.?0+$/, "");
}

export function applyLiveQuoteToTickers(tickers: TickerProfile[], tick: LiveQuoteEvent): TickerProfile[] {
  const sym = tick.symbol.toUpperCase().trim();
  let matched = false;
  const updated = tickers.map((tk) => {
    if (tk.symbol.toUpperCase() !== sym) return tk;
    matched = true;
    const shares = tk.shares ?? 0;
    const costBasis = tk.cost_basis;
    const realized = tk.realized_pnl ?? 0;

    let market_value: number | null = tk.position_stats?.market_value ?? null;
    let cost_value: number | null = tk.position_stats?.cost_value ?? null;
    let unrealized_pnl: number | null = tk.position_stats?.unrealized_pnl ?? null;
    let return_pct: number | null = tk.position_stats?.return_pct ?? null;
    let total_pnl: number = realized;

    if (tick.position_stats) {
      market_value = tick.position_stats.market_value ?? null;
      cost_value = tick.position_stats.cost_value ?? null;
      unrealized_pnl = tick.position_stats.unrealized_pnl ?? null;
      return_pct = tick.position_stats.return_pct ?? null;
      total_pnl = tick.position_stats.total_pnl ?? round2((unrealized_pnl ?? 0) + realized);
    } else if (shares > 0) {
      market_value = round2(tick.price * shares);
      if (costBasis != null && costBasis > 0) {
        cost_value = round2(costBasis * shares);
        unrealized_pnl = round2(market_value - cost_value);
        return_pct = cost_value > 0 ? round2((unrealized_pnl / cost_value) * 100) : null;
      }
      total_pnl = round2((unrealized_pnl ?? 0) + realized);
    }

    return {
      ...tk,
      last_price: tick.price,
      prev_close: tick.prev_close ?? tk.prev_close,
      intraday_change_pct: tick.intraday_change_pct,
      price_updated_at: tick.updated_at,
      ...(tick.valuation !== undefined ? { valuation: tick.valuation } : {}),
      ...(tick.metrics !== undefined ? { metrics: tick.metrics } : {}),
      position_stats: {
        ...tk.position_stats,
        market_value,
        cost_value,
        unrealized_pnl,
        return_pct,
        realized_pnl: realized,
        total_pnl,
      },
    };
  });

  if (!matched) return tickers;

  // Recompute portfolio weight_pct across all active holdings
  let totalBasis = 0;
  for (const tk of updated) {
    if ((tk.shares ?? 0) <= 0) continue;
    const val = tk.position_stats?.market_value ?? tk.position_stats?.cost_value ?? 0;
    if (val > 0) totalBasis += val;
  }

  return updated.map((tk) => {
    const isHeld = (tk.shares ?? 0) > 0;
    const val = isHeld ? tk.position_stats?.market_value ?? tk.position_stats?.cost_value ?? 0 : 0;
    const weight_pct = totalBasis > 0 && val > 0 ? round2((val / totalBasis) * 100) : null;
    if (tk.position_stats?.weight_pct === weight_pct) return tk;
    return {
      ...tk,
      position_stats: {
        ...tk.position_stats,
        weight_pct,
      },
    };
  });
}
