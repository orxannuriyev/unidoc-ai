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
  // product icons (round caps)
  check: "M4.5 10.5l3.5 3.5 7.5-8",
  plus: "M10 4v12M4 10h12",
  filter: "M3.5 5h13l-5 6v4.5l-3 1.5V11z",
  checkCircle: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM7 10.2l2 2 4-4.4",
  alertCircle: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM10 6.5v4M10 13.5v.01",
  help: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM8 8a2 2 0 1 1 2.8 1.8c-.5.3-.8.7-.8 1.2v.5M10 14v.01",
  xCircle: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM7.5 7.5l5 5M12.5 7.5l-5 5",
  folder: "M2.5 5.5a1 1 0 0 1 1-1h4l1.5 2h7.5a1 1 0 0 1 1 1V15a1 1 0 0 1-1 1h-13a1 1 0 0 1-1-1z",
  fileSheet: "M5 2.5h7l3 3v12H5zM12 2.5v3h3M7.5 9.5h5v5h-5zM7.5 12h5M10 9.5v5",
  fileCode: "M5 2.5h7l3 3v12H5zM12 2.5v3h3M8.5 10 7 11.75 8.5 13.5M11.5 10l1.5 1.75-1.5 1.75",
  fileText: "M5 2.5h7l3 3v12H5zM12 2.5v3h3M7.5 10h5M7.5 12.5h5M7.5 15h3",
  layers: "M10 3 17.5 7 10 11 2.5 7zM2.5 10.5 10 14.5l7.5-4M2.5 13.5 10 17.5l7.5-4",
  rows: "M7.5 3.5 6 16.5M14 3.5l-1.5 13M3.5 7.5h13M3 12.5h13",
  shield: "M10 2.5 16 5v5c0 3.5-2.6 6.2-6 7.5-3.4-1.3-6-4-6-7.5V5zM7.2 10l2 2 3.8-4",
  link: "M8.5 11.5a3 3 0 0 0 4.2 0l2.6-2.6a3 3 0 0 0-4.2-4.2l-.9.9M11.5 8.5a3 3 0 0 0-4.2 0l-2.6 2.6a3 3 0 0 0 4.2 4.2l.9-.9",
  compass: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM12.8 7.2l-1.6 4-4 1.6 1.6-4z",
  factory: "M2.5 17V9l4.5 3V9l4.5 3V4.5h4V17zM2.5 17h15M14 7.5h.01",
  route: "M5 3.5a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3zM15 13.5a1.5 1.5 0 1 0 0 3 1.5 1.5 0 0 0 0-3zM6.5 5h6a2.75 2.75 0 0 1 0 5.5h-5a2.75 2.75 0 0 0 0 5.5h6",
  cog: "M10 5a5 5 0 1 0 0 10 5 5 0 0 0 0-10zM10 8a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM10 2.5V5M10 15v2.5M2.5 10H5M15 10h2.5M4.7 4.7l1.8 1.8M13.5 13.5l1.8 1.8M4.7 15.3l1.8-1.8M13.5 6.5l1.8-1.8",
  cpu: "M6 6h8v8H6zM8.5 8.5h3v3h-3zM8 3.5V6M12 3.5V6M8 14v2.5M12 14v2.5M3.5 8H6M3.5 12H6M14 8h2.5M14 12h2.5",
  sensor: "M10 9a1 1 0 1 0 0 2 1 1 0 0 0 0-2zM6.5 6.5a5 5 0 0 0 0 7M13.5 6.5a5 5 0 0 1 0 7M4.2 4.2a8.2 8.2 0 0 0 0 11.6M15.8 4.2a8.2 8.2 0 0 1 0 11.6",
  activity: "M2.5 10h3l2-5 4 10 2-5h4",
  pause: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM8.2 7.5v5M11.8 7.5v5",
  wrench: "M12.5 3.2a4 4 0 0 0-4.6 5.4L3.5 13a1.8 1.8 0 0 0 2.5 2.5l4.4-4.4a4 4 0 0 0 5.4-4.6l-2.4 2.4-2.2-.6-.6-2.2z",
  box: "M10 2.5 17 6v8l-7 3.5L3 14V6zM3 6l7 3.5L17 6M10 9.5v8",
  flask: "M8 2.5h4M8.5 2.5v5L4 15.5a1.2 1.2 0 0 0 1 1.8h10a1.2 1.2 0 0 0 1-1.8l-4.5-8v-5M6 12h8",
  bottle: "M7.5 2.5h5M8 2.5v3L6 8v9h8V8l-2-2.5v-3M6 11h8",
  warehouse: "M2.5 17V7.5L10 3l7.5 4.5V17M5.5 17v-6.5h9V17M5.5 13.5h9",
  receipt: "M5 2.5h10v15l-2-1.3-1.5 1.3-1.5-1.3-1.5 1.3L7 16.2l-2 1.3zM7.5 6.5h5M7.5 9.5h5M7.5 12.5h3",
  users: "M7.5 4a2.75 2.75 0 1 0 0 5.5 2.75 2.75 0 0 0 0-5.5zM2.5 16.5c0-2.8 2.2-4.5 5-4.5s5 1.7 5 4.5M13 4.2a2.6 2.6 0 0 1 0 5.1M14.5 12.2c1.8.5 3 1.9 3 4.3",
  user: "M10 3.5a3 3 0 1 0 0 6 3 3 0 0 0 0-6zM4 17c0-3 2.7-5 6-5s6 2 6 5",
  coins: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM12.2 7.3c-.4-.7-1.2-1.1-2.2-1.1-1.3 0-2.2.7-2.2 1.7 0 2.3 4.6 1.2 4.6 3.7 0 1-1 1.8-2.4 1.8-1.1 0-2-.5-2.4-1.3M10 5v1.2M10 13.4v1.3",
  bulb: "M7.5 14.5h5M8 17h4M10 2.5a5 5 0 0 0-3 9c.6.5 1 1.2 1 2V14h4v-.5c0-.8.4-1.5 1-2a5 5 0 0 0-3-9z",
  sparkle: "M10 2.5l1.6 4.4 4.4 1.6-4.4 1.6L10 14.5l-1.6-4.4L4 8.5l4.4-1.6zM15.5 13.5l.6 1.4 1.4.6-1.4.6-.6 1.4-.6-1.4-1.4-.6 1.4-.6z",
  paperclip: "M15.5 9.5l-5.8 5.8a3.5 3.5 0 0 1-5-5l6.4-6.4a2.3 2.3 0 0 1 3.3 3.3l-6.4 6.4a1.2 1.2 0 0 1-1.7-1.7l5.8-5.8",
  clock: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM10 6v4l2.8 1.8",
  zap: "M11 2.5 4.5 11H10l-1 6.5L15.5 9H10z",
  arrowRight: "M4 10h12M11.5 5.5 16 10l-4.5 4.5",
  arrowLeft: "M16 10H4M8.5 5.5 4 10l4.5 4.5",
  wind: "M3 7.5h9a2.5 2.5 0 1 0-2.5-2.5M3 12.5h11a2.5 2.5 0 1 1-2.5 2.5M3 10h6",
  snowflake: "M10 2.5v15M3.5 6.25l13 7.5M3.5 13.75l13-7.5M8 4l2 1.5L12 4M8 16l2-1.5 2 1.5",
  tag: "M3 3h6.5l8 8-6.5 6.5-8-8zM6.5 6.5h.01",
  flame: "M10 17.5a5 5 0 0 0 5-5c0-3-2.5-4.5-3-8-2 1-3.5 3-3.5 5C7.5 8.5 7 8 6.8 7 5.7 8.2 5 10 5 12.5a5 5 0 0 0 5 5z",
  scissors: "M6 4a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM6 12a2 2 0 1 0 0 4 2 2 0 0 0 0-4zM7.6 7.2 16 14M7.6 12.8 16 6",
  droplet: "M10 2.5S4.5 8.5 4.5 12a5.5 5.5 0 0 0 11 0C15.5 8.5 10 2.5 10 2.5z",
  trendUp: "M2.5 14.5 7.5 9.5l3 3 7-7M13 5.5h4.5V10",
  target: "M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM10 6.5a3.5 3.5 0 1 0 0 7 3.5 3.5 0 0 0 0-7zM10 9.5v1",
  eyeOff: "M3 3l14 14M8.6 8.6a2 2 0 0 0 2.8 2.8M6.2 6.3C4.5 7.3 3.2 8.7 2.5 10c1.4 2.6 4.3 5 7.5 5 1.3 0 2.5-.4 3.6-1M9 5.1c.3 0 .7-.1 1-.1 3.2 0 6.1 2.4 7.5 5-.4.8-1 1.6-1.6 2.3",
  eye: "M2.5 10c1.4-2.6 4.3-5 7.5-5s6.1 2.4 7.5 5c-1.4 2.6-4.3 5-7.5 5s-6.1-2.4-7.5-5zM10 7.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5z",
  trash: "M3.5 5.5h13M8 5.5V3.5h4v2M5 5.5l.8 11h8.4l.8-11M8.5 8.5v5M11.5 8.5v5",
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
      strokeLinecap="round"
      strokeLinejoin="round"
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

