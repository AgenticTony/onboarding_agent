/**
 * Compose class names, letting later Tailwind utilities win.
 *
 * `clsx` handles conditional inputs; `tailwind-merge` removes conflicting
 * utilities so a consumer's `className` overrides the primitive's default.
 */
import { clsx, type ClassValue } from "clsx";
import { twMerge } from "tailwind-merge";

export function cn(...inputs: ClassValue[]): string {
  return twMerge(clsx(inputs));
}
