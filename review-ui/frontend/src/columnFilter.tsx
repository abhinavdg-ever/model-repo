import { useEffect, useRef, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";
import { ChevronDown, Filter, Search, X } from "lucide-react";

/** A table column's filter: an icon button at the right of the header title and a popover
 * under it. The popover is fixed-position so the table's scroll box does not clip it.
 * The History table and Accuracy View share it, so their filters look and behave alike. */
export function ColumnFilterButton({
  label,
  active,
  icon,
  width = 220,
  align = "end",
  popoverClassName,
  text,
  children,
}: {
  label: string;
  active: boolean;
  icon: ReactNode;
  /** Set for a toolbar filter: a labelled button ("Source: All") instead of a bare icon. */
  text?: ReactNode;
  /** Popover width in px, used to keep it on screen. */
  width?: number;
  /** "end": the popover's right edge under the button; "start": its left edge. */
  align?: "start" | "end";
  popoverClassName?: string;
  /** The popover's content; ``close`` shuts it (after Apply, say). */
  children: (close: () => void) => ReactNode;
}) {
  const [anchor, setAnchor] = useState<{ top: number; left: number; maxHeight: number } | null>(null);
  const buttonRef = useRef<HTMLButtonElement>(null);
  const popoverRef = useRef<HTMLDivElement>(null);

  useEffect(() => {
    if (!anchor) return;
    const close = (event: Event) => {
      const target = event.target as Node;
      if (popoverRef.current?.contains(target) || buttonRef.current?.contains(target)) return;
      setAnchor(null);
    };
    const onKey = (event: KeyboardEvent) => {
      if (event.key === "Escape") setAnchor(null);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("keydown", onKey);
    window.addEventListener("resize", close);
    // Scrolling the table or page would leave the popover behind its column.
    window.addEventListener("scroll", close, true);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("keydown", onKey);
      window.removeEventListener("resize", close);
      window.removeEventListener("scroll", close, true);
    };
  }, [anchor]);

  function toggle() {
    if (anchor) {
      setAnchor(null);
      return;
    }
    const rect = buttonRef.current?.getBoundingClientRect();
    if (!rect) return;
    const wanted = align === "end" ? rect.right - width : rect.left;
    const top = rect.bottom + 6;
    // Never past the window: the popover scrolls inside itself instead.
    setAnchor({
      top,
      left: Math.max(8, Math.min(wanted, window.innerWidth - width - 8)),
      maxHeight: Math.max(160, window.innerHeight - top - 8),
    });
  }

  return (
    <>
      <button
        ref={buttonRef}
        type="button"
        className={`${text ? "top-filter-btn" : "column-filter-btn"}${active ? " active" : ""}`}
        title={active ? `Filter ${label} (on)` : `Filter ${label}`}
        aria-label={`Filter ${label}`}
        aria-pressed={active}
        aria-expanded={anchor !== null}
        onClick={toggle}
      >
        {icon}
        {text}
      </button>
      {/* 2026-11-30: on the page, not inside the header cell -- a sticky header cell is its own
          stacking layer, so the header cells after it painted over the popover (it looked
          transparent). */}
      {anchor
        ? createPortal(
            <div
              ref={popoverRef}
              className={`column-filter-popover${popoverClassName ? ` ${popoverClassName}` : ""}`}
              style={{ top: anchor.top, left: anchor.left, width, maxHeight: anchor.maxHeight }}
              role="dialog"
              aria-label={`Filter ${label}`}
            >
              {children(() => setAnchor(null))}
            </div>,
            document.body,
          )
        : null}
    </>
  );
}

/** Edits to turn ``a`` into ``b``, stopping once it passes ``limit``. */
function editDistance(a: string, b: string, limit: number): number {
  if (Math.abs(a.length - b.length) > limit) return limit + 1;
  let previous = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    const current = [i];
    let best = i;
    for (let j = 1; j <= b.length; j++) {
      const cost = a[i - 1] === b[j - 1] ? 0 : 1;
      current[j] = Math.min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + cost);
      best = Math.min(best, current[j]);
    }
    if (best > limit) return limit + 1;
    previous = current;
  }
  return previous[b.length];
}

