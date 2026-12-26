export function parseFiniteNumber(raw: string): number | null {
  const trimmed = raw.trim();
  if (!trimmed) return null;
  const num = Number(trimmed);
  return Number.isFinite(num) ? num : null;
}

export function parsePositiveNumber(raw: string): number | null {
  const num = parseFiniteNumber(raw);
  return num !== null && num > 0 ? num : null;
}

export function parseNumberWithFallback(raw: string, fallback: number): number {
  const num = parseFiniteNumber(raw);
  return num !== null ? num : fallback;
}

export function parseParamsJson(
  raw: string,
  locale: "en" | "zh" = "en"
): { ok: true; value: Record<string, number> } | { ok: false; error: string } {
  const trimmed = raw.trim();
  if (!trimmed) return { ok: true, value: {} };
  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch (err) {
    const detail = err instanceof Error ? err.message : String(err);
    return {
      ok: false,
      error: locale === "zh" ? `JSON 语法错误：${detail}` : `Invalid JSON syntax: ${detail}`,
    };
  }
  if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
    return {
      ok: false,
      error:
        locale === "zh"
          ? '估值参数必须是 JSON 对象（例如 {"target_pe": 24}）'
          : 'Valuation params must be a JSON object (e.g. {"target_pe": 24})',
    };
  }
  const out: Record<string, number> = {};
  for (const [k, v] of Object.entries(parsed)) {
    if (typeof v !== "number" || !Number.isFinite(v)) {
      return {
        ok: false,
        error:
          locale === "zh"
            ? `参数 "${k}" 必须是有限数值`
            : `Param "${k}" must be a finite number`,
      };
    }
    out[k] = v;
  }
  return { ok: true, value: out };
}
