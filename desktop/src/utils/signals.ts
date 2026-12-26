import type { Signal, SignalDirection } from "../types";

export interface SignalFilterState {
  selectedSymbols: string[]; // empty array = ALL
  highImpactOnly: boolean; // impact_score >= 7
  collisionOnly: boolean; // thesis_collision === true
  direction: SignalDirection | null; // "bullish" | "bearish" | null
  showNoise: boolean; // include impact_score < 4
}

export interface DisplaySignal extends Signal {
  relatedSymbols: string[];
  duplicateCount: number;
}

const PUBLISHER_SUFFIX_RE =
  /\s*[-|–—]\s*(reuters|bloomberg|cnbc|yahoo finance|seeking alpha|marketwatch|the motley fool|motley fool|barron'?s|wsj|wall street journal|investor'?s business daily|tipranks|zacks|benzinga|financial times|associated press|ap news|investopedia|business insider|forbes|thestreet|barchart|investing\.com|guru ?focus|simply wall st|24\/7 wall st\.?)\s*$/i;

export function normalizeSignalTitle(title: string): string {
  let s = (title || "").trim();
  if (!s) return "";
  for (let i = 0; i < 2; i += 1) {
    const next = s.replace(PUBLISHER_SUFFIX_RE, "").trim();
    if (next === s) break;
    s = next;
  }
  return s
    .toLowerCase()
    .replace(/[\u2018\u2019\u201c\u201d]/g, "'")
    .replace(/[^a-z0-9\u4e00-\u9fff]+/g, " ")
    .replace(/\s+/g, " ")
    .trim();
}

export function filterSignals<T extends Signal>(
  signals: T[],
  filter: SignalFilterState,
  alwaysKeepSignalId?: string | null
): T[] {
  const symSet = filter.selectedSymbols.length > 0 ? new Set(filter.selectedSymbols) : null;
  return signals.filter((s) => {
    const related = (s as Partial<DisplaySignal>).relatedSymbols;
    if (symSet) {
      const hitSelf = symSet.has(s.symbol);
      const hitRelated = Array.isArray(related) && related.some((sym) => symSet.has(sym));
      if (!hitSelf && !hitRelated) return false;
    }
    if (alwaysKeepSignalId && s.signal_id === alwaysKeepSignalId) return true;
    if (!filter.showNoise && s.impact_score < 4) return false;
    if (filter.highImpactOnly && s.impact_score < 7) return false;
    if (filter.collisionOnly && !s.thesis_collision) return false;
    if (filter.direction && s.direction !== filter.direction) return false;
    return true;
  });
}

export function countFoldedNoise(signals: Signal[], selectedSymbols: string[]): number {
  const symSet = selectedSymbols.length > 0 ? new Set(selectedSymbols) : null;
  return signals.filter((s) => s.impact_score < 4 && (!symSet || symSet.has(s.symbol))).length;
}

const PLACEHOLDER_ANALYSIS_PREFIXES = [
  "AI analysis is manual-only",
  "Impact score is below",
  "Reasoning model is not configured",
];

function isPlaceholderAnalysis(sig: Signal): boolean {
  const md = (sig.analysis_md || "").trim();
  if (!md) return true;
  return PLACEHOLDER_ANALYSIS_PREFIXES.some((prefix) => md.startsWith(prefix));
}

function isBetterPrimary(candidate: Signal, current: Signal): boolean {
  const candPlaceholder = isPlaceholderAnalysis(candidate);
  const currPlaceholder = isPlaceholderAnalysis(current);
  if (candPlaceholder !== currPlaceholder) {
    return !candPlaceholder;
  }
  if (!candPlaceholder && !currPlaceholder) {
    if ((candidate.created_at || "") !== (current.created_at || "")) {
      return (candidate.created_at || "") > (current.created_at || "");
    }
    return candidate.impact_score > current.impact_score;
  }
  if (candidate.impact_score !== current.impact_score) {
    return candidate.impact_score > current.impact_score;
  }
  return (candidate.created_at || "") > (current.created_at || "");
}

export function dedupeSignalsForDisplay(signals: Signal[]): DisplaySignal[] {
  interface Group {
    primary: Signal;
    order: number;
    symbols: Set<string>;
    count: number;
  }

  const groups: Group[] = [];
  const byEventId = new Map<string, Group>();
  const byNormTitle = new Map<string, Group>();

  signals.forEach((sig, idx) => {
    const normTitle = normalizeSignalTitle(sig.event_title || sig.summary || "");
    const existing =
      (sig.event_id ? byEventId.get(sig.event_id) : undefined) ||
      (normTitle.length >= 10 ? byNormTitle.get(normTitle) : undefined);

    if (existing) {
      existing.count += 1;
      existing.symbols.add(sig.symbol);
      if (isBetterPrimary(sig, existing.primary)) {
        existing.primary =
          !sig.event_url && existing.primary.event_url
            ? { ...sig, event_url: existing.primary.event_url }
            : sig;
        existing.order = Math.min(existing.order, idx);
      } else if (!existing.primary.event_url && sig.event_url) {
        existing.primary = { ...existing.primary, event_url: sig.event_url };
      }
      if (sig.event_id && !byEventId.has(sig.event_id)) {
        byEventId.set(sig.event_id, existing);
      }
      if (normTitle.length >= 10 && !byNormTitle.has(normTitle)) {
        byNormTitle.set(normTitle, existing);
      }
      return;
    }

    const group: Group = {
      primary: sig,
      order: idx,
      symbols: new Set([sig.symbol]),
      count: 1,
    };
    groups.push(group);
    if (sig.event_id) byEventId.set(sig.event_id, group);
    if (normTitle.length >= 10) byNormTitle.set(normTitle, group);
  });

  groups.sort((a, b) => a.order - b.order);

  return groups.map((g) => {
    const orderedSymbols = [
      g.primary.symbol,
      ...Array.from(g.symbols).filter((sym) => sym !== g.primary.symbol),
    ];
    return {
      ...g.primary,
      relatedSymbols: orderedSymbols,
      duplicateCount: g.count,
    };
  });
}
