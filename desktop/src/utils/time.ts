function pad2(n: number): string {
  return String(n).padStart(2, "0");
}

function parseIso(iso: string | null | undefined): Date | null {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return d;
}

/** Formats an ISO timestamp as local "MM-DD HH:mm" (24h). */
export function formatLocalDateTime(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = parseIso(iso);
  if (!d) return iso.slice(5, 16).replace("T", " ");
  return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())} ${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

/** Formats an ISO timestamp as local "MM-DD". */
export function formatLocalMonthDay(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = parseIso(iso);
  if (!d) return iso.slice(5, 10);
  return `${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

/** Formats an ISO timestamp as local "YYYY-MM-DD". */
export function formatLocalDate(iso: string | null | undefined): string {
  if (!iso) return "";
  const d = parseIso(iso);
  if (!d) return iso.slice(0, 10);
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}
