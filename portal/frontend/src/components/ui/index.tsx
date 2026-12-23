import { createContext, useCallback, useContext, useEffect, useId, useRef, useState, type ReactNode } from "react";
import { Icon } from "./Icon";
import type { ConnectionTestResult, ExecutionStatus, IssueLevel, PipelineStatus, TableRunStatus, ValidationIssue } from "../../types/domain";
import { errorText } from "../../lib/hooks";

export { Icon };

/* ---------------- Button ---------------- */
type BtnProps = React.ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: "primary" | "default" | "ghost" | "danger";
  size?: "sm" | "md" | "lg";
  loading?: boolean;
  icon?: string;
};
export function Button({ variant = "default", size = "md", loading, icon, children, className = "", disabled, ...rest }: BtnProps) {
  const cls = ["btn", variant !== "default" && `btn-${variant}`, size !== "md" && `btn-${size}`, className].filter(Boolean).join(" ");
  return (
    <button type="button" className={cls} disabled={disabled || loading} {...rest}>
      {loading ? <span className="spinner" /> : icon ? <Icon name={icon} size={size === "sm" ? 14 : 16} /> : null}
      {children}
    </button>
  );
}

/* ---------------- Card ---------------- */
export function Card({ title, subtitle, actions, children, footer, tight, className = "" }: {
  title?: ReactNode; subtitle?: ReactNode; actions?: ReactNode; children?: ReactNode; footer?: ReactNode; tight?: boolean; className?: string;
}) {
  return (
    <section className={`card ${className}`}>
      {(title || actions) && (
        <div className="card-head">
          <div className="grow">
            {title && <h2>{title}</h2>}
            {subtitle && <p>{subtitle}</p>}
          </div>
          {actions && <div className="row">{actions}</div>}
        </div>
      )}
      <div className={`card-body ${tight ? "tight" : ""}`}>{children}</div>
      {footer && <div className="card-foot">{footer}</div>}
    </section>
  );
}

export function PageHeader({ title, description, actions }: { title: ReactNode; description?: ReactNode; actions?: ReactNode }) {
  return (
    <div className="page-header">
      <div>
        <h1>{title}</h1>
        {description && <p>{description}</p>}
      </div>
      {actions && <div className="row">{actions}</div>}
    </div>
  );
}

/* ---------------- Badges ---------------- */
export function Badge({ kind, children, dot, className = "", title }: { kind?: "ok" | "warn" | "err" | "info" | "accent" | "outline"; children: ReactNode; dot?: boolean; className?: string; title?: string }) {
  return <span className={`badge ${kind ?? ""} ${className}`} title={title}>{dot && <span className="dot" />}{children}</span>;
}

const PIPE: Record<PipelineStatus, [string, "ok" | "warn" | "err" | "info" | undefined]> = {
  active: ["Active", "ok"], draft: ["Draft", "info"], disabled: ["Disabled", undefined],
};
export function PipelineStatusBadge({ status }: { status: PipelineStatus }) {
  const [l, k] = PIPE[status];
  return <Badge kind={k} dot>{l}</Badge>;
}
const EX: Record<ExecutionStatus | TableRunStatus, [string, "ok" | "warn" | "err" | "info" | "accent" | undefined]> = {
  queued: ["Queued", "info"], running: ["Running", "accent"], succeeded: ["Succeeded", "ok"], failed: ["Failed", "err"],
  cancelled: ["Cancelled", "warn"], pending: ["Pending", undefined], skipped: ["Skipped", undefined],
};
export function RunStatusBadge({ status }: { status: ExecutionStatus | TableRunStatus }) {
  const [l, k] = EX[status];
  return <Badge kind={k} dot className={status === "running" ? "running" : ""}>{l}</Badge>;
}
export function SimulatedTag() {
  return <Badge kind="warn" className="sq" title="Produced by the mock API — no real SAP or PostgreSQL call was made">Simulated</Badge>;
}

