import { SCORING_MODES, type ScoringMode } from "./clientView";
import { useEffect, useRef, useState } from "react";
import { ClipboardList, Database, FlaskConical, Gauge, Layers, LogOut, Search, Users } from "lucide-react";
import { type DbStore } from "./dbBackend";
import { roleLabel } from "./UsersView";

type Props = {
  displayName?: string;
  initials?: string;
  /** The signed-in user's role, shown under the name (Admin / Reviewer / Viewer). */
  role?: string;
  currentView?: "landing" | "folder" | "accuracy" | "manual-review" | "playground" | "users" | "search" | "review-log";
  /** Admins only: given, the menu offers the Playground. */
  onOpenPlayground?: () => void;
  /** Admins only: given, the menu offers Users (create a user / reset a password). */
  onOpenUsers?: () => void;
  /** Admins only: given, the menu offers Search (a word in the Tesseract OCR). */
  onOpenSearch?: () => void;
  /** Every user: their own history of ground-truth saves. */
  onOpenReviewLog?: () => void;
  /** Include Extracted: Yes scores on the better of Final and Extracted; No on the Final
   * alone, and every tab hides the Extracted values, as the client's copy does. */
  /** 2026-11-30 (user): what accuracy scores on -- Only E | Only F | Both. */
  scoringMode?: ScoringMode;
  /** Admins only: given, the menu's Yes / No can be switched; otherwise it shows the setting. */
  onChangeScoringMode?: (mode: ScoringMode) => void;
  /** Admins only (2026-11-14): the store this browser reads, and the ones it can switch to. */
  dbStore?: DbStore;
  dbStores?: DbStore[];
  onChangeDbStore?: (store: DbStore) => void;
  /** Admins on the Accuracy view (2026-11-25, user): Page Type / Codability calibration on the
   * pages listed. ``status`` names what is calibrated; each action resolves to an error or null. */
  calibration?: { status: string; on: boolean; calibrate: () => Promise<string | null>; reset: () => Promise<string | null> };
  onLogout: () => void;
};

