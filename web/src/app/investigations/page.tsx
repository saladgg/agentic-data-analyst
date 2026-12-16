import type { Metadata } from "next";
import { Suspense } from "react";
import { Investigations } from "@/components/investigations";

export const metadata: Metadata = { title: "Investigate" };

export default function Page() {
  return (
    <Suspense>
      <Investigations />
    </Suspense>
  );
}