const TONE = {
  blue: "bg-gradient-to-br from-[#EFF6FF] to-[#DBEAFE] text-[#2563EB] ring-[#BFDBFE]",
  indigo: "bg-gradient-to-br from-[#EEF2FF] to-[#E0E7FF] text-[#4F46E5] ring-[#C7D2FE]",
  green: "bg-gradient-to-br from-[#F0FDF4] to-[#DCFCE7] text-[#16A34A] ring-[#BBF7D0]",
  amber: "bg-gradient-to-br from-[#FFFBEB] to-[#FEF3C7] text-[#D97706] ring-[#FDE68A]",
  red: "bg-gradient-to-br from-[#FEF2F2] to-[#FEE2E2] text-[#DC2626] ring-[#FECACA]",
  violet: "bg-gradient-to-br from-[#F5F3FF] to-[#EDE9FE] text-[#7C3AED] ring-[#DDD6FE]",
  cyan: "bg-gradient-to-br from-[#ECFEFF] to-[#CFFAFE] text-[#0891B2] ring-[#A5F3FC]",
  slate: "bg-gradient-to-br from-[#F8FAFC] to-[#EEF2F7] text-[#475569] ring-[#E2E8F0]",
} as const;
export type IconTone = keyof typeof TONE;

/** Icon on a soft tinted rounded tile — used for list rows, stat cards and empty states. */
export function IconTile({ name, tone = "blue", size = 40, className }: { name: IconName; tone?: IconTone; size?: number; className?: string }) {
  return (
    <span
      aria-hidden
      className={`inline-flex shrink-0 items-center justify-center rounded-xl ring-1 ring-inset ${TONE[tone]} ${className ?? ""}`}
      style={{ width: size, height: size }}
    >
      <Icon name={name} size={Math.round(size * 0.5)} strokeWidth={1.7} />
    </span>
  );
}
