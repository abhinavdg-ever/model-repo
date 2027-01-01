import { useEffect, useState } from "react";
import { formatIst } from "./istTime";
import { ArrowLeft, Eye, EyeOff, KeyRound, ShieldCheck, UserPlus } from "lucide-react";
import PageMessage from "./PageMessage";
import { readSession } from "./session";
import {
  createUser,
  errorDetail,
  listUsers,
  resetUserPassword,
  setUserRole,
  getAdminTags,
  setTagArchived,
  type AdminTag,
  type UserRole,
  type UserRow,
} from "./api";

type Props = { onBack: () => void };
type Mode = "create" | "reset" | "role";

const MIN_PASSWORD = 8;
const ROLE_LABEL: Record<UserRole, string> = { admin: "Admin", lead: "Lead", reviewer: "Reviewer", viewer: "Viewer" };

export function roleLabel(role: string | undefined): string {
  return ROLE_LABEL[(role ?? "") as UserRole] ?? (role ? role[0].toUpperCase() + role.slice(1) : "");
}

/** A password box with an eye button that shows / hides what was typed. */
function PasswordInput({ value, onChange }: { value: string; onChange: (value: string) => void }) {
  const [shown, setShown] = useState(false);
  return (
    <div className="password-field">
      <input
        type={shown ? "text" : "password"}
        value={value}
        autoComplete="new-password"
        onChange={(e) => onChange(e.target.value)}
      />
      <button
        type="button"
        className="password-eye"
        onClick={() => setShown((v) => !v)}
        aria-label={shown ? "Hide password" : "Show password"}
        aria-pressed={shown}
        title={shown ? "Hide password" : "Show password"}
      >
        {shown ? <EyeOff size={15} aria-hidden="true" /> : <Eye size={15} aria-hidden="true" />}
      </button>
    </div>
  );
}

