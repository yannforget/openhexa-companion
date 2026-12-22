import { type ClassValue, clsx } from "clsx";
import { twMerge } from "tailwind-merge";

/** Storage of hosted OpenHEXA. The API doesn't say which host other instances use. */
export const DEFAULT_STORAGE_HOST = "storage.googleapis.com";

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** Return the slug from a workspace slug or a pasted OpenHEXA workspace address. */
export function parseWorkspaceSlug(value: string): string {
  const match = value.match(/\/workspaces\/([^/?#\s]+)/);
  return match ? match[1] : value.trim();
}

/** Ref callback moving focus to an element that appears after an action. */
export function focusOnMount(element: HTMLElement | null) {
  element?.focus();
}

/** Format a past date for display, such as "today" or "20 Dec 2026". */
export function formatDate(iso: string): string {
  const date = new Date(iso);
  const yesterday = new Date();
  yesterday.setDate(yesterday.getDate() - 1);
  if (date.toDateString() === new Date().toDateString()) return "today";
  if (date.toDateString() === yesterday.toDateString()) return "yesterday";
  return date.toLocaleDateString("en-GB", { day: "numeric", month: "short", year: "numeric" });
}

/** Format the time left before a date, such as "in 1 h 25 min". */
export function formatExpiry(iso: string): string {
  const minutes = Math.round((Date.parse(iso) - Date.now()) / 60_000);
  if (minutes < 1) return "in less than a minute";
  if (minutes < 60) return `in ${minutes} min`;
  const rest = minutes % 60;
  return `in ${Math.floor(minutes / 60)} h${rest ? ` ${rest} min` : ""}`;
}
