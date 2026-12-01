"use client";
import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { Icon, type IconName } from "./Icon";

export type ButtonVariant = "primary" | "secondary" | "ghost" | "danger";
export type ButtonSize = "sm" | "md";

export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: ButtonSize;
  icon?: IconName;
  /** Keeps the label and shows a static progress glyph (no spinner animation under reduced motion). */
  loading?: boolean;
  children?: ReactNode;
}

const VARIANT: Record<ButtonVariant, string> = {
  primary: "bg-accent-fill text-accent-on border border-accent-fill hover:bg-accent-hover hover:border-accent-hover",
  secondary: "bg-surface text-primary border border-line hover:bg-hover hover:border-line-strong active:bg-active",
  ghost: "bg-transparent text-primary border border-transparent hover:bg-hover active:bg-active",
  danger: "bg-surface text-sev-critical-fg border border-sev-critical-fg hover:bg-sev-critical-subtle",
};

/**
 * Button (DESIGN §9): primary = accent fill (interaction colour), secondary = strong outline,
 * ghost, danger = critical outline. Radius 2 px. Labels say exactly what happens — no trailing arrows.
 */
export const Button = forwardRef<HTMLButtonElement, ButtonProps>(function Button(
  { variant = "secondary", size = "md", icon, loading = false, className, children, disabled, type = "button", ...rest },
  ref,
) {
  return (
    <button
      ref={ref}
      type={type}
      disabled={disabled || loading}
      aria-busy={loading || undefined}
      className={cn(
        "inline-flex items-center justify-center gap-1.5 rounded-lg font-medium whitespace-nowrap select-none",
        "transition-colors duration-[var(--nx-dur-instant)] ease-standard",
        "disabled:opacity-55 disabled:cursor-not-allowed",
        size === "sm" ? "h-7 px-2 text-label" : "h-control px-3 text-body min-h-6",
        VARIANT[variant],
        className,
      )}
      {...rest}
    >
      {loading ? <ProgressGlyph /> : icon ? <Icon name={icon} size={16} /> : null}
      {children}
    </button>
  );
});

/** Square icon-only button with a ≥24 px hit area. `label` is required (accessible name + tooltip). */
export const IconButton = forwardRef<HTMLButtonElement, Omit<ButtonProps, "children" | "icon"> & { icon: IconName; label: string }>(
  function IconButton({ icon, label, variant = "ghost", size = "md", className, ...rest }, ref) {
    return (
      <button
        ref={ref}
        type="button"
        aria-label={label}
        title={label}
        className={cn(
          "inline-flex items-center justify-center rounded-lg text-secondary hover:text-primary",
          "transition-colors duration-[var(--nx-dur-instant)]",
          "disabled:opacity-55 disabled:cursor-not-allowed",
          size === "sm" ? "size-7" : "size-8",
          VARIANT[variant],
          variant === "ghost" && "text-secondary",
          className,
        )}
        {...rest}
      >
        <Icon name={icon} size={size === "sm" ? 16 : 18} />
      </button>
    );
  },
);

function ProgressGlyph() {
  return (
    <svg width="14" height="14" viewBox="0 0 14 14" aria-hidden className="motion-safe:animate-spin">
      <circle cx="7" cy="7" r="5.5" fill="none" stroke="currentColor" strokeOpacity="0.35" strokeWidth="1.5" />
      <path d="M7 1.5A5.5 5.5 0 0 1 12.5 7" fill="none" stroke="currentColor" strokeWidth="1.5" />
    </svg>
  );
}

export function Kbd({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <kbd className={cn("inline-flex items-center h-5 min-w-5 justify-center px-1 rounded-xs border border-line bg-sunken font-mono text-[11px] leading-none text-secondary", className)}>
      {children}
    </kbd>
  );
}
