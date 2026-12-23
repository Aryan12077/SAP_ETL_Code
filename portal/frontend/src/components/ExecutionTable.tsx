import { Link } from "react-router-dom";
import type { ExecutionSummary } from "../types/domain";
import { fmtDateTime, fmtDuration, fmtNum, fmtRelative, triggerLabel } from "../lib/format";
import { RunStatusBadge, SimulatedTag } from "./ui";

export function ExecutionTable({ items, onOpen, showPipeline = true }: {
  items: ExecutionSummary[]; onOpen?: (id: string) => void; showPipeline?: boolean;
}) {
  return (
    <div className="table-wrap">
      <table className="dt">
        <thead>
          <tr>
            <th>Status</th>{showPipeline && <th>Pipeline</th>}<th>Started</th><th>Trigger</th>
            <th className="num">Duration</th><th className="num">Rows loaded</th><th>Run ID</th>
          </tr>
        </thead>
        <tbody>
          {items.map((e) => (
            <tr key={e.id} className={onOpen ? "clickable" : ""} onClick={() => onOpen?.(e.id)}>
              <td><RunStatusBadge status={e.status} /></td>
              {showPipeline && <td><Link to={`/pipelines/${e.pipelineId}`} onClick={(ev) => ev.stopPropagation()}>{e.pipelineName}</Link></td>}
              <td className="nowrap" title={fmtDateTime(e.startedAt)}>{fmtRelative(e.startedAt)}</td>
              <td className="subtle">{triggerLabel(e)}</td>
              <td className="num">{fmtDuration(e.durationMs)}</td>
              <td className="num">{fmtNum(e.rowsLoaded)}</td>
              <td className="mono small nowrap">{e.id} {e.simulated && <SimulatedTag />}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
