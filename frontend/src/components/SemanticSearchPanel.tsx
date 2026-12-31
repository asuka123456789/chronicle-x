import { ArrowUpRight, Loader2, Search, ShieldCheck, SlidersHorizontal } from "lucide-react";
import { useState } from "react";

import type { ChronicleApiClient } from "../api/client";
import type { EventSelectionOrigin } from "../hooks/useEventSelection";
import type { JsonValue, SemanticDocumentPreviewGate, SemanticSearchResponse } from "../types";
import { formatConfidence, formatDate } from "../utils/formatters";

type SemanticSearchPanelProps = {
  client: ChronicleApiClient;
  selectedEventId?: string | null;
  onSelectEvent?: (eventId: string, origin: EventSelectionOrigin) => void;
};

const DEFAULT_LIMIT = 8;
const DEFAULT_MIN_SCORE = 0.05;

export function SemanticSearchPanel({
  client,
  selectedEventId = null,
  onSelectEvent,
}: SemanticSearchPanelProps) {
  const [query, setQuery] = useState("");
  const [limit, setLimit] = useState(DEFAULT_LIMIT);
  const [minScore, setMinScore] = useState(DEFAULT_MIN_SCORE);
  const [includeInferred, setIncludeInferred] = useState(false);
  const [includeDocumentPreviews, setIncludeDocumentPreviews] = useState(true);
  const [result, setResult] = useState<SemanticSearchResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function runSearch() {
    const normalizedQuery = query.trim();
    if (!normalizedQuery) {
      setError("Enter a search query before running semantic search.");
      return;
    }

    setLoading(true);
    setError(null);
    try {
      const response = await client.semanticSearch({
        query: normalizedQuery,
        limit,
        minScore,
        includeInferred,
        includeDocumentPreviews,
      });
      setResult(response);
    } catch (searchError: unknown) {
      setError(searchError instanceof Error ? searchError.message : "Semantic search failed.");
    } finally {
      setLoading(false);
    }
  }

  const provider = result?.embedding_provider;
  const indexedEvents = numberStat(result?.stats, "source_events_indexed");
  const rejectedPreviews = numberStat(result?.stats, "document_previews_rejected");
  const embeddedPreviews = numberStat(result?.stats, "document_previews_embedded");

  return (
    <section className="rounded-3xl border border-white/10 bg-white/[0.04] p-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex items-center gap-3">
          <Search className="text-cyan-300" />
          <div>
            <h2 className="text-2xl font-semibold">Local semantic search</h2>
            <p className="text-sm text-slate-400">
              Query persisted evidence with a local embedding provider. Document previews are indexed
              only when redaction and parser provenance gates pass.
            </p>
          </div>
        </div>
        <div className="rounded-2xl border border-emerald-300/20 bg-emerald-300/10 px-4 py-3 text-sm text-emerald-100">
          <span className="flex items-center gap-2">
            <ShieldCheck size={16} />
            Local-only provider
          </span>
        </div>
      </div>

      <div className="mt-5 grid gap-4 rounded-2xl border border-white/10 bg-slate-950/50 p-4">
        <label className="flex flex-col gap-2">
          <span className="text-xs uppercase tracking-[0.16em] text-slate-500">Query</span>
          <input
            className="rounded-2xl border border-white/10 bg-slate-950 px-4 py-3 text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
            placeholder="project, document title, browser topic, or recalled phrase"
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === "Enter") {
                void runSearch();
              }
            }}
          />
        </label>

        <div className="grid gap-3 md:grid-cols-[8rem_10rem_1fr]">
          <label className="flex flex-col gap-2">
            <span className="text-xs uppercase tracking-[0.16em] text-slate-500">Limit</span>
            <input
              className="rounded-2xl border border-white/10 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
              min={1}
              max={50}
              type="number"
              value={limit}
              onChange={(event) => setLimit(clampLimit(Number(event.target.value)))}
            />
          </label>

          <label className="flex flex-col gap-2">
            <span className="text-xs uppercase tracking-[0.16em] text-slate-500">Min score</span>
            <input
              className="rounded-2xl border border-white/10 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
              max={1}
              min={0}
              step={0.01}
              type="number"
              value={minScore}
              onChange={(event) => setMinScore(clampScore(Number(event.target.value)))}
            />
          </label>

          <div className="flex flex-wrap items-end gap-3">
            <TogglePill
              checked={includeDocumentPreviews}
              label="Index gated previews"
              onChange={setIncludeDocumentPreviews}
            />
            <TogglePill
              checked={includeInferred}
              label="Include inferred events"
              onChange={setIncludeInferred}
            />
            <button
              className="rounded-2xl bg-cyan-300 px-5 py-2.5 text-sm font-semibold text-slate-950 transition hover:bg-cyan-200 disabled:cursor-not-allowed disabled:opacity-60"
              disabled={loading}
              onClick={() => void runSearch()}
            >
              {loading ? (
                <span className="flex items-center gap-2">
                  <Loader2 className="animate-spin" size={16} />
                  Searching
                </span>
              ) : (
                "Search"
              )}
            </button>
          </div>
        </div>
      </div>

      {error ? (
        <p className="mt-4 rounded-2xl border border-rose-300/30 bg-rose-300/10 p-4 text-sm text-rose-100">
          {error}
        </p>
      ) : null}

      {result ? (
        <div className="mt-5 grid gap-4 md:grid-cols-4">
          <SearchMetric label="Results" value={result.results.length.toLocaleString()} />
          <SearchMetric label="Indexed events" value={indexedEvents.toLocaleString()} />
          <SearchMetric label="Previews embedded" value={embeddedPreviews.toLocaleString()} />
          <SearchMetric label="Previews rejected" value={rejectedPreviews.toLocaleString()} />
        </div>
      ) : null}

      {provider ? (
        <div className="mt-4 rounded-2xl border border-white/10 bg-slate-950/70 p-4 text-sm text-slate-300">
          <div className="flex flex-wrap items-center gap-2 text-cyan-100">
            <SlidersHorizontal size={16} />
            <span className="font-semibold">{provider.name}</span>
            <span>v{provider.version}</span>
            <span>{provider.dimensions.toLocaleString()} dimensions</span>
          </div>
          <p className="mt-2 text-xs text-slate-500">
            Generated {formatDate(result.generated_at)} for query "{result.query}". Inferred
            events are excluded unless explicitly enabled.
          </p>
        </div>
      ) : null}

      {result?.warnings.length ? (
        <ul className="mt-4 list-inside list-disc rounded-2xl border border-amber-300/30 bg-amber-300/10 p-4 text-sm text-amber-100">
          {result.warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      ) : null}

      {result && result.results.length === 0 ? (
        <p className="mt-5 rounded-2xl border border-dashed border-white/10 p-4 text-sm text-slate-400">
          No semantic results met the current score threshold. Lower the threshold or scan more
          explicit evidence roots.
        </p>
      ) : null}

      <div className="mt-5 space-y-3">
        {result?.results.map((hit) => {
          const anchorId = semanticSearchHitAnchorId(hit.event_id);
          const isSelected = hit.event_id === selectedEventId;
          return (
            <article
              className={`rounded-2xl border p-4 transition focus:outline-none focus:ring-2 focus:ring-cyan-300/60 ${
                isSelected
                  ? "border-cyan-300/50 bg-cyan-300/10"
                  : "border-white/10 bg-slate-950/70"
              }`}
              id={anchorId}
              key={hit.event_id}
              tabIndex={-1}
            >
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <div className="flex flex-wrap items-center gap-2">
                    <span className="rounded-full bg-white/10 px-3 py-1 text-xs text-cyan-100">
                      {hit.event_type}
                    </span>
                    <span className="text-xs text-slate-500">{formatDate(hit.occurred_at)}</span>
                  </div>
                  <h3 className="mt-3 font-semibold text-slate-100">{hit.title}</h3>
                  <p className="mt-2 text-sm text-slate-400">{hit.summary}</p>
                </div>
                <div className="rounded-2xl bg-cyan-300/10 px-4 py-3 text-right">
                  <div className="text-xs uppercase tracking-[0.16em] text-cyan-200">Score</div>
                  <div className="mt-1 text-lg font-semibold text-cyan-50">
                    {(hit.score * 100).toFixed(1)}%
                  </div>
                </div>
              </div>

              <div className="mt-4 grid gap-3 md:grid-cols-3">
                <ResultDatum label="Collector" value={hit.source.collector} />
                <ResultDatum label="Event confidence" value={formatConfidence(hit.event_confidence)} />
                <ResultDatum
                  label="Source IDs"
                  value={hit.source_event_ids.length.toLocaleString()}
                />
              </div>

              <div className="mt-4 flex flex-wrap gap-2 text-xs text-slate-300">
                {hit.indexed_fields.map((field) => (
                  <span className="rounded-full border border-white/10 px-3 py-1" key={field}>
                    {field}
                  </span>
                ))}
              </div>

              <PreviewGateBadge gate={hit.safety.document_preview_gate} />

              {onSelectEvent ? (
                <div className="mt-4 flex flex-wrap items-center justify-between gap-3 border-t border-white/10 pt-3">
                  <span className="truncate font-mono text-xs text-slate-400" title={hit.event_id}>
                    Event ID: {hit.event_id}
                  </span>
                  <button
                    className="inline-flex items-center gap-1.5 rounded-2xl border border-cyan-300/40 px-3.5 py-1.5 text-xs font-semibold text-cyan-100 transition hover:bg-cyan-300/10"
                    onClick={() =>
                      onSelectEvent(hit.event_id, {
                        source: "semantic_search",
                        label: `Semantic search · ${hit.title}`,
                        returnLabel: "Back to semantic search",
                        returnTargetId: anchorId,
                      })
                    }
                    type="button"
                  >
                    {isSelected ? "Inspecting source event" : "Inspect source event"}
                    <ArrowUpRight size={14} />
                  </button>
                </div>
              ) : null}
            </article>
          );
        })}
      </div>
    </section>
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
        className="h-4 w-4 accent-cyan-300"
        checked={checked}
        type="checkbox"
        onChange={(event) => onChange(event.target.checked)}
      />
      {label}
    </label>
  );
}

