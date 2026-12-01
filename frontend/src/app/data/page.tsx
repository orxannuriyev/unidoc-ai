import type { Metadata } from "next";
import { DataHub } from "@/components/data/DataHub";

export const metadata: Metadata = { title: "Data Hub" };

export default function DataPage() {
  return <DataHub />;
}
