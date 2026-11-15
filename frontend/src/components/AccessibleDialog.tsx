import { useEffect, useLayoutEffect, useId, useRef, useState, type ReactNode, type RefObject } from "react";
import { createPortal } from "react-dom";
import { X } from "lucide-react";

type Props = {
  open: boolean;
  onClose: () => void;
  title: string;
  description?: string;
  children: ReactNode;
  variant?: "modal" | "drawer" | "sheet";
  className?: string;
  dismissible?: boolean;
  initialFocusRef?: RefObject<HTMLElement | null>;
  returnFocusRef?: RefObject<HTMLElement | null>;
};

/** A real dialog: keyboard containment, Escape, scroll lock and focus return. */
export function AccessibleDialog({ open, onClose, title, description, children, variant = "modal", className = "", dismissible = true, initialFocusRef, returnFocusRef }: Props) {
  const id = useId();
  const [present, setPresent] = useState(open);
  const dialogRef = useRef<HTMLDivElement>(null);
  const closeRef = useRef(onClose);
  const dismissRef = useRef(dismissible);
  const openRef = useRef(open);
  const returnRef = useRef(returnFocusRef);
  closeRef.current = onClose;
  dismissRef.current = dismissible;
  openRef.current = open;
  returnRef.current = returnFocusRef;

  // Logical closing happens immediately in the parent; only the visual shell
  // stays briefly. Never postpone request cancellation for an exit animation.
  useLayoutEffect(() => {
    if (open) { setPresent(true); return; }
    if (!present) return;
    dialogRef.current?.focus();
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches
      || document.documentElement.dataset.reducedMotion === "true";
    const timer = window.setTimeout(() => setPresent(false), reduced ? 0 : 220);
    return () => window.clearTimeout(timer);
  }, [open, present]);

  useEffect(() => {
    if (!present) return;
    const trigger = document.activeElement instanceof HTMLElement ? document.activeElement : null;
    const app = document.getElementById("root");
    const wasInert = app?.inert ?? false;
    if (app) app.inert = true;
    const oldOverflow = document.body.style.overflow;
    const oldDrawer = document.documentElement.dataset.evidenceDrawer;
    document.body.style.overflow = "hidden";
    const media = window.matchMedia("(min-width: 1440px)");
    const syncDrawer = () => {
      if (variant === "drawer") document.documentElement.dataset.evidenceDrawer = media.matches ? "open" : "overlay";
    };
    syncDrawer();
    media.addEventListener("change", syncDrawer);
    const frame = requestAnimationFrame(() => {
      const first = initialFocusRef?.current ?? dialogRef.current?.querySelector<HTMLElement>("button:not([disabled]), input:not([disabled]), [href]");
      (first ?? dialogRef.current)?.focus();
    });
    const keys = (event: KeyboardEvent) => {
      const dialog = dialogRef.current;
      if (!dialog) return;
      if (event.key === "Escape" && dismissRef.current && openRef.current) {
        event.preventDefault();
        closeRef.current();
      }
      if (event.key !== "Tab") return;
      const controls = [...dialog.querySelectorAll<HTMLElement>('button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], summary, [tabindex="0"]')]
        .filter(element => {
          if (element.tabIndex < 0 || element.getClientRects().length === 0 || element.closest("[hidden], [inert]")) return false;
          // Closed <details> can still expose layout rectangles for descendants.
          // Only its summary belongs to the keyboard order until it is opened.
          for (let parent = element.parentElement; parent && parent !== dialog; parent = parent.parentElement) {
            if (parent instanceof HTMLDetailsElement && !parent.open) {
              const summary = [...parent.children].find(child => child.tagName === "SUMMARY");
              if (!summary?.contains(element)) return false;
            }
          }
          return true;
        });
      const first = controls[0];
      const last = controls.at(-1);
      if (!first || !last) { event.preventDefault(); dialog.focus(); return; }
      if (event.shiftKey && (document.activeElement === first || !dialog.contains(document.activeElement) || document.activeElement === dialog)) {
        event.preventDefault(); last.focus();
      } else if (!event.shiftKey && (document.activeElement === last || !dialog.contains(document.activeElement))) {
        event.preventDefault(); first.focus();
      }
    };
    document.addEventListener("keydown", keys);
    return () => {
      cancelAnimationFrame(frame);
      document.removeEventListener("keydown", keys);
      media.removeEventListener("change", syncDrawer);
      document.body.style.overflow = oldOverflow;
      if (app) app.inert = wasInert;
      if (variant === "drawer") {
        if (oldDrawer === undefined) delete document.documentElement.dataset.evidenceDrawer;
        else document.documentElement.dataset.evidenceDrawer = oldDrawer;
      }
      const preferred = returnRef.current?.current;
      const focusTarget = [preferred, trigger].find(element => element?.isConnected && element !== document.body && !element.matches(':disabled,[aria-disabled="true"]'));
      (focusTarget ?? document.getElementById("research-content"))?.focus();
    };
  }, [present, variant, initialFocusRef]);

  if (!present) return null;
  return createPortal(
    <div className={`ui-overlay ui-overlay-${variant}`} data-state={open ? "open" : "closing"} onAnimationEnd={event => {
      if (event.target === event.currentTarget && !openRef.current) setPresent(false);
    }} onMouseDown={event => {
      if (event.target === event.currentTarget && dismissible && open) onClose();
    }}>
      <div ref={dialogRef} className={`ui-dialog ui-dialog-${variant} ${className}`} role="dialog" aria-modal="true" aria-labelledby={`${id}-title`} aria-describedby={description ? `${id}-description` : undefined} tabIndex={-1}>
        <header className="ui-dialog-heading">
          <div><h2 id={`${id}-title`}>{title}</h2>{description && <p id={`${id}-description`}>{description}</p>}</div>
          <button type="button" className="ui-dialog-close" onClick={onClose} disabled={!dismissible || !open} aria-label="Đóng hộp thoại"><X size={20} /></button>
        </header>
        <div className="ui-dialog-body" inert={!open}>{children}</div>
      </div>
    </div>, document.body,
  );
}
