import { useEffect, useMemo, useState } from "react";
import { ArrowLeft, RefreshCw, Search } from "lucide-react";
import PageMessage from "./PageMessage";
import { errorDetail, getLlmCost, type LlmCostResponse } from "./api";
import { formatIstPlain } from "./istTime";

type Props = {
  onBack: () => void;
  chartHref: (folderId: string) => string;
};

/** 2026-12-20 (user: "llm cost add to review UI under the profile for admin"; "chart_name as row, types as
 * columns"; "Show number of pages"; "LLM Cost just name it"): chart_llm_cost, one row per chart's last run. */
const TYPE_LABELS: Record<string, string> = {
  rotation: "Rotation", readability: "Readability", blank_junk: "Blank / Junk", page_type: "Page Type",
  member: "Member", signature: "Signature", dos: "DOS", encounter: "Encounter", duplicates: "Duplicates",
  other: "Other",
};

function money(value: unknown): string {
  const n = Number(value ?? 0);
  return n ? "$" + n.toFixed(4) : "—";
}

export default function LlmCostView({ onBack, chartHref }: Props) {
  const [data, setData] = useState<LlmCostResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [reload, setReload] = useState(0);

  useEffect(() => {
    let cancelled = false;
    getLlmCost()
      .then((res) => {
        if (!cancelled) setData(res);
      })
      .catch((err) => {
        if (!cancelled) setError(errorDetail(err, "Could not load the LLM cost"));
      });
    return () => {
      cancelled = true;
    };
  }, [reload]);

  const types = data?.types ?? [];
  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return (data?.items ?? []).filter((r) => !q || String(r.chart_name).toLowerCase().includes(q));
  }, [data, query]);
  // Types no chart spent anything on are left out.
  const shown = types.filter((t) => rows.some((r) => Number(r[`${t}_cost`] ?? 0) > 0));
  const sum = (key: string) => rows.reduce((total, r) => total + Number(r[key] ?? 0), 0);

  return (
    <div className="workspace accuracy-view review-log-view">
      <div className="workspace-header">
        <div className="workspace-header-start">
          <button type="button" className="back-btn" onClick={onBack}>
            <ArrowLeft size={15} aria-hidden="true" />
            Back
          </button>
          <div className="workspace-title">
            <h1>LLM Cost</h1>
          </div>
        </div>
      </div>

      {error ? (
        <PageMessage kind="error" onClose={() => setError(null)}>
          {error}
        </PageMessage>
      ) : null}
      {data?.missing_table ? (
        <p className="accuracy-note">The chart_llm_cost table is missing: run schema/migrate.sql, then re-run a chart.</p>
      ) : null}

      <section className="accuracy-section" aria-label="LLM cost by chart">
        <div className="review-log-toolbar">
          <label className="landing-search review-log-search">
            <Search size={14} aria-hidden="true" />
            <input
              type="search"
              placeholder="Search chart…"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              aria-label="Search charts"
            />
          </label>
          <button type="button" className="back-btn" onClick={() => setReload((n) => n + 1)} title="Reload">
            <RefreshCw size={14} aria-hidden="true" />
          </button>
          <span className="review-log-count">
            {rows.length} chart{rows.length === 1 ? "" : "s"}
          </span>
        </div>
        <div className="accuracy-table-wrap">
          <table className="accuracy-table">
            <thead>
              <tr>
                <th scope="col">Chart</th>
                <th scope="col">Last run</th>
                <th scope="col">Pages</th>
                <th scope="col">LLM calls</th>
                {shown.map((t) => (
                  <th key={t} scope="col">
                    {TYPE_LABELS[t] ?? t}
                  </th>
                ))}
                <th scope="col">LLM total</th>
                <th scope="col">Doc Intel</th>
                <th scope="col">Total</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={String(r.chart_id)}>
                  <th scope="row">
                    <a href={chartHref(String(r.chart_name))}>{String(r.chart_name)}</a>
                  </th>
                  <td>{r.last_run_completed_at ? formatIstPlain(String(r.last_run_completed_at)) : "—"}</td>
                  <td>{Number(r.pages ?? 0)}</td>
                  <td>{Number(r.llm_calls ?? 0)}</td>
                  {shown.map((t) => (
                    <td key={t}>{money(r[`${t}_cost`])}</td>
                  ))}
                  <td>
                    <strong>{money(r.llm_cost)}</strong>
                  </td>
                  <td>{money(r.docintel_cost)}</td>
                  <td>
                    <strong>{money(r.total_cost)}</strong>
                  </td>
                </tr>
              ))}
            </tbody>
            {rows.length ? (
              <tfoot>
                <tr>
                  <th scope="row">Total</th>
                  <td />
                  <td>{sum("pages")}</td>
                  <td>{sum("llm_calls")}</td>
                  {shown.map((t) => (
                    <td key={t}>{money(sum(`${t}_cost`))}</td>
                  ))}
                  <td>
                    <strong>{money(sum("llm_cost"))}</strong>
                  </td>
                  <td>{money(sum("docintel_cost"))}</td>
                  <td>
                    <strong>{money(sum("total_cost"))}</strong>
                  </td>
                </tr>
              </tfoot>
            ) : null}
          </table>
        </div>
      </section>
    </div>
  );
}