/* ---------------- Form fields ---------------- */
export function Field({ label, required, hint, error, children, className = "" }: {
  label?: ReactNode; required?: boolean; hint?: ReactNode; error?: string; children: ReactNode; className?: string;
}) {
  return (
    <div className={`field ${className}`}>
      {label && <label>{label}{required && <span className="req">*</span>}</label>}
      {children}
      {error ? <span className="ferr">{error}</span> : hint ? <span className="hint">{hint}</span> : null}
    </div>
  );
}

export function PasswordInput({ value, onChange, placeholder, hasStored, autoComplete = "new-password", id }: {
  value: string; onChange: (v: string) => void; placeholder?: string; hasStored?: boolean; autoComplete?: string; id?: string;
}) {
  const [show, setShow] = useState(false);
  return (
    <div className="input-group">
      <input id={id} className="input" type={show ? "text" : "password"} value={value} autoComplete={autoComplete}
        placeholder={placeholder ?? (hasStored ? "•••••••• stored — leave blank to keep" : "")}
        onChange={(e) => onChange(e.target.value)} spellCheck={false} />
      <Button className="icon-btn" icon={show ? "eyeOff" : "eye"} onClick={() => setShow((s) => !s)}
        aria-label={show ? "Hide password" : "Show password"} title={show ? "Hide" : "Show"} disabled={!value} />
    </div>
  );
}

export function Checkbox({ checked, onChange, label, disabled, indeterminate }: {
  checked: boolean; onChange: (v: boolean) => void; label?: ReactNode; disabled?: boolean; indeterminate?: boolean;
}) {
  const id = useId();
  return (
    <label className="check" htmlFor={id}>
      <input id={id} type="checkbox" checked={checked} disabled={disabled}
        ref={(el) => { if (el) el.indeterminate = !!indeterminate; }}
        onChange={(e) => onChange(e.target.checked)} />
      {label}
    </label>
  );
}

export function Segmented<T extends string>({ value, options, onChange }: {
  value: T; options: { value: T; label: ReactNode; disabled?: boolean; title?: string }[]; onChange: (v: T) => void;
}) {
  return (
    <div className="seg" role="radiogroup">
      {options.map((o) => (
        <button key={o.value} type="button" role="radio" aria-checked={o.value === value} className={o.value === value ? "on" : ""}
          disabled={o.disabled} title={o.title} onClick={() => onChange(o.value)}>{o.label}</button>
      ))}
    </div>
  );
}

/* ---------------- Feedback ---------------- */
/** Copy text to the clipboard. Falls back to execCommand where the Clipboard API is unavailable
 *  (the portal opened over plain http from another PC on the LAN is not a secure context). */
export async function copyText(text: string): Promise<boolean> {
  try {
    if (navigator.clipboard && window.isSecureContext) { await navigator.clipboard.writeText(text); return true; }
  } catch { /* fall back */ }
  const ta = document.createElement("textarea");
  ta.value = text; ta.setAttribute("readonly", ""); ta.style.position = "fixed"; ta.style.opacity = "0";
  document.body.appendChild(ta); ta.select();
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  document.body.removeChild(ta);
  return ok;
}

/** Small "Copy" button; `text` may be a function so it can read the rendered message. */
export function CopyButton({ text, label = "Copy" }: { text: string | (() => string); label?: string }) {
  const [state, setState] = useState<"idle" | "ok" | "fail">("idle");
  return (
    <button type="button" className="copy-btn" title="Copy the full message, e.g. to send it to support"
      onClick={async () => { const ok = await copyText(typeof text === "function" ? text() : text); setState(ok ? "ok" : "fail"); setTimeout(() => setState("idle"), 1800); }}>
      <Icon name={state === "ok" ? "check" : "copy"} size={13} /> {state === "ok" ? "Copied" : state === "fail" ? "Select and copy" : label}
    </button>
  );
}

