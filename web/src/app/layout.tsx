import type { Metadata } from "next";
import { cookies, headers } from "next/headers";
import type { ReactNode } from "react";
import { Nav } from "@/components/nav";
import { Providers } from "@/components/providers";
import { getConfig } from "@/server/config";
import { readSession, sessionCookie } from "@/server/session";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "Analyst", template: "%s | Analyst" },
  description: "Ask questions of your data, and see where each number comes from.",
};

export default async function Layout({ children }: { children: ReactNode }) {
  // Rendered per request: the CSP's nonce (proxy.ts) is different each time.
  await headers();
  const session = await readSession((await cookies()).get(sessionCookie())?.value);
  return (
    <html lang="en">
      <body>
        <a
          href="#main"
          className="sr-only focus:not-sr-only focus:absolute focus:z-30 focus:bg-page focus:p-3"
        >
          Skip to the content
        </a>
        <header className="border-b border-line">
          <div className="mx-auto flex max-w-6xl flex-wrap items-center gap-x-10 gap-y-1 px-5 py-2">
            <p className="text-lg font-bold">Analyst</p>
            {session && <Nav />}
            {session && getConfig().oidc && (
              <form
                action="/auth/logout"
                method="post"
                className="ml-auto flex items-center gap-4"
              >
                <span className="text-muted">{session.name}</span>
                <button type="submit" className="link">
                  Sign out
                </button>
              </form>
            )}
          </div>
        </header>
        <main id="main" className="mx-auto max-w-6xl px-5 py-10">
          <Providers>{children}</Providers>
        </main>
      </body>
    </html>
  );
}
