import { useRef, useState } from "react";
import { ArrowLeft, Download, Upload } from "lucide-react";
import PageMessage from "./PageMessage";
import {
  applyAllocation,
  downloadAllocationResults,
  downloadAllocationTemplate,
  errorDetail,
  previewAllocation,
  type AllocationResult,
} from "./api";

type Props = { onBack: () => void };

/** Allocation (2027-01-01, user: the AI Imaging POC UI requirement, "Allocating records"): Admins and Leads
 * assign records to reviewers, move them or unassign them from one .xlsx. Upload → preview (nothing changes) →
 * Apply → download the results. Only records in Review Pending change; one bad row never stops the others. */
export default function AllocationView({ onBack }: Props) {
  const [file, setFile] = useState<File | null>(null);
  const [result, setResult] = useState<AllocationResult | null>(null);
  const [busy, setBusy] = useState<"preview" | "apply" | "download" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);

  async function run(what: "preview" | "apply", chosen: File | null = file) {
    if (!chosen) return;
    setBusy(what);
    setError(null);
    try {
      setResult(await (what === "apply" ? applyAllocation(chosen) : previewAllocation(chosen)));
    } catch (err) {
      setResult(null);
      setError(errorDetail(err, what === "apply" ? "Could not apply the file" : "Could not read the file"));
    } finally {
      setBusy(null);
    }
  }

  async function download(what: () => Promise<void>) {
    setBusy("download");
    setError(null);
    try {
      await what();
    } catch (err) {
      setError(errorDetail(err, "Could not download"));
    } finally {
      setBusy(null);
    }
  }

  const rows = result?.rows ?? [];
  const count = (...names: string[]) => rows.filter((r) => names.includes(r.result)).length;
  const willChange = count("Will allocate", "Will deallocate");
  const resultClass = (name: string) =>
    name === "Error" ? "allocation-result-error" : name === "No change" ? "allocation-result-same" : "allocation-result-ok";

  return (
    <div className="workspace accuracy-view allocation-panel">
      <div className="workspace-header">
        <div className="workspace-header-start">
          <button type="button" className="back-btn" onClick={onBack}>
            <ArrowLeft size={15} aria-hidden="true" />
            Back
          </button>
          <div className="workspace-title">
            <h1>Allocation</h1>
            <p>Assign records to reviewers, move them to someone else, or unassign them, from one .xlsx file.</p>
          </div>
        </div>
      </div>

      {error ? (
        <PageMessage kind="error" onClose={() => setError(null)}>
          {error}
        </PageMessage>
      ) : null}

      <section className="accuracy-section" aria-label="Allocation upload">
        <p className="accuracy-note">
          One row per record: <strong>Record ID</strong> (the Chart column on History), <strong>User</strong> (email or
          username; needed to Allocate, optional to Deallocate) and <strong>Action</strong> (Allocate / Deallocate). Only
          records in Review Pending can be changed.
        </p>
        <div className="allocation-steps">
          <button
            type="button"
            className="landing-file-viewer-btn"
            disabled={busy !== null}
            onClick={() => void download(downloadAllocationTemplate)}
          >
            <Download size={15} aria-hidden="true" /> Download template
          </button>
          <input
            ref={input}
            type="file"
            accept=".xlsx"
            hidden
            onChange={(e) => {
              const chosen = e.target.files?.[0] ?? null;
              e.target.value = "";
              setFile(chosen);
              setResult(null);
              if (chosen) void run("preview", chosen);
            }}
          />
          <button
            type="button"
            className="landing-file-viewer-btn"
            disabled={busy !== null}
            onClick={() => input.current?.click()}
          >
            <Upload size={15} aria-hidden="true" /> {file ? "Upload another file" : "Upload file"}
          </button>
          {file ? <span className="accuracy-note">{file.name}</span> : null}
          {result && !result.applied ? (
            <button
              type="button"
              className="landing-file-viewer-btn primary"
              disabled={busy !== null || willChange === 0}
              title={willChange === 0 ? "No row would change anything" : `Carry out the ${willChange} change(s)`}
              onClick={() => void run("apply")}
            >
              {busy === "apply" ? "Applying…" : `Apply ${willChange} change(s)`}
            </button>
          ) : null}
          {result ? (
            <button
              type="button"
              className="landing-file-viewer-btn"
              disabled={busy !== null}
              onClick={() => void download(() => downloadAllocationResults(result))}
            >
              <Download size={15} aria-hidden="true" /> {result.applied ? "Download results" : "Download preview"}
            </button>
          ) : null}
        </div>

        {busy === "preview" ? <p className="accuracy-note">Reading the file…</p> : null}

        {result ? (
          <>
            <p className="accuracy-note">
              {result.applied
                ? "Done. What happened to every row:"
                : "Preview: what will happen to each record. Nothing has changed yet."}
            </p>
            <div className="allocation-summary">
              {result.applied ? (
                <>
                  <span>Allocated: {count("Allocated")}</span>
                  <span>Deallocated: {count("Deallocated")}</span>
                </>
              ) : (
                <>
                  <span>Will allocate: {count("Will allocate")}</span>
                  <span>Will deallocate: {count("Will deallocate")}</span>
                </>
              )}
              <span>No change: {count("No change")}</span>
              <span>Errors: {count("Error")}</span>
            </div>
            <table className="allocation-table">
              <thead>
                <tr>
                  <th>Row</th>
                  <th>Record ID</th>
                  <th>User</th>
                  <th>Action</th>
                  <th>Result</th>
                  <th>Why / what</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((r) => (
                  <tr key={`${r.row}-${r.record}`}>
                    <td>{r.row}</td>
                    <td>{r.record}</td>
                    <td>{r.user}</td>
                    <td>{r.action}</td>
                    <td className={resultClass(r.result)}>{r.result}</td>
                    <td>{r.message}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        ) : null}
      </section>
    </div>
  );
}
