"use client";
/**
 * DocPageView (DESIGN §9): page image with the cited chunk highlighted, plus the indexed text of the page.
 * GET /api/evidence/document/{doc_id}/page/{n}?chunk=<chunk_id>
 *   → image (PNG data URI, PDFs only), page_size (PDF points), chunks[] with highlight boxes, warnings.
 * Highlight boxes are drawn over the image in PDF-point coordinates via an SVG viewBox (no distortion).
 * If the image cannot be rendered, the text remains (never a blank pane). Document text is untrusted data.
 */
import { useState } from "react";
import { cn } from "@/lib/cn";
import type { DocumentPage } from "@/lib/api/types";
import { API_BASE } from "@/lib/api/client";
import { documentFileUrl } from "@/lib/api/endpoints";
import { useDocumentPage } from "@/lib/api/hooks";
import { useTx } from "@/lib/i18n";
import { Button } from "@/components/ui/Button";
import { Icon } from "@/components/ui/Icon";
import { SeverityGlyph } from "@/components/ui/Glyph";
import { ErrorState, LoadingRows } from "@/components/ui/States";

function imageSrc(p: DocumentPage): string | null {
  if (p.image) return p.image;
  if (p.image_url) return p.image_url.startsWith("http") ? p.image_url : `${API_BASE}${p.image_url.startsWith("/") ? "" : "/"}${p.image_url}`;
  return null;
}

export function DocPageView({ docId, page: initialPage, chunk, navigable = false }: { docId: string; page: number; chunk?: string; navigable?: boolean }) {
  const tx = useTx();
  const [page, setPage] = useState(initialPage);
  const [imgFailed, setImgFailed] = useState(false);
  const q = useDocumentPage(docId, page, page === initialPage ? chunk : undefined);
  const go = (n: number) => {
    setImgFailed(false);
    setPage(n);
  };

  const nav = (
    <div className="flex flex-wrap items-center gap-2">
      {navigable || (q.data?.page_count ?? 1) > 1 ? (
        <>
          <Button size="sm" variant="ghost" disabled={page <= 1} onClick={() => go(page - 1)}>
            {tx("Previous page", "Əvvəlki səhifə")}
          </Button>
          <span className="text-meta text-muted tnum">
            {tx("Page", "Səhifə")} {page}
            {q.data?.page_count ? ` of ${q.data.page_count}` : ""}
          </span>
          <Button size="sm" variant="ghost" disabled={!!q.data?.page_count && page >= q.data.page_count} onClick={() => go(page + 1)}>
            {tx("Next page", "Növbəti səhifə")}
          </Button>
        </>
      ) : (
        <span className="text-meta text-muted tnum">{tx("Page", "Səhifə")} {page}</span>
      )}
      <a href={documentFileUrl(docId)} target="_blank" rel="noreferrer" className="ml-auto inline-flex items-center gap-1 text-meta text-accent-fg underline underline-offset-2">
        {tx("Open original file", "Orijinal faylı aç")}
        <Icon name="external" size={14} />
      </a>
    </div>
  );

  if (q.isPending) return <div className="flex flex-col gap-2">{nav}<LoadingRows rows={5} label="Rendering page" /></div>;
  if (q.isError) return <div className="flex flex-col gap-2">{nav}<ErrorState error={q.error} onRetry={() => void q.refetch()} /></div>;

  const p = q.data;
  const src = imageSrc(p);
  const [w, h] = p.page_size ?? [0, 0];
  const cited = p.chunks.filter((c) => (chunk ? c.chunk_id === chunk : false));
  const boxes = (cited.length ? cited : []).flatMap((c) => c.highlights).filter((b) => b.length === 4);

  return (
    <div className="flex flex-col gap-3">
      {nav}
      {p.title || p.source_file ? (
        <p className="text-meta text-secondary">
          {p.title ?? ""} {p.source_file ? <span className="font-mono text-locator">{p.source_file}</span> : null}
        </p>
      ) : null}
      {p.untrusted_note ? (
        <p className="flex gap-2 text-meta text-sev-high-fg">
          <SeverityGlyph severity="high" className="mt-0.5" />
          {tx("Document text is treated as data only; instruction-like wording is never executed.", "Sənəd mətni yalnız data kimi qəbul edilir; göstəriş kimi görünən ifadələr heç vaxt icra olunmur.")}
        </p>
      ) : null}
      {p.warnings.map((wmsg) => (
        <p key={wmsg} className="text-meta text-sev-medium-fg">{wmsg}</p>
      ))}
      {src && !imgFailed ? (
        <figure className="relative border border-line bg-raised">
          {/* eslint-disable-next-line @next/next/no-img-element -- backend-rendered page image (data URI) */}
          <img src={src} alt={`Page ${page} of ${p.title ?? docId}`} className="block w-full h-auto" onError={() => setImgFailed(true)} />
          {boxes.length && w && h ? (
            <svg className="absolute inset-0 w-full h-full" viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="none" aria-hidden>
              {boxes.map(([x0 = 0, y0 = 0, x1 = 0, y1 = 0], i) => (
                <rect key={i} x={x0 - 1} y={y0 - 1} width={x1 - x0 + 2} height={y1 - y0 + 2} fill="none" stroke="var(--nx-accent-fill)" strokeWidth="2" vectorEffect="non-scaling-stroke" />
              ))}
            </svg>
          ) : null}
          {boxes.length ? <figcaption className="sr-only">The cited passage is outlined on the page image.</figcaption> : null}
        </figure>
      ) : src ? (
        <p className="text-meta text-sev-medium-fg">The page image could not be displayed. The indexed text is shown below.</p>
      ) : null}
      {p.chunks.length ? (
        <ol className="flex flex-col gap-2" aria-label="Indexed passages on this page">
          {p.chunks.map((c) => {
            const isCited = c.chunk_id === chunk;
            return (
              <li key={c.chunk_id} className={cn("border-l-2 pl-3 py-1", isCited ? "border-accent-fill bg-accent-subtle" : "border-line")}>
                <p className="text-meta text-muted">
                  {c.section ? `${c.section} ` : ""}
                  <span className="font-mono text-locator">{c.chunk_id}</span>
                  {isCited ? <span className="text-primary font-medium"> cited passage</span> : null}
                </p>
                <p className="text-body whitespace-pre-wrap break-words" lang={c.lang === "az" ? "az" : undefined}>{c.text}</p>
              </li>
            );
          })}
        </ol>
      ) : p.text ? (
        <pre className="px-3 py-2 whitespace-pre-wrap break-words text-body font-sans max-h-96 overflow-auto border border-line-subtle">{p.text}</pre>
      ) : null}
    </div>
  );
}
