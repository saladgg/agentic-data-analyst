"use client";

import {
  useEffect,
  useEffectEvent,
  useRef,
  useState,
  useSyncExternalStore,
} from "react";
import { type Spec, themed } from "@/lib/chart";

const DARK = "(prefers-color-scheme: dark)";

function useDark(): boolean {
  return useSyncExternalStore(
    (changed) => {
      const query = window.matchMedia(DARK);
      query.addEventListener("change", changed);
      return () => query.removeEventListener("change", changed);
    },
    () => window.matchMedia(DARK).matches,
    () => false,
  );
}

/** What a mark shows, when the API says (agent/report/charts.py). */
export interface Source {
  kind: "metric" | "evidence";
  id: string;
  /** The value that was picked out of a result of many. */
  value?: { what: string; text: string };
}

function sourceOf(datum: unknown): Source | null {
  const { trace, segment, period, label } = (datum ?? {}) as Record<string, unknown>;
  const { kind, id } = (trace ?? {}) as Record<string, unknown>;
  if (typeof id !== "string") return null;
  if (kind === "metric") return { kind, id };
  if (kind !== "evidence") return null;
  return { kind, id, value: { what: `${segment}, ${period}`, text: String(label) } };
}

interface Tip {
  x: number;
  y: number;
  lines: [string, string][];
}

/**
 * A Vega-Lite chart. Expressions run on Vega's interpreter, never through
 * eval, and the tooltip is React text. Every chart has its table nearby, so
 * one that can't be drawn says so and nothing is lost. ``onPick`` gets the
 * source of a mark that is clicked; the table offers the same by keyboard.
 */
export function Chart({
  spec,
  onPick,
}: {
  spec: Spec;
  onPick?: (source: Source) => void;
}) {
  const holder = useRef<HTMLDivElement>(null);
  const dark = useDark();
  const [failed, setFailed] = useState(false);
  const [tip, setTip] = useState<Tip | null>(null);
  const pick = useEffectEvent((datum: unknown) => {
    const source = sourceOf(datum);
    if (!source || !onPick) return;
    setTip(null);
    // Closing what opens returns here.
    holder.current?.focus({ preventScroll: true });
    onPick(source);
  });

  useEffect(() => {
    let gone = false;
    let close = () => {};
    async function draw() {
      const [vega, lite, { expressionInterpreter }] = await Promise.all([
        import("vega"),
        import("vega-lite"),
        import("vega-interpreter"),
      ]);
      if (gone || !holder.current) return;
      const compiled = lite.compile(
        themed(spec, dark) as unknown as Parameters<typeof lite.compile>[0],
      );
      const view = new vega.View(vega.parse(compiled.spec, undefined, { ast: true }), {
        expr: expressionInterpreter,
        renderer: "svg",
        container: holder.current,
        hover: true,
        // The charts are all inline data: nothing may be fetched.
        loader: { load: refuse, sanitize: refuse, http: refuse, file: refuse },
        tooltip: (_handler, event, _item, value) => {
          const lines =
            value && typeof value === "object"
              ? Object.entries(value).map(([k, v]): [string, string] => [k, String(v)])
              : [];
          setTip(lines.length ? { x: event.clientX, y: event.clientY, lines } : null);
        },
      });
      // A line's own datum is its first point's; the points have their own.
      view.addEventListener("click", (_event, item) => {
        if (item?.mark.marktype !== "line") pick(item?.datum);
      });
      close = () => view.finalize();
      await view.runAsync();
    }
    draw().catch((error: unknown) => {
      console.error("A chart couldn't be drawn", error);
      if (!gone) setFailed(true);
    });
    return () => {
      gone = true;
      close();
    };
  }, [spec, dark]);

  if (failed) {
    return (
      <p className="text-muted">
        This chart can’t be drawn here. The table has its numbers.
      </p>
    );
  }
  return (
    <>
      <div
        ref={holder}
        tabIndex={-1}
        className={`w-full overflow-hidden outline-none ${onPick ? "pickable" : ""}`}
        onMouseLeave={() => setTip(null)}
      />
      {tip && <Tooltip {...tip} />}
    </>
  );
}

async function refuse(): Promise<never> {
  throw new Error("Charts don't load anything.");
}

function Tooltip({ x, y, lines }: Tip) {
  const place = (element: HTMLDivElement | null) => {
    if (!element) return;
    // Through the CSSOM: the page's CSP refuses style attributes.
    const left = Math.min(x + 12, window.innerWidth - element.offsetWidth - 8);
    element.style.left = `${left}px`;
    element.style.top = `${y + 12}px`;
  };
  return (
    <div
      ref={place}
      aria-hidden
      className="pointer-events-none fixed z-20 rounded-md border border-line bg-page px-3 py-2 text-sm shadow-md"
    >
      {lines.map(([name, value]) => (
        <p key={name}>
          <span className="text-muted">{name}:</span> {value}
        </p>
      ))}
    </div>
  );
}
