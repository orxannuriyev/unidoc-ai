import type { Metadata } from "next";
import { SearchHome } from "@/components/search/SearchHome";

export const metadata: Metadata = { title: "UniDocAI — Disconnected data. Connected intelligence." };

export default function HomePage() {
  return <SearchHome />;
}
