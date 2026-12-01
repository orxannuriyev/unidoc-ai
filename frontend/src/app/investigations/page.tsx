import type { Metadata } from "next";
import { InvestigationList } from "@/components/investigation/InvestigationList";

export const metadata: Metadata = { title: "Investigations" };

export default function InvestigationsPage() {
  return <InvestigationList />;
}
