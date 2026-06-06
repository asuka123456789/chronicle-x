import { GitBranch, Network, RefreshCw, Search } from "lucide-react";
import { useCallback, useEffect, useMemo, useState } from "react";

import type { ChronicleApiClient } from "../api/client";
import type {
  EventEntity,
  EventPage,
  GraphEntityPage,
  GraphIndexHealth,
  GraphRelationshipPage,
} from "../types";
import { formatConfidence, formatDate } from "../utils/formatters";

const ENTITY_PAGE_SIZE = 12;
const DETAIL_PAGE_SIZE = 8;
const ENTITY_KIND_OPTIONS = [
  "Chapter",
  "Directory",
  "Document",
  "File",
  "Location",
  "Photo",
  "Project",
  "Technology",
  "Topic",
  "Website",
];

type GraphIndexPanelProps = {
  client: ChronicleApiClient;
  refreshKey?: string | number;
};

export function GraphIndexPanel({ client, refreshKey }: GraphIndexPanelProps) {
  const [kind, setKind] = useState("");
  const [entityOffset, setEntityOffset] = useState(0);
  const [entityPage, setEntityPage] = useState<GraphEntityPage | null>(null);
  const [selectedEntity, setSelectedEntity] = useState<EventEntity | null>(null);
  const [health, setHealth] = useState<GraphIndexHealth | null>(null);
  const [entityEvents, setEntityEvents] = useState<EventPage | null>(null);
  const [entityRelationships, setEntityRelationships] = useState<GraphRelationshipPage | null>(
    null,
  );
  const [loadingEntities, setLoadingEntities] = useState(false);
  const [loadingDetails, setLoadingDetails] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const selectedEntityKey = selectedEntity?.key ?? null;
  const firstVisibleEntity = entityPage && entityPage.total > 0 ? entityPage.offset + 1 : 0;
  const lastVisibleEntity = entityPage ? entityPage.offset + entityPage.items.length : 0;
  const previousOffset = Math.max(0, entityOffset - ENTITY_PAGE_SIZE);
  const nextOffset = entityOffset + ENTITY_PAGE_SIZE;
  const hasCurrentIndexes = health?.is_current ?? false;
  const relationshipCountForSelected = entityRelationships?.total ?? 0;
  const eventCountForSelected = entityEvents?.total ?? 0;
  const selectedKindOptions = useMemo(
    () => Array.from(new Set(ENTITY_KIND_OPTIONS.concat(kind ? [kind] : []))).sort(),
    [kind],
  );

  const loadEntityPage = useCallback(
    async (offset: number) => {
      setLoadingEntities(true);
      setError(null);
      try {
        const page = await client.graphEntities(
          ENTITY_PAGE_SIZE,
          offset,
          kind.trim() || undefined,
        );
        setEntityPage(page);
        setHealth(page.index_health);
        setSelectedEntity((current) =>
          page.items.some((entity) => entity.key === current?.key)
            ? current
            : page.items[0] ?? null,
        );
      } catch (loadError: unknown) {
        setError(loadError instanceof Error ? loadError.message : "Unable to load graph entities.");
      } finally {
        setLoadingEntities(false);
      }
    },
    [client, kind],
  );

  useEffect(() => {
    void loadEntityPage(entityOffset);
  }, [entityOffset, loadEntityPage, refreshKey]);

  useEffect(() => {
    if (!selectedEntityKey) {
      setEntityEvents(null);
      setEntityRelationships(null);
      return;
    }

    let mounted = true;
    setLoadingDetails(true);
    setError(null);
    Promise.all([
      client.graphEntityEvents(selectedEntityKey, DETAIL_PAGE_SIZE, 0, true),
      client.graphEntityRelationships(selectedEntityKey, DETAIL_PAGE_SIZE, 0),
    ])
      .then(([eventsPage, relationshipsPage]) => {
        if (!mounted) {
          return;
        }
        setEntityEvents(eventsPage);
        setEntityRelationships(relationshipsPage);
        setHealth(relationshipsPage.index_health);
      })
      .catch((loadError: unknown) => {
        if (!mounted) {
          return;
        }
        setError(
          loadError instanceof Error ? loadError.message : "Unable to load entity graph detail.",
        );
      })
      .finally(() => {
        if (mounted) {
          setLoadingDetails(false);
        }
      });

    return () => {
      mounted = false;
    };
  }, [client, selectedEntityKey]);

  async function refresh() {
    setError(null);
    try {
      const [healthResponse] = await Promise.all([
        client.graphIndexHealth(),
        loadEntityPage(entityOffset),
      ]);
      setHealth(healthResponse);
    } catch (refreshError: unknown) {
      setError(
        refreshError instanceof Error ? refreshError.message : "Unable to refresh graph indexes.",
      );
    }
  }

  function updateKind(nextKind: string) {
    setKind(nextKind);
    setEntityOffset(0);
  }

  return (
    <section className="rounded-3xl border border-white/10 bg-white/[0.04] p-6">
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div className="flex items-center gap-3">
          <Network className="text-cyan-300" />
          <div>
            <h2 className="text-2xl font-semibold">Normalized graph index</h2>
            <p className="text-sm text-slate-400">
              Browse entity and relationship tables that are backfilled from canonical event JSON,
              not a replacement for the source-of-truth events.
            </p>
          </div>
        </div>
        <button
          className="rounded-2xl border border-cyan-300/40 px-4 py-2 text-sm font-semibold text-cyan-100 transition hover:bg-cyan-300/10 disabled:cursor-not-allowed disabled:opacity-60"
          disabled={loadingEntities}
          onClick={() => void refresh()}
        >
          <span className="flex items-center gap-2">
            <RefreshCw className={loadingEntities ? "animate-spin" : ""} size={16} />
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
        <GraphMetric
          label="Index status"
          value={hasCurrentIndexes ? "Current" : health ? "Needs rebuild" : "Loading"}
          tone={hasCurrentIndexes ? "ok" : "warn"}
        />
        <GraphMetric label="Indexed events" value={health?.indexed_event_count ?? 0} />
        <GraphMetric label="Entities" value={health?.entity_count ?? 0} />
        <GraphMetric label="Relationships" value={health?.relationship_count ?? 0} />
      </div>

      <div className="mt-5 grid gap-5 lg:grid-cols-[0.9fr_1.1fr]">
        <div className="rounded-2xl border border-white/10 bg-slate-950/50 p-4">
          <div className="flex flex-wrap items-end justify-between gap-3">
            <label className="flex min-w-48 flex-1 flex-col gap-2">
              <span className="text-xs uppercase tracking-[0.16em] text-slate-500">
                Entity kind
              </span>
              <select
                className="rounded-2xl border border-white/10 bg-slate-950 px-3 py-2 text-sm text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
                value={kind}
                onChange={(event) => updateKind(event.target.value)}
              >
                <option value="">All kinds</option>
                {selectedKindOptions.map((option) => (
                  <option key={option} value={option}>
                    {option}
                  </option>
                ))}
              </select>
            </label>
            <span className="text-xs text-slate-500">
              {firstVisibleEntity}-{lastVisibleEntity} of {entityPage?.total ?? 0}
            </span>
          </div>

          <div className="mt-4 space-y-2">
            {entityPage?.items.length === 0 && !loadingEntities ? (
              <p className="rounded-2xl border border-dashed border-white/10 p-4 text-sm text-slate-400">
                No normalized entities match this filter yet.
              </p>
            ) : null}
            {entityPage?.items.map((entity) => (
              <button
                className={`w-full rounded-2xl border p-3 text-left text-sm transition ${
                  entity.key === selectedEntityKey
                    ? "border-cyan-300/50 bg-cyan-300/10"
                    : "border-white/10 bg-slate-950/70 hover:border-cyan-300/30"
                }`}
                key={entity.key}
                onClick={() => setSelectedEntity(entity)}
              >
                <div className="flex items-center justify-between gap-3">
                  <span className="font-semibold text-slate-100">{entity.label}</span>
                  <span className="rounded-full bg-white/10 px-2 py-1 text-xs text-cyan-100">
                    {entity.kind}
                  </span>
                </div>
                <div className="mt-1 break-all text-xs text-slate-500">{entity.key}</div>
              </button>
            ))}
          </div>

          <div className="mt-4 flex justify-between gap-3">
            <button
              className="rounded-2xl border border-white/10 px-4 py-2 text-sm text-slate-200 transition hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-40"
              disabled={entityOffset === 0 || loadingEntities}
              onClick={() => setEntityOffset(previousOffset)}
            >
              Previous
            </button>
            <button
              className="rounded-2xl border border-white/10 px-4 py-2 text-sm text-slate-200 transition hover:bg-white/5 disabled:cursor-not-allowed disabled:opacity-40"
              disabled={!entityPage?.has_more || loadingEntities}
              onClick={() => setEntityOffset(nextOffset)}
            >
              Next
            </button>
          </div>
        </div>

        <div className="rounded-2xl border border-white/10 bg-slate-950/50 p-4">
          {selectedEntity ? (
            <>
              <div className="flex flex-wrap items-start justify-between gap-3">
                <div>
                  <p className="text-xs uppercase tracking-[0.16em] text-cyan-300">
                    Selected entity
                  </p>
                  <h3 className="mt-1 text-xl font-semibold">{selectedEntity.label}</h3>
                  <p className="mt-1 break-all text-xs text-slate-500">{selectedEntity.key}</p>
                </div>
                <span className="rounded-full bg-white/10 px-3 py-1 text-xs text-slate-200">
                  {selectedEntity.kind}
                </span>
              </div>

              <div className="mt-4 grid gap-3 md:grid-cols-2">
                <GraphMetric label="Touching events" value={eventCountForSelected} />
                <GraphMetric label="Touching relationships" value={relationshipCountForSelected} />
              </div>

              <div className="mt-4 grid gap-4 md:grid-cols-2">
                <DetailList title="Recent supporting events" loading={loadingDetails}>
                  {entityEvents?.items.length === 0 ? (
                    <EmptyDetail text="No supporting events were found for this entity." />
                  ) : null}
                  {entityEvents?.items.map((event) => (
                    <article className="rounded-2xl bg-slate-950/70 p-3 text-sm" key={event.id}>
                      <div className="font-semibold text-slate-100">{event.title}</div>
                      <div className="mt-1 text-xs text-slate-500">
                        {event.event_type} · {formatDate(event.occurred_at)}
                      </div>
                      <p className="mt-2 text-xs text-slate-300">{event.summary}</p>
                    </article>
                  ))}
                </DetailList>

                <DetailList title="Relationship evidence" loading={loadingDetails}>
                  {entityRelationships?.items.length === 0 ? (
                    <EmptyDetail text="No relationship rows touch this entity." />
                  ) : null}
                  {entityRelationships?.items.map((row) => (
                    <article
                      className="rounded-2xl bg-slate-950/70 p-3 text-sm"
                      key={`${row.event_id}-${row.position}`}
                    >
                      <div className="flex items-center gap-2 font-semibold text-slate-100">
                        <GitBranch size={14} />
                        <span>
                          {row.relationship.source.label} → {row.relationship.target.label}
                        </span>
                      </div>
                      <div className="mt-1 text-xs text-slate-500">
                        {row.relationship.relationship_type} ·{" "}
                        {formatConfidence(row.relationship.confidence)}
                      </div>
                      <div className="mt-1 break-all text-xs text-slate-600">{row.event_id}</div>
                    </article>
                  ))}
                </DetailList>
              </div>
            </>
          ) : (
            <div className="flex min-h-64 flex-col items-center justify-center rounded-2xl border border-dashed border-white/10 p-6 text-center text-slate-400">
              <Search className="mb-3 text-slate-500" />
              <p>Select or collect an entity to inspect indexed graph evidence.</p>
            </div>
          )}
        </div>
      </div>

      {health ? (
        <p className="mt-4 text-xs text-slate-500">
          Health check compares {health.indexed_event_count.toLocaleString()} indexed events,
          {health.event_entity_count.toLocaleString()} direct event-entity rows, and{" "}
          {health.relationship_count.toLocaleString()} relationship rows against per-event index
          manifests. Stale tables can be rebuilt from canonical event payloads at startup.
        </p>
      ) : null}
    </section>
  );
}

