/** The chart viewer's keys (2026-12-15, user), listed in the profile menu. None fires while typing in a box. */
export const KEYBOARD_SHORTCUTS: [string, string][] = [
  ["← / →", "Previous / next page"],
  ["Shift + →", "Next chart"],
  ["Tab", "Highlight the first ground-truth field, then edit the highlighted one"],
  ["↓ / ↑", "Highlight the next / previous field"],
  ["Enter", "Edit the highlighted field; Enter again saves it"],
  ["↓ / ↑ (editing)", "Keep the change, highlight the next / previous field"],
  ["Tab / Shift + Tab (editing)", "Keep the change, edit the next / previous field"],
  ["Esc", "Cancel the edit, then drop the highlight"],
  ["+ / − / 0", "Zoom in / out / 100%"],
];
