import { Fragment, useEffect, useRef, useState } from "react";
import { Archive, Bot, Layers, ClipboardList, Database, DollarSign, FlaskConical, Keyboard, LogOut, Search, Users } from "lucide-react";
import { KEYBOARD_SHORTCUTS } from "./shortcuts";
import { type ExtractedMode } from "./extractedMode";
import { type DbStore } from "./dbBackend";
import { LATEST, type DeploymentChoice } from "./deployment";
import { roleLabel } from "./UsersView";

type Props = {
  displayName?: string;
  initials?: string;
  /** The signed-in user's role, shown under the name (Admin / Reviewer / Viewer). */
  role?: string;
  currentView?: "landing" | "folder" | "accuracy" | "manual-review" | "playground" | "users" | "search" | "review-log" | "llm-cost" | "allocation";
  /** Admins only: given, the menu offers the Playground. */
  onOpenPlayground?: () => void;
  /** Admins only: given, the menu offers Users (create a user / reset a password). */
  onOpenUsers?: () => void;
  /** Admins only: given, the menu offers Search (a word in the Tesseract OCR). */
  onOpenSearch?: () => void;
  /** Admins only (2026-12-20): given, the menu offers LLM Cost (cost by chart). */
  onOpenLlmCost?: () => void;
  /** Every user: their own history of ground-truth saves. */
  onOpenReviewLog?: () => void;
  /** Admins only (2026-11-14): the store this browser reads, and the ones it can switch to. */
  dbStore?: DbStore;
  dbStores?: DbStore[];
  onChangeDbStore?: (store: DbStore) => void;
  /** 2026-12-08 (user): admins on our copy: the chart view's Extracted, No LLM or LLM. */
  extractedMode?: ExtractedMode;
  onChangeExtractedMode?: (mode: ExtractedMode) => void;
  /** 2026-12-16 (user): admins: charts with an archived tag hidden (default) or shown. */
  showArchived?: boolean;
  onChangeShowArchived?: (show: boolean) => void;
  /** 2026-12-27 (user): Cosmos deployment versions: latest by default, a chosen one, some left out. */
  deployments?: string[];
  deploymentChoice?: DeploymentChoice;
  onChangeDeployment?: (choice: DeploymentChoice) => void;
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
  onOpenLlmCost,
  onOpenReviewLog,
  dbStore,
  dbStores = [],
  onChangeDbStore,
  extractedMode = "llm",
  onChangeExtractedMode,
  showArchived = false,
  onChangeShowArchived,
  deployments = [],
  deploymentChoice = { version: LATEST, exclude: [] },
  onChangeDeployment,
  onLogout,
}: Props) {
  const [open, setOpen] = useState(false);
  const [keysOpen, setKeysOpen] = useState(false);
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

          {onChangeExtractedMode ? (
            <div
              className="user-menu-item include-extracted-row"
              role="group"
              aria-label="Extracted"
              title="This browser: the chart view's Extracted member name, DOB, DOS and Blank / Junk as extraction read them (No LLM) or after the LLM (LLM, the default). The Accuracy page has its own No LLM | LLM | Final."
            >
              <Bot size={14} aria-hidden="true" />
              <span className="user-menu-switch-label">Extracted</span>
              <span className="include-extracted">
                {(["raw", "llm"] as const).map((mode) => (
                  <button
                    key={mode}
                    type="button"
                    className={`include-extracted-option${extractedMode === mode ? " is-active" : ""}`}
                    aria-pressed={extractedMode === mode}
                    onClick={() => {
                      if (extractedMode !== mode) onChangeExtractedMode(mode);
                    }}
                  >
                    {mode === "llm" ? "LLM" : "No LLM"}
                  </button>
                ))}
              </span>
            </div>
          ) : null}

          {onChangeShowArchived ? (
            <div
              className="user-menu-item include-extracted-row"
              role="group"
              aria-label="Archived charts"
              title="This browser: charts with an archived tag (Users page) are hidden for everyone; Show lists them again for you."
            >
              <Archive size={14} aria-hidden="true" />
              <span className="user-menu-switch-label">Archived</span>
              <span className="include-extracted">
                {([false, true] as const).map((show) => (
                  <button
                    key={String(show)}
                    type="button"
                    className={`include-extracted-option${showArchived === show ? " is-active" : ""}`}
                    aria-pressed={showArchived === show}
                    onClick={() => {
                      if (showArchived !== show) onChangeShowArchived(show);
                    }}
                  >
                    {show ? "Show" : "Hide"}
                  </button>
                ))}
              </span>
            </div>
          ) : null}

          {onChangeDeployment && deployments.length ? (
            <div
              className="user-menu-item include-extracted-row deployment-row"
              role="group"
              aria-label="Deployment"
              title="This browser: which deployment's output to show. Latest = each chart's newest version not left out. Untick a version to leave it out."
            >
              <Layers size={14} aria-hidden="true" />
              <span className="user-menu-switch-label">Deployment</span>
              <select
                value={deploymentChoice.version}
                onChange={(e) => onChangeDeployment({ ...deploymentChoice, version: e.target.value })}
              >
                <option value={LATEST}>Latest</option>
                {deployments.map((v) => (
                  <option key={v} value={v}>
                    {v}
                  </option>
                ))}
              </select>
              {deployments.length > 1 ? (
                <span className="deployment-include">
                  {deployments.map((v) => {
                    const kept = !deploymentChoice.exclude.includes(v);
                    return (
                      <label key={v} title={kept ? `Leave ${v} out` : `Show ${v} again`}>
                        <input
                          type="checkbox"
                          checked={kept}
                          onChange={() =>
                            onChangeDeployment({
                              ...deploymentChoice,
                              exclude: kept
                                ? [...deploymentChoice.exclude, v]
                                : deploymentChoice.exclude.filter((x) => x !== v),
                            })
                          }
                        />
                        {v}
                      </label>
                    );
                  })}
                </span>
              ) : null}
            </div>
          ) : null}

          {/* 2026-12-02 (user): Calibrate Confidence removed from the menu. */}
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

          {onOpenLlmCost && currentView !== "llm-cost" ? (
            <button
              type="button"
              className="user-menu-item"
              role="menuitem"
              onClick={() => {
                setOpen(false);
                onOpenLlmCost();
              }}
            >
              <DollarSign size={14} aria-hidden="true" />
              LLM Cost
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

          {/* 2026-12-15 (user): the chart viewer's keyboard shortcuts, in the home page menu. */}
          <button
            type="button"
            className="user-menu-item"
            role="menuitem"
            aria-expanded={keysOpen}
            onClick={() => setKeysOpen((v) => !v)}
          >
            <Keyboard size={14} aria-hidden="true" />
            Keyboard Shortcuts
          </button>
          {keysOpen ? (
            <div className="viewer-menu-shortcuts user-menu-shortcuts" aria-label="Keyboard shortcuts">
              <dl>
                {KEYBOARD_SHORTCUTS.map(([keys, what]) => (
                  <Fragment key={keys}><dt><kbd>{keys}</kbd></dt><dd>{what}</dd></Fragment>
                ))}
              </dl>
            </div>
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
