/* SQL text area with line numbers. Ctrl/Cmd+Enter runs the preview, Tab indents. No external editor library.
 * `fill`: the editor takes the height of its container and scrolls inside (no page scrolling for long queries). */
import { useRef, type KeyboardEvent } from "react";

export function SqlEditor({ value, onChange, onRun, readOnly, minRows = 16, label = "SQL", insertRef, fill, autoFocus }: {
  value: string;
  onChange?: (v: string) => void;
  onRun?: () => void;
  readOnly?: boolean;
  minRows?: number;
  label?: string;
  /** receives a function that inserts text at the cursor (used by the staging browser) */
  insertRef?: (fn: (text: string) => void) => void;
  fill?: boolean;
  autoFocus?: boolean;
}) {
  const ta = useRef<HTMLTextAreaElement>(null);
  const gutter = useRef<HTMLDivElement>(null);
  const lines = fill ? value.split("\n").length : Math.max(minRows, value.split("\n").length);

  insertRef?.((text: string) => {
    const el = ta.current;
    if (!el || readOnly || !onChange) return;
    const { selectionStart: a, selectionEnd: b } = el;
    const next = value.slice(0, a) + text + value.slice(b);
    onChange(next);
    requestAnimationFrame(() => { el.focus(); el.selectionStart = el.selectionEnd = a + text.length; });
  });

  function key(e: KeyboardEvent<HTMLTextAreaElement>) {
    if ((e.ctrlKey || e.metaKey) && e.key === "Enter") { e.preventDefault(); onRun?.(); return; }
    if (e.key === "Tab" && !readOnly && onChange) {
      e.preventDefault();
      const el = e.currentTarget;
      const { selectionStart: a, selectionEnd: b } = el;
      onChange(value.slice(0, a) + "    " + value.slice(b));
      requestAnimationFrame(() => { el.selectionStart = el.selectionEnd = a + 4; });
    }
  }

  return (
    <div className={`sql-editor${fill ? " fill" : ""}`}>
      <div className="sql-gutter" ref={gutter} aria-hidden="true">
        {Array.from({ length: lines }, (_, i) => <div key={i}>{i + 1}</div>)}
      </div>
      <textarea ref={ta} className="sql-text" aria-label={label} spellCheck={false} value={value} readOnly={readOnly}
        rows={fill ? undefined : lines} autoFocus={autoFocus} onChange={(e) => onChange?.(e.target.value)} onKeyDown={key}
        onScroll={(e) => { if (gutter.current) gutter.current.scrollTop = e.currentTarget.scrollTop; }} />
    </div>
  );
}
