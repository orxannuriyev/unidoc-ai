import type { Metadata, Viewport } from "next";
import { Archivo, IBM_Plex_Mono, Inter } from "next/font/google";
import { AppShell } from "@/components/shell/AppShell";
import { PREFS_BOOT_SCRIPT } from "@/components/shell/Preferences";
import "./globals.css";

// DESIGN §6.5 / §14: Archivo (variable, width axis) for everything; Plex Mono only for machine strings.
const archivo = Archivo({ subsets: ["latin", "latin-ext"], axes: ["wdth"], variable: "--font-archivo", display: "swap" });
const inter = Inter({ subsets: ["latin", "latin-ext"], variable: "--font-inter", display: "swap" });
const plexMono = IBM_Plex_Mono({ subsets: ["latin", "latin-ext"], weight: ["400", "500"], variable: "--font-plex-mono", display: "swap" });

export const metadata: Metadata = {
  title: { default: "NexusFactory AI", template: "%s — NexusFactory AI" },
  description: "Industrial intelligence: evidence-graded answers, investigations and impact analysis over your plant data.",
};

export const viewport: Viewport = {
  width: "device-width",
  initialScale: 1,
  themeColor: [
    { media: "(prefers-color-scheme: light)", color: "#F6F7F9" },
    { media: "(prefers-color-scheme: dark)", color: "#151817" },
  ],
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return (
    <html lang="en" className={`${archivo.variable} ${inter.variable} ${plexMono.variable}`} suppressHydrationWarning>
      <head>
        {/* Applies stored theme + density before first paint (no flash). Wrapped in try/catch inside. */}
        <script dangerouslySetInnerHTML={{ __html: PREFS_BOOT_SCRIPT }} />
        {/* Switzer (Fontshare, free licence) for headings and UI; Inter is the fallback */}
        <link rel="preconnect" href="https://api.fontshare.com" />
        { }
        <link rel="stylesheet" href="https://api.fontshare.com/v2/css?f[]=switzer@400,500,600,700,400i,500i&display=swap" />
      </head>
      <body>
        <AppShell>{children}</AppShell>
      </body>
    </html>
  );
}
