import { useEffect, useMemo, useState } from "react";
import { ArrowLeft, ChevronLeft, ChevronRight, RefreshCw, Search } from "lucide-react";
import PageMessage from "./PageMessage";
import { errorDetail, formatBatchLabel, formatRunLabel, getLlmCost, type LlmCostResponse } from "./api";
import { TopCheckFilter } from "./columnFilter";
import { formatIstPlain } from "./istTime";

type Props = {
  onBack: () => void;
  chartHref: (folderId: string) => string;
};

type Row = LlmCostResponse["items"][number];

/** 2026-12-20 (user: "llm cost add to review UI under the profile for admin"; "chart_name as row, types as
 * columns"; "Show number of pages"; "LLM Cost just name it"; "Format this same as other table. some 15 in a page and
 * paginate ... cost per page ... a row with cost per page across all and cost per chart (assuming 60 pages per
 * chart) ... filters by tag, run, batch"): chart_llm_cost, one row per chart's last run. */
const TYPE_LABELS: Record<string, string> = {
  rotation: "Rotation", readability: "Readability", blank_junk: "Blank / Junk", page_type: "Page Type",
  member: "Member", signature: "Signature", dos: "DOS", encounter: "Encounter", duplicates: "Duplicates",
  other: "Other",
};
const PAGE_SIZE = 15;
const BLANK = "(Blank)";

const num = (value: unknown) => Number(value ?? 0) || 0;

function money(value: unknown, digits = 4): string {
  const n = num(value);
  return n ? "$" + n.toFixed(digits) : "—";
}

function perPage(cost: number, pages: number): string {
  return pages > 0 && cost > 0 ? money(cost / pages) : "—";
}

function pageWindow(page: number, totalPages: number): number[] {
  const out = new Set([1, totalPages, page - 1, page, page + 1]);
  return [...out].filter((n) => n >= 1 && n <= totalPages).sort((a, b) => a - b);
}

const runOf = (r: Row) => formatRunLabel(r.run_id as string | null) || BLANK;
const batchOf = (r: Row) => formatBatchLabel(r.batch_id as string | null) || BLANK;
const tagsOf = (r: Row) => (Array.isArray(r.tags) && r.tags.length ? (r.tags as string[]) : [BLANK]);
const sorted = (values: Iterable<string>) => [...new Set(values)].sort((a, b) => a.localeCompare(b, undefined, { numeric: true }));

