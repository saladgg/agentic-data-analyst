import type { Metadata } from "next";
import { notFound } from "next/navigation";
import { Investigation } from "@/components/investigation";

export const metadata: Metadata = { title: "Investigation" };

export default async function Page({ params }: PageProps<"/investigations/[id]">) {
  const { id } = await params;
  if (!/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(id)) notFound();
  return <Investigation id={id} />;
}
