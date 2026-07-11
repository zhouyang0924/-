export function cls(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(" ");
}

/**
 * Normalise an LLM-emitted optional string field:
 *   - convert nullish / non-string values to ""
 *   - strip whitespace
 *   - treat the explicit Chinese sentinel "未明确" as empty
 *
 * Used everywhere a paper_overview / abstract / methods field is rendered;
 * the analyzer prompts deliberately emit "未明确" instead of dropping
 * fields so the schema is stable, but UI should treat it as absence.
 */
export function cleanText(s: unknown): string {
  const v = (s ?? "").toString().trim();
  return v && v !== "未明确" ? v : "";
}

/** Best-effort error → human string. Lets call sites write
 *  ``catch (e) { setError(errMsg(e) || "fallback") }`` without the usual
 *  ``e: any`` cast, while still surfacing useful messages from `Error`,
 *  fetch responses with `detail`, etc. */
export function errMsg(e: unknown): string {
  if (!e) return "";
  if (e instanceof Error) return e.message || "";
  if (typeof e === "string") return e;
  if (typeof e === "object") {
    const m = (e as { message?: unknown }).message;
    if (typeof m === "string") return m;
  }
  return String(e);
}

export function formatDate(iso: string): string {
  try {
    const d = new Date(iso);
    return d.toLocaleString("zh-CN", { hour12: false });
  } catch {
    return iso;
  }
}

export function downloadCSV(filename: string, rows: Record<string, string>[]): void {
  if (rows.length === 0) return;
  const headers = Object.keys(rows[0]);
  const escape = (v: string) =>
    `"${String(v ?? "").replace(/"/g, '""').replace(/\r?\n/g, " ")}"`;
  const csv = [
    headers.join(","),
    ...rows.map((r) => headers.map((h) => escape(r[h] ?? "")).join(",")),
  ].join("\n");
  downloadBlob(filename, "\uFEFF" + csv, "text/csv;charset=utf-8");
}

export function downloadText(filename: string, text: string): void {
  downloadBlob(filename, text, "text/plain;charset=utf-8");
}

export function downloadBlob(filename: string, body: string, mime: string): void {
  const blob = new Blob([body], { type: mime });
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = filename;
  a.click();
  URL.revokeObjectURL(url);
}

/** Escape regex meta chars in a user-typed search string. */
export function escapeRegExp(str: string): string {
  return str.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/** Smooth scroll to an element by DOM id within a scroll container. */
export function scrollToId(id: string): void {
  const el = document.getElementById(id);
  if (el) el.scrollIntoView({ behavior: "smooth", block: "start" });
}

/** Format a number of characters into a friendly count string. */
export function fmtCount(n: number): string {
  if (n < 1000) return `${n}`;
  if (n < 10000) return `${(n / 1000).toFixed(1)}K`;
  return `${Math.round(n / 1000)}K`;
}
