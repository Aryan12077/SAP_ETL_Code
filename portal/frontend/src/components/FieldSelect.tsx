/* Searchable SAP field picker: shows "Client (MANDT)", searches business and technical names. */
import { useEffect, useMemo, useRef, useState } from "react";
import { fieldLabel, rankFields, type FieldInfo } from "../lib/fieldLabel";

export function FieldSelect({ fields, value, onChange, width = 260, placeholder = "— select field —", ariaLabel = "Field", allowEmpty }: {
  fields: FieldInfo[];
  value: string;
  onChange: (name: string) => void;
  width?: number | string;
  placeholder?: string;
  ariaLabel?: string;
  /** shows a first entry that clears the value */
  allowEmpty?: string;
}) {
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState("");
  const [hi, setHi] = useState(0);
  const box = useRef<HTMLDivElement>(null);
  const list = useRef<HTMLDivElement>(null);
  const current = fields.find((f) => f.name === value);
  const shown = useMemo(() => rankFields(fields, q), [fields, q]);
  const options: (FieldInfo | null)[] = allowEmpty && !q ? [null, ...shown] : shown;

  useEffect(() => {
    if (!open) return;
    const close = (e: MouseEvent) => { if (box.current && !box.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  useEffect(() => { setHi(0); }, [q, open]);
  useEffect(() => {
    list.current?.querySelector<HTMLElement>(`[data-i="${hi}"]`)?.scrollIntoView({ block: "nearest" });
  }, [hi]);

  const pick = (f: FieldInfo | null) => { onChange(f ? f.name : ""); setOpen(false); setQ(""); };
  const label = value ? fieldLabel(value, current?.description) : (allowEmpty ?? placeholder);

  return (
    <div className="field-select" ref={box} style={{ width }}>
      {open ? (
        <input className="input" autoFocus value={q} placeholder="Search business or technical name" aria-label={ariaLabel}
          onChange={(e) => setQ(e.target.value)}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") { e.preventDefault(); setHi((h) => Math.min(h + 1, options.length - 1)); }
            else if (e.key === "ArrowUp") { e.preventDefault(); setHi((h) => Math.max(h - 1, 0)); }
            else if (e.key === "Enter") { e.preventDefault(); if (options[hi] !== undefined) pick(options[hi]); }
            else if (e.key === "Escape") { setOpen(false); setQ(""); }
          }} />
      ) : (
        <button type="button" className="select field-select-btn" aria-label={ariaLabel} title={label}
          onClick={() => setOpen(true)}>
          <span className={value ? "" : "subtle"}>{label}</span>
        </button>
      )}
      {open && (
        <div className="field-select-list" ref={list} role="listbox">
          {options.length === 0 && <div className="subtle small" style={{ padding: "8px 10px" }}>No field matches “{q}”.</div>}
          {options.map((f, i) => (
            <div key={f ? f.name : "__empty"} data-i={i} role="option" aria-selected={f ? f.name === value : !value}
              className={`field-select-opt${i === hi ? " hi" : ""}${(f ? f.name === value : !value) ? " sel" : ""}`}
              onMouseEnter={() => setHi(i)} onMouseDown={(e) => { e.preventDefault(); pick(f); }}>
              {f ? <>
                <span>{f.description?.trim() || <span className="subtle">no description</span>}</span>
                <span className="mono subtle">{f.name}{f.isKey ? " · key" : ""}</span>
              </> : <span className="subtle">{allowEmpty}</span>}
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
