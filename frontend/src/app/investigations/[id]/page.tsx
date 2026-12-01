import type { Metadata } from "next";
import { InvestigationView } from "@/components/investigation/InvestigationView";

export const metadata: Metadata = { title: "Case Board" };

export default async function CaseBoardPage({ params }: { params: Promise<{ id: string }> }) {
  const { id } = await params;
  return <InvestigationView answerId={id} />;
}
