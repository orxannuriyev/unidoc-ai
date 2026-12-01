import type { Metadata } from "next";
import { Suspense } from "react";
import { EvidenceExplorer } from "@/components/evidence-explorer/EvidenceExplorer";

export const metadata: Metadata = { title: "Evidence Explorer" };

export default function EvidencePage() {
  return (
    <Suspense>
      <EvidenceExplorer />
    </Suspense>
  );
}