function PreviewGateBadge({ gate }: { gate: SemanticDocumentPreviewGate | null }) {
  if (!gate) {
    return (
      <p className="mt-4 rounded-2xl border border-white/10 bg-white/[0.03] p-3 text-xs text-slate-400">
        No document preview gate was needed for this event.
      </p>
    );
  }

  const tone = gate.eligible
    ? "border-emerald-300/30 bg-emerald-300/10 text-emerald-100"
    : "border-amber-300/30 bg-amber-300/10 text-amber-100";
  return (
    <div className={`mt-4 rounded-2xl border p-3 text-xs ${tone}`}>
      <div className="font-semibold">
        Preview gate: {gate.eligible ? "eligible" : "rejected"} ({gate.reason})
      </div>
      <div className="mt-1 flex flex-wrap gap-3 text-slate-300">
        {gate.policy_name ? <span>policy: {gate.policy_name}</span> : null}
        {gate.parser_name ? <span>parser: {gate.parser_name}</span> : null}
        {gate.parser_version ? <span>parser version: {gate.parser_version}</span> : null}
        {gate.preview_returned_bytes !== null ? (
          <span>preview bytes: {gate.preview_returned_bytes.toLocaleString()}</span>
        ) : null}
      </div>
    </div>
  );
}

function SearchMetric({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-2xl bg-slate-950/70 p-4">
      <div className="text-xs uppercase tracking-[0.16em] text-slate-500">{label}</div>
      <div className="mt-2 text-lg font-semibold text-slate-100">{value}</div>
    </div>
  );
}

function ResultDatum({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-2xl bg-white/[0.03] p-3 text-sm">
      <div className="text-xs uppercase tracking-[0.16em] text-slate-500">{label}</div>
      <div className="mt-1 truncate text-slate-200" title={value}>
        {value}
      </div>
    </div>
  );
}

function numberStat(stats: Record<string, JsonValue> | undefined, key: string) {
  const value = stats?.[key];
  return typeof value === "number" && Number.isFinite(value) ? value : 0;
}

function clampLimit(value: number) {
  if (!Number.isFinite(value)) {
    return 1;
  }
  return Math.min(50, Math.max(1, Math.trunc(value)));
}

function clampScore(value: number) {
  if (!Number.isFinite(value)) {
    return 0;
  }
  return Math.min(1, Math.max(0, value));
}

function semanticSearchHitAnchorId(eventId: string) {
  return `semantic-hit-${eventId.replace(/[^A-Za-z0-9_-]/g, "_")}`;
}
