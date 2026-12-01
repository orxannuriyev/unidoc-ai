/**
 * Placeholder rendered by each module route until its owner replaces it.
 * Shows no data at all (DESIGN §13: no placeholder values in production views) — only what the
 * module is for and which backend endpoints it will be built on.
 */
import { PageHeader } from "./PageHeader";
import { moduleById } from "./nav";

export function ModulePlaceholder({ moduleId, note }: { moduleId: string; note?: string }) {
  const m = moduleById(moduleId);
  return (
    <div className="flex flex-col min-h-full">
      <PageHeader title={m.label} description={m.job} />
      <div className="grid gap-px bg-line md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)] flex-1 content-start">
        <section aria-labelledby={`${m.id}-status`} className="bg-surface p-4 md:p-6">
          <h2 id={`${m.id}-status`} className="text-title-section">
            Module under construction
          </h2>
          <p className="text-body-long text-secondary mt-2 measure">
            The shell, design system, API client and evidence inspector are in place. This view is being built next and will show only results returned by the
            backend.
          </p>
          {note ? <p className="text-body text-secondary mt-2 measure">{note}</p> : null}
          <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 mt-4 text-body">
            <dt className="text-secondary">Display level</dt>
            <dd>{m.level === "Supporting" ? "Supporting module" : `${m.level} (ISA-101)`}</dd>
            <dt className="text-secondary">Shortcut</dt>
            <dd>
              <kbd className="font-mono text-locator">g</kbd> then <kbd className="font-mono text-locator">{m.chord}</kbd>
            </dd>
          </dl>
        </section>
        <section aria-labelledby={`${m.id}-endpoints`} className="bg-surface p-4 md:p-6">
          <h2 id={`${m.id}-endpoints`} className="text-title-section">
            Backend endpoints
          </h2>
          <ul className="mt-2 flex flex-col">
            {m.endpoints.map((e) => (
              <li key={e} className="font-mono text-locator text-primary py-1.5 border-b border-line-subtle break-words">
                {e}
              </li>
            ))}
          </ul>
        </section>
      </div>
    </div>
  );
}
