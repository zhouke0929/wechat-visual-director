import { useCallback, useLayoutEffect, useRef, useState } from "react";

type Panel = "images" | "cover" | "editor" | "readiness" | "publisher" | "revisions" | "operations";
type State = "loading" | "ready" | "failed" | "retrying";

// Independent GETs only. A newer read or an authoritative write supersedes
// just that panel, including any delayed error from the previous request.
export function usePanelReads(taskId: string) {
  const latest = useRef(new Map<Panel, symbol>());
  const [states, setStates] = useState<Partial<Record<Panel, State>>>({});
  useLayoutEffect(() => {
    const requests = latest.current;
    setStates({});
    return () => requests.clear();
  }, [taskId]);

  const accept = useCallback((...panels: Panel[]) => {
    for (const panel of panels) latest.current.delete(panel);
    setStates(previous => {
      const next = { ...previous };
      for (const panel of panels) next[panel] = "ready";
      return next;
    });
  }, []);

  const read = useCallback(async <T,>(
    panel: Panel, fetch: () => Promise<T>, apply: (data: T) => void, current = () => true,
  ) => {
    const ticket = Symbol();
    latest.current.set(panel, ticket);
    setStates(previous => ({
      ...previous, [panel]: previous[panel] === "failed" || previous[panel] === "retrying" ? "retrying" : "loading",
    }));
    const valid = () => latest.current.get(panel) === ticket && current();
    let data: T;
    try {
      data = await fetch();
    } catch {
      if (valid()) setStates(previous => ({ ...previous, [panel]: "failed" }));
      return;
    }
    if (!valid()) return;
    apply(data);
    accept(panel);
  }, [accept]);

  return { states, read, accept };
}
