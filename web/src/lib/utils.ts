import { clsx, type ClassValue } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

// The theme's own type steps (globals.css): without this, tailwind-merge reads text-meta as a colour and drops it.
const twMerge = extendTailwindMerge({ extend: { theme: { text: ["meta", "section", "key"] } } });
export const cn = (...inputs: ClassValue[]) => twMerge(clsx(inputs));

const num = new Intl.NumberFormat("en-GB");
export const fmtInt = (n: number) => num.format(n);

export function fmtBytes(b: number): string {
  if (b < 1024) return `${b} B`;
  if (b < 1024 ** 2) return `${(b / 1024).toFixed(0)} KB`;
  if (b < 1024 ** 3) return `${(b / 1024 ** 2).toFixed(1)} MB`;
  return `${(b / 1024 ** 3).toFixed(2)} GB`;
}

export function fmtDuration(ms: number | null): string {
  if (ms === null) return "";
  if (ms < 1000) return `${ms} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(1)} s`;
  const s = Math.round(ms / 1000);
  return `${Math.floor(s / 60)} min ${s % 60} s`;
}

const dateTime = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
const time = new Intl.DateTimeFormat("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" });
export const fmtDateTime = (iso: string) => dateTime.format(new Date(iso));
export const fmtTime = (iso: string) => time.format(new Date(iso));
// Calendar dates (YYYY-MM-DD) carry no time zone, so format them in UTC: never a day early.
const day = new Intl.DateTimeFormat("en-GB", { day: "numeric", month: "short", year: "numeric", timeZone: "UTC" });
export const fmtDate = (ymd: string) => (/^\d{4}-\d{2}-\d{2}$/.test(ymd) ? day.format(new Date(`${ymd}T00:00:00Z`)) : ymd);

export const KIND_LABELS = { pdf: "PDF", image: "Image", xlsx: "XLSX", xls: "XLS", csv: "CSV" } as const;

/** US dollars as the API sends them (a decimal string, never rounded): "0.004210" → "US$0.004210". */
export const fmtUsd = (s: string) => `US$${s}`;

/** "3 hours ago" style age, for queues and backlogs. */
export function fmtAge(iso: string, now = Date.now()): string {
  const min = Math.max(0, Math.round((now - Date.parse(iso)) / 60_000));
  if (min < 1) return "just now";
  if (min < 60) return `${min} min ago`;
  const h = Math.round(min / 60);
  if (h < 48) return `${h} ${h === 1 ? "hour" : "hours"} ago`;
  return `${Math.round(h / 24)} days ago`;
}
