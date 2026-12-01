import type { Metadata } from "next";
import { Suspense } from "react";
import { CopilotWorkspace } from "@/components/copilot/CopilotWorkspace";

export const metadata: Metadata = { title: "AI Copilot" };

export default function CopilotPage() {
  return (
    <Suspense>
      <CopilotWorkspace />
    </Suspense>
  );
}
