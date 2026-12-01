import type { Metadata } from "next";
import { SimulatorWorkspace } from "@/components/simulate/SimulatorWorkspace";

export const metadata: Metadata = { title: "What-if Simulator" };

export default function SimulatePage() {
  return <SimulatorWorkspace />;
}
