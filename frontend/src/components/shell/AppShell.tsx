"use client";
/**
 * App shell (DESIGN §7.2): rail + context bar + module content (panes edge to edge) + global evidence drawer.
 * Providers: React Query, preferences, time window, evidence, toasts.
 */
import { useCallback, useState, type ReactNode } from "react";
import { usePathname } from "next/navigation";
import { cn } from "@/lib/cn";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { isApiError } from "@/lib/api/client";
import { ToastProvider } from "@/components/ui/Toast";
import { EvidenceProvider } from "@/components/evidence/EvidenceContext";
import { EvidenceDrawer } from "@/components/evidence/EvidenceDrawer";
import { PreferencesProvider } from "./Preferences";
import { TimeWindowProvider } from "./TimeWindow";
import { TopNav } from "./TopNav";
import { CommandPalette } from "./CommandPalette";
import { ShortcutSheet, useGlobalShortcuts } from "./Shortcuts";

function makeQueryClient() {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 30_000,
        refetchOnWindowFocus: false,
        // Do not hammer an unreachable backend or retry real 4xx answers.
        retry: (count, err) => {
          if (isApiError(err) && (err.kind === "http" || err.kind === "abort" || err.kind === "parse")) return false;
          return count < 1;
        },
      },
      mutations: { retry: false },
    },
  });
}

export function Providers({ children }: { children: ReactNode }) {
  const [client] = useState(makeQueryClient);
  return (
    <QueryClientProvider client={client}>
      <PreferencesProvider>
        <TimeWindowProvider>
          <EvidenceProvider>
            <ToastProvider>{children}</ToastProvider>
          </EvidenceProvider>
        </TimeWindowProvider>
      </PreferencesProvider>
    </QueryClientProvider>
  );
}

function Frame({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [paletteOpen, setPaletteOpen] = useState(false);
  const [sheetOpen, setSheetOpen] = useState(false);
  const openPalette = useCallback(() => setPaletteOpen(true), []);
  const openSheet = useCallback(() => setSheetOpen(true), []);
  useGlobalShortcuts({ openPalette, openSheet });

  return (
    <div className="flex h-dvh min-h-0 overflow-hidden">
      <a href="#main" className="sr-only focus:not-sr-only focus:absolute focus:z-50 focus:top-2 focus:left-2 focus:bg-raised focus:px-3 focus:py-2 focus:rounded-xs focus:shadow-e1">
        Skip to content
      </a>
      <div className="flex flex-col flex-1 min-w-0 min-h-0">
        <TopNav />
        <main id="main" tabIndex={-1} className="flex-1 min-h-0 overflow-auto outline-none">
          {/* keyed by route: every page change replays a short fade/slide-in */}
          <div key={pathname} className={cn("nx-page min-h-full", pathname !== "/" && !pathname.startsWith("/copilot") && "nx-container")}>{children}</div>
        </main>
      </div>
      <EvidenceDrawer />
      <CommandPalette open={paletteOpen} onClose={() => setPaletteOpen(false)} onShowShortcuts={openSheet} />
      <ShortcutSheet open={sheetOpen} onClose={() => setSheetOpen(false)} />
    </div>
  );
}

export function AppShell({ children }: { children: ReactNode }) {
  return (
    <Providers>
      <Frame>{children}</Frame>
    </Providers>
  );
}
