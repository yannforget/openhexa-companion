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
