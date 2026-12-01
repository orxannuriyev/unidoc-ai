import type { Metadata, Viewport } from "next";
import { Archivo, IBM_Plex_Mono } from "next/font/google";
import { AppShell } from "@/components/shell/AppShell";
import { PREFS_BOOT_SCRIPT } from "@/components/shell/Preferences";
import "./globals.css";

// DESIGN §6.5 / §14: Archivo (variable, width axis) for everything; Plex Mono only for machine strings.
const archivo = Archivo({ subsets: ["latin", "latin-ext"], axes: ["wdth"], variable: "--font-archivo", display: "swap" });
const plexMono = IBM_Plex_Mono({ subsets: ["latin", "latin-ext"], weight: ["400", "500"], variable: "--font-plex-mono", display: "swap" });

export const metadata: Metadata = {
  title: { default: "NexusFactory AI", template: "%s — NexusFactory AI" },
  description: "Industrial intelligence: evidence-graded answers, investigations and impact analysis over your plant data.",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#E7E9E6" },
    { media: "(prefers-color-scheme: dark)", color: "#151817" },
  ],
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${archivo.variable} ${plexMono.variable}`} suppressHydrationWarning>
      <head>
        {/* Applies stored theme + density before first paint (no flash). Wrapped in try/catch inside. */}
        <script dangerouslySetInnerHTML={{ __html: PREFS_BOOT_SCRIPT }} />
      </head>
      <body>
        <AppShell>{children}</AppShell>
      </body>
    </html>
  );
}
