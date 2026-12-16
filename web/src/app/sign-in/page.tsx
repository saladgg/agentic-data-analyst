import type { Metadata } from "next";
import { localPath } from "@/server/session";

export const metadata: Metadata = { title: "Sign in" };

const PROBLEMS: Record<string, string> = {
  failed: "Signing in didn’t work. Try again.",
  unavailable: "The sign-in service isn’t answering. Try again in a moment.",
};

export default async function Page({ searchParams }: PageProps<"/sign-in">) {
  const { next, problem } = await searchParams;
  const target = localPath(typeof next === "string" ? next : null);
  const message = typeof problem === "string" ? PROBLEMS[problem] : undefined;
  return (
    <div className="max-w-md space-y-5">
      <h1 className="text-2xl font-semibold">Sign in to ask questions of your data</h1>
      {message && (
        <p role="alert" className="border-l-4 border-bad bg-mist px-4 py-3">
          {message}
        </p>
      )}
      {/* A plain link: it leaves the app. */}
      <a
        className="button button-main"
        href={`/auth/login?next=${encodeURIComponent(target)}`}
      >
        Sign in
      </a>
    </div>
  );
}
