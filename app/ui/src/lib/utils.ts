import { type ClassValue, clsx } from "clsx";
import { extendTailwindMerge } from "tailwind-merge";

// `text-md` (15 px, theme/globals.css) is a font size, not a colour: tell tailwind-merge so it is not
// dropped next to a `text-<colour>` class.
const twMerge = extendTailwindMerge({ extend: { theme: { text: ["md"] } } });

/** Compose Tailwind classes; later classes win over conflicting earlier ones (§9.1). */
export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs));
}

/** Text link (§18.9): primary colour, underline on hover. */
export const linkClass = "text-primary underline-offset-4 hover:underline focus-visible:underline focus-visible:outline-none";
