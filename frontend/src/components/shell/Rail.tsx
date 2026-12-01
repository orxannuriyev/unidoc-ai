"use client";
/**
 * Navigation (theme v2): dark navy sidebar, five primary modules up front, the rest under "More tools".
 * Labels and one-line purposes come from i18n (AZ / EN). Collapsible to icons.
 */
import Link from "next/link";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/cn";
import { useStatus } from "@/lib/api/hooks";
import { useT, type I18nKey } from "@/lib/i18n";
import { Icon } from "@/components/ui/Icon";
import { CountBadge } from "@/components/ui/Badge";
import { MODULES, moduleForPath } from "./nav";
import { usePreferences } from "./Preferences";

const PRIMARY = ["command", "copilot", "risk", "simulate", "data"];
const MORE = ["investigations", "graph", "evidence", "reports"];

export function NavList({ onNavigate, expanded = true }: { onNavigate?: () => void; expanded?: boolean }) {
  const pathname = usePathname();
  const active = moduleForPath(pathname);
  const status = useStatus();
  const { t } = useT();
  const pending = status.data?.warehouse?.pending_aliases ?? 0;
  const groups: { title: I18nKey; ids: string[] }[] = [
    { title: "nav.group.main", ids: PRIMARY },
    { title: "nav.group.more", ids: MORE },
  ];
  return (
    <ul className="flex flex-col">
      {groups.map((g, gi) => (
        <li key={g.title} className={cn(gi > 0 && "mt-5")}>
          <p className={cn("nx-nav-group nx-rail-label px-5 pb-1.5 font-semibold", !expanded && "opacity-0")}>{t(g.title)}</p>
          <ul>
            {g.ids.map((id) => {
              const m = MODULES.find((x) => x.id === id);
              if (!m) return null;
              const current = active?.id === m.id;
              return (
                <li key={m.id}>
                  <Link
                    href={m.href}
                    onClick={onNavigate}
                    aria-current={current ? "page" : undefined}
                    className="nx-nav-item relative flex min-h-12 items-center gap-3 py-1.5 pr-3 text-body whitespace-nowrap"
                  >
                    <Icon name={m.icon} size={20} className="shrink-0" />
                    <span className={cn("nx-rail-label flex min-w-0 flex-col", !expanded && "opacity-0")}>
                      <span className={cn("truncate", current && "font-semibold")}>{t(`nav.${m.id}.label` as I18nKey)}</span>
                      <span className="nx-nav-job truncate text-meta">{t(`nav.${m.id}.job` as I18nKey)}</span>
                    </span>
                    {m.id === "data" && pending > 0 ? (
                      <span className="nx-rail-label ml-auto">
                        <CountBadge count={pending} label="items waiting for review" />
                      </span>
                    ) : null}
                  </Link>
                </li>
              );
            })}
          </ul>
        </li>
      ))}
    </ul>
  );
}

export function Rail() {
  const { railPinned, set } = usePreferences();
  const { t } = useT();
  return (
    <nav
      aria-label="Modules"
      data-print="hide"
      data-collapsed={!railPinned}
      className={cn(
        "nx-rail nx-sidebar group/rail relative z-10 hidden shrink-0 flex-col border-r md:flex",
        "transition-[width] duration-[var(--nx-dur-base)] ease-standard",
        railPinned ? "w-[264px]" : "w-16",
      )}
    >
      <div
        className={cn(
          "flex h-full flex-col",
          !railPinned &&
            "absolute inset-y-0 left-0 w-16 overflow-hidden border-r group-hover/rail:w-[264px] group-focus-within/rail:w-[264px] group-hover/rail:shadow-e2 transition-[width] duration-[var(--nx-dur-base)] ease-standard",
        )}
      >
        <div className="flex h-16 shrink-0 items-center pl-4">
          <span aria-hidden className="nx-brand-mark inline-flex size-9 items-center justify-center text-[15px] font-bold tracking-tight">NF</span>
          <span className="nx-rail-label ml-3 flex flex-col whitespace-nowrap">
            <span className="text-[16px] font-semibold text-white">NexusFactory</span>
            <span className="text-meta text-[var(--nx-navy-muted)]">Industrial AI</span>
          </span>
        </div>
        <div className="flex min-h-0 flex-1 flex-col overflow-x-hidden overflow-y-auto py-3">
          <NavList />
        </div>
        <button
          type="button"
          onClick={() => set({ railPinned: !railPinned })}
          aria-pressed={railPinned}
          className="flex h-11 shrink-0 items-center gap-3 border-t pl-5 pr-3 text-meta whitespace-nowrap"
        >
          <Icon name={railPinned ? "chevronLeft" : "pin"} size={18} className="shrink-0" />
          <span className="nx-rail-label">{railPinned ? t("nav.collapse") : t("nav.expand")}</span>
        </button>
      </div>
    </nav>
  );
}