export default function LlmCostView({ onBack, chartHref }: Props) {
  const [data, setData] = useState<LlmCostResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [query, setQuery] = useState("");
  const [reload, setReload] = useState(0);
  const [tagPick, setTagPick] = useState<string[]>([]);
  const [runPick, setRunPick] = useState<string[]>([]);
  const [batchPick, setBatchPick] = useState<string[]>([]);
  const [page, setPage] = useState(1);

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

  const items = data?.items ?? [];
  const tagOptions = useMemo(() => sorted(items.flatMap(tagsOf)), [items]);
  const runOptions = useMemo(() => sorted(items.map(runOf)), [items]);
  const batchOptions = useMemo(
    () => sorted(items.filter((r) => !runPick.length || runPick.includes(runOf(r))).map(batchOf)),
    [items, runPick],
  );

  const rows = useMemo(() => {
    const q = query.trim().toLowerCase();
    return items.filter(
      (r) =>
        (!q || String(r.chart_name).toLowerCase().includes(q)) &&
        (!tagPick.length || tagsOf(r).some((t) => tagPick.includes(t))) &&
        (!runPick.length || runPick.includes(runOf(r))) &&
        (!batchPick.length || batchPick.includes(batchOf(r))),
    );
  }, [items, query, tagPick, runPick, batchPick]);

  useEffect(() => setPage(1), [query, tagPick, runPick, batchPick, reload]);
  const totalPages = Math.max(1, Math.ceil(rows.length / PAGE_SIZE));
  const current = Math.min(page, totalPages);
  const shownRows = rows.slice((current - 1) * PAGE_SIZE, current * PAGE_SIZE);

  const types = data?.types ?? [];
  // Types no chart in the filter spent anything on are left out.
  const shown = types.filter((t) => rows.some((r) => num(r[`${t}_cost`]) > 0));
  const sum = (key: string) => rows.reduce((total, r) => total + num(r[key]), 0);
  const pages = sum("pages");
  const llm = sum("llm_cost");
  const total = sum("total_cost");
  const perChart = data?.pages_per_chart ?? 60;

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

      <section className="accuracy-section" aria-label="Cost overall">
        <div className="landing-history-scroll">
          <table className="landing-history-table">
            <thead>
              <tr>
                <th>Charts</th>
                <th>Pages</th>
                <th>LLM cost</th>
                <th>Doc Intel</th>
                <th>Total cost</th>
                <th>LLM / page</th>
                <th>Total / page</th>
                <th>LLM / chart ({perChart} pages)</th>
                <th>Total / chart ({perChart} pages)</th>
              </tr>
            </thead>
            <tbody>
              <tr>
                <td className="landing-col-num">{rows.length}</td>
                <td className="landing-col-num">{pages}</td>
                <td className="landing-col-num">{money(llm)}</td>
                <td className="landing-col-num">{money(sum("docintel_cost"))}</td>
                <td className="landing-col-num">
                  <strong>{money(total)}</strong>
                </td>
                <td className="landing-col-num">{perPage(llm, pages)}</td>
                <td className="landing-col-num">
                  <strong>{perPage(total, pages)}</strong>
                </td>
                <td className="landing-col-num">{pages > 0 ? money((llm / pages) * perChart) : "—"}</td>
                <td className="landing-col-num">
                  <strong>{pages > 0 ? money((total / pages) * perChart) : "—"}</strong>
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <p className="accuracy-note">
          Doc Intel = pages with Final OCR 2 text × ${data?.docintel_per_page ?? 0.053} (counted even when a rerun reused
          the OCR). A batched LLM call is split evenly over the types it answered.
        </p>
      </section>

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
          <TopCheckFilter label="Tag" title="Tags" options={tagOptions} selected={tagPick} onChange={setTagPick} />
          <TopCheckFilter label="Run" title="Runs" options={runOptions} selected={runPick} onChange={setRunPick} />
          <TopCheckFilter label="Batch" title="Batches" options={batchOptions} selected={batchPick} onChange={setBatchPick} />
          <button type="button" className="back-btn" onClick={() => setReload((n) => n + 1)} title="Reload">
            <RefreshCw size={14} aria-hidden="true" />
          </button>
          <span className="review-log-count">
            {rows.length} chart{rows.length === 1 ? "" : "s"}
          </span>
        </div>
        <div className="landing-history-scroll">
          <table className="landing-history-table">
            <thead>
              <tr>
                <th>Chart ID</th>
                <th>Run</th>
                <th>Batch</th>
                <th>Last run (IST)</th>
                <th>Pages</th>
                <th>LLM calls</th>
                {shown.map((t) => (
                  <th key={t}>{TYPE_LABELS[t] ?? t}</th>
                ))}
                <th>LLM total</th>
                <th>Doc Intel pages</th>
                <th>Doc Intel</th>
                <th>Total</th>
                <th>LLM / page</th>
                <th>Total / page</th>
              </tr>
            </thead>
            <tbody>
              {shownRows.map((r) => (
                <tr key={String(r.chart_id)}>
                  <td className="landing-col-name" title={String(r.chart_name)}>
                    <a href={chartHref(String(r.chart_name))}>{String(r.chart_name)}</a>
                  </td>
                  <td className="landing-col-num">{runOf(r)}</td>
                  <td className="landing-col-num">{batchOf(r)}</td>
                  <td className="landing-col-updated">
                    {r.last_run_completed_at ? formatIstPlain(String(r.last_run_completed_at)) : "—"}
                  </td>
                  <td className="landing-col-num">{num(r.pages)}</td>
                  <td className="landing-col-num">{num(r.llm_calls)}</td>
                  {shown.map((t) => (
                    <td key={t} className="landing-col-num">
                      {money(r[`${t}_cost`])}
                    </td>
                  ))}
                  <td className="landing-col-num">
                    <strong>{money(r.llm_cost)}</strong>
                  </td>
                  <td className="landing-col-num">{num(r.docintel_pages)}</td>
                  <td className="landing-col-num">{money(r.docintel_cost)}</td>
                  <td className="landing-col-num">
                    <strong>{money(r.total_cost)}</strong>
                  </td>
                  <td className="landing-col-num">{perPage(num(r.llm_cost), num(r.pages))}</td>
                  <td className="landing-col-num">{perPage(num(r.total_cost), num(r.pages))}</td>
                </tr>
              ))}
              {rows.length === 0 ? (
                <tr>
                  <td colSpan={12 + shown.length} className="accuracy-note">
                    No charts{items.length ? " match the filters" : " yet: a chart appears after its next run"}.
                  </td>
                </tr>
              ) : null}
            </tbody>
            {rows.length ? (
              <tfoot>
                <tr>
                  <td>
                    <strong>Total ({rows.length})</strong>
                  </td>
                  <td />
                  <td />
                  <td />
                  <td className="landing-col-num">{pages}</td>
                  <td className="landing-col-num">{sum("llm_calls")}</td>
                  {shown.map((t) => (
                    <td key={t} className="landing-col-num">
                      {money(sum(`${t}_cost`))}
                    </td>
                  ))}
                  <td className="landing-col-num">
                    <strong>{money(llm)}</strong>
                  </td>
                  <td className="landing-col-num">{sum("docintel_pages")}</td>
                  <td className="landing-col-num">{money(sum("docintel_cost"))}</td>
                  <td className="landing-col-num">
                    <strong>{money(total)}</strong>
                  </td>
                  <td className="landing-col-num">
                    <strong>{perPage(llm, pages)}</strong>
                  </td>
                  <td className="landing-col-num">
                    <strong>{perPage(total, pages)}</strong>
                  </td>
                </tr>
              </tfoot>
            ) : null}
          </table>
        </div>
        {rows.length > PAGE_SIZE ? (
          <div className="landing-pagination" aria-label="LLM cost pagination">
            <span className="landing-pagination-meta">
              {(current - 1) * PAGE_SIZE + 1}–{Math.min(current * PAGE_SIZE, rows.length)} of {rows.length}
            </span>
            <div className="landing-pagination-controls">
              <button
                type="button"
                className="landing-page-btn"
                disabled={current <= 1}
                onClick={() => setPage(current - 1)}
                aria-label="Previous page"
              >
                <ChevronLeft size={14} />
              </button>
              {pageWindow(current, totalPages).map((n, idx, all) => (
                <span key={n} className="landing-page-num-wrap">
                  {idx > 0 && n - all[idx - 1] > 1 ? <span className="landing-page-ellipsis">…</span> : null}
                  <button
                    type="button"
                    className={`landing-page-num${n === current ? " active" : ""}`}
                    onClick={() => setPage(n)}
                    aria-label={`Page ${n}`}
                    aria-current={n === current ? "page" : undefined}
                  >
                    {n}
                  </button>
                </span>
              ))}
              <button
                type="button"
                className="landing-page-btn"
                disabled={current >= totalPages}
                onClick={() => setPage(current + 1)}
                aria-label="Next page"
              >
                <ChevronRight size={14} />
              </button>
            </div>
          </div>
        ) : null}
      </section>
    </div>
  );
}
