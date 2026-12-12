import { useEffect, useEffectEvent } from "react";

/** Tab switches, app switches and the browser back/forward cache can report the same return. */
export function useWorkbenchReturn(onReturn: () => void) {
  const check = useEffectEvent(onReturn);
  useEffect(() => {
    let timer: number | undefined;
    let insideFrame = false;
    let frameEvents: AbortController | undefined;
    function schedule() {
      window.clearTimeout(timer);
      if (!document.hidden) {
        timer = window.setTimeout(() => {
          if (!document.hidden) check();
        }, 90);
      }
    }
    function blur() {
      // Entering the inline document is not leaving the workbench.
      const element = document.activeElement;
      const frame = element instanceof HTMLIFrameElement && element.contentDocument?.defaultView;
      insideFrame = Boolean(frame && document.hasFocus());
      if (!frame) return;
      // With the caret in a same-origin frame only *its* window may receive
      // the next app switch. Ignore focus moving between the two documents.
      frameEvents?.abort();
      frameEvents = new AbortController();
      const { signal } = frameEvents;
      frame.addEventListener("blur", () => {
        if (!document.hasFocus()) insideFrame = false;
      }, { signal });
      frame.addEventListener("focus", () => {
        if (!insideFrame) schedule();
        insideFrame = true;
      }, { signal });
    }
    function focus() {
      if (!insideFrame) schedule();
      insideFrame = false;
      frameEvents?.abort();
    }
    function visibility() {
      insideFrame = false;
      schedule();
    }
    function restore(event: PageTransitionEvent) {
      if (event.persisted) schedule();
    }
    window.addEventListener("blur", blur);
    window.addEventListener("focus", focus);
    window.addEventListener("pageshow", restore);
    document.addEventListener("visibilitychange", visibility);
    return () => {
      window.clearTimeout(timer);
      frameEvents?.abort();
      window.removeEventListener("blur", blur);
      window.removeEventListener("focus", focus);
      window.removeEventListener("pageshow", restore);
      document.removeEventListener("visibilitychange", visibility);
    };
  }, []);
}