export default function UserProfileMenu({
  displayName = "imaging-user",
  initials = "IU",
  role,
  currentView = "landing",
  onOpenPlayground,
  onOpenUsers,
  onOpenSearch,
  onOpenReviewLog,
  scoringMode = "both",
  onChangeScoringMode,
  dbStore,
  dbStores = [],
  onChangeDbStore,
  calibration,
  onLogout,
}: Props) {
  const [open, setOpen] = useState(false);
  const [calibrationNote, setCalibrationNote] = useState<string | null>(null);
  const calibrate = (action: () => Promise<string | null>, busy: string) => {
    setCalibrationNote(busy);
    void action().then((error) => setCalibrationNote(error));
  };
  const rootRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!open) return;
    function onDocClick(e: MouseEvent) {
      if (!rootRef.current?.contains(e.target as Node)) setOpen(false);
    }
    function onKey(e: KeyboardEvent) {
      if (e.key === "Escape") setOpen(false);
    }
    const timer = window.setTimeout(() => {
      document.addEventListener("mousedown", onDocClick);
    }, 0);
    document.addEventListener("keydown", onKey);
    return () => {
      window.clearTimeout(timer);
      document.removeEventListener("mousedown", onDocClick);
      document.removeEventListener("keydown", onKey);
    };
  }, [open]);

  return (
    <div className="user-menu" ref={rootRef}>
      <button
        type="button"
        className={`user-avatar-btn${open ? " open" : ""}`}
        onClick={() => setOpen((v) => !v)}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-label="User profile"
        title={displayName}
      >
        <span className="user-avatar">{initials}</span>
      </button>
      {open ? (
        <div className="user-menu-dropdown" role="menu">
          <div className="user-menu-header">
            <div>
              <strong>{displayName}</strong>
              <p>Signed in{role ? ` · ${roleLabel(role)}` : ""}</p>
            </div>
          </div>


          <div
            className="user-menu-item include-extracted-row"
            role="group"
            aria-label="Score accuracy on"
            title="Only E: the Extracted values. Only F: the Final values (the Extracted column is hidden, as the client's copy shows it). Both: the better of Final and Extracted."
          >
            <Layers size={14} aria-hidden="true" />
            <span className="user-menu-switch-label">Score on</span>
            <span className="include-extracted">
              {SCORING_MODES.map(({ mode, short, label }) => (
                <button
                  key={mode}
                  type="button"
                  className={`include-extracted-option${scoringMode === mode ? " is-active" : ""}`}
                  aria-pressed={scoringMode === mode}
                  title={`Score on ${label}`}
                  disabled={!onChangeScoringMode}
                  onClick={() => {
                    if (scoringMode !== mode) onChangeScoringMode?.(mode);
                  }}
                >
                  {short}
                </button>
              ))}
            </span>
          </div>

          {onChangeDbStore && dbStores.length > 1 ? (
            <div
              className="user-menu-item include-extracted-row"
              role="group"
              aria-label="DB"
              title="Admins only, this browser only: read and write Postgres or Cosmos, to compare them. Everyone else stays on the deployment's store."
            >
              <Database size={14} aria-hidden="true" />
              <span className="user-menu-switch-label">DB</span>
              <span className="include-extracted">
                {dbStores.map((store) => (
                  <button
                    key={store}
                    type="button"
                    className={`include-extracted-option${dbStore === store ? " is-active" : ""}`}
                    aria-pressed={dbStore === store}
                    onClick={() => {
                      if (dbStore !== store) onChangeDbStore(store);
                    }}
                  >
                    {store === "cosmos" ? "Cosmos" : "Postgres"}
                  </button>
                ))}
              </span>
            </div>
          ) : null}

          {calibration ? (
            <>
              {/* 2026-11-25 (user): one row, an Off | On switch like the others. On fits Page Type /
                  Codability to their measured accuracy on the pages listed; Off goes back to the raw
                  confidence. To refit after changing the filter: Off, then On. */}
              <div
                className="user-menu-item include-extracted-row"
                role="group"
                aria-label="Calibrate Confidence"
                title={`On: Page Type / Codability confidence fitted to its measured accuracy on the pages listed (the current filter). Off: the raw confidence. Now: ${calibration.status}. To refit on other pages: Off, then On.`}
              >
                <Gauge size={14} aria-hidden="true" />
                <span className="user-menu-switch-label">Calibrate Confidence</span>
                <span className="include-extracted">
                  {(["Off", "On"] as const).map((choice) => {
                    const on = choice === "On";
                    return (
                      <button
                        key={choice}
                        type="button"
                        className={`include-extracted-option${calibration.on === on ? " is-active" : ""}`}
                        aria-pressed={calibration.on === on}
                        onClick={() => {
                          if (calibration.on === on) return;
                          if (on) calibrate(calibration.calibrate, "Calibrating…");
                          else calibrate(calibration.reset, "Clearing…");
                        }}
                      >
                        {choice}
                      </button>
                    );
                  })}
                </span>
              </div>
              {calibrationNote ? <p className="user-menu-note">{calibrationNote}</p> : null}
            </>
          ) : null}

          {onOpenReviewLog && currentView !== "review-log" ? (
            <button
              type="button"
              className="user-menu-item"
              role="menuitem"
              onClick={() => {
                setOpen(false);
                onOpenReviewLog();
              }}
            >
              <ClipboardList size={14} aria-hidden="true" />
              Review Log
            </button>
          ) : null}

          {onOpenPlayground && currentView !== "playground" ? (
            <button
              type="button"
              className="user-menu-item"
              role="menuitem"
              onClick={() => {
                setOpen(false);
                onOpenPlayground();
              }}
            >
              <FlaskConical size={14} aria-hidden="true" />
              Playground
            </button>
          ) : null}

          {onOpenSearch && currentView !== "search" ? (
            <button
              type="button"
              className="user-menu-item"
              role="menuitem"
              onClick={() => {
                setOpen(false);
                onOpenSearch();
              }}
            >
              <Search size={14} aria-hidden="true" />
              Search
            </button>
          ) : null}

          {onOpenUsers && currentView !== "users" ? (
            <button
              type="button"
              className="user-menu-item"
              role="menuitem"
              onClick={() => {
                setOpen(false);
                onOpenUsers();
              }}
            >
              <Users size={14} aria-hidden="true" />
              User Management
            </button>
          ) : null}

          <button
            type="button"
            className="user-menu-item"
            role="menuitem"
            onClick={() => {
              setOpen(false);
              onLogout();
            }}
          >
            <LogOut size={14} aria-hidden="true" />
            Log out
          </button>
        </div>
      ) : null}
    </div>
  );
}
