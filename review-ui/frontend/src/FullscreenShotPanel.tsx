import { useEffect, useRef, useState } from "react";
import { Download, X } from "lucide-react";

type Props = {
  preview: string; // data URL of the captured view
  title: string; // "Chart … · Page n / N"
  onSave: (comment: string) => Promise<void> | void;
  onCancel: () => void;
};

/** Full View: the screenshot just taken and a comment box at the bottom; Save downloads the PNG
 * with the comment under the page (2026-12-08, user). */
export default function FullscreenShotPanel({ preview, title, onSave, onCancel }: Props) {
  const [comment, setComment] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const box = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    box.current?.focus();
  }, []);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await onSave(comment);
    } catch (exc) {
      setError(exc instanceof Error ? exc.message : String(exc));
      setBusy(false);
    }
  }

  return (
    <div
      className="fs-shot"
      role="dialog"
      aria-label="Screenshot comment"
      // Presses and keys stay here: no pan, no toolbar drag, no page hotkey.
      onPointerDown={(e) => e.stopPropagation()}
      onMouseDown={(e) => e.stopPropagation()}
      onWheel={(e) => e.stopPropagation()}
      onKeyDown={(e) => {
        e.stopPropagation();
        if (e.key === "Enter" && (e.ctrlKey || e.metaKey)) {
          e.preventDefault();
          void save();
        }
      }}
    >
      <img className="fs-shot-preview" src={preview} alt="Screenshot" />
      <div className="fs-shot-body">
        <div className="fs-shot-title">{title}</div>
        <textarea
          ref={box}
          className="fs-shot-comment"
          rows={3}
          value={comment}
          onChange={(e) => setComment(e.target.value)}
          placeholder="Comment (saved under the page in the PNG)"
        />
        {error ? <div className="fs-shot-error">{error}</div> : null}
        <div className="fs-shot-actions">
          <span className="fs-shot-hint">Ctrl+Enter saves</span>
          <button type="button" className="fs-shot-cancel" onClick={onCancel} disabled={busy}>
            <X size={14} /> Cancel
          </button>
          <button type="button" className="fs-shot-save" onClick={() => void save()} disabled={busy}>
            <Download size={14} /> {busy ? "Saving…" : "Save PNG"}
          </button>
        </div>
      </div>
    </div>
  );
}