function GraphMetric({
  label,
  value,
  tone = "neutral",
}: {
  label: string;
  value: number | string;
  tone?: "neutral" | "ok" | "warn";
}) {
  const toneClass =
    tone === "ok"
      ? "text-emerald-100"
      : tone === "warn"
        ? "text-amber-100"
        : "text-slate-100";
  return (
    <div className="rounded-2xl bg-slate-950/70 p-4">
      <div className="text-xs uppercase tracking-[0.16em] text-slate-500">{label}</div>
      <div className={`mt-2 truncate text-lg font-semibold ${toneClass}`}>
        {typeof value === "number" ? value.toLocaleString() : value}
      </div>
    </div>
  );
}

function DetailList({
  title,
  loading,
  children,
}: {
  title: string;
  loading: boolean;
  children: React.ReactNode;
}) {
  return (
    <section className="rounded-2xl border border-white/10 bg-slate-950/50 p-4">
      <h4 className="mb-3 text-xs font-semibold uppercase tracking-[0.16em] text-slate-500">
        {title}
      </h4>
      {loading ? <p className="text-sm text-slate-400">Loading index rows...</p> : null}
      <div className="space-y-2">{children}</div>
    </section>
  );
}

function EmptyDetail({ text }: { text: string }) {
  return <p className="rounded-2xl bg-slate-950/70 p-3 text-sm text-slate-500">{text}</p>;
}