/** Admins only: create a user, or reset an existing user's password. */
export default function UsersView({ onBack }: Props) {
  const [mode, setMode] = useState<Mode>("create");
  const [users, setUsers] = useState<UserRow[]>([]);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [username, setUsername] = useState("");
  const [name, setName] = useState("");
  const [role, setRole] = useState<UserRole>("reviewer");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  async function load() {
    try {
      setUsers(await listUsers());
      setLoadError(null);
    } catch (err) {
      setLoadError(errorDetail(err, "Could not load the users"));
    }
  }

  useEffect(() => {
    void load();
  }, []);

  const taken = users.some((u) => u.username.toLowerCase() === username.trim().toLowerCase());
  const problem =
    !username.trim()
      ? "Give a username"
      : mode === "create" && taken
        ? `${username.trim()} already exists: reset its password instead`
        : mode !== "create" && !taken && users.length > 0
          ? `No user named ${username.trim()}: create it instead`
          : mode === "role"
            ? username.trim().toLowerCase() === (readSession()?.user.username ?? "").toLowerCase()
              ? "You cannot change your own role: ask another admin"
              : users.find((u) => u.username.toLowerCase() === username.trim().toLowerCase())?.role === role
                ? `${username.trim()} is already ${roleLabel(role)}`
                : null
          : password.length < MIN_PASSWORD
            ? `The password needs at least ${MIN_PASSWORD} characters`
            : password !== confirm
              ? "The two passwords differ"
              : null;

  /** A row in the list: reset that user's password (or, on Change role, pick that user). */
  function pick(user: UserRow) {
    if (mode !== "role") switchMode("reset");
    setUsername(user.username);
    if (mode === "role") setRole(user.role as UserRole);
  }

  function switchMode(next: Mode) {
    setMode(next);
    setError(null);
    setNotice(null);
    setPassword("");
    setConfirm("");
  }

  async function submit() {
    if (problem) return;
    setBusy(true);
    setError(null);
    setNotice(null);
    try {
      if (mode === "create") {
        const made = await createUser({ username: username.trim(), name: name.trim(), password, role });
        setNotice(`Created ${made.username} (${roleLabel(made.role)}).`);
        setUsername("");
        setName("");
        setRole("reviewer");
      } else if (mode === "role") {
        const changed = await setUserRole({ username: username.trim(), role });
        setNotice(`${changed.username} is now ${roleLabel(changed.role)}.`);
      } else {
        const changed = await resetUserPassword({ username: username.trim(), password });
        setNotice(`Password reset for ${changed.username}.`);
      }
      setPassword("");
      setConfirm("");
      await load();
    } catch (err) {
      setError(errorDetail(err, mode === "create" ? "Could not create the user"
        : mode === "role" ? "Could not change the role" : "Could not reset the password"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="workspace accuracy-view playground-view">
      <div className="workspace-header">
        <div className="workspace-header-start">
          <button type="button" className="back-btn" onClick={onBack}>
            <ArrowLeft size={15} aria-hidden="true" />
            Back
          </button>
          <div className="workspace-title">
            <h1>User Management</h1>
          </div>
        </div>
      </div>

      {error ? (
        <PageMessage kind="error" onClose={() => setError(null)}>
          {error}
        </PageMessage>
      ) : null}
      {notice ? (
        <PageMessage kind="success" onClose={() => setNotice(null)}>
          {notice}
        </PageMessage>
      ) : null}
      <div className="users-layout">
      <section className="accuracy-section users-form" aria-label="Create or reset">
        <div className="output-tabs" role="tablist" aria-label="User action">
          <button
            type="button"
            role="tab"
            aria-selected={mode === "create"}
            className={mode === "create" ? "active" : ""}
            onClick={() => switchMode("create")}
          >
            <UserPlus size={14} aria-hidden="true" /> Create new user
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "reset"}
            className={mode === "reset" ? "active" : ""}
            onClick={() => switchMode("reset")}
          >
            <KeyRound size={14} aria-hidden="true" /> Reset password
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={mode === "role"}
            className={mode === "role" ? "active" : ""}
            onClick={() => switchMode("role")}
          >
            <ShieldCheck size={14} aria-hidden="true" /> Change role
          </button>
        </div>
        <p className="accuracy-note">
          {mode === "create"
            ? "A new sign-in. The username must not exist yet (letters are compared without case)."
            : mode === "role"
              ? "Upgrade (or change) an existing user's role. Their password stays as it is; it applies at their next sign-in."
              : "A new password for an existing user. Their name and role stay as they are."}
        </p>

        <div className="playground-form">
          <label>
            <span>Username</span>
            {mode !== "create" && users.length ? (
              <select
                value={username}
                onChange={(e) => {
                  setUsername(e.target.value);
                  const found = users.find((u) => u.username === e.target.value);
                  if (mode === "role" && found) setRole(found.role as UserRole);
                }}
              >
                <option value="">Choose a user…</option>
                {users.map((u) => (
                  <option key={u.username} value={u.username}>
                    {u.username} — {u.name} ({roleLabel(u.role)})
                  </option>
                ))}
              </select>
            ) : (
              <input value={username} autoComplete="off" onChange={(e) => setUsername(e.target.value)} />
            )}
          </label>
          {mode === "role" ? (
            <label>
              <span>New role</span>
              <select value={role} onChange={(e) => setRole(e.target.value as UserRole)}>
                <option value="reviewer">Reviewer</option>
                <option value="lead">Lead (Reviewer + Allocation)</option>
                <option value="admin">Admin</option>
                <option value="viewer">Viewer</option>
              </select>
            </label>
          ) : null}
          {mode === "create" ? (
            <>
              <label>
                <span>Name (optional)</span>
                <input value={name} placeholder="Shown in the profile" onChange={(e) => setName(e.target.value)} />
              </label>
              <label>
                <span>Role</span>
                <select value={role} onChange={(e) => setRole(e.target.value as UserRole)}>
                  <option value="reviewer">Reviewer</option>
                  <option value="lead">Lead (Reviewer + Allocation)</option>
                  <option value="admin">Admin</option>
                  <option value="viewer">Viewer</option>
                </select>
              </label>
            </>
          ) : null}
          {mode !== "role" ? (
            <>
              <label>
                <span>{mode === "create" ? "Password" : "New password"}</span>
                <PasswordInput value={password} onChange={setPassword} />
              </label>
              <label>
                <span>Confirm password</span>
                <PasswordInput value={confirm} onChange={setConfirm} />
              </label>
            </>
          ) : null}
          {problem && (username || password || confirm) ? <small className="playground-error">{problem}</small> : null}
          <div>
            <button
              type="button"
              className="landing-file-viewer-btn"
              disabled={Boolean(problem) || busy}
              onClick={submit}
            >
              {mode === "create" ? <UserPlus size={14} aria-hidden="true" />
                : mode === "role" ? <ShieldCheck size={14} aria-hidden="true" /> : <KeyRound size={14} aria-hidden="true" />}
              {busy ? "Saving…" : mode === "create" ? "Create user" : mode === "role" ? "Change role" : "Reset password"}
            </button>
          </div>
        </div>
      </section>

      <section className="accuracy-section users-list" aria-label="Users">
        <h2>Users ({users.length})</h2>
        <p className="accuracy-note">
          {mode === "role" ? "Click a user to change their role." : "Click a user to reset their password."}
        </p>
        {loadError ? <PageMessage kind="error">{loadError}</PageMessage> : null}
        <table className="playground-users">
          <thead>
            <tr>
              <th>Username</th>
              <th>Name</th>
              <th>Role</th>
              <th>Active</th>
              <th>Last sign-in</th>
            </tr>
          </thead>
          <tbody>
            {users.map((u) => (
              <tr
                key={u.username}
                className={mode !== "create" && u.username === username ? "selected" : ""}
                onClick={() => pick(u)}
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    pick(u);
                  }
                }}
                title={`Reset the password of ${u.username}`}
              >
                <td>{u.username}</td>
                <td>{u.name}</td>
                <td>{roleLabel(u.role)}</td>
                <td>{u.isActive ? "Yes" : "No"}</td>
                <td>{formatIst(u.lastLoginAt, "Never")}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </section>
      </div>
      <ArchivedTags />
    </div>
  );
}

/** 2026-12-16 (user: "within users can the admin get option to archive. wherein he/she can hide certain tags"):
 * every chart tag; an archived one hides its charts (chart list, Accuracy, Playground) for everyone. Admins see
 * them again with Archived: Show in the profile menu. */
function ArchivedTags() {
  const [tags, setTags] = useState<AdminTag[] | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);
  const [filter, setFilter] = useState("");

  async function load() {
    try {
      setTags((await getAdminTags()).tags);
      setError(null);
    } catch (err) {
      setError(errorDetail(err, "Could not load the tags"));
    }
  }
  useEffect(() => {
    void load();
  }, []);

  async function toggle(tag: AdminTag) {
    setBusy(tag.tag);
    try {
      await setTagArchived(tag.tag, !tag.archived);
      await load();
    } catch (err) {
      setError(errorDetail(err, "Could not save the tag"));
    } finally {
      setBusy(null);
    }
  }

  const wanted = filter.trim().toLowerCase();
  const shown = (tags ?? []).filter((t) => !wanted || t.tag.toLowerCase().includes(wanted));
  const archivedCount = (tags ?? []).filter((t) => t.archived).length;
  return (
    <section className="accuracy-section users-list" aria-label="Archived tags">
      <h2>Chart tags ({tags?.length ?? 0}, {archivedCount} archived)</h2>
      <p className="accuracy-note">
        Archive a tag to hide every chart carrying it from the chart list, Accuracy and the Playground, for everyone.
        Nothing is deleted. Admins can see them again with Archived: Show in the profile menu.
      </p>
      {error ? <PageMessage kind="error">{error}</PageMessage> : null}
      <input
        type="search"
        className="users-tag-filter"
        placeholder="Filter tags"
        value={filter}
        onChange={(e) => setFilter(e.target.value)}
        aria-label="Filter tags"
      />
      <table className="playground-users">
        <thead>
          <tr>
            <th>Tag</th>
            <th>Charts</th>
            <th>Status</th>
            <th />
          </tr>
        </thead>
        <tbody>
          {tags === null && !error ? (
            <tr><td colSpan={4}>Loading tags...</td></tr>
          ) : shown.length === 0 ? (
            <tr><td colSpan={4}>No tags.</td></tr>
          ) : (
            shown.map((t) => (
              <tr key={t.tag}>
                <td>{t.tag}</td>
                <td>{t.charts}</td>
                <td>{t.archived ? "Archived (hidden)" : "Shown"}</td>
                <td>
                  <button type="button" className="landing-file-viewer-btn" disabled={busy !== null}
                          onClick={() => void toggle(t)}>
                    {busy === t.tag ? "Saving..." : t.archived ? "Unarchive" : "Archive"}
                  </button>
                </td>
              </tr>
            ))
          )}
        </tbody>
      </table>
    </section>
  );
}
