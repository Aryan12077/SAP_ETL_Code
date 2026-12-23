/* T-code combobox: type-ahead search in the T-code registry (sap_tcode_extractor.py), never SAP.
   Free text is still accepted - the T-code is optional and only a label. */
import { useEffect, useId, useRef, useState } from "react";
import { useApi } from "../api";
import type { SapSystemType, TcodeItem, TcodePage } from "../types/domain";
import { Badge, Icon } from "./ui";

export function SystemBadges({ systems }: { systems: SapSystemType[] }) {
  return <span className="row gap-4" style={{ display: "inline-flex" }}>{systems.map((s) => <Badge key={s} kind={s === "HANA" ? "accent" : undefined}>{s === "HANA" ? "S/4" : "ECC"}</Badge>)}</span>;
}

export function TcodePicker({ value, onChange, onPick, system, invalid }: {
  value: string;
  onChange: (tcode: string) => void;
  /** called when a registry entry is chosen (not for free typing) */
  onPick?: (item: TcodeItem) => void;
  /** rank but do not hide T-codes of other systems */
  system?: SapSystemType;
  invalid?: boolean;
}) {
  const api = useApi();
  const listId = useId();
  const [open, setOpen] = useState(false);
  const [q, setQ] = useState(value);
  const [page, setPage] = useState<TcodePage | null>(null);
  const [loading, setLoading] = useState(false);
  const [active, setActive] = useState(0);
  const [selected, setSelected] = useState<TcodeItem | null>(null);
  const wrap = useRef<HTMLDivElement>(null);

  useEffect(() => { setQ(value); }, [value]);

  // what the current value is (description under the field), also for pipelines opened for editing
  useEffect(() => {
    if (!value) { setSelected(null); return; }
    if (selected?.tcode === value) return;
    let alive = true;
    api.getTcode(value).then((t) => alive && setSelected(t)).catch(() => alive && setSelected(null));
    return () => { alive = false; };
  }, [api, value]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (!open) return;
    let alive = true;
    setLoading(true);
    const t = window.setTimeout(async () => {
      try {
        const r = await api.searchTcodes({ q: q.trim(), limit: 25 });
        if (alive) { setPage(r); setActive(0); }
      } catch { if (alive) setPage(null); }
      finally { if (alive) setLoading(false); }
    }, 220);
    return () => { alive = false; window.clearTimeout(t); };
  }, [api, q, open]);

  useEffect(() => {
    const h = (e: MouseEvent) => { if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false); };
    document.addEventListener("mousedown", h);
    return () => document.removeEventListener("mousedown", h);
  }, []);

  const items = page?.items ?? [];
  // T-codes of the chosen source system first, others after (they still show which system has them)
  const ordered = system ? [...items.filter((i) => i.systems.includes(system)), ...items.filter((i) => !i.systems.includes(system))] : items;

  function pick(it: TcodeItem) {
    setSelected(it); setQ(it.tcode); setOpen(false);
    onChange(it.tcode); onPick?.(it);
  }

  return (
    <div className="combo" ref={wrap}>
      <div className="combo-input">
        <Icon name="search" size={14} />
        <input className={`input mono ${invalid ? "invalid" : ""}`} value={q} placeholder="Search T-code, description or program"
          role="combobox" aria-expanded={open} aria-controls={listId} aria-autocomplete="list"
          onFocus={() => setOpen(true)}
          onChange={(e) => {
            const t = e.target.value.toUpperCase().replace(/\s/g, "");
            setQ(e.target.value); setOpen(true); onChange(t);
          }}
          onKeyDown={(e) => {
            if (e.key === "ArrowDown") { e.preventDefault(); setOpen(true); setActive((a) => Math.min(a + 1, ordered.length - 1)); }
            else if (e.key === "ArrowUp") { e.preventDefault(); setActive((a) => Math.max(a - 1, 0)); }
            else if (e.key === "Enter" && open && ordered[active]) { e.preventDefault(); pick(ordered[active]); }
            else if (e.key === "Escape") setOpen(false);
          }} />
        {value && <button type="button" className="combo-clear" aria-label="Clear T-code" onClick={() => { setQ(""); setSelected(null); onChange(""); }}><Icon name="x" size={13} /></button>}
      </div>
      {selected && selected.tcode === value && !open && (
        <div className="combo-selected small">
          <b>{selected.description || "—"}</b>
          {selected.program && <span className="mono subtle"> · {selected.program}</span>}{" "}
          <SystemBadges systems={selected.systems} />
          {system && !selected.systems.includes(system) && <span className="warn-text"> · not in the {system === "HANA" ? "S/4HANA" : "ECC"} registry</span>}
        </div>
      )}
      {open && (
        <div className="combo-pop" id={listId} role="listbox">
          {page?.error && <div className="combo-note warn-text">{page.error.message} {page.error.hint} Showing catalogue T-codes.</div>}
          {page?.missing?.length ? <div className="combo-note subtle">No T-code registry for {page.missing.map((m) => m.system).join(", ")} yet ({page.missing[0].hint})</div> : null}
          {loading && !items.length ? <div className="combo-note subtle">Searching…</div> : !ordered.length ? (
            <div className="combo-note subtle">{q.trim() ? `No T-code matches "${q.trim()}". You can still keep it as a free label.` : "No T-codes."}</div>
          ) : ordered.map((it, i) => (
            <div key={it.tcode} role="option" aria-selected={i === active} className={`combo-opt ${i === active ? "on" : ""}`}
              onMouseEnter={() => setActive(i)} onMouseDown={(e) => { e.preventDefault(); pick(it); }}>
              <span className="mono combo-code">{it.tcode}</span>
              <span className="combo-desc">{it.description}{it.catalogue && <span className="subtle"> · {it.catalogue.source === "pipeline" ? "used by a pipeline" : "PICFARE catalogue"}</span>}</span>
              <span className="mono subtle small combo-prog">{it.program ?? ""}</span>
              <span className="combo-sys"><SystemBadges systems={it.systems} /></span>
            </div>
          ))}
          {page && page.total > 0 && (
            <div className="combo-foot subtle small">
              {page.total > items.length ? `Top ${items.length} of ${page.total.toLocaleString()} — type more to narrow down` : `${page.total.toLocaleString()} T-code${page.total === 1 ? "" : "s"}`}
              {page.source === "registry" && <> · from the T-code registry</>}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
