"use client";

import Link from "next/link";
import { useRouter } from "next/navigation";
import { useAnswer, useStatus } from "@/lib/api/hooks";
import { QueryState, StaleBanner } from "@/components/ui/States";
import { CaseBoard } from "./CaseBoard";

export function InvestigationView({ answerId }: { answerId: string }) {
  const q = useAnswer(answerId);
  const router = useRouter();
  const status = useStatus();
  const current = (status.data as { warehouse?: { version?: string | null } } | undefined)?.warehouse?.version ?? null;
  return (
    <div className="flex min-h-0 flex-col">
      <nav className="border-b border-line px-4 py-1.5 text-meta text-secondary">
        <Link href="/investigations" className="underline">Investigations</Link> › {answerId}
      </nav>
      <QueryState query={q}>
        {(a) => (
          <>
            {a.warehouse_version && current && a.warehouse_version !== current && (
              <StaleBanner
                shownVersion={a.warehouse_version}
                currentVersion={current}
                onRerun={() => router.push(`/copilot?q=${encodeURIComponent(a.question)}&run=1`)}
              />
            )}
            <CaseBoard answer={a} />
          </>
        )}
      </QueryState>
    </div>
  );
}
