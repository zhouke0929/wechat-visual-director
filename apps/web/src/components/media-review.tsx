import { useLayoutEffect, useRef, type ReactNode } from "react";
import { createPortal } from "react-dom";

type CandidateProps = {
  id?: string;
  selected: boolean;
  index: number;
  label: string;
  preview: ReactNode;
  children: ReactNode;
};

export function MediaCandidate({ id, selected, index, label, preview, children }: CandidateProps) {
  return (
    <article className={selected ? "candidate-card selected" : "candidate-card"} id={id} tabIndex={-1}>
      {preview}
      <p className="candidate-caption">
        <span className="media-number">{String(index).padStart(2, "0")}</span>
        <strong>{label}</strong>
      </p>
      {children}
    </article>
  );
}

type DialogProps = {
  className: string;
  label: string;
  kicker: string;
  title: ReactNode;
  busy?: boolean;
  dismissLabel?: string;
  onDismiss: () => void;
  children: ReactNode;
};

export function MediaDialog({ className, label, kicker, title, busy, onDismiss, dismissLabel = "关闭", children }: DialogProps) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    // Close before React removes the dialog so the browser restores the trigger's focus.
    return () => dialog.close();
  }, []);

  return createPortal(
    <dialog
      ref={ref}
      aria-label={label}
      className={`media-dialog ${className}`}
      onCancel={(event) => {
        event.preventDefault();
        if (!busy) onDismiss();
      }}
      onClick={(event) => {
        if (event.target === event.currentTarget && !busy) onDismiss();
      }}
    >
      <header className="media-dialog-header">
        <div><span>{kicker}</span><h3>{title}</h3></div>
        <button className="workspace-button" disabled={busy} onClick={onDismiss} type="button">{dismissLabel}</button>
      </header>
      {children}
    </dialog>,
    document.body,
  );
}