/** How well ``text`` answers a typed search, 0 = not at all. Starts of the text or of a
 * word rank first, then anywhere in it, then every typed word somewhere in it, then the
 * letters in order ("athint" finds "Athena Integration"), then a word one or two typos off
 * ("athina"). */
export function fuzzyScore(query: string, text: string): number {
  const q = query.trim().toLowerCase();
  if (!q) return 1;
  const t = text.toLowerCase();
  if (t.startsWith(q)) return 6;
  const words = t.split(/[^a-z0-9]+/).filter(Boolean);
  if (words.some((w) => w.startsWith(q))) return 5;
  if (t.includes(q)) return 4;
  const parts = q.split(/\s+/).filter(Boolean);
  if (parts.length > 1 && parts.every((part) => t.includes(part))) return 3;
  let at = 0;
  for (const ch of q.replace(/\s+/g, "")) {
    at = t.indexOf(ch, at);
    if (at < 0) break;
    at += 1;
  }
  if (at > 0 && q.replace(/\s+/g, "").length >= 2) return 2;
  const typos = (part: string) => (part.length >= 7 ? 2 : part.length >= 4 ? 1 : 0);
  if (
    parts.every((part) => {
      const limit = typos(part);
      return limit > 0 && words.some((w) => editDistance(part, w.slice(0, part.length + limit), limit) <= limit);
    })
  ) {
    return 1;
  }
  return 0;
}

/** A filter popover's tick list: a search box (fuzzy, like Excel's), "Select all" (no
 * filter) or, while searching, "Select all shown", and one box per value. */
export function CheckListFilter({
  options,
  selected,
  onChange,
  formatOption,
  lockedHint,
  excludable = false,
}: {
  options: string[];
  selected: string[];
  onChange: (next: string[]) => void;
  formatOption: (value: string) => string;
  /** Set when the list cannot be used yet ("Select a run first"). */
  lockedHint?: string;
  /** 2026-12-30 (user: "tags filter give option to remove a tag also from selection - exclude"): each value can be
   * excluded too, kept in ``selected`` as "!value" (excludedValue). */
  excludable?: boolean;
}) {
  const [query, setQuery] = useState("");
  const excluded = selected.filter(isExcluded);
  selected = selected.filter((v) => !isExcluded(v));
  const emit = onChange;
  onChange = (next: string[]) => emit([...next, ...excluded]);
  const toggleExclude = (value: string) => {
    const key = excludedValue(value);
    emit([...selected.filter((v) => v !== value),
          ...(excluded.includes(key) ? excluded.filter((v) => v !== key) : [...excluded, key])]);
  };
  if (lockedHint) return <p className="column-filter-hint">{lockedHint}</p>;
  const byNumber = (a: string, b: string) => a.localeCompare(b, undefined, { numeric: true });
  const toggle = (value: string) =>
    onChange(selected.includes(value) ? selected.filter((v) => v !== value) : [...selected, value].sort(byNumber));
  const searching = query.trim() !== "";
  const shown = searching
    ? options
        .map((value, index) => ({ value, index, score: fuzzyScore(query, formatOption(value)) }))
        .filter((row) => row.score > 0)
        .sort((a, b) => b.score - a.score || a.index - b.index)
        .map((row) => row.value)
    : options;
  const allShownPicked = shown.length > 0 && shown.every((value) => selected.includes(value));
  function pickShown() {
    if (allShownPicked) onChange(selected.filter((value) => !shown.includes(value)));
    else onChange([...new Set([...selected, ...shown])].sort(byNumber));
  }
  return (
    <>
      {options.length > 0 ? (
        <label className="column-filter-search">
          <Search size={12} aria-hidden="true" />
          <input
            type="search"
            value={query}
            placeholder="Search…"
            aria-label="Search the values"
            autoFocus
            onChange={(e) => setQuery(e.target.value)}
            onKeyDown={(e) => {
              // Enter ticks every value the search shows, as Excel's does.
              if (e.key === "Enter" && searching && shown.length && !allShownPicked) pickShown();
            }}
          />
        </label>
      ) : null}
      <div className="column-filter-list" role="listbox" aria-multiselectable="true">
        {searching ? (
          <label className="landing-multi-option landing-multi-select-all">
            <input type="checkbox" checked={allShownPicked} disabled={!shown.length} onChange={pickShown} />
            <span>Select all shown ({shown.length})</span>
          </label>
        ) : (
          <label className="landing-multi-option landing-multi-select-all">
            <input
              type="checkbox"
              checked={selected.length === 0}
              onChange={() => {
                if (selected.length > 0) onChange([]);
              }}
            />
            <span>Select all</span>
          </label>
        )}
        {options.length === 0 ? (
          <div className="landing-multi-empty">No values yet</div>
        ) : shown.length === 0 ? (
          <div className="landing-multi-empty">No value matches “{query.trim()}”</div>
        ) : (
          shown.map((value) => (
            <label key={value} className="landing-multi-option" title={formatOption(value)}>
              <input type="checkbox" checked={selected.includes(value)} onChange={() => toggle(value)} />
              <span className={excluded.includes(excludedValue(value)) ? "is-excluded" : undefined}>{formatOption(value)}</span>
              {excludable ? (
                <button
                  type="button"
                  className={`exclude-toggle${excluded.includes(excludedValue(value)) ? " is-on" : ""}`}
                  title={excluded.includes(excludedValue(value)) ? "Excluded -- click to stop excluding" : "Exclude charts with this"}
                  aria-pressed={excluded.includes(excludedValue(value))}
                  onClick={(e) => {
                    e.preventDefault();
                    toggleExclude(value);
                  }}
                >
                  Exclude
                </button>
              ) : null}
            </label>
          ))
        )}
      </div>
      <button
        type="button"
        className="column-filter-clear"
        disabled={selected.length + excluded.length === 0}
        onClick={() => emit([])}
      >
        Clear{selected.length + excluded.length ? ` (${selected.length + excluded.length})` : ""}
      </button>
    </>
  );
}

