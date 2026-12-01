"use client";

import { useTx } from "@/lib/i18n";
/**
 * Global evidence drawer (DESIGN §7.2 entity inspector / §8.2 evidence drawer): right side, 420 px
 * (90 vw on small screens), radius 0, flat edge with a 1 px rule; elevation only below 1280 px where it overlays.
 * Esc closes and focus returns to the chip that opened it.
 */
import { useEffect, useRef } from "react";
import { IconButton } from "@/components/ui/Button";
import { useEvidence } from "./EvidenceContext";
import { EvidenceInspector } from "./EvidenceInspector";

export function EvidenceDrawer() {
  const tx = useTx();
  const { target, history, back, close } = useEvidence();
  const panel = useRef<HTMLElement>(null);

  useEffect(() => {
    if (!target) return;
    panel.current?.focus();
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape" && !(e.target as HTMLElement | null)?.closest("dialog")) {
        e.stopPropagation();
        close();
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, [target, close]);

  if (!target) return null;

  return (
    <aside
      ref={panel}
      tabIndex={-1}
      role="complementary"
      aria-label="Evidence inspector"
      data-print="hide"
      className="fixed top-0 right-0 bottom-0 z-20 w-[min(420px,90vw)] flex flex-col bg-surface border-l border-line-strong shadow-e2 xl:shadow-none outline-none"
    >
      <div className="flex items-center gap-1 h-10 px-2 border-b border-line shrink-0">
        {history.length ? <IconButton icon="chevronLeft" label="Back to previous evidence" size="sm" onClick={back} /> : null}
        <h2 className="text-title-pane flex-1 px-1">{tx("Evidence", "Sübut")}</h2>
        <IconButton icon="close" label="Close evidence (Esc)" size="sm" onClick={close} />
      </div>
      <div className="min-h-0 flex-1 overflow-y-auto overscroll-contain">
        <EvidenceInspector key={JSON.stringify(target.type === "ref" ? target.ref.id + target.ref.title : target)} target={target} />
      </div>
    </aside>
  );
}
