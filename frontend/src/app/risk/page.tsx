import type { Metadata } from "next";
import { RiskWorkspace } from "@/components/risk/RiskWorkspace";

export const metadata: Metadata = { title: "Risk & Predictive" };

export default function RiskPage() {
  return <RiskWorkspace />;
}
