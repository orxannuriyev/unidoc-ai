import type { Metadata } from "next";
import { ReportingCenter } from "@/components/reports/ReportingCenter";

export const metadata: Metadata = { title: "Reporting Center" };

export default function ReportsPage() {
  return <ReportingCenter />;
}
