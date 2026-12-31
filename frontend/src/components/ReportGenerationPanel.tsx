import { ArrowUpRight, FileText, Loader2, ShieldCheck, Sparkles } from "lucide-react";
import { useState } from "react";

import type { ChronicleApiClient } from "../api/client";
import type { EventSelectionOrigin } from "../hooks/useEventSelection";
import type {
  GeneratedReport,
  JsonValue,
  LifeEvent,
  ReportCitation,
  ReportGenerationResponse,
  ReportOmission,
} from "../types";
import { formatConfidence, formatDate } from "../utils/formatters";

type ReportSelectHandler = (
  eventId: string,
  origin: EventSelectionOrigin,
  cachedEvent?: LifeEvent,
) => void;

type ReportGenerationPanelProps = {
  client: ChronicleApiClient;
  onPersisted?: (response: ReportGenerationResponse) => Promise<void> | void;
  selectedEventId?: string | null;
  onSelectEvent?: ReportSelectHandler;
};

const DEFAULT_MAX_CITATIONS = 40;
const DEFAULT_MAX_TIMELINE_EVENTS = 8;
const DEFAULT_PREVIEW_EXCERPT_CHARS = 240;

export function ReportGenerationPanel({
  client,
  onPersisted,
  selectedEventId = null,
  onSelectEvent,
}: ReportGenerationPanelProps) {
  const [title, setTitle] = useState("");
  const [maxCitations, setMaxCitations] = useState(DEFAULT_MAX_CITATIONS);
  const [maxTimelineEvents, setMaxTimelineEvents] = useState(DEFAULT_MAX_TIMELINE_EVENTS);
  const [includeInferred, setIncludeInferred] = useState(false);
  const [includeDocumentPreviewSnippets, setIncludeDocumentPreviewSnippets] = useState(false);
  const [previewExcerptChars, setPreviewExcerptChars] = useState(DEFAULT_PREVIEW_EXCERPT_CHARS);
  const [persist, setPersist] = useState(false);
  const [result, setResult] = useState<ReportGenerationResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function generateReport() {
    setLoading(true);
    setError(null);
    try {
      const response = await client.generateReport({
        title,
        maxCitations,
        maxTimelineEvents,
        includeInferred,
        includeDocumentPreviewSnippets,
        previewExcerptChars,
        persist,
      });
      setResult(response);
      if (response.events_persisted > 0 && onPersisted) {
        try {
          await onPersisted(response);
        } catch (refreshError: unknown) {
          setError(
            refreshError instanceof Error
              ? `Report generated, but refresh failed: ${refreshError.message}`
              : "Report generated, but refresh failed.",
          );
        }
      }
    } catch (reportError: unknown) {
      setError(reportError instanceof Error ? reportError.message : "Report generation failed.");
    } finally {
      setLoading(false);
    }
  }

  const report = result?.report ?? null;
  const usedEvents = numberStat(result?.stats, "source_events_used");
  const citationsReturned = numberStat(result?.stats, "citations_returned");
  const previewSnippets = numberStat(result?.stats, "document_preview_snippets_included");
  const omissionsRecorded = numberStat(result?.stats, "omissions_recorded");

  return (
    <section className="rounded-3xl border border-white/10 bg-white/[0.04] p-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex items-center gap-3">
          <FileText className="text-cyan-300" />
          <div>
            <h2 className="text-2xl font-semibold">Citation-backed local report</h2>
            <p className="text-sm text-slate-400">
              Generate deterministic Markdown from persisted events only. Every claim is tied to
              event IDs; inferred events and document preview bodies stay out by default.
            </p>
          </div>
        </div>
        <div className="rounded-2xl border border-emerald-300/20 bg-emerald-300/10 px-4 py-3 text-sm text-emerald-100">
          <span className="flex items-center gap-2">
            <ShieldCheck size={16} />
            No artifact reads
          </span>
        </div>
      </div>

      <div className="mt-5 grid gap-4 rounded-2xl border border-white/10 bg-slate-950/50 p-4">
        <label className="flex flex-col gap-2">
          <span className="text-xs uppercase tracking-[0.16em] text-slate-500">Title</span>
          <input
            className="rounded-2xl border border-white/10 bg-slate-950 px-4 py-3 text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
            maxLength={200}
            placeholder="Chronicle X local evidence report"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
          />
        </label>

        <div className="grid gap-3 md:grid-cols-[9rem_10rem_12rem_1fr]">
          <NumberField
            label="Citations"
            max={500}
            min={1}
            value={maxCitations}
            onChange={(value) => setMaxCitations(clampInteger(value, 1, 500))}
          />
          <NumberField
            label="Timeline"
            max={100}
            min={1}
            value={maxTimelineEvents}
            onChange={(value) => setMaxTimelineEvents(clampInteger(value, 1, 100))}
          />
          <NumberField
            label="Preview chars"
            max={1000}
            min={32}
            value={previewExcerptChars}
            onChange={(value) => setPreviewExcerptChars(clampInteger(value, 32, 1000))}
          />

          <div className="flex flex-wrap items-end gap-3">
            <TogglePill
              checked={includeInferred}
              label="Include inferred"
              onChange={setIncludeInferred}
            />
            <TogglePill
              checked={includeDocumentPreviewSnippets}
              label="Quote gated previews"
              onChange={setIncludeDocumentPreviewSnippets}
            />
            <TogglePill checked={persist} label="Persist narrative event" onChange={setPersist} />
            <button
              className="rounded-2xl bg-cyan-300 px-5 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-cyan-200 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={loading}
              onClick={() => void generateReport()}
            >
              {loading ? (
                <span className="flex items-center gap-2">
                  <Loader2 className="animate-spin" size={16} />
                  Generating
                </span>
              ) : (
                <span className="flex items-center gap-2">
                  <Sparkles size={16} />
                  Generate
                </span>
              )}
            </button>
          </div>
        </div>

        <p className="text-xs leading-relaxed text-slate-500">
          Preview snippets require explicit opt-in plus the same provenance and redaction gate used
          by semantic search. Unsafe or disabled preview bodies are recorded as omissions instead of
          being quoted.
        </p>
      </div>

      {error ? (
        <p className="mt-4 rounded-2xl border border-rose-300/30 bg-rose-300/10 p-4 text-sm text-rose-100">
          {error}
        </p>
      ) : null}

      {result ? (
        <div className="mt-5 grid gap-4 md:grid-cols-5">
          <ReportMetric label="Used events" value={usedEvents.toLocaleString()} />
          <ReportMetric label="Citations" value={citationsReturned.toLocaleString()} />
          <ReportMetric label="Snippets" value={previewSnippets.toLocaleString()} />
          <ReportMetric label="Omissions" value={omissionsRecorded.toLocaleString()} />
          <ReportMetric label="Persisted" value={result.events_persisted.toLocaleString()} />
        </div>
      ) : null}

      {result?.warnings.length ? (
        <ul className="mt-4 list-inside list-disc rounded-2xl border border-amber-300/30 bg-amber-300/10 p-4 text-sm text-amber-100">
          {result.warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      ) : null}

      {report ? (
        <ReportPreview
          onSelectEvent={onSelectEvent}
          report={report}
          selectedEventId={selectedEventId}
        />
      ) : null}

      {result?.events_persisted ? (
        <div
          className={`mt-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border p-4 text-sm text-emerald-100 transition focus:outline-none focus:ring-2 focus:ring-cyan-300/60 ${
            selectedEventId === result.narrative_event.id
              ? "border-cyan-300/50 bg-cyan-300/10"
              : "border-emerald-300/30 bg-emerald-300/10"
          }`}
          id={reportPersistedAnchorId(result.narrative_event.id)}
          tabIndex={-1}
        >
          <p className="break-all">
            Persisted NarrativeGenerated event:{" "}
            <span className="font-mono">{result.narrative_event.id}</span>
          </p>
          {onSelectEvent ? (
            <button
              className="inline-flex items-center gap-1.5 rounded-2xl border border-emerald-200/40 px-3.5 py-1.5 text-xs font-semibold text-emerald-50 transition hover:bg-emerald-200/10"
              onClick={() =>
                onSelectEvent(
                  result.narrative_event.id,
                  {
                    source: "report_narrative",
                    label: "Persisted narrative report",
                    returnLabel: "Back to persisted report",
                    returnTargetId: reportPersistedAnchorId(result.narrative_event.id),
                  },
                  result.narrative_event,
                )
              }
              type="button"
            >
              {selectedEventId === result.narrative_event.id
                ? "Inspecting persisted event"
                : "Inspect persisted event"}
              <ArrowUpRight size={14} />
            </button>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}

function ReportPreview({
  report,
  selectedEventId,
  onSelectEvent,
}: {
  report: GeneratedReport;
  selectedEventId: string | null;
  onSelectEvent?: ReportSelectHandler;
}) {
  return (
    <div className="mt-5 grid gap-5 xl:grid-cols-[1.1fr_0.9fr]">
      <article className="rounded-2xl border border-white/10 bg-slate-950/70 p-4">
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div>
            <h3 className="text-lg font-semibold text-slate-100">{report.title}</h3>
            <p className="mt-1 text-xs text-slate-500">
              Generated {formatDate(report.generated_at)} from{" "}
              {report.source_event_ids.length.toLocaleString()} source event IDs.
            </p>
          </div>
          <span className="rounded-full bg-white/10 px-3 py-1 text-xs text-cyan-100">
            Markdown
          </span>
        </div>
        <pre className="mt-4 max-h-[42rem] overflow-auto whitespace-pre-wrap rounded-2xl bg-slate-950 p-4 text-sm leading-relaxed text-slate-200">
          {report.markdown}
        </pre>
      </article>

      <aside className="space-y-4">
        <section className="rounded-2xl border border-white/10 bg-slate-950/70 p-4">
          <h3 className="text-sm font-semibold uppercase tracking-[0.16em] text-slate-400">
            Citations
          </h3>
          {report.citations.length === 0 ? (
            <EmptyState text="No citations were available for the selected event window." />
          ) : (
            <div className="mt-3 space-y-3">
              {report.citations.map((citation) => (
                <CitationCard
                  citation={citation}
                  key={citation.key}
                  onSelectEvent={onSelectEvent}
                  selected={citation.event_id === selectedEventId}
                />
              ))}
            </div>
          )}
        </section>

        <section className="rounded-2xl border border-white/10 bg-slate-950/70 p-4">
          <h3 className="text-sm font-semibold uppercase tracking-[0.16em] text-slate-400">
            Omissions
          </h3>
          {report.omissions.length === 0 ? (
            <EmptyState text="No privacy or boundedness omissions were needed." />
          ) : (
            <div className="mt-3 space-y-3">
              {report.omissions.map((omission, index) => (
                <OmissionCard
                  index={index}
                  key={`${omission.kind}-${omission.reason}-${omission.event_id ?? index}`}
                  omission={omission}
                  onSelectEvent={onSelectEvent}
                  selected={Boolean(omission.event_id && omission.event_id === selectedEventId)}
                />
              ))}
            </div>
          )}
        </section>
      </aside>
    </div>
  );
}

function CitationCard({
  citation,
  selected,
  onSelectEvent,
}: {
  citation: ReportCitation;
  selected: boolean;
  onSelectEvent?: ReportSelectHandler;
}) {
  const anchorId = reportCitationAnchorId(citation.key);
  return (
    <article
      className={`rounded-2xl border p-3 text-sm transition focus:outline-none focus:ring-2 focus:ring-cyan-300/60 ${
        selected ? "border-cyan-300/50 bg-cyan-300/10" : "border-white/10 bg-white/[0.03]"
      }`}
      id={anchorId}
      tabIndex={-1}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-full bg-cyan-300/10 px-3 py-1 text-xs font-semibold text-cyan-100">
            {citation.key}
          </span>
          <span className="rounded-full bg-white/10 px-3 py-1 text-xs text-slate-300">
            {citation.event_type}
          </span>
          <span className="text-xs text-slate-500">{formatDate(citation.occurred_at)}</span>
        </div>
        {onSelectEvent ? (
          <button
            className="inline-flex items-center gap-1 rounded-2xl border border-cyan-300/40 px-3 py-1 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-300/10"
            onClick={() =>
              onSelectEvent(citation.event_id, {
                source: "report_citation",
                label: `Report citation ${citation.key}`,
                returnLabel: `Back to citation ${citation.key}`,
                returnTargetId: anchorId,
              })
            }
            type="button"
          >
            {selected ? "Inspecting" : "Inspect source event"}
            <ArrowUpRight size={13} />
          </button>
        ) : null}
      </div>
      <h4 className="mt-3 font-semibold text-slate-100">{citation.title}</h4>
      <p className="mt-2 text-xs text-slate-400">{citation.summary}</p>
      <dl className="mt-3 grid gap-2 text-xs">
        <CitationDatum label="Event ID" value={citation.event_id} />
        <CitationDatum label="Source URI" value={citation.source_uri} />
        <CitationDatum label="Collector" value={citation.collector} />
        <CitationDatum label="Event confidence" value={formatConfidence(citation.event_confidence)} />
        <CitationDatum label="Source confidence" value={formatConfidence(citation.source_confidence)} />
        <CitationDatum label="Fields" value={citation.referenced_fields.join(", ")} />
      </dl>
    </article>
  );
}

function OmissionCard({
  omission,
  index,
  selected,
  onSelectEvent,
}: {
  omission: ReportOmission;
  index: number;
  selected: boolean;
  onSelectEvent?: ReportSelectHandler;
}) {
  const omissionEventId = omission.event_id;
  const anchorId = omissionEventId ? reportOmissionAnchorId(omissionEventId, index) : undefined;
  return (
    <article
      className={`rounded-2xl border p-3 text-sm text-amber-50 transition focus:outline-none focus:ring-2 focus:ring-cyan-300/60 ${
        selected ? "border-cyan-300/50 bg-cyan-300/10" : "border-amber-300/20 bg-amber-300/10"
      }`}
      id={anchorId}
      tabIndex={anchorId ? -1 : undefined}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="rounded-full bg-amber-300/10 px-3 py-1 text-xs font-semibold">
            {omission.kind}
          </span>
          <span className="text-xs text-amber-100">{omission.reason}</span>
        </div>
        {omissionEventId && anchorId && onSelectEvent ? (
          <button
            className="inline-flex items-center gap-1 rounded-2xl border border-amber-200/40 px-3 py-1 text-xs font-semibold text-amber-50 transition hover:bg-amber-200/10"
            onClick={() =>
              onSelectEvent(omissionEventId, {
                source: "report_omission",
                label: `Report omission (${omission.kind})`,
                returnLabel: "Back to report omission",
                returnTargetId: anchorId,
              })
            }
            type="button"
          >
            {selected ? "Inspecting" : "Inspect source event"}
            <ArrowUpRight size={13} />
          </button>
        ) : null}
      </div>
      {omissionEventId ? (
        <p className="mt-2 break-words text-xs text-slate-300">Event: {omissionEventId}</p>
      ) : null}
      {Object.keys(omission.details).length > 0 ? (
        <pre className="mt-2 max-h-32 overflow-auto rounded-2xl bg-slate-950/70 p-3 text-xs text-slate-300">
          {JSON.stringify(omission.details, null, 2)}
        </pre>
      ) : null}
    </article>
  );
}

function NumberField({
  label,
  max,
  min,
  value,
  onChange,
}: {
  label: string;
  max: number;
  min: number;
  value: number;
  onChange: (value: number) => void;
}) {
  return (
    <label className="flex flex-col gap-2">
      <span className="text-xs uppercase tracking-[0.16em] text-slate-500">{label}</span>
      <input
        className="rounded-2xl border border-white/10 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
        max={max}
        min={min}
        type="number"
        value={value}
        onChange={(event) => onChange(Number(event.target.value))}
      />
    </label>
  );
}

function TogglePill({
  checked,
  label,
  onChange,
}: {
  checked: boolean;
  label: string;
  onChange: (checked: boolean) => void;
}) {
  return (
    <label className="flex cursor-pointer items-center gap-2 rounded-2xl border border-white/10 px-3 py-2 text-sm text-slate-200 transition hover:bg-white/10">
      <input
        checked={checked}
        className="h-4 w-4 accent-cyan-300"
        type="checkbox"
        onChange={(event) => onChange(event.target.checked)}
      />
      {label}
    </label>
  );
}

function ReportMetric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-2xl bg-slate-950/70 p-4">
      <div className="text-xs uppercase tracking-[0.16em] text-slate-500">{label}</div>
      <div className="mt-2 text-lg font-semibold text-slate-100">{value}</div>
    </div>
  );
}

function CitationDatum({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-2xl bg-slate-950/70 p-3">
      <dt className="uppercase tracking-[0.16em] text-slate-500">{label}</dt>
      <dd className="mt-1 break-words text-slate-200">{value}</dd>
    </div>
  );
}

function EmptyState({ text }: { text: string }) {
  return <p className="mt-3 rounded-2xl bg-white/[0.03] p-3 text-sm text-slate-500">{text}</p>;
}

function numberStat(stats: Record<string, JsonValue> | undefined, key: string) {
  const value = stats?.[key];
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function clampInteger(value: number, min: number, max: number) {
  if (!Number.isFinite(value)) {
    return min;
  }
  return Math.min(max, Math.max(min, Math.trunc(value)));
}

function sanitizeAnchorSegment(value: string) {
  return value.replace(/[^A-Za-z0-9_-]/g, "_");
}

function reportCitationAnchorId(citationKey: string) {
  return `report-citation-${sanitizeAnchorSegment(citationKey)}`;
}

function reportOmissionAnchorId(eventId: string, index: number) {
  return `report-omission-${index}-${sanitizeAnchorSegment(eventId)}`;
}

function reportPersistedAnchorId(eventId: string) {
  return `report-persisted-${sanitizeAnchorSegment(eventId)}`;
}