/** Every error alert gets a Copy button (title + text + hint), so users can pass errors on. */
export function Alert({ kind, title, children, action, copy }: { kind: "ok" | "warn" | "err" | "info"; title?: ReactNode; children?: ReactNode; action?: ReactNode; copy?: boolean }) {
  const icon = kind === "ok" ? "ok" : kind === "err" ? "error" : kind === "warn" ? "alert" : "info";
  const body = useRef<HTMLDivElement>(null);
  const showCopy = copy ?? kind === "err";
  return (
    <div className={`alert ${kind}`} role={kind === "err" ? "alert" : "status"}>
      <Icon name={icon} />
      <div className="grow" ref={body} style={{ userSelect: "text" }}>
        {title && <div className="t">{title}</div>}
        {children && <div>{children}</div>}
      </div>
      {(action || showCopy) && <div className="alert-actions">{action}{showCopy && <CopyButton text={() => body.current?.innerText.trim() ?? ""} />}</div>}
    </div>
  );
}

export function ErrorAlert({ error, onRetry }: { error: unknown; onRetry?: () => void }) {
  const e = errorText(error);
  return (
    <Alert kind="err" title={e.message} action={onRetry && <Button size="sm" onClick={onRetry} icon="refresh">Retry</Button>}>
      {e.hint}{e.code && <span className="subtle"> ({e.code})</span>}
    </Alert>
  );
}

export function TestResultAlert({ result }: { result: ConnectionTestResult }) {
  return (
    <Alert kind={result.ok ? "ok" : "err"} title={<span className="row">{result.ok ? "Connection succeeded" : "Connection failed"}{result.simulated && <SimulatedTag />}</span>}>
      <div>{result.message}</div>
      {result.hint && <div className="mt-4"><b>What to check:</b> {result.hint}</div>}
      {result.details && (
        <div className="row wrap mt-8 gap-12 small">
          {Object.entries(result.details).map(([k, v]) => <span key={k}><span className="subtle">{k}:</span> {v}</span>)}
          {result.latencyMs !== undefined && <span><span className="subtle">Latency:</span> {result.latencyMs} ms</span>}
        </div>
      )}
    </Alert>
  );
}

export function Spinner() { return <span className="spinner" aria-label="Loading" />; }
export function Loading({ label = "Loading…" }: { label?: string }) {
  return <div className="loading-block"><Spinner /> {label}</div>;
}

export function EmptyState({ icon = "info", title, children, action }: { icon?: string; title: ReactNode; children?: ReactNode; action?: ReactNode }) {
  return (
    <div className="empty">
      <div className="ico"><Icon name={icon} size={20} /></div>
      <h3>{title}</h3>
      {children && <p>{children}</p>}
      {action}
    </div>
  );
}

export function Progress({ value, error }: { value: number; error?: boolean }) {
  return <div className={`progress ${error ? "err" : ""}`}><div style={{ width: `${Math.max(0, Math.min(100, value))}%` }} /></div>;
}

const LEVEL_ICON: Record<IssueLevel, string> = { error: "error", warning: "alert", info: "info" };
export function IssueList({ issues, empty, showStep }: { issues: ValidationIssue[]; empty?: ReactNode; showStep?: boolean }) {
  if (!issues.length) return <>{empty ?? null}</>;
  const sorted = [...issues].sort((a, b) => rankLevel(a.level) - rankLevel(b.level) || a.step - b.step);
  return (
    <div className="issues">
      {sorted.map((i, n) => (
        <div key={n} className={`issue ${i.level}`}>
          <Icon name={LEVEL_ICON[i.level]} />
          <div>
            <div>
              {showStep && <span className="subtle">Step {i.step} · </span>}
              {i.table && <b className="mono">{i.table}: </b>}
              {i.message}
            </div>
            {i.hint && <div className="h">{i.hint}</div>}
          </div>
        </div>
      ))}
    </div>
  );
}
const rankLevel = (l: IssueLevel) => (l === "error" ? 0 : l === "warning" ? 1 : 2);

