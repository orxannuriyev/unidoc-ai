"use client";
import { useEffect, useState } from "react";

/** Animated count-up for headline numbers; instant when the viewer prefers reduced motion. */
export function useCountUp(target: number | null | undefined, durationMs = 900): number | null {
  const [v, setV] = useState<number | null>(target == null ? null : 0);
  useEffect(() => {
    if (target == null) return;
    const reduce = typeof window !== "undefined" && window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
    const dur = reduce ? 0 : durationMs;
    let raf = 0;
    const t0 = performance.now();
    const tick = (now: number) => {
      const p = dur <= 0 ? 1 : Math.min(1, (now - t0) / dur);
      const eased = 1 - Math.pow(1 - p, 3);
      setV(target * eased);
      if (p < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [target, durationMs]);
  return target == null ? null : v;
}
