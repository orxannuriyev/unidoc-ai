/**
 * Small monochrome icon set drawn for this product (no icon library: keeps the bundle and disk small).
 * 20×20 grid, 1.5 px stroke, square caps — matches the square structure of the UI (DESIGN §6.6).
 * Icons are decorative by default (aria-hidden); pass `title` when an icon is the only label.
 */
import type { SVGProps } from "react";

const PATHS = {
  // modules
  command: "M3 4h14v12H3zM3 9h14M8 9v7M6 6.5h.01M9 6.5h.01",
  copilot: "M4 4h12v9H9l-4 3v-3H4zM7 7.5h6M7 10h4",
  data: "M4 5c0-1.1 2.7-2 6-2s6 .9 6 2-2.7 2-6 2-6-.9-6-2zM4 5v10c0 1.1 2.7 2 6 2s6-.9 6-2V5M4 10c0 1.1 2.7 2 6 2s6-.9 6-2",
  graph: "M5 5h3v3H5zM12 3h3v3h-3zM12 12h3v3h-3zM4 13h3v3H4zM8 6.5l4-2M8 7l4 5.5M6.5 8v5",
  investigation: "M3 3h9v14H3zM12 6h5v11h-5M5.5 7h4M5.5 10h4M5.5 13h2",
  evidence: "M8.5 3.5a5 5 0 1 0 0 10 5 5 0 0 0 0-10zM12.2 12.2 17 17M6.5 8.5h4",
  risk: "M10 3 18 17H2zM10 8v4.5M10 14.5v.01",
  simulate: "M4 5h12M4 10h12M4 15h12M7 3.5v3M13 8.5v3M9 13.5v3",
  reports: "M5 2.5h7l3 3v12H5zM12 2.5v3h3M7.5 9.5h5M7.5 12h5M7.5 14.5h3",
  // utility
  search: "M8.5 3.5a5 5 0 1 0 0 10 5 5 0 0 0 0-10zM12.2 12.2 16.5 16.5",
  close: "M5 5l10 10M15 5 5 15",
  chevronDown: "M5.5 8 10 12.5 14.5 8",
  chevronRight: "M8 5.5 12.5 10 8 14.5",
  chevronLeft: "M12 5.5 7.5 10 12 14.5",
  sun: "M10 6.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7zM10 2.5v1.5M10 16v1.5M2.5 10H4M16 10h1.5M4.7 4.7l1 1M14.3 14.3l1 1M4.7 15.3l1-1M14.3 5.7l1-1",
  moon: "M15.5 12.5A6.5 6.5 0 0 1 7.5 4.5a6.5 6.5 0 1 0 8 8z",
  monitor: "M3 4h14v9H3zM7.5 16.5h5M10 13v3.5",
  copy: "M7 7h9v9H7zM4 13V4h9",
  external: "M11 3.5h5.5V9M16.5 3.5 9.5 10.5M14 12v4.5H3.5V6H8",
  menu: "M3.5 6h13M3.5 10h13M3.5 14h13",
  pin: "M7 3h6l-1 5 3 3H5l3-3zM10 11v6",
  sort: "M7 4v12M4.5 13.5 7 16l2.5-2.5M13 16V4M10.5 6.5 13 4l2.5 2.5",
  sortAsc: "M10 15V5M6 9l4-4 4 4",
  sortDesc: "M10 5v10M6 11l4 4 4-4",
  upload: "M10 13V3.5M6 7.5l4-4 4 4M3.5 13v3.5h13V13",
  download: "M10 3.5V13M6 9l4 4 4-4M3.5 13v3.5h13V13",
  refresh: "M16 10a6 6 0 1 1-1.8-4.3M16 3.5v3.5h-3.5",
  play: "M6 4v12l10-6z",
  stop: "M5 5h10v10H5z",
  info: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM10 9v4.5M10 6.5v.01",
  keyboard: "M2.5 5.5h15v9h-15zM5 8.5h.01M8 8.5h.01M11 8.5h.01M14 8.5h.01M6 11.5h8",
  table: "M3 4h14v12H3zM3 8h14M3 12h14M8 4v12",
  chart: "M3.5 3.5v13h13M6.5 13l3-4 3 2 4-5.5",
  // evidence kinds
  record: "M3 5h14v10H3zM3 8.5h14M7 5v10",
  sql: "M4 4.5c0-.8 2.7-1.5 6-1.5s6 .7 6 1.5v11c0 .8-2.7 1.5-6 1.5s-6-.7-6-1.5zM4 4.5c0 .8 2.7 1.5 6 1.5s6-.7 6-1.5",
  document: "M5 2.5h7l3 3v12H5zM12 2.5v3h3",
  computation: "M4 4h12v12H4zM7 7.5h6M10 4.5v6M7 13h6",
  edge: "M4.5 4.5h3v3h-3zM12.5 12.5h3v3h-3zM7.5 7.5l5 5",
} as const;

export type IconName = keyof typeof PATHS;

export interface IconProps extends Omit<SVGProps<SVGSVGElement>, "name"> {
  name: IconName;
  size?: number;
  title?: string;
}

export function Icon({ name, size = 20, title, strokeWidth = 1.5, ...rest }: IconProps) {
  return (
    <svg
      width={size}
      height={size}
      viewBox="0 0 20 20"
      fill="none"
      stroke="currentColor"
      strokeWidth={strokeWidth}
      strokeLinecap="square"
      strokeLinejoin="miter"
      aria-hidden={title ? undefined : true}
      role={title ? "img" : undefined}
      focusable="false"
      {...rest}
    >
      {title ? <title>{title}</title> : null}
      <path d={PATHS[name]} />
    </svg>
  );
}
