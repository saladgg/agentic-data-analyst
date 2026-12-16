"use client";

import Link from "next/link";
import { usePathname } from "next/navigation";

const PAGES = [
  { href: "/", name: "Ask" },
  { href: "/investigations", name: "Investigate" },
] as const;

export function Nav() {
  const path = usePathname();
  return (
    <nav aria-label="Main" className="flex gap-6">
      {PAGES.map(({ href, name }) => {
        const here = href === "/" ? path === "/" : path.startsWith(href);
        return (
          <Link
            key={href}
            href={href}
            aria-current={here ? "page" : undefined}
            className="border-b-2 border-transparent py-2 forced-colors:border-[Canvas] forced-colors:aria-[current=page]:border-[CanvasText] font-medium text-muted hover:text-ink aria-[current=page]:border-plum aria-[current=page]:text-ink"
          >
            {name}
          </Link>
        );
      })}
    </nav>
  );
}
