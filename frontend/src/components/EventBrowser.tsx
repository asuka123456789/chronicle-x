import type { CollectorManifest, EventFilters, LifeEvent } from "../types";
import { formatConfidence, formatDate } from "../utils/formatters";

export const EVENT_PAGE_SIZE = 12;
export const DEFAULT_EVENT_FILTERS: EventFilters = { newestFirst: true };

const EVENT_TYPE_OPTIONS = [
  "DirectoryObserved",
  "FileObserved",
  "DocumentObserved",
  "PhotoCaptured",
  "WebsiteVisited",
  "ProjectDetected",
  "TechnologyObserved",
  "LifeChapterDetected",
  "ProjectDormancyDetected",
  "NarrativeGenerated",
];

type EventBrowserProps = {
  collectors: CollectorManifest[];
  events: LifeEvent[];
  filters: EventFilters;
  appliedFilters: EventFilters;
  hasMore: boolean;
  limit: number;
  loading: boolean;
  offset: number;
  total: number;
  error: string | null;
  selectedEventId: string | null;
  onApplyFilters: () => void;
  onClearFilters: () => void;
  onFilterDraftChange: (filters: EventFilters) => void;
  onPageChange: (offset: number) => void;
  onSelect: (eventId: string) => void;
};

export function EventBrowser({
  collectors,
  events,
  filters,
  appliedFilters,
  hasMore,
  limit,
  loading,
  offset,
  total,
  error,
  selectedEventId,
  onApplyFilters,
  onClearFilters,
  onFilterDraftChange,
  onPageChange,
  onSelect,
}: EventBrowserProps) {
  const firstVisible = total === 0 ? 0 : offset + 1;
  const lastVisible = offset + events.length;
  const previousOffset = Math.max(0, offset - limit);
  const nextOffset = offset + limit;
  const collectorOptions = Array.from(
    new Set(
      collectors
        .map((collector) => collector.name)
        .concat(filters.collector ? [filters.collector] : []),
    ),
  );
  const hasActiveFilters = hasActiveEventFilters(appliedFilters);
  const hasUnappliedChanges =
    JSON.stringify(normalizeEventFilters(filters)) !==
    JSON.stringify(normalizeEventFilters(appliedFilters));

  function updateFilterDraft(patch: Partial<EventFilters>) {
    onFilterDraftChange(normalizeEventFilters({ ...filters, ...patch }));
  }

  return (
    <div className="rounded-3xl border border-white/10 bg-white/[0.04] p-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <h2 className="text-2xl font-semibold">Evidence-backed events</h2>
          <p className="mt-1 text-sm text-slate-400">
            Browse persisted events with bounded filters before local histories become large.
          </p>
        </div>
        <div className="rounded-2xl bg-slate-950/70 px-4 py-3 text-right text-sm text-slate-300">
          <div className="font-semibold text-slate-100">
            {firstVisible.toLocaleString()}–{lastVisible.toLocaleString()} of{" "}
            {total.toLocaleString()}
          </div>
          <div className="text-xs uppercase tracking-[0.16em] text-slate-500">
            {loading ? "loading" : hasActiveFilters ? "filtered" : "all events"}
          </div>
        </div>
      </div>

      <div className="mt-5 grid gap-3 rounded-2xl border border-white/10 bg-slate-950/50 p-4">
        <div className="grid gap-3 md:grid-cols-2">
          <label className="flex flex-col gap-2">
            <span className="text-xs uppercase tracking-[0.16em] text-slate-500">Event type</span>
            <select
              className="rounded-2xl border border-white/10 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
              value={filters.eventType ?? ""}
              onChange={(event) =>
                updateFilterDraft({ eventType: optionalValue(event.target.value) })
              }
            >
              <option value="">All event types</option>
              {EVENT_TYPE_OPTIONS.map((eventType) => (
                <option key={eventType} value={eventType}>
                  {eventType}
                </option>
              ))}
            </select>
          </label>

          <label className="flex flex-col gap-2">
            <span className="text-xs uppercase tracking-[0.16em] text-slate-500">Collector</span>
            <select
              className="rounded-2xl border border-white/10 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
              value={filters.collector ?? ""}
              onChange={(event) =>
                updateFilterDraft({ collector: optionalValue(event.target.value) })
              }
            >
              <option value="">All collectors</option>
              {collectorOptions.map((collector) => (
                <option key={collector} value={collector}>
                  {collector}
                </option>
              ))}
            </select>
          </label>
        </div>

        <label className="flex flex-col gap-2">
          <span className="text-xs uppercase tracking-[0.16em] text-slate-500">
            Source URI contains
          </span>
          <input
            className="rounded-2xl border border-white/10 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
            placeholder="folder, filename, domain, or profile fragment"
            value={filters.sourceContains ?? ""}
            onChange={(event) =>
              updateFilterDraft({ sourceContains: optionalValue(event.target.value) })
            }
          />
        </label>

        <div className="grid gap-3 md:grid-cols-2">
          <label className="flex flex-col gap-2">
            <span className="text-xs uppercase tracking-[0.16em] text-slate-500">
              Minimum confidence
            </span>
            <select
              className="rounded-2xl border border-white/10 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
              value={filters.minConfidence === undefined ? "" : String(filters.minConfidence)}
              onChange={(event) =>
                updateFilterDraft({
                  minConfidence:
                    event.target.value === "" ? undefined : Number(event.target.value),
                })
              }
            >
              <option value="">Any confidence</option>
              <option value="0.5">50%+</option>
              <option value="0.75">75%+</option>
              <option value="0.9">90%+</option>
            </select>
          </label>

          <label className="flex flex-col gap-2">
            <span className="text-xs uppercase tracking-[0.16em] text-slate-500">Ordering</span>
            <select
              className="rounded-2xl border border-white/10 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
              value={filters.newestFirst === false ? "oldest" : "newest"}
              onChange={(event) =>
                updateFilterDraft({ newestFirst: event.target.value !== "oldest" })
              }
            >
              <option value="newest">Newest first</option>
              <option value="oldest">Oldest first</option>
            </select>
          </label>
        </div>

        <div className="grid gap-3 md:grid-cols-2">
          <label className="flex flex-col gap-2">
            <span className="text-xs uppercase tracking-[0.16em] text-slate-500">
              Occurred after
            </span>
            <input
              className="rounded-2xl border border-white/10 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
              type="datetime-local"
              value={isoToDatetimeLocalValue(filters.occurredAfter)}
              onChange={(event) =>
                updateFilterDraft({
                  occurredAfter: datetimeLocalValueToIso(event.target.value),
                })
              }
            />
          </label>

          <label className="flex flex-col gap-2">
            <span className="text-xs uppercase tracking-[0.16em] text-slate-500">
              Occurred before
            </span>
            <input
              className="rounded-2xl border border-white/10 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
              type="datetime-local"
              value={isoToDatetimeLocalValue(filters.occurredBefore)}
              onChange={(event) =>
                updateFilterDraft({
                  occurredBefore: datetimeLocalValueToIso(event.target.value),
                })
              }
            />
          </label>
        </div>

        <div className="flex flex-wrap gap-3">
          <button
            className="rounded-2xl bg-cyan-300 px-4 py-2 text-sm font-semibold text-slate-950 transition hover:bg-cyan-200 disabled:cursor-not-allowed disabled:opacity-60"
            disabled={loading}
            onClick={onApplyFilters}
          >
            {hasUnappliedChanges ? "Apply filters" : "Refresh"}
          </button>
          <button
            className="rounded-2xl border border-white/10 px-4 py-2 text-sm font-semibold text-slate-100 transition hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-60"
            disabled={loading || (!hasActiveFilters && !hasUnappliedChanges)}
            onClick={onClearFilters}
          >
            Clear filters
          </button>
        </div>
      </div>

      {error ? (
        <p className="mt-4 rounded-2xl border border-rose-300/30 bg-rose-300/10 p-4 text-sm text-rose-100">
          {error}
        </p>
      ) : null}

      <div className="mt-5 space-y-3">
        {events.length === 0 ? (
          <p className="rounded-2xl border border-dashed border-white/10 p-4 text-sm text-slate-400">
            {hasActiveFilters
              ? "No persisted events match the current filters."
              : "No events persisted yet. Run an explicit local scan to populate the evidence graph."}
          </p>
        ) : null}
        {events.map((event) => {
          const selected = event.id === selectedEventId;
          return (
            <button
              className={`w-full rounded-2xl border p-4 text-left transition ${
                selected
                  ? "border-cyan-300/50 bg-cyan-300/10"
                  : "border-white/10 bg-slate-950/70 hover:border-cyan-300/30"
              }`}
              key={event.id}
              onClick={() => onSelect(event.id)}
            >
              <div className="flex flex-wrap items-center justify-between gap-3">
                <span className="rounded-full bg-white/10 px-3 py-1 text-xs text-cyan-100">
                  {event.event_type}
                </span>
                <span className="text-xs text-slate-500">{formatDate(event.occurred_at)}</span>
              </div>
              <h3 className="mt-3 font-semibold text-slate-100">{event.title}</h3>
              <p className="mt-2 line-clamp-2 text-sm text-slate-400">{event.summary}</p>
              <div className="mt-3 flex flex-wrap gap-2 text-xs text-slate-300">
                <span>collector: {event.source.collector}</span>
                <span>confidence: {formatConfidence(event.confidence)}</span>
              </div>
            </button>
          );
        })}
      </div>

      <div className="mt-5 flex flex-wrap items-center justify-between gap-3">
        <p className="text-xs uppercase tracking-[0.16em] text-slate-500">
          Page size: {limit.toLocaleString()} · Offset: {offset.toLocaleString()}
        </p>
        <div className="flex gap-3">
          <button
            className="rounded-2xl border border-white/10 px-4 py-2 text-sm font-semibold text-slate-100 transition hover:bg-white/10 disabled:cursor-not-allowed disabled:opacity-50"
            disabled={loading || offset === 0}
            onClick={() => onPageChange(previousOffset)}
          >
            Previous
          </button>
          <button
            className="rounded-2xl border border-cyan-300/40 px-4 py-2 text-sm font-semibold text-cyan-100 transition hover:bg-cyan-300/10 disabled:cursor-not-allowed disabled:opacity-50"
            disabled={loading || !hasMore}
            onClick={() => onPageChange(nextOffset)}
          >
            Next
          </button>
        </div>
      </div>
    </div>
  );
}

