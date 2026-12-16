import { useContext, useEffect, useState, type ReactNode } from "react";
import { Lock } from "lucide-react";
import {
  GROUND_TRUTH_SAVED,
  getGroundTruthUpdates,
  setChartReview,
  type ChartGroundTruthUpdates,
  type GroundTruthUpdate,
  type PageGroundTruth,
} from "./api";
import { ChartReviewContext, SetChartReviewContext } from "./chartFrozen";
import { ClientViewContext } from "./clientView";
import { formatIst, serverTime } from "./istTime";
import { readSession } from "./session";

/** The ground-truth tabs that carry the banner. */
export type GroundTruthTab = Exclude<keyof ChartGroundTruthUpdates, "missing">;

/** "Last Updated By Bulk Upload on X" / "Last Updated By User: Y on X". */
export function lastUpdatedText(update: GroundTruthUpdate | undefined): string {
  if (!update?.at) return "Last Updated: no ground truth yet";
  if (update.bulk) return `Last Updated By Bulk Upload on ${formatIst(update.at)}`;
  return `Last Updated By User: ${update.by || "unknown"} on ${formatIst(update.at)}`;
}

/** One page's Last Updated: its last manual save, or its last spreadsheet load when that
 * came later (or there is no save). */
export function pageUpdate(gt: PageGroundTruth | null | undefined): GroundTruthUpdate {
  const manual = serverTime(gt?.reviewedAt)?.getTime() ?? null;
  const bulk = serverTime(gt?.bulkUploadedAt)?.getTime() ?? null;
  if (manual != null && (bulk == null || manual >= bulk)) {
    return { bulk: false, by: gt?.reviewedBy, at: gt?.reviewedAt };
  }
  if (bulk != null) return { bulk: true, at: gt?.bulkUploadedAt };
  return { bulk: false };
}

/** The constant banner at the top of Page Details, Encounter, Sequencing and Rejection
 * Rules (2026-10-28, user): who last updated the tab's ground truth and when (Page Details:
 * the page shown, ``update``; the other tabs: the chart), after "Chart Review Completed on
 * <date>" for a chart marked Reviewed (one line, 2026-10-29, user). An admin, or whoever marked it, can enable
 * review again from here. */
export default function GroundTruthBanner({
  folderId,
  tab,
  update,
  children,
}: {
  folderId: string;
  tab: GroundTruthTab;
  /** Shown instead of the chart's: Page Details passes the page's own. */
  update?: GroundTruthUpdate;
  /** A line under it in the same box (Page Details: the Page Confidence line, 2026-12-16). */
  children?: ReactNode;
}) {
  const review = useContext(ChartReviewContext);
  const onReviewChange = useContext(SetChartReviewContext);
  // Include Extracted: No (and the client's copy): as wide as the narrower Page Details.
  const finalOnly = useContext(ClientViewContext);
  const [updates, setUpdates] = useState<ChartGroundTruthUpdates | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [finishing, setFinishing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    let cancelled = false;
    const load = () =>
      getGroundTruthUpdates(folderId)
        .then((next) => !cancelled && setUpdates(next))
        .catch(() => !cancelled && setUpdates(null));
    const onSaved = (event: Event) => {
      if ((event as CustomEvent<string>).detail === folderId) void load();
    };
    void load();
    window.addEventListener(GROUND_TRUTH_SAVED, onSaved);
    return () => {
      cancelled = true;
      window.removeEventListener(GROUND_TRUTH_SAVED, onSaved);
    };
  }, [folderId]);

  useEffect(() => {
    setConfirming(false);
    setFinishing(false);
    setError(null);
  }, [folderId, review?.reviewed]);

  const user = readSession()?.user;
  const reviewed = review?.reviewed ? review : null;
  const canEnable =
    Boolean(reviewed) &&
    (user?.role === "admin" || (user?.id != null && reviewed?.reviewedById === user.id));

  // 2026-12-16 (user: "have like Save permanent"): mark the chart Reviewed from here -- its ground truth is frozen
  // (the landing page's Mark Reviewed). Reviewers and admins; an Admin, or whoever marked it, can enable review again.
  const canFinish = !reviewed && Boolean(user) && user?.role !== "viewer";

  async function savePermanently() {
    setBusy(true);
    setError(null);
    try {
      onReviewChange?.(await setChartReview(folderId, true));
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
      setFinishing(false);
    }
  }

  async function enableReview() {
    setBusy(true);
    setError(null);
    try {
      onReviewChange?.(await setChartReview(folderId, false));
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
    } finally {
      setBusy(false);
      setConfirming(false);
    }
  }

  return (
    <div className={`gt-banner${reviewed ? " is-reviewed" : ""}${finalOnly ? " is-final-only" : ""}`} role="status">
      <div className="gt-banner-line">
        {reviewed ? (
          <>
            <span
              className="gt-banner-locked"
              title={`Marked Reviewed by ${reviewed.reviewedBy || "a reviewer"}: the ground truth cannot be edited.${
                canEnable ? "" : " Reach out to an Admin to enable review."
              }`}
            >
              <Lock size={12} aria-hidden="true" /> Chart Review Completed on {formatIst(reviewed.reviewedAt)}
            </span>
            <span className="gt-banner-sep" aria-hidden="true">|</span>
          </>
        ) : null}
        <span>{lastUpdatedText(update ?? updates?.[tab])}</span>
        {canEnable ? (
          confirming ? (
            <span className="gt-banner-actions">
              Enable review? Its ground truth can be edited again.
              <button type="button" disabled={busy} onClick={() => void enableReview()}>
                {busy ? "Saving…" : "Enable"}
              </button>
              <button type="button" disabled={busy} onClick={() => setConfirming(false)}>
                Cancel
              </button>
            </span>
          ) : (
            <button type="button" className="gt-banner-enable" onClick={() => setConfirming(true)}>
              Enable review
            </button>
          )
        ) : null}
        {canFinish ? (
          finishing ? (
            <span className="gt-banner-actions gt-banner-enable">
              Save permanently? The chart is marked Reviewed and its ground truth can no longer be edited.
              <button type="button" disabled={busy} onClick={() => void savePermanently()}>
                {busy ? "Saving…" : "Save permanently"}
              </button>
              <button type="button" disabled={busy} onClick={() => setFinishing(false)}>
                Cancel
              </button>
            </span>
          ) : (
            <button
              type="button"
              className="gt-banner-enable"
              title="Mark the chart Reviewed: its ground truth is frozen (an Admin can enable review again)"
              onClick={() => setFinishing(true)}
            >
              <Lock size={11} aria-hidden="true" /> Save permanently
            </button>
          )
        ) : null}
      </div>
      {error ? <div className="gt-banner-line gt-banner-error">{error}</div> : null}
      {children}
    </div>
  );
}
