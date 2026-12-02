"use client";

import Link from "next/link";
import { useAnswer } from "@/lib/api/hooks";
import { QueryState } from "@/components/ui/States";
import { Icon } from "@/components/ui/Icon";
import { useTx } from "@/lib/i18n";
import { CaseBoard } from "./CaseBoard";
import { LivingAnswerBanner } from "./LivingAnswer";

export function InvestigationView({ answerId }: { answerId: string }) {
  const tx = useTx();
  const q = useAnswer(answerId);
  return (
    <div className="flex min-h-0 flex-col">
      <nav className="mx-4 mt-4 flex items-center gap-1.5 text-[13.5px] text-secondary md:mx-6">
        <Link href="/investigations" className="inline-flex items-center gap-1 hover:text-accent-fg"><Icon name="arrowLeft" size={14} />{tx("Saved answers", "Saxlanılan cavablar")}</Link>
      </nav>
      <LivingAnswerBanner answerId={answerId} />
      <QueryState query={q}>{(a) => <CaseBoard answer={a} />}</QueryState>
    </div>
  );
}
