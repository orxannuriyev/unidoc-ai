"use client";

import { useTx } from "@/lib/i18n";
/**
 * DataTable (DESIGN §9): density from <html data-density> (row height only), sortable headers with aria-sort,
 * sticky header, row selection, pagination (client-side, or server-side via `page`/`total`/`onPageChange`).
 * Horizontal overflow scrolls inside the table region — never the page (DESIGN §12).
 */
import { useMemo, useState, type KeyboardEvent, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { formatCell } from "@/lib/format";
import { Icon } from "./Icon";
import { Button } from "./Button";

export interface Column<R> {
  key: string;
  header: ReactNode;
  /** cell renderer; default formats row[key] */
  cell?: (row: R, index: number) => ReactNode;
  /** value used for sorting; default row[key] */
  sortValue?: (row: R) => string | number | null | undefined;
  sortable?: boolean;
  align?: "left" | "right";
  /** numeric columns are right-aligned with tabular figures */
  numeric?: boolean;
  /** mono for literal machine strings only (ids, SQL, locators) */
  mono?: boolean;
  width?: string;
}

export type SortState = { key: string; dir: "asc" | "desc" } | null;

export interface DataTableProps<R> {
  columns: Column<R>[];
  rows: R[];
  rowKey: (row: R, index: number) => string;
  caption?: string;
  /** visually hidden caption (still announced) */
  hideCaption?: boolean;
  onRowClick?: (row: R, index: number) => void;
  selectedKey?: string | null;
  /** client-side page size; set 0 to disable pagination */
  pageSize?: number;
  /** server-side pagination: current 0-based page and total row count */
  page?: number;
  total?: number | null;
  onPageChange?: (page: number) => void;
  /** controlled sort (server-side sorting); omit for client-side sort */
  sort?: SortState;
  onSortChange?: (s: SortState) => void;
  maxHeight?: string;
  empty?: ReactNode;
  /** row emphasis (e.g. highlighted record in context) */
  rowClassName?: (row: R, index: number) => string | undefined;
  className?: string;
}

function defaultValue(row: unknown, key: string): unknown {
  return row && typeof row === "object" ? (row as Record<string, unknown>)[key] : undefined;
}

export function DataTable<R>({
  columns,
  rows,
  rowKey,
  caption,
  hideCaption = true,
  onRowClick,
  selectedKey,
  pageSize = 50,
  page: serverPage,
  total,
  onPageChange,
  sort: controlledSort,
  onSortChange,
  maxHeight,
  empty,
  rowClassName,
  className,
}: DataTableProps<R>) {
  const tx = useTx();
  const [localSort, setLocalSort] = useState<SortState>(null);
  const [localPage, setLocalPage] = useState(0);
  const server = serverPage !== undefined && onPageChange !== undefined;
  const sort = controlledSort !== undefined ? controlledSort : localSort;

  const sorted = useMemo(() => {
    if (!sort || controlledSort !== undefined) return rows;
    const col = columns.find((c) => c.key === sort.key);
    const get = col?.sortValue ?? ((r: R) => defaultValue(r, sort.key) as string | number | null | undefined);
    const out = [...rows].sort((a, b) => {
      const va = get(a);
      const vb = get(b);
      if (va === vb) return 0;
      if (va === null || va === undefined) return 1;
      if (vb === null || vb === undefined) return -1;
      const cmp = typeof va === "number" && typeof vb === "number" ? va - vb : String(va).localeCompare(String(vb), undefined, { numeric: true });
      return sort.dir === "asc" ? cmp : -cmp;
    });
    return out;
  }, [rows, sort, columns, controlledSort]);

  const pageCount = server ? Math.max(1, Math.ceil((total ?? rows.length) / Math.max(1, pageSize))) : pageSize > 0 ? Math.max(1, Math.ceil(sorted.length / pageSize)) : 1;
  const page = server ? serverPage! : Math.min(localPage, pageCount - 1);
  const visible = server || pageSize <= 0 ? sorted : sorted.slice(page * pageSize, page * pageSize + pageSize);
  const offset = server ? page * pageSize : pageSize > 0 ? page * pageSize : 0;

  const toggleSort = (key: string) => {
    const next: SortState = !sort || sort.key !== key ? { key, dir: "asc" } : sort.dir === "asc" ? { key, dir: "desc" } : null;
    if (onSortChange) onSortChange(next);
    else setLocalSort(next);
    if (!server) setLocalPage(0);
  };
  const goto = (p: number) => (server ? onPageChange!(p) : setLocalPage(p));

  const onRowKey = (e: KeyboardEvent<HTMLTableRowElement>, row: R, i: number) => {
    if (!onRowClick) return;
    if (e.key === "Enter" || e.key === " ") {
      e.preventDefault();
      onRowClick(row, i);
    } else if (e.key === "ArrowDown" || e.key === "j") {
      e.preventDefault();
      (e.currentTarget.nextElementSibling as HTMLElement | null)?.focus();
    } else if (e.key === "ArrowUp" || e.key === "k") {
      e.preventDefault();
      (e.currentTarget.previousElementSibling as HTMLElement | null)?.focus();
    }
  };

  const totalRows = server ? total : sorted.length;

  return (
    <div className={cn("flex flex-col min-h-0 min-w-0", className)}>
      <div className="overflow-auto min-h-0" style={{ maxHeight }} tabIndex={-1}>
        <table className="w-full border-collapse type-dense">
          {caption ? <caption className={cn("text-left text-label text-secondary px-cell py-1", hideCaption && "sr-only")}>{caption}</caption> : null}
          <thead className="sticky top-0 z-[1] bg-sunken">
            <tr>
              {columns.map((c) => {
                const active = sort?.key === c.key;
                const right = c.align === "right" || c.numeric;
                const sortable = c.sortable !== false;
                return (
                  <th
                    key={c.key}
                    scope="col"
                    aria-sort={active ? (sort!.dir === "asc" ? "ascending" : "descending") : sortable ? "none" : undefined}
                    className={cn("h-row px-cell text-[13px] font-semibold uppercase tracking-wide text-muted border-b border-line-subtle whitespace-nowrap", right ? "text-right" : "text-left")}
                    style={{ width: c.width }}
                  >
                    {sortable ? (
                      <button
                        type="button"
                        onClick={() => toggleSort(c.key)}
                        className={cn("inline-flex items-center gap-1 hover:text-primary", right && "flex-row-reverse", active && "text-primary")}
                      >
                        {c.header}
                        <Icon name={active ? (sort!.dir === "asc" ? "sortAsc" : "sortDesc") : "sort"} size={12} className={active ? "" : "opacity-50"} />
                      </button>
                    ) : (
                      c.header
                    )}
                  </th>
                );
              })}
            </tr>
          </thead>
          <tbody>
            {visible.length === 0 ? (
              <tr>
                <td colSpan={columns.length} className="px-cell py-4 text-body text-muted">
                  {empty ?? "No rows."}
                </td>
              </tr>
            ) : (
              visible.map((row, vi) => {
                const i = offset + vi;
                const key = rowKey(row, i);
                const selected = selectedKey != null && key === selectedKey;
                return (
                  <tr
                    key={key}
                    tabIndex={onRowClick ? 0 : undefined}
                    aria-selected={onRowClick ? selected : undefined}
                    onClick={onRowClick ? () => onRowClick(row, i) : undefined}
                    onKeyDown={(e) => onRowKey(e, row, i)}
                    className={cn(
                      "border-b border-line-subtle",
                      onRowClick && "cursor-pointer hover:bg-hover focus-visible:-outline-offset-2",
                      selected && "bg-selected shadow-[inset_2px_0_0_var(--nx-accent-fill)]",
                      rowClassName?.(row, i),
                    )}
                  >
                    {columns.map((c) => (
                      <td
                        key={c.key}
                        className={cn(
                          "h-row px-cell align-middle",
                          (c.align === "right" || c.numeric) && "text-right tnum",
                          c.mono && "font-mono text-locator",
                          "max-w-[40ch] truncate",
                        )}
                      >
                        {c.cell ? c.cell(row, i) : formatCell(defaultValue(row, c.key))}
                      </td>
                    ))}
                  </tr>
                );
              })
            )}
          </tbody>
        </table>
      </div>
      {pageSize > 0 && pageCount > 1 ? (
        <nav aria-label="Table pages" className="flex items-center justify-between gap-2 px-cell h-row border-t border-line text-meta text-muted">
          <span className="tnum">
            {totalRows != null ? `${offset + 1}–${Math.min(offset + pageSize, totalRows)} ${tx("of", "/")} ${totalRows}` : `${tx("Page", "Səhifə")} ${page + 1}`}
          </span>
          <span className="flex items-center gap-1">
            <Button size="sm" variant="ghost" disabled={page <= 0} onClick={() => goto(page - 1)} aria-label="Previous page">
              {tx("Previous", "Əvvəlki")}
            </Button>
            <span className="tnum">
              {page + 1} / {pageCount}
            </span>
            <Button size="sm" variant="ghost" disabled={page >= pageCount - 1} onClick={() => goto(page + 1)} aria-label="Next page">
              {tx("Next", "Növbəti")}
            </Button>
          </span>
        </nav>
      ) : null}
    </div>
  );
}

/** Build columns from the keys of the first rows (for raw tables / SQL results). */
export function inferColumns(rows: Record<string, unknown>[], explicit?: string[]): Column<Record<string, unknown>>[] {
  const keys = explicit ?? Array.from(new Set(rows.slice(0, 20).flatMap((r) => Object.keys(r))));
  return keys.map((k) => {
    const sample = rows.find((r) => r[k] !== null && r[k] !== undefined)?.[k];
    const numeric = typeof sample === "number";
    return { key: k, header: k, numeric, mono: k === "_record_id" || k.endsWith("_id") };
  });
}
