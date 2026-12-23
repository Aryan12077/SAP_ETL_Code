import { Link } from "react-router-dom";
import type { SqlCheck, SqlCheckTable } from "../../types/domain";
import { Badge } from "../ui";
import { fieldLabel } from "../../lib/fieldLabel";

const STATUS: Record<SqlCheckTable["status"], [string, "ok" | "warn" | "err" | undefined]> = {
  ready: ["Ready", "ok"], not_loaded: ["Not loaded yet", "warn"], missing_columns: ["Columns missing", "err"], missing: ["Not extracted", "err"],
};

export function RequirementsTable({ check, purposes }: { check: SqlCheck; purposes?: Record<string, string> }) {
  if (!check.tables.length) return <div className="subtle small">This SQL uses no SAP table placeholders.</div>;
  return (
    <div style={{ overflowX: "auto" }}>
      <table className="dt">
        <thead><tr><th>SAP table</th><th>Staging table</th><th>Status</th><th>Columns</th></tr></thead>
        <tbody>
          {check.tables.map((t) => {
            const [label, kind] = STATUS[t.status];
            return (
              <tr key={t.sapTable} className={t.status === "missing" || t.status === "missing_columns" ? "row-warn" : ""}>
                <td className="mono"><b>{t.sapTable}</b>{(purposes?.[t.sapTable] || t.description) && <div className="subtle small" style={{ fontFamily: "var(--font)" }}>{purposes?.[t.sapTable] || t.description}</div>}</td>
                <td className="mono small">
                  {t.table ? <>{t.schema}.{t.table}{!t.own && <div className="subtle" style={{ fontFamily: "var(--font)" }}>from pipeline <Link to={`/pipelines/${t.pipelineId}`}>{t.pipelineName}</Link></div>}</> : <span className="subtle">—</span>}
                </td>
                <td><Badge kind={kind} dot>{label}</Badge></td>
                <td className="small">
                  {t.columnsMissing.length ? <span style={{ color: "var(--err)" }}>missing: {t.columnsMissing.map((c) => fieldLabel(c.toUpperCase(), t.columnLabels?.[c])).join(", ")}</span>
                    : t.columnsNeeded.length ? <span className="subtle" title={t.columnsNeeded.map((c) => fieldLabel(c.toUpperCase(), t.columnLabels?.[c])).join("\n")}>✓ {t.columnsNeeded.length} used</span> : <span className="subtle">—</span>}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
