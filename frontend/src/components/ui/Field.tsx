"use client";
import { forwardRef, useId, type InputHTMLAttributes, type ReactNode, type SelectHTMLAttributes, type TextareaHTMLAttributes } from "react";
import { cn } from "@/lib/cn";

const control =
  "w-full rounded-xs border border-line-strong bg-sunken text-primary placeholder:text-muted px-2 " +
  "disabled:opacity-55 disabled:cursor-not-allowed read-only:bg-surface " +
  "aria-[invalid=true]:border-sev-critical-fg";

/** Field wrapper: sentence-case label (12/16, weight 500), optional hint, inline error (DESIGN §9 copy rules). */
export function Field({
  label,
  hint,
  error,
  children,
  htmlFor,
  className,
}: {
  label: ReactNode;
  hint?: ReactNode;
  error?: ReactNode;
  children: ReactNode;
  htmlFor: string;
  className?: string;
}) {
  return (
    <div className={cn("flex flex-col gap-1", className)}>
      <label htmlFor={htmlFor} className="text-label text-secondary">
        {label}
      </label>
      {children}
      {error ? (
        <p id={`${htmlFor}-error`} className="text-meta text-sev-critical-fg">
          {error}
        </p>
      ) : hint ? (
        <p id={`${htmlFor}-hint`} className="text-meta text-muted">
          {hint}
        </p>
      ) : null}
    </div>
  );
}

export const Input = forwardRef<HTMLInputElement, InputHTMLAttributes<HTMLInputElement> & { invalid?: boolean }>(function Input(
  { className, invalid, ...rest },
  ref,
) {
  return <input ref={ref} aria-invalid={invalid || undefined} className={cn(control, "h-control text-body", className)} {...rest} />;
});

export const Textarea = forwardRef<HTMLTextAreaElement, TextareaHTMLAttributes<HTMLTextAreaElement> & { invalid?: boolean }>(
  function Textarea({ className, invalid, ...rest }, ref) {
    return <textarea ref={ref} aria-invalid={invalid || undefined} className={cn(control, "py-1.5 text-body min-h-20", className)} {...rest} />;
  },
);

export const Select = forwardRef<HTMLSelectElement, SelectHTMLAttributes<HTMLSelectElement> & { invalid?: boolean }>(function Select(
  { className, invalid, children, ...rest },
  ref,
) {
  return (
    <select ref={ref} aria-invalid={invalid || undefined} className={cn(control, "h-control text-body pr-6", className)} {...rest}>
      {children}
    </select>
  );
});

export function Checkbox({ label, className, ...rest }: InputHTMLAttributes<HTMLInputElement> & { label: ReactNode }) {
  const id = useId();
  return (
    <label htmlFor={rest.id ?? id} className={cn("inline-flex items-center gap-2 min-h-6 text-body cursor-pointer", className)}>
      <input id={rest.id ?? id} type="checkbox" className="size-4 accent-[var(--nx-accent-fill)]" {...rest} />
      {label}
    </label>
  );
}

/** Segmented control (single choice), implemented as a radio group for keyboard + SR support. */
export function Segmented<T extends string>({
  value,
  onChange,
  options,
  label,
  size = "md",
}: {
  value: T;
  onChange: (v: T) => void;
  options: { value: T; label: ReactNode; title?: string }[];
  label: string;
  size?: "sm" | "md";
}) {
  const name = useId();
  return (
    <div role="radiogroup" aria-label={label} className="inline-flex border border-line-strong rounded-xs overflow-hidden bg-surface">
      {options.map((o, i) => {
        const checked = o.value === value;
        return (
          <label
            key={o.value}
            title={o.title}
            className={cn(
              "relative inline-flex items-center px-2 cursor-pointer text-label",
              size === "sm" ? "h-6" : "h-7",
              i > 0 && "border-l border-line",
              checked ? "bg-selected text-primary" : "text-secondary hover:bg-hover",
              "has-[:focus-visible]:outline-2 has-[:focus-visible]:outline-accent-fill has-[:focus-visible]:-outline-offset-2",
            )}
          >
            <input type="radio" name={name} value={o.value} checked={checked} onChange={() => onChange(o.value)} className="sr-only" />
            {o.label}
          </label>
        );
      })}
    </div>
  );
}
