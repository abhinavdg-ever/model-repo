/** Archived chart tags (2026-12-16, user: "within users can the admin get option to archive ... hide certain tags";
 * "Hide charts, admins can show"). A chart carrying an archived tag is hidden in the chart list, Accuracy and the
 * Playground for everyone; an admin's "Show archived" (kept in this browser) sends X-Show-Archived: 1 and sees them
 * again. The backend takes the header only from an admin (app/main.py). */

const KEY = "review-ui.show-archived";

export function readShowArchived(): boolean {
  try {
    return localStorage.getItem(KEY) === "1";
  } catch {
    return false;
  }
}

export function writeShowArchived(show: boolean): void {
  try {
    if (show) localStorage.setItem(KEY, "1");
    else localStorage.removeItem(KEY);
  } catch {
    /* private window: the choice lasts for this page only */
  }
}

/** The header for an API call; empty when archived charts stay hidden. */
export function showArchivedHeader(): Record<string, string> {
  return readShowArchived() ? { "X-Show-Archived": "1" } : {};
}
