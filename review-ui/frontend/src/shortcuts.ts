/** The chart viewer's keys (2026-12-15, user), listed in the profile menu. None fires while typing in a box. */
export const KEYBOARD_SHORTCUTS: [string, string][] = [
  ["← / →", "Previous / next page"],
  ["Shift + →", "Next chart"],
  ["Tab / ↓", "Highlight the first / next ground-truth field"],
  ["Shift + Tab / ↑", "Highlight the previous field"],
  ["Enter", "Edit the highlighted field; Enter again saves it and highlights the next"],
  ["↓ / ↑ (editing)", "Walk the field's options"],
  ["Tab / Shift + Tab (editing)", "Keep the change, highlight the next / previous field"],
  ["Esc", "Cancel the edit, then drop the highlight"],
  ["+ / − / 0", "Zoom in / out / 100%"],
];
