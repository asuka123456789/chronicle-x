import { BarChart3, CalendarClock, RefreshCw, Tags } from "lucide-react";

import type {
  AnalyticsCounterRow,
  AnalyticsSignal,
  AnalyticsTimeline,
  AnalyticsYear,
} from "../types";
import { formatConfidence, formatDate } from "../utils/formatters";

type AnalyticsDashboardProps = {
  timeline: AnalyticsTimeline | null;
  loading: boolean;
  error: string | null;
  onRefresh: () => void;
};

export function AnalyticsDashboard({
  timeline,
  loading,
  error,
  onRefresh,
}: AnalyticsDashboardProps) {
  const years = timeline ? [...timeline.years].reverse() : [];
  const topInterest = timeline?.totals.top_interests[0] ?? null;
  const topProject = timeline?.totals.top_projects[0] ?? null;

  return (
    <section className="rounded-3xl border border-white/10 bg-white/[0.04] p-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex items-center gap-3">
          <BarChart3 className="text-cyan-300" />
          <div>
            <h2 className="text-2xl font-semibold">Personal analytics timeline</h2>
            <p className="text-sm text-slate-400">
              Yearly trends are aggregated from persisted event IDs, collector provenance, and
              confidence scores.
            </p>
          </div>
        </div>
        <button
          className="rounded-2xl border border-cyan-300/40 px-4 py-2 text-sm font-semibold text-cyan-100 transition hover:bg-cyan-300/10 disabled:cursor-not-allowed disabled:opacity-60"
          disabled={loading}
          onClick={onRefresh}
        >
          <span className="flex items-center gap-2">
            <RefreshCw className={loading ? "animate-spin" : ""} size={16} />
            Refresh
          </span>
        </button>
      </div>

      {error ? (
        <p className="mt-4 rounded-2xl border border-rose-300/30 bg-rose-300/10 p-4 text-sm text-rose-100">
          {error}
        </p>
      ) : null}

      <div className="mt-5 grid gap-4 md:grid-cols-4">
        <AnalyticsMetric
          label="Events used"
          value={timeline?.totals.event_count.toLocaleString() ?? "—"}
        />
        <AnalyticsMetric
          label="Years"
          value={timeline?.totals.year_count.toLocaleString() ?? "—"}
        />
        <AnalyticsMetric label="Top project" value={topProject?.label ?? "No project yet"} />
        <AnalyticsMetric label="Top interest" value={topInterest?.label ?? "No interest yet"} />
      </div>

      {timeline?.warnings.length ? (
        <ul className="mt-4 list-inside list-disc rounded-2xl border border-amber-300/30 bg-amber-300/10 p-4 text-sm text-amber-100">
          {timeline.warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      ) : null}

      {timeline ? (
        <div className="mt-4 grid gap-4 md:grid-cols-2">
          <CounterPanel title="Event types used" rows={timeline.totals.event_type_counts} />
          <CounterPanel title="Collectors used" rows={timeline.totals.collector_counts} />
        </div>
      ) : null}

      {!loading && timeline && timeline.years.length === 0 ? (
        <p className="mt-5 rounded-2xl border border-dashed border-white/10 p-4 text-sm text-slate-400">
          No source events are available for analytics yet. Run an explicit scan to populate the
          yearly timeline.
        </p>
      ) : null}

      <div className="mt-5 grid gap-4 lg:grid-cols-2">
        {years.map((year) => (
          <YearCard key={year.year} year={year} />
        ))}
      </div>

      {timeline ? (
        <p className="mt-4 text-xs text-slate-500">
          Generated {formatDate(timeline.generated_at)} · source IDs preserved:{" "}
          {timeline.totals.source_event_ids.length.toLocaleString()} · inferred excluded by
          default.
        </p>
      ) : null}
    </section>
  );
}

function AnalyticsMetric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-2xl bg-slate-950/70 p-4">
      <div className="text-xs uppercase tracking-[0.16em] text-slate-500">{label}</div>
      <div className="mt-2 truncate text-lg font-semibold text-slate-100" title={value}>
        {value}
      </div>
    </div>
  );
}

