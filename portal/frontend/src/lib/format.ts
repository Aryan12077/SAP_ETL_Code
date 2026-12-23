export function fmtDateTime(iso?: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleString(undefined, { day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit" });
}

export function fmtRelative(iso?: string | null): string {
  if (!iso) return "—";
  const s = (Date.now() - Date.parse(iso)) / 1000;
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return `${Math.floor(s / 86400)} d ago`;
}

export function fmtDuration(ms?: number | null): string {
  if (ms === null || ms === undefined) return "—";
  const s = Math.round(ms / 1000);
  if (s < 60) return `${s}s`;
  const m = Math.floor(s / 60);
  if (m < 60) return `${m}m ${s % 60}s`;
  return `${Math.floor(m / 60)}h ${m % 60}m`;
}

export function fmtNum(n?: number | null): string {
  return n === null || n === undefined ? "—" : n.toLocaleString();
}

/** How a run was started, for lists and the run header. */
export function triggerLabel(e: { trigger: string; load?: { requested?: string } | null }): string {
  if (e.trigger === "transform") return "transformations only";
  if (e.trigger === "schedule") return e.load?.requested === "full" ? "scheduled · full reload" : "scheduled";
  if (e.load?.requested === "full") return `${e.trigger} · full reload`;
  return e.trigger;
}

export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

/** "Daily at 02:00 IST" — same wording as the backend scheduler. */
export function describeSchedule(s: { frequency: string; time: string; weekday?: number; dayOfMonth?: number; paused?: boolean } | undefined): string {
  if (!s || s.frequency === "manual") return "Manual runs only";
  const [h = "02", m = "00"] = (s.time || "02:00").split(":");
  const t = `${h.padStart(2, "0")}:${m.padStart(2, "0")}`;
  const text = s.frequency === "hourly" ? `Every hour at :${m.padStart(2, "0")}`
    : s.frequency === "daily" ? `Daily at ${t}`
    : s.frequency === "weekly" ? `Every ${WEEKDAYS[s.weekday ?? 0]} at ${t}`
    : `Monthly on day ${s.dayOfMonth ?? 1} at ${t}`;
  return `${text} IST${s.paused ? " (paused)" : ""}`;
}

/** An ISO time with offset shown in IST, e.g. "16 Dec 2026, 02:00". */
export function fmtIst(iso: string | null | undefined): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("en-GB", { timeZone: "Asia/Kolkata", day: "2-digit", month: "short", year: "numeric", hour: "2-digit", minute: "2-digit", hour12: false });
}
