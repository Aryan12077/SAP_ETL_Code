/* Line-by-line difference between the base template's SQL and the user's version. */
import { useMemo } from "react";

type Line = { kind: "same" | "add" | "del"; text: string; a?: number; b?: number };

export function diffLines(base: string, mine: string): Line[] {
  const a = base.replace(/\r\n/g, "\n").split("\n");
  const b = mine.replace(/\r\n/g, "\n").split("\n");
  const n = a.length, m = b.length;
  if (n * m > 4_000_000) {   // very long SQL: no alignment, just both texts
    return [...a.map((t, i) => ({ kind: "del" as const, text: t, a: i + 1 })), ...b.map((t, j) => ({ kind: "add" as const, text: t, b: j + 1 }))];
  }
  const eq = (x: string, y: string) => x.trimEnd() === y.trimEnd();
  const L = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let i = n - 1; i >= 0; i--) for (let j = m - 1; j >= 0; j--) L[i][j] = eq(a[i], b[j]) ? L[i + 1][j + 1] + 1 : Math.max(L[i + 1][j], L[i][j + 1]);
  const out: Line[] = [];
  let i = 0, j = 0;
  while (i < n && j < m) {
    if (eq(a[i], b[j])) { out.push({ kind: "same", text: b[j], a: i + 1, b: j + 1 }); i++; j++; }
    else if (L[i + 1][j] >= L[i][j + 1]) { out.push({ kind: "del", text: a[i], a: i + 1 }); i++; }
    else { out.push({ kind: "add", text: b[j], b: j + 1 }); j++; }
  }
  while (i < n) { out.push({ kind: "del", text: a[i], a: i + 1 }); i++; }
  while (j < m) { out.push({ kind: "add", text: b[j], b: j + 1 }); j++; }
  return out;
}

export function SqlDiff({ base, mine, baseLabel = "Base", mineLabel = "Yours" }: { base: string; mine: string; baseLabel?: string; mineLabel?: string }) {
  const lines = useMemo(() => diffLines(base, mine), [base, mine]);
  const added = lines.filter((l) => l.kind === "add").length;
  const removed = lines.filter((l) => l.kind === "del").length;
  return (
    <div className="sql-diff">
      <div className="small subtle" style={{ padding: "6px 10px", borderBottom: "1px solid var(--border)" }}>
        {added || removed
          ? <><span className="diff-add-t">+{added}</span> line{added === 1 ? "" : "s"} in {mineLabel.toLowerCase()} · <span className="diff-del-t">−{removed}</span> line{removed === 1 ? "" : "s"} from {baseLabel.toLowerCase()}</>
          : "No differences."}
      </div>
      <pre className="mono">
        {lines.map((l, k) => (
          <div key={k} className={`diff-${l.kind}`}>
            <span className="diff-n">{l.a ?? ""}</span><span className="diff-n">{l.b ?? ""}</span>
            <span className="diff-s">{l.kind === "add" ? "+" : l.kind === "del" ? "−" : " "}</span>{l.text || " "}
          </div>
        ))}
      </pre>
    </div>
  );
}