/* ---------------- Tabs ---------------- */
export function Tabs<T extends string>({ value, tabs, onChange }: { value: T; tabs: { value: T; label: ReactNode }[]; onChange: (v: T) => void }) {
  return (
    <div className="tabs" role="tablist">
      {tabs.map((t) => (
        <button key={t.value} role="tab" aria-selected={t.value === value} className={`tab ${t.value === value ? "on" : ""}`} onClick={() => onChange(t.value)}>{t.label}</button>
      ))}
    </div>
  );
}

/* ---------------- Modal ---------------- */
export function Modal({ title, children, footer, onClose, wide }: { title: ReactNode; children: ReactNode; footer?: ReactNode; onClose: () => void; wide?: boolean }) {
  return (
    <div className="modal-back" onMouseDown={(e) => { if (e.target === e.currentTarget) onClose(); }}>
      <div className={`modal ${wide ? "wide" : ""}`} role="dialog" aria-modal="true">
        <div className="modal-head"><h2>{title}</h2><Button variant="ghost" className="icon-btn" icon="x" onClick={onClose} aria-label="Close" /></div>
        <div className="modal-body">{children}</div>
        {footer && <div className="modal-foot">{footer}</div>}
      </div>
    </div>
  );
}

/* ---------------- Confirm (in-app; never the browser's window.confirm, which embedded browsers suppress) ---------------- */
export interface ConfirmOptions { title: ReactNode; message?: ReactNode; confirmLabel?: string; cancelLabel?: string; danger?: boolean }
const ConfirmCtx = createContext<(o: ConfirmOptions) => Promise<boolean>>(async () => false);
export function ConfirmProvider({ children }: { children: ReactNode }) {
  const [req, setReq] = useState<(ConfirmOptions & { resolve: (ok: boolean) => void }) | null>(null);
  const ask = useCallback((o: ConfirmOptions) => new Promise<boolean>((resolve) => setReq({ ...o, resolve })), []);
  const close = (ok: boolean) => { req?.resolve(ok); setReq(null); };
  useEffect(() => {
    if (!req) return;
    const onKey = (e: KeyboardEvent) => { if (e.key === "Escape") close(false); };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }); // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <ConfirmCtx.Provider value={ask}>
      {children}
      {req && (
        <Modal title={req.title} onClose={() => close(false)}
          footer={<>
            <Button variant="ghost" onClick={() => close(false)}>{req.cancelLabel ?? "Cancel"}</Button>
            <Button variant={req.danger ? "danger" : "primary"} autoFocus onClick={() => close(true)}>{req.confirmLabel ?? "OK"}</Button>
          </>}>
          {typeof req.message === "string" ? <p style={{ margin: 0 }}>{req.message}</p> : req.message}
        </Modal>
      )}
    </ConfirmCtx.Provider>
  );
}
/** `if (!(await confirm({ title: "Delete X?", danger: true, confirmLabel: "Delete" }))) return;` */
export const useConfirm = () => useContext(ConfirmCtx);

/* ---------------- Toasts ---------------- */
interface Toast { id: number; text: string; kind: "ok" | "err" }
const ToastCtx = createContext<(text: string, kind?: "ok" | "err") => void>(() => {});
export function ToastProvider({ children }: { children: ReactNode }) {
  const [items, setItems] = useState<Toast[]>([]);
  const push = useCallback((text: string, kind: "ok" | "err" = "ok") => {
    const id = Date.now() + Math.random();
    setItems((x) => [...x, { id, text, kind }]);
    setTimeout(() => setItems((x) => x.filter((t) => t.id !== id)), 4200);
  }, []);
  return (
    <ToastCtx.Provider value={push}>
      {children}
      <div className="toast-wrap" aria-live="polite">
        {items.map((t) => <div key={t.id} className={`toast ${t.kind === "err" ? "err" : ""}`}><Icon name={t.kind === "err" ? "error" : "ok"} />{t.text}</div>)}
      </div>
    </ToastCtx.Provider>
  );
}
export const useToast = () => useContext(ToastCtx);
