import { useState } from "react";

/** Run times are shown in India time (Last Run At), so the filter reads them that way too. */
const RUN_AFTER_OFFSET = "+05:30";

/** "YYYY-MM-DD" and "HH:MM" of an ISO instant in India time; no instant is today, 12:00 AM. */
export function indiaParts(iso: string | null): { date: string; time: string } {
  const d = iso ? new Date(iso) : new Date();
  if (Number.isNaN(d.getTime())) return { date: "", time: "00:00" };
  const parts = Object.fromEntries(
    new Intl.DateTimeFormat("en-CA", {
      timeZone: "Asia/Kolkata",
      year: "numeric",
      month: "2-digit",
      day: "2-digit",
      hour: "2-digit",
      minute: "2-digit",
      hourCycle: "h23",
    })
      .formatToParts(d)
      .map((part) => [part.type, part.value]),
  );
  return {
    date: `${parts.year}-${parts.month}-${parts.day}`,
    time: iso ? `${parts.hour}:${parts.minute}` : "00:00",
  };
}

/** The date `days` before today, India time, "YYYY-MM-DD". */
function indiaDaysAgo(days: number): string {
  return indiaParts(new Date(Date.now() - days * 86_400_000).toISOString()).date;
}

/** A run-time filter value: "from" (runs at or after it) or, with a range (2026-12-04, user),
 * "from|until" where either side may be empty. */
function splitRange(value: string): [string, string] {
  const [from = "", until = ""] = value.split("|");
  return [from, until];
}

/** "17 Oct 2026, 12:00 am", India time, for text that names the filter ("a – b" for a range). */
export function formatRunAfter(value: string): string {
  if (value.includes("|")) {
    const [from, until] = splitRange(value);
    if (from && until) return `${formatRunAfter(from)} – ${formatRunAfter(until)}`;
    return from ? `${formatRunAfter(from)} onwards` : `up to ${formatRunAfter(until)}`;
  }
  const iso = value;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat("en-IN", {
    timeZone: "Asia/Kolkata",
    day: "2-digit",
    month: "short",
    year: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hour12: true,
  }).format(d);
}

/** True when the ISO run time is at or after ``runAfter`` (no filter: always); a range
 * ("from|until") also needs it at or before ``until``. */
export function ranAfter(lastRun: string | null | undefined, runAfter: string | null): boolean {
  if (!runAfter) return true;
  const ran = lastRun ? new Date(lastRun).getTime() : NaN;
  if (Number.isNaN(ran)) return false;
  const [from, until] = splitRange(runAfter);
  return (!from || ran >= new Date(from).getTime()) && (!until || ran <= new Date(until).getTime());
}

const QUICK: [string, number][] = [
  ["Today", 0],
  ["Yesterday", 1],
  ["Last 7 days", 7],
];

/** "HH:MM" (24 h) <-> the hour (1-12), minute and AM / PM the picker shows. */
function toParts(time: string): { hour: number; minute: number; pm: boolean } {
  const [h, m] = (time || "00:00").split(":").map((n) => Number(n) || 0);
  return { hour: h % 12 === 0 ? 12 : h % 12, minute: m, pm: h >= 12 };
}

function fromParts(hour: number, minute: number, pm: boolean): string {
  const h = (hour % 12) + (pm ? 12 : 0);
  return `${String(h).padStart(2, "0")}:${String(minute).padStart(2, "0")}`;
}

const HOURS = Array.from({ length: 12 }, (_, i) => i + 1);
const MINUTES = Array.from({ length: 12 }, (_, i) => i * 5);

/** Hour, minute and AM / PM, in the app's own style rather than the browser's time box. */
function TimePicker({ value, onChange }: { value: string; onChange: (next: string) => void }) {
  const { hour, minute, pm } = toParts(value);
  // A saved time off the 5-minute steps (10:07) still shows as itself.
  const minutes = MINUTES.includes(minute) ? MINUTES : [...MINUTES, minute].sort((a, b) => a - b);
  return (
    <div className="run-after-time" role="group" aria-label="Time">
      <select
        className="run-after-select"
        value={hour}
        aria-label="Hour"
        onChange={(e) => onChange(fromParts(Number(e.target.value), minute, pm))}
      >
        {HOURS.map((h) => (
          <option key={h} value={h}>
            {h}
          </option>
        ))}
      </select>
      <span className="run-after-colon" aria-hidden="true">:</span>
      <select
        className="run-after-select"
        value={minute}
        aria-label="Minute"
        onChange={(e) => onChange(fromParts(hour, Number(e.target.value), pm))}
      >
        {minutes.map((m) => (
          <option key={m} value={m}>
            {String(m).padStart(2, "0")}
          </option>
        ))}
      </select>
      <div className="run-after-ampm">
        {(["AM", "PM"] as const).map((label) => (
          <button
            key={label}
            type="button"
            className={(label === "PM") === pm ? "is-on" : undefined}
            aria-pressed={(label === "PM") === pm}
            onClick={() => onChange(fromParts(hour, minute, label === "PM"))}
          >
            {label}
          </button>
        ))}
      </div>
    </div>
  );
}

const WEEKDAYS = ["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"];

/** "YYYY-MM-DD" of a year, month (0-11) and day. */
function ymd(y: number, m: number, d: number): string {
  return `${y}-${String(m + 1).padStart(2, "0")}-${String(d).padStart(2, "0")}`;
}

/** A month calendar picking a From day and an optional To day (2026-12-30, user: "opens like a calendar for to date
 * and end date (optional) till now assumed"). First click sets From, a later day sets To, an earlier one restarts. */
