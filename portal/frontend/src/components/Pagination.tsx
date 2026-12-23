/* Pagination for every list in the portal. `usePaged` pages an in-memory list; for server-paged lists
   (activity log, table search) render <Pager> with the server's total. */
import { useEffect, useMemo, useState } from "react";
import { Icon } from "./ui";

export const PAGE_SIZES = [10, 25, 50, 100];

export function usePaged<T>(items: T[] | undefined, initialSize = 25, resetKey?: unknown) {
  const [page, setPage] = useState(1);
  const [size, setSize] = useState(initialSize);
  const total = items?.length ?? 0;
  const pages = Math.max(1, Math.ceil(total / size));
  // back to page 1 when filters change; stay in range when rows disappear
  useEffect(() => { setPage(1); }, [resetKey, size]);
  useEffect(() => { if (page > pages) setPage(pages); }, [page, pages]);
  const pageItems = useMemo(() => (items ?? []).slice((page - 1) * size, page * size), [items, page, size]);
  return {
    pageItems,
    pager: <Pager page={page} pageSize={size} total={total} onPage={setPage} onPageSize={setSize} />,
    page, size, total,
  };
}

function pageList(page: number, pages: number): (number | "…")[] {
  if (pages <= 7) return Array.from({ length: pages }, (_, i) => i + 1);
  const out: (number | "…")[] = [1];
  const lo = Math.max(2, page - 1), hi = Math.min(pages - 1, page + 1);
  if (lo > 2) out.push("…");
  for (let i = lo; i <= hi; i++) out.push(i);
  if (hi < pages - 1) out.push("…");
  out.push(pages);
  return out;
}

export function Pager({ page, pageSize, total, onPage, onPageSize, sizes = PAGE_SIZES, label = "rows" }: {
  page: number; pageSize: number; total: number; onPage: (p: number) => void; onPageSize?: (s: number) => void;
  sizes?: number[]; label?: string;
}) {
  const pages = Math.max(1, Math.ceil(total / pageSize));
  if (total === 0) return null;
  const from = (page - 1) * pageSize + 1;
  const to = Math.min(total, page * pageSize);
  return (
    <nav className="pager" aria-label="Pagination">
      <span className="subtle small">{from.toLocaleString()}–{to.toLocaleString()} of {total.toLocaleString()} {label}</span>
      <div className="grow" />
      {onPageSize && (
        <label className="small subtle row" style={{ gap: 6 }}>
          Rows per page
          <select className="select select-sm" value={pageSize} onChange={(e) => onPageSize(Number(e.target.value))} aria-label="Rows per page">
            {sizes.map((s) => <option key={s} value={s}>{s}</option>)}
          </select>
        </label>
      )}
      {pages > 1 && (
        <div className="pager-pages">
          <button type="button" className="pg" disabled={page === 1} onClick={() => onPage(page - 1)} aria-label="Previous page">
            <Icon name="arrowLeft" size={13} />
          </button>
          {pageList(page, pages).map((p, i) => p === "…"
            ? <span key={`e${i}`} className="pg gap">…</span>
            : <button key={p} type="button" className={`pg ${p === page ? "on" : ""}`} aria-current={p === page ? "page" : undefined} onClick={() => onPage(p)}>{p}</button>)}
          <button type="button" className="pg" disabled={page === pages} onClick={() => onPage(page + 1)} aria-label="Next page">
            <Icon name="chevronRight" size={13} />
          </button>
        </div>
      )}
    </nav>
  );
}
