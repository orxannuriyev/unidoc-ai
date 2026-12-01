import type { Metadata } from "next";
import { SearchHome } from "@/components/search/SearchHome";

export const metadata: Metadata = { title: "NexusFactory AI" };

export default function HomePage() {
  return <SearchHome />;
}