function RangeCalendar({
  from,
  until,
  onPick,
}: {
  from: string;
  until: string;
  onPick: (from: string, until: string) => void;
}) {
  const today = indiaParts(null).date;
  const seed = from || until || today;
  const [month, setMonth] = useState(() => ({ y: Number(seed.slice(0, 4)), m: Number(seed.slice(5, 7)) - 1 }));
  const first = new Date(Date.UTC(month.y, month.m, 1));
  const lead = (first.getUTCDay() + 6) % 7; // Monday first
  const days = new Date(Date.UTC(month.y, month.m + 1, 0)).getUTCDate();
  const cells: (string | null)[] = [...Array(lead).fill(null), ...Array.from({ length: days }, (_, i) => ymd(month.y, month.m, i + 1))];
  const shift = (n: number) => setMonth(({ y, m }) => ({ y: m + n < 0 ? y - 1 : m + n > 11 ? y + 1 : y, m: (m + n + 12) % 12 }));
  const label = new Intl.DateTimeFormat("en-IN", { month: "long", year: "numeric", timeZone: "UTC" }).format(first);
  function pick(day: string) {
    if (!from || until || day < from) onPick(day, "");
    else onPick(from, day);
  }
  return (
    <div className="run-cal" role="group" aria-label="Pick a From and To date">
      <div className="run-cal-head">
        <button type="button" onClick={() => shift(-1)} aria-label="Previous month">‹</button>
        <span>{label}</span>
        <button type="button" onClick={() => shift(1)} aria-label="Next month">›</button>
      </div>
      <div className="run-cal-grid">
        {WEEKDAYS.map((w) => <span key={w} className="run-cal-dow">{w}</span>)}
        {cells.map((day, i) =>
          day ? (
            <button
              key={day}
              type="button"
              disabled={day > today}
              className={[
                "run-cal-day",
                day === from || day === until ? "is-end" : "",
                from && until && day > from && day < until ? "is-in" : "",
                day === today ? "is-today" : "",
              ].filter(Boolean).join(" ")}
              onClick={() => pick(day)}
            >
              {Number(day.slice(8))}
            </button>
          ) : (
            <span key={`b${i}`} />
          ),
        )}
      </div>
    </div>
  );
}

/** The Last Run At picker: Today / Yesterday / Last 7 days, a calendar for From and an optional To (empty = till now),
 *  a From time (12:00 AM unless changed), Clear and Apply. Mount it when the popover opens; it starts from ``value``.
 *  The value is "from" alone, or "from|until" when a To day is picked (the whole To day counts). */
export function RunAfterForm({
  value,
  onApply,
}: {
  value: string | null;
  onApply: (next: string | null) => void;
  /** Kept for callers; every picker offers a To day since 2026-12-30. */
  range?: boolean;
}) {
  const [fromValue, untilValue] = value ? splitRange(value) : ["", ""];
  const [date, setDate] = useState(() => (fromValue ? indiaParts(fromValue).date : ""));
  const [time, setTime] = useState(() => (fromValue ? indiaParts(fromValue).time : "00:00"));
  const [untilDate, setUntilDate] = useState(() => (untilValue ? indiaParts(untilValue).date : ""));

  const at = (day: string, clock: string) => `${day}T${clock || "00:00"}:00${RUN_AFTER_OFFSET}`;

  function apply() {
    if (!date && !untilDate) return;
    if (untilDate) {
      // The whole To day counts (up to 11:59:59 PM).
      const until = new Date(new Date(at(untilDate, "23:59")).getTime() + 59_999).toISOString();
      onApply(`${date ? at(date, time) : ""}|${until}`);
      return;
    }
    onApply(at(date, time));
  }

  const fmtDay = (day: string) =>
    new Intl.DateTimeFormat("en-IN", { day: "2-digit", month: "short", year: "numeric", timeZone: "UTC" }).format(
      new Date(`${day}T00:00:00Z`),
    );

  return (
    <div className="run-after-form">
      <div className="run-after-quick">
        {QUICK.map(([label, days]) => {
          const day = indiaDaysAgo(days);
          return (
            <button
              key={label}
              type="button"
              className={`run-after-chip${date === day && !untilDate && time === "00:00" ? " is-on" : ""}`}
              onClick={() => {
                setDate(day);
                setUntilDate(label === "Yesterday" ? day : "");
                setTime("00:00");
              }}
            >
              {label}
            </button>
          );
        })}
      </div>
      <RangeCalendar
        from={date}
        until={untilDate}
        onPick={(f, u) => {
          setDate(f);
          setUntilDate(u);
        }}
      />
      <p className="run-cal-summary">
        <strong>From</strong> {date ? fmtDay(date) : "-"} · <strong>To</strong> {untilDate ? fmtDay(untilDate) : "now"}
        {untilDate ? (
          <button type="button" className="run-cal-now" onClick={() => setUntilDate("")}>till now</button>
        ) : null}
      </p>
      <div className="run-after-fields">
        <div className="run-after-field">
          <span>From time</span>
          <TimePicker value={time} onChange={setTime} />
        </div>
      </div>
      <p className="run-after-hint">India time · charts last run from the From day and time up to the To day (none: till now)</p>
      <div className="run-after-actions">
        <button type="button" className="run-after-clear" onClick={() => onApply(null)} disabled={!value}>
          Clear
        </button>
        <button type="button" className="run-after-apply" onClick={apply} disabled={!date && !untilDate}>
          Apply
        </button>
      </div>
    </div>
  );
}