/** An excluded value in a filter's list ("!tag"): charts carrying it are left out. */
export function excludedValue(value: string): string {
  return `!${value}`;
}

export function isExcluded(value: string): boolean {
  return value.startsWith("!");
}

/** True when a chart's values pass a list with included and excluded ("!value") entries: none of the excluded, and
 * any of the included when some are picked. */
export function passesIncludeExclude(values: string[], wanted: string[]): boolean {
  const out = wanted.filter(isExcluded).map((v) => v.slice(1));
  const keep = wanted.filter((v) => !isExcluded(v));
  if (out.length && values.some((v) => out.includes(v))) return false;
  return !keep.length || values.some((v) => keep.includes(v));
}

/** Shown once any column filter is on: clears every one of them (not the search box). */
export function ClearAllFilters({ count, onClear }: { count: number; onClear: () => void }) {
  if (count === 0) return null;
  return (
    <button type="button" className="clear-all-filters" onClick={onClear} title="Clear every column filter">
      <X size={13} aria-hidden="true" />
      Clear all filters ({count})
    </button>
  );
}

/** The chart-metadata filters both tables offer (manifest / metadata CSV). */
export type MetaFilterKey = "scope" | "source" | "measure" | "retrieval" | "tag" | "cluster" | "reviewed" | "truth";
export type MetaFilters = Partial<Record<MetaFilterKey, string[]>>;
export const META_FILTERS: { key: MetaFilterKey; label: string; title: string }[] = [
  { key: "scope", label: "Scope", title: "Scope (Project Scope)" },
  { key: "measure", label: "Measure", title: "Measure" },
  { key: "source", label: "Source Name", title: "Source Name" },
  { key: "retrieval", label: "Retrieval Method", title: "Retrieval Method (RR Method)" },
  // 2026-11-07 (user): chart_list.tags, set with utilities/tag_chart.py; a chart with any
  // picked tag passes.
  { key: "tag", label: "Tag", title: "Tag (utilities/tag_chart.py)" },
  // 2026-11-15 (user): chart_list.chart_cluster from chart-clustering.
  { key: "cluster", label: "Cluster", title: "Cluster (chart-clustering)" },
  // 2026-11-05 (user).
  // Shown as History column filters, not in the toolbar (2026-11-05, user).
  { key: "reviewed", label: "Reviewed", title: "Reviewed (marked Reviewed in History)" },
  { key: "truth", label: "Ground Truth", title: "Ground Truth (any saved on the chart)" },
];

