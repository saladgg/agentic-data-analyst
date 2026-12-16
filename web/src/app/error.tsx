"use client";

export default function PageError({ reset }: { reset: () => void }) {
  return (
    <div role="alert" className="space-y-4">
      <h1 className="text-2xl font-semibold">This page stopped working</h1>
      <button type="button" className="button" onClick={reset}>
        Load it again
      </button>
    </div>
  );
}
