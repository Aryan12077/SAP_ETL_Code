import type { SqlPreview } from "../../types/domain";

export function ResultGrid({ preview }: { preview: SqlPreview }) {
  if (!preview.columns.length) return <div className="subtle" style={{ padding: 14 }}>The query returned no columns.</div>;
  return (
    <div className="result-grid">
      <table className="dt">
        <thead>
          <tr>
            <th className="subtle" style={{ width: 40 }}>#</th>
            {preview.columns.map((c, i) => <th key={i}>{c.name}<div className="subtle" style={{ fontWeight: 400, fontSize: 11 }}>{c.type}</div></th>)}
          </tr>
        </thead>
        <tbody>
          {preview.rows.map((r, i) => (
            <tr key={i}>
              <td className="subtle small">{i + 1}</td>
              {r.map((v, j) => <td key={j} className="mono-sm">{v === null || v === undefined ? <span className="subtle">null</span> : String(v)}</td>)}
            </tr>
          ))}
        </tbody>
      </table>
      {!preview.rows.length && <div className="subtle" style={{ padding: 14 }}>No rows. Check the joins and filters, or whether the staging tables are loaded.</div>}
    </div>
  );
}