/** The chart-metadata filters only (Accuracy View has no Reviewed / Ground Truth). */
export const CHART_META_FILTERS = META_FILTERS.filter(({ key }) => key !== "reviewed" && key !== "truth");

/** A metadata filter's option for a chart with no value (same as the API's). */
export const BLANK_META = "(Blank)";

/** How many of the metadata filters are on. */
export function metaFilterCount(filters: MetaFilters | undefined): number {
  return META_FILTERS.filter(({ key }) => (filters?.[key]?.length ?? 0) > 0).length;
}

/** A labelled tick-list filter in a table's toolbar ("Run: All ▾"). */
export function TopCheckFilter({
  label,
  title,
  options,
  selected,
  onChange,
  formatOption = (value) => value,
  excludable = false,
}: {
  label: string;
  title?: string;
  options: string[];
  selected: string[];
  onChange: (next: string[]) => void;
  formatOption?: (value: string) => string;
  excludable?: boolean;
}) {
  const shownValue = (value: string) => (isExcluded(value) ? `not ${formatOption(value.slice(1))}` : formatOption(value));
  // A count badge, not the value: a long source name made the button wrap.
  const summary =
    selected.length === 0 ? (
      "All"
    ) : (
      <span className="top-filter-count" aria-label={`${selected.length} selected`}>
        {selected.length}
      </span>
    );
  return (
    <ColumnFilterButton
      label={title ?? label}
      active={selected.length > 0}
      icon={<Filter size={12} aria-hidden="true" />}
      align="start"
      width={240}
      text={
        <span
          className="top-filter-text"
          title={selected.length ? `${label}: ${selected.map(shownValue).join(", ")}` : undefined}
        >
          <span className="top-filter-label">{label}:</span>
          <span className="top-filter-value">{summary}</span>
          <ChevronDown size={12} aria-hidden="true" />
        </span>
      }
    >
      {() => (
        <CheckListFilter options={options} selected={selected} onChange={onChange} formatOption={formatOption}
                         excludable={excludable} />
      )}
    </ColumnFilterButton>
  );
}

/** A chart tag as shown: "_" reads as a space (2026-11-16, user); it is stored and filtered
 * with the "_". */
export function tagLabel(tag: string): string {
  return tag.replace(/_+/g, " ").replace(/\s+/g, " ").trim() || tag;
}

/** Source / Measure / Retrieval as labelled filters in a table's toolbar. */
export function MetaFilterBar({
  options,
  filters,
  onChange,
  only = META_FILTERS,
}: {
  options: Partial<Record<MetaFilterKey, string[]>>;
  filters: MetaFilters;
  onChange: (next: MetaFilters) => void;
  /** Which filters to show (default: all, as History). */
  only?: typeof META_FILTERS;
}) {
  return (
    <>
      {only.map((filter) => (
        <TopCheckFilter
          key={filter.key}
          label={filter.label}
          title={filter.title}
          options={options[filter.key] ?? []}
          selected={filters[filter.key] ?? []}
          onChange={(next) => onChange({ ...filters, [filter.key]: next })}
          formatOption={filter.key === "tag" ? tagLabel : undefined}
          excludable={filter.key === "tag"}
        />
      ))}
    </>
  );
}

/** A min / max range (inclusive); null = open on that side. */
export type NumberRange = { min: number | null; max: number | null };

export function rangeOn(range: NumberRange | null | undefined): boolean {
  return Boolean(range) && (range?.min != null || range?.max != null);
}

/** True when ``value`` is within ``range`` (no range: always; no value: never). */
export function inNumberRange(value: number | null | undefined, range: NumberRange | null | undefined): boolean {
  if (!range || !rangeOn(range)) return true;
  if (value == null || !Number.isFinite(value)) return false;
  return (range.min == null || value >= range.min) && (range.max == null || value <= range.max);
}

function parseBound(text: string, limit?: number): number | null {
  const n = Number(text.trim());
  if (text.trim() === "" || !Number.isFinite(n)) return null;
  const whole = Math.max(0, Math.round(n));
  return limit != null ? Math.min(limit, whole) : whole;
}

