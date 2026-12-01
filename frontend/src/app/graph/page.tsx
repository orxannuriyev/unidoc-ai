import type { Metadata } from "next";
import { GraphExplorer } from "@/components/graph/GraphExplorer";

export const metadata: Metadata = { title: "Knowledge Graph" };

export default function GraphPage() {
  return <GraphExplorer />;
}