export function normalizeEventFilters(filters: EventFilters): EventFilters {
  const confidence = filters.minConfidence;
  return {
    eventType: optionalValue(filters.eventType),
    collector: optionalValue(filters.collector),
    sourceContains: optionalValue(filters.sourceContains),
    minConfidence:
      confidence === undefined || !Number.isFinite(confidence)
        ? undefined
        : Math.min(1, Math.max(0, confidence)),
    occurredAfter: optionalValue(filters.occurredAfter),
    occurredBefore: optionalValue(filters.occurredBefore),
    newestFirst: filters.newestFirst ?? true,
  };
}

function optionalValue(value: string | undefined) {
  const normalized = value?.trim();
  return normalized ? normalized : undefined;
}

function hasActiveEventFilters(filters: EventFilters) {
  const normalized = normalizeEventFilters(filters);
  return Boolean(
    normalized.eventType ||
      normalized.collector ||
      normalized.sourceContains ||
      normalized.minConfidence !== undefined ||
      normalized.occurredAfter ||
      normalized.occurredBefore ||
      normalized.newestFirst === false,
  );
}

function datetimeLocalValueToIso(value: string) {
  if (!value) {
    return undefined;
  }
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? undefined : date.toISOString();
}

function isoToDatetimeLocalValue(value: string | undefined) {
  if (!value) {
    return "";
  }
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) {
    return "";
  }
  const offsetMilliseconds = date.getTimezoneOffset() * 60_000;
  return new Date(date.getTime() - offsetMilliseconds).toISOString().slice(0, 16);
}