/** Min / Max boxes with Apply and Clear (2026-11-25, user: the Pages and Confidence columns). */
export function NumberRangeForm({
  value,
  unit,
  limit,
  onApply,
}: {
  value: NumberRange | null | undefined;
  /** Shown after each box ("%"), if any. */
  unit?: string;
  /** The highest value a box takes (100 for a percent). */
  limit?: number;
  onApply: (next: NumberRange | null) => void;
}) {
  const [min, setMin] = useState(value?.min != null ? String(value.min) : "");
  const [max, setMax] = useState(value?.max != null ? String(value.max) : "");
  const lo = parseBound(min, limit);
  const hi = parseBound(max, limit);
  const backwards = lo != null && hi != null && lo > hi;
  const apply = () => onApply(lo == null && hi == null ? null : { min: lo, max: hi });
  return (
    <form
      className="number-range-form"
      onSubmit={(event) => {
        event.preventDefault();
        if (!backwards) apply();
      }}
    >
      <div className="number-range-row">
        <label>
          <span>Min{unit ? ` (${unit})` : ""}</span>
          <input type="number" inputMode="numeric" min={0} max={limit} value={min} onChange={(e) => setMin(e.target.value)} />
        </label>
        <label>
          <span>Max{unit ? ` (${unit})` : ""}</span>
          <input type="number" inputMode="numeric" min={0} max={limit} value={max} onChange={(e) => setMax(e.target.value)} />
        </label>
      </div>
      {backwards ? <p className="column-filter-hint">Min is above Max.</p> : null}
      <div className="number-range-actions">
        <button
          type="button"
          className="run-after-clear"
          disabled={!rangeOn(value) && min === "" && max === ""}
          onClick={() => {
            setMin("");
            setMax("");
            onApply(null);
          }}
        >
          Clear
        </button>
        <button type="submit" className="run-after-apply" disabled={backwards}>
          Apply
        </button>
      </div>
    </form>
  );
}

/** The Confidence column's filter: levels ticked, and the shown percent within a range. */
export type ConfidenceFilter = { levels: string[]; range: NumberRange | null };
export const CONFIDENCE_LEVEL_OPTIONS = ["High", "Medium", "Low", BLANK_META];

export function confidenceFilterOn(filter: ConfidenceFilter | null | undefined): boolean {
  return Boolean(filter) && ((filter?.levels.length ?? 0) > 0 || rangeOn(filter?.range));
}

/** One chart's confidence ({level, value 0..1}) against the filter; the percent as shown, rounded. */
export function passesConfidence(
  confidence: { level?: string | null; value?: number | null } | null | undefined,
  filter: ConfidenceFilter | null | undefined,
): boolean {
  if (!filter || !confidenceFilterOn(filter)) return true;
  const level = confidence?.level ? confidence.level[0].toUpperCase() + confidence.level.slice(1).toLowerCase() : null;
  if (filter.levels.length && !filter.levels.includes(level ?? BLANK_META)) return false;
  if (!rangeOn(filter.range)) return true;
  const value = confidence?.value;
  return value != null && inNumberRange(Math.round(value * 100), filter.range);
}

export function ConfidenceFilterForm({
  value,
  onChange,
}: {
  value: ConfidenceFilter | null | undefined;
  onChange: (next: ConfidenceFilter | null) => void;
}) {
  const levels = value?.levels ?? [];
  const range = value?.range ?? null;
  const set = (next: ConfidenceFilter) => onChange(confidenceFilterOn(next) ? next : null);
  return (
    <>
      <p className="column-filter-hint">Level</p>
      <div className="column-filter-list" role="listbox" aria-multiselectable="true">
        {CONFIDENCE_LEVEL_OPTIONS.map((option) => (
          <label key={option} className="landing-multi-option">
            <input
              type="checkbox"
              checked={levels.includes(option)}
              onChange={() =>
                set({
                  levels: levels.includes(option)
                    ? levels.filter((l) => l !== option)
                    : CONFIDENCE_LEVEL_OPTIONS.filter((l) => l === option || levels.includes(l)),
                  range,
                })
              }
            />
            <span>{option === BLANK_META ? "(Blank) - not scored" : option}</span>
          </label>
        ))}
      </div>
      <p className="column-filter-hint">Confidence %</p>
      <NumberRangeForm value={range} unit="%" limit={100} onApply={(next) => set({ levels, range: next })} />
    </>
  );
}
