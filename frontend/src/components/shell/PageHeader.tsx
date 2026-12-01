/**
 * Page header for module views: title-page heading, the module's job in one line, optional actions.
 * Sits flush on the surface with a 1 px rule below (no hero, no eyebrow labels).
 */
import type { ReactNode } from "react";
import { cn } from "@/lib/cn";

export function PageHeader({ title, description, actions, className }: { title: ReactNode; description?: ReactNode; actions?: ReactNode; className?: string }) {
  return (
    <div className={cn("nx-anim flex flex-wrap items-end justify-between gap-3 px-4 md:px-6 pt-7 pb-2", className)}>
      <div className="min-w-0">
        <h1 className="text-title-page text-primary">{title}</h1>
        {description ? <p className="text-body-long text-secondary mt-1.5 max-w-[75ch]">{description}</p> : null}
      </div>
      {actions ? <div className="flex items-center gap-2">{actions}</div> : null}
    </div>
  );
}