function CounterPanel({ title, rows }: { title: string; rows: AnalyticsCounterRow[] }) {
  return (
    <div className="rounded-2xl border border-white/10 bg-slate-950/70 p-4">
      <div className="text-xs uppercase tracking-[0.16em] text-slate-500">{title}</div>
      <CounterChips rows={rows.slice(0, 8)} emptyLabel={`No ${title.toLowerCase()} yet.`} />
    </div>
  );
}

function CounterChips({
  rows,
  emptyLabel,
}: {
  rows: AnalyticsCounterRow[];
  emptyLabel: string;
}) {
  if (rows.length === 0) {
    return <p className="mt-3 text-sm text-slate-500">{emptyLabel}</p>;
  }
  return (
    <div className="mt-3 flex flex-wrap gap-2 text-xs text-slate-300">
      {rows.map((row) => (
        <span className="rounded-full border border-white/10 px-3 py-1" key={row.value}>
          {row.value}: {row.count.toLocaleString()}
        </span>
      ))}
    </div>
  );
}

function YearCard({ year }: { year: AnalyticsYear }) {
  return (
    <article className="rounded-2xl border border-white/10 bg-slate-950/70 p-4">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <div>
          <div className="flex items-center gap-2 text-cyan-200">
            <CalendarClock size={18} />
            <h3 className="text-xl font-semibold">{year.year}</h3>
          </div>
          <p className="mt-1 text-sm text-slate-400">
            {formatDate(year.first_event_at)} → {formatDate(year.last_event_at)}
          </p>
        </div>
        <div className="rounded-full bg-white/10 px-3 py-1 text-sm text-slate-200">
          {year.event_count.toLocaleString()} events
        </div>
      </div>

      <div className="mt-4 grid gap-3 md:grid-cols-2">
        <SignalList title="Projects" signals={year.top_projects} />
        <SignalList title="Interests" signals={year.top_interests} />
      </div>

      <div className="mt-4 grid gap-3 md:grid-cols-2">
        <div>
          <div className="text-xs uppercase tracking-[0.16em] text-slate-500">Event types</div>
          <CounterChips rows={year.event_type_counts.slice(0, 4)} emptyLabel="No event types." />
        </div>
        <div>
          <div className="text-xs uppercase tracking-[0.16em] text-slate-500">Collectors</div>
          <CounterChips rows={year.collector_counts.slice(0, 4)} emptyLabel="No collectors." />
        </div>
      </div>

      <p className="mt-3 text-xs text-slate-500">
        Evidence IDs in bucket: {year.source_event_ids.length.toLocaleString()} · average
        confidence {formatConfidence(year.average_confidence)}
      </p>
    </article>
  );
}

function SignalList({ title, signals }: { title: string; signals: AnalyticsSignal[] }) {
  return (
    <div>
      <div className="mb-2 flex items-center gap-2 text-xs uppercase tracking-[0.16em] text-slate-500">
        <Tags size={14} />
        {title}
      </div>
      {signals.length === 0 ? (
        <p className="rounded-2xl bg-white/[0.03] p-3 text-sm text-slate-500">
          No {title.toLowerCase()} signals.
        </p>
      ) : null}
      <div className="space-y-2">
        {signals.map((signal) => (
          <div className="rounded-2xl bg-white/[0.03] p-3 text-sm" key={signal.key}>
            <div className="flex items-center justify-between gap-3">
              <span className="truncate font-semibold text-slate-100" title={signal.label}>
                {signal.label}
              </span>
              <span className="text-xs text-cyan-200">{signal.event_count}</span>
            </div>
            <div className="mt-1 text-xs text-slate-500">
              {signal.kind} · {signal.source_event_ids.length} source IDs ·{" "}
              {formatConfidence(signal.average_confidence)}
            </div>
          </div>
        ))}
      </div>
    </div>
  );
}
