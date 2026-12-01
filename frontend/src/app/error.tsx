"use client";
/** Route-level error boundary: says what failed and offers a retry (DESIGN §9 copy rules). */
import { useEffect } from "react";
import { Button } from "@/components/ui/Button";

export default function RouteError({ error, reset }: { error: Error & { digest?: string }; reset: () => void }) {
  useEffect(() => {
    console.error(error);
  }, [error]);
  return (
    <div role="alert" className="p-6 measure">
      <h1 className="text-title-page">This view failed to render</h1>
      <p className="text-body-long text-secondary mt-2">{error.message || "An unexpected error occurred in the interface."}</p>
      {error.digest ? <p className="text-meta text-muted mt-1 font-mono">Reference {error.digest}</p> : null}
      <Button className="mt-4" icon="refresh" onClick={reset}>
        Try again
      </Button>
    </div>
  );
}
