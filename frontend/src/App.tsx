import {
  Activity,
  AlertTriangle,
  ArrowLeft,
  Database,
  FileSearch,
  FolderOpen,
  GitBranch,
  Loader2,
  Network,
  RefreshCw,
  ShieldCheck,
} from "lucide-react";
import { type RefObject, useCallback, useEffect, useMemo, useRef, useState } from "react";

import { ChronicleApiClient } from "./api/client";
import { AnalyticsDashboard } from "./components/AnalyticsDashboard";
import {
  BrowserHistoryPanel,
  type BrowserHistoryState,
} from "./components/BrowserHistoryPanel";
import {
  DEFAULT_EVENT_FILTERS,
  EVENT_PAGE_SIZE,
  EventBrowser,
  normalizeEventFilters,
} from "./components/EventBrowser";
import { GraphIndexPanel } from "./components/GraphIndexPanel";
import { ReportGenerationPanel } from "./components/ReportGenerationPanel";
import { SemanticSearchPanel } from "./components/SemanticSearchPanel";
import {
  type EventDetailState,
  type EventSelectionOrigin,
  useEventSelection,
} from "./hooks/useEventSelection";
import type {
  AnalyticsTimeline,
  BrowserProfileCandidate,
  CollectionResponse,
  CollectorManifest,
  EventFilters,
  GraphSummary,
  HealthResponse,
  JsonValue,
  LifeEvent,
  ReportGenerationResponse,
  ScanJob,
} from "./types";
import { formatConfidence, formatDate } from "./utils/formatters";

type LoadState = "idle" | "loading" | "ready" | "error";
type ScanState =
  | "idle"
  | "selecting"
  | "queued"
  | "running"
  | "succeeded"
  | "failed"
  | "cancelled";

const terminalScanStates = new Set<ScanJob["status"]>(["succeeded", "failed", "cancelled"]);

const formatPolicyList = (items: string[]) => (items.length > 0 ? items.join(", ") : "none");

const formatVerification = (verified: boolean) => (verified ? "yes" : "no");

export function App() {
  const client = useMemo(() => new ChronicleApiClient(), []);
  const [health, setHealth] = useState<HealthResponse | null>(null);
  const [collectors, setCollectors] = useState<CollectorManifest[]>([]);
  const [summary, setSummary] = useState<GraphSummary>({ events: 0, entities: 0, relationships: 0 });
  const [events, setEvents] = useState<LifeEvent[]>([]);
  const [eventFilters, setEventFilters] = useState<EventFilters>(DEFAULT_EVENT_FILTERS);
  const [eventFilterDraft, setEventFilterDraft] = useState<EventFilters>(DEFAULT_EVENT_FILTERS);
  const [eventOffset, setEventOffset] = useState(0);
  const [eventTotal, setEventTotal] = useState(0);
  const [eventHasMore, setEventHasMore] = useState(false);
  const [eventsLoading, setEventsLoading] = useState(false);
  const [eventsError, setEventsError] = useState<string | null>(null);
  const [scanRoot, setScanRoot] = useState("");
  const [scanDepth, setScanDepth] = useState(4);
  const [scanState, setScanState] = useState<ScanState>("idle");
  const [scanJob, setScanJob] = useState<ScanJob | null>(null);
  const [lastCollection, setLastCollection] = useState<CollectionResponse | null>(null);
  const [browserProfiles, setBrowserProfiles] = useState<BrowserProfileCandidate[]>([]);
  const [browserRoot, setBrowserRoot] = useState("");
  const [browserMaxEventsPerProfile, setBrowserMaxEventsPerProfile] = useState(100);
  const [browserState, setBrowserState] = useState<BrowserHistoryState>("idle");
  const [browserMessage, setBrowserMessage] = useState(
    "Discover standard profiles or choose a browser profile folder before collecting history.",
  );
  const [analyticsTimeline, setAnalyticsTimeline] = useState<AnalyticsTimeline | null>(null);
  const [analyticsLoading, setAnalyticsLoading] = useState(false);
  const [analyticsError, setAnalyticsError] = useState<string | null>(null);
  const [state, setState] = useState<LoadState>("idle");
  const [message, setMessage] = useState("Connect to the local API to begin reconstruction.");

  const isScanBusy = scanState === "selecting" || scanState === "queued" || scanState === "running";
  const nativePickerAvailable = Boolean(window.chroniclex?.selectDirectory);
  const pageRequestSeqRef = useRef(0);
  const pageAbortControllerRef = useRef<AbortController | null>(null);
  const eventDetailRef = useRef<HTMLDivElement | null>(null);
  const {
    selectedEventId,
    selectionOrigin,
    detailState,
    selectEvent,
    seedInitialSelection,
    retry: retryEventDetail,
  } = useEventSelection(client, events);
  const selectedEventInCurrentPage = useMemo(
    () =>
      detailState.status === "ready" &&
      events.some((event) => event.id === detailState.event.id),
    [detailState, events],
  );

  const handleSelectEventFromOrigin = useCallback(
    (eventId: string, origin: EventSelectionOrigin, cachedEvent?: LifeEvent) => {
      selectEvent(eventId, origin, cachedEvent ?? null);
      const detailElement = eventDetailRef.current;
      if (detailElement) {
        detailElement.scrollIntoView({ behavior: "smooth", block: "start" });
        detailElement.focus({ preventScroll: true });
      }
    },
    [selectEvent],
  );

  const handleReturnToOrigin = useCallback(() => {
    const targetId = selectionOrigin?.returnTargetId;
    if (!targetId) {
      return;
    }
    const targetElement = document.getElementById(targetId);
    if (targetElement) {
      targetElement.scrollIntoView({ behavior: "smooth", block: "center" });
      targetElement.focus({ preventScroll: true });
    }
  }, [selectionOrigin]);

  useEffect(() => {
    let mounted = true;
    const initialAbortController = new AbortController();
    setState("loading");
    setAnalyticsLoading(true);
    setAnalyticsError(null);
    Promise.all([
      client.health(),
      client.collectors(),
      client.graphSummary(),
      client.searchEvents(EVENT_PAGE_SIZE, 0, DEFAULT_EVENT_FILTERS, initialAbortController.signal),
    ])
      .then(([healthResponse, collectorResponse, graphResponse, eventPage]) => {
        if (!mounted) {
          return;
        }
        setHealth(healthResponse);
        setCollectors(collectorResponse);
        setSummary(graphResponse);
        setEvents(eventPage.items);
        setEventOffset(eventPage.offset);
        setEventTotal(eventPage.total);
        setEventHasMore(eventPage.has_more);
        seedInitialSelection(eventPage.items[0] ?? null);
        setState("ready");
        setMessage("Local API connected. Choose a root to scan.");
      })
      .catch((error: unknown) => {
        if (!mounted || isAbortError(error)) {
          return;
        }
        setState("error");
        setMessage(error instanceof Error ? error.message : "Unable to reach Chronicle X API.");
      });

    client
      .analyticsTimeline()
      .then((timeline) => {
        if (mounted) {
          setAnalyticsTimeline(timeline);
        }
      })
      .catch((error: unknown) => {
        if (mounted) {
          setAnalyticsError(
            error instanceof Error ? error.message : "Unable to load analytics timeline.",
          );
        }
      })
      .finally(() => {
        if (mounted) {
          setAnalyticsLoading(false);
        }
      });
    return () => {
      mounted = false;
      initialAbortController.abort();
      pageAbortControllerRef.current?.abort();
    };
  }, [client, seedInitialSelection]);

  async function loadEventPage(offset: number, filters: EventFilters) {
    const normalizedFilters = normalizeEventFilters(filters);
    pageRequestSeqRef.current += 1;
    const seq = pageRequestSeqRef.current;
    pageAbortControllerRef.current?.abort();
    const controller = new AbortController();
    pageAbortControllerRef.current = controller;

    setEventsLoading(true);
    setEventsError(null);
    try {
      const page = await client.searchEvents(
        EVENT_PAGE_SIZE,
        offset,
        normalizedFilters,
        controller.signal,
      );
      if (seq !== pageRequestSeqRef.current || controller.signal.aborted) {
        return;
      }
      setEvents(page.items);
      setEventOffset(page.offset);
      setEventTotal(page.total);
      setEventHasMore(page.has_more);
      setEventFilters(normalizedFilters);
      seedInitialSelection(page.items[0] ?? null);
    } catch (error: unknown) {
      if (seq !== pageRequestSeqRef.current || controller.signal.aborted || isAbortError(error)) {
        return;
      }
      setEventsError(error instanceof Error ? error.message : "Unable to load events.");
    } finally {
      if (seq === pageRequestSeqRef.current) {
        if (pageAbortControllerRef.current === controller) {
          pageAbortControllerRef.current = null;
        }
        setEventsLoading(false);
      }
    }
  }

  async function loadAnalyticsTimeline() {
    setAnalyticsLoading(true);
    setAnalyticsError(null);
    try {
      const timeline = await client.analyticsTimeline();
      setAnalyticsTimeline(timeline);
    } catch (error: unknown) {
      setAnalyticsError(error instanceof Error ? error.message : "Unable to load analytics timeline.");
    } finally {
      setAnalyticsLoading(false);
    }
  }

  async function refreshAfterEventMutation() {
    const [graphResponse, healthResponse] = await Promise.all([
      client.graphSummary(),
      client.health(),
    ]);
    setSummary(graphResponse);
    setHealth(healthResponse);
    await Promise.all([loadEventPage(0, eventFilters), loadAnalyticsTimeline()]);
  }

  async function refreshAfterReportGeneration(response: ReportGenerationResponse) {
    await refreshAfterEventMutation();
    setMessage(`Persisted ${response.narrative_event.event_type} event ${response.narrative_event.id}.`);
  }

  async function applyEventFilters() {
    const normalizedFilters = normalizeEventFilters(eventFilterDraft);
    setEventFilterDraft(normalizedFilters);
    await loadEventPage(0, normalizedFilters);
  }

  async function clearEventFilters() {
    setEventFilterDraft(DEFAULT_EVENT_FILTERS);
    await loadEventPage(0, DEFAULT_EVENT_FILTERS);
  }

  async function chooseScanRoot() {
    const selectDirectory = window.chroniclex?.selectDirectory;
    if (!selectDirectory) {
      setMessage("Native folder picker is unavailable in this browser context; enter a path manually.");
      return;
    }

    setScanState("selecting");
    setMessage("Waiting for an explicit folder selection...");
    try {
      const selection = await selectDirectory();
      if (!selection.canceled && selection.path) {
        setScanRoot(selection.path);
        setMessage("Folder selected. Review depth and start the scan when ready.");
      } else {
        setMessage("Folder selection canceled. Chronicle X will not scan anything without a root.");
      }
      setScanState("idle");
    } catch (error: unknown) {
      setScanState("failed");
      setMessage(error instanceof Error ? error.message : "Unable to open the folder picker.");
    }
  }

  async function runScan() {
    const root = scanRoot.trim();
    if (!root) {
      setMessage("Choose or enter an explicit local root before scanning.");
      return;
    }

    setScanState("queued");
    setScanJob(null);
    setMessage("Starting a local scan job...");
    try {
      const startedJob = await client.startFilesystemScanJob(root, scanDepth);
      setScanJob(startedJob);
      setScanState(jobStatusToScanState(startedJob.status));
      setMessage(messageForJob(startedJob));

      let currentJob = startedJob;
      while (!terminalScanStates.has(currentJob.status)) {
        await delay(500);
        currentJob = await client.filesystemScanJob(startedJob.id);
        setScanJob(currentJob);
        setScanState(jobStatusToScanState(currentJob.status));
        setMessage(messageForJob(currentJob));
      }

      if (currentJob.status === "failed") {
        throw new Error(currentJob.error ?? "Scan job failed.");
      }
      if (currentJob.status === "cancelled") {
        setScanState("cancelled");
        setMessage("Scan job cancelled. Already completed collector writes remain durable.");
        return;
      }

      await refreshAfterEventMutation();
      setLastCollection(collectionFromJob(currentJob));
      setScanState("succeeded");
      setState("ready");
      setMessage(
        `Collected ${currentJob.events_collected} events from ${currentJob.collectors.join(", ")}.`,
      );
    } catch (error: unknown) {
      setScanState("failed");
      setMessage(error instanceof Error ? error.message : "Collection failed.");
    }
  }

  async function cancelScan() {
    if (!scanJob || terminalScanStates.has(scanJob.status)) {
      return;
    }
    setMessage("Cancelling the active scan job...");
    try {
      const cancelledJob = await client.cancelFilesystemScanJob(scanJob.id);
      setScanJob(cancelledJob);
      setScanState(jobStatusToScanState(cancelledJob.status));
      setMessage(
        cancelledJob.status === "cancelled"
          ? "Scan job cancelled."
          : "Cancellation requested; waiting for the active collector to stop.",
      );
    } catch (error: unknown) {
      setMessage(error instanceof Error ? error.message : "Unable to cancel scan job.");
    }
  }

  async function discoverBrowserProfiles() {
    setBrowserState("discovering");
    setBrowserMessage("Looking for standard local browser profiles without reading history rows...");
    try {
      const profiles = await client.browserHistoryProfiles();
      setBrowserProfiles(profiles);
      setBrowserState("idle");
      setBrowserMessage(
        profiles.length === 0
          ? "No standard browser history profiles were found. Choose a profile folder manually if needed."
          : `Found ${profiles.length} candidate profile${profiles.length === 1 ? "" : "s"}. Approve one before collection.`,
      );
    } catch (error: unknown) {
      setBrowserState("failed");
      setBrowserMessage(error instanceof Error ? error.message : "Unable to discover browser profiles.");
    }
  }

  async function chooseBrowserRoot() {
    const selectDirectory = window.chroniclex?.selectDirectory;
    if (!selectDirectory) {
      setBrowserMessage("Native folder picker is unavailable; enter a browser profile path manually.");
      return;
    }

    setBrowserState("discovering");
    setBrowserMessage("Waiting for an explicit browser profile folder selection...");
    try {
      const selection = await selectDirectory();
      if (!selection.canceled && selection.path) {
        setBrowserRoot(selection.path);
        setBrowserMessage("Browser profile root selected. Review it, then collect approved history.");
      } else {
        setBrowserMessage("Browser profile selection cancelled.");
      }
      setBrowserState("idle");
    } catch (error: unknown) {
      setBrowserState("failed");
      setBrowserMessage(error instanceof Error ? error.message : "Unable to open the folder picker.");
    }
  }

  function approveBrowserProfile(profile: BrowserProfileCandidate) {
    setBrowserRoot(profile.root_for_collection);
    setBrowserMessage(
      `Approved ${profile.browser} profile "${profile.profile_name}". Collection will use copy-before-read safety.`,
    );
  }

  async function collectBrowserHistory() {
    const root = browserRoot.trim();
    if (!root) {
      setBrowserMessage("Choose, discover, or type a browser profile root before collecting.");
      return;
    }

    setBrowserState("collecting");
    setBrowserMessage("Collecting approved browser history metadata with copy-before-read safety...");
    try {
      const collection = await client.collectBrowserHistory(root, browserMaxEventsPerProfile);
      await refreshAfterEventMutation();
      setLastCollection(collection);
      setBrowserState("succeeded");
      setState("ready");
      setBrowserMessage(
        `Collected ${collection.events_collected} browser history event${collection.events_collected === 1 ? "" : "s"} from approved root.`,
      );
      setMessage(`Browser history collection added ${collection.events_collected} persisted events.`);
    } catch (error: unknown) {
      setBrowserState("failed");
      setBrowserMessage(error instanceof Error ? error.message : "Browser history collection failed.");
    }
  }

  return (
    <main className="min-h-screen bg-slate-950 text-slate-100">
      <section className="mx-auto flex max-w-7xl flex-col gap-8 px-6 py-8">
        <header className="overflow-hidden rounded-[2rem] border border-white/10 bg-gradient-to-br from-slate-900 via-slate-900 to-indigo-950 p-8 shadow-2xl shadow-indigo-950/30">
          <div className="flex flex-col gap-6 lg:flex-row lg:items-end lg:justify-between">
            <div>
              <p className="text-sm uppercase tracking-[0.35em] text-cyan-300">Chronicle X</p>
              <h1 className="mt-3 max-w-3xl text-4xl font-semibold tracking-tight md:text-6xl">
                Reconstruct your digital life from local evidence.
              </h1>
              <p className="mt-4 max-w-2xl text-lg text-slate-300">
                Metadata-first collection, explainable event graphs, and a desktop experience built
                for privacy-preserving personal archaeology.
              </p>
            </div>
            <StatusCard state={state} health={health} message={message} />
          </div>
        </header>

        <section className="grid gap-4 md:grid-cols-3">
          <MetricCard icon={<Database />} label="Events" value={summary.events} />
          <MetricCard icon={<Network />} label="Entities" value={summary.entities} />
          <MetricCard icon={<GitBranch />} label="Relationships" value={summary.relationships} />
        </section>

        <section className="grid gap-6 lg:grid-cols-[1.1fr_0.9fr]">
          <div className="rounded-3xl border border-white/10 bg-white/[0.04] p-6">
            <div className="flex items-center gap-3">
              <FileSearch className="text-cyan-300" />
              <div>
                <h2 className="text-2xl font-semibold">Start a local reconstruction</h2>
                <p className="text-sm text-slate-400">
                  Chronicle X scans only a root you explicitly select or type, then records
                  metadata-backed evidence with live job counters.
                </p>
              </div>
            </div>
            <div className="mt-6 grid gap-4 md:grid-cols-[1fr_auto_8rem_auto]">
              <label className="flex flex-col gap-2">
                <span className="text-sm font-medium text-slate-300">Local root path</span>
                <input
                  className="rounded-2xl border border-white/10 bg-slate-950 px-4 py-3 text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
                  placeholder="C:\\Users\\you\\Documents"
                  value={scanRoot}
                  onChange={(event) => setScanRoot(event.target.value)}
                />
              </label>
              <button
                className="self-end rounded-2xl border border-cyan-300/40 px-4 py-3 font-semibold text-cyan-100 transition hover:bg-cyan-300/10 disabled:cursor-not-allowed disabled:opacity-60"
                disabled={isScanBusy || !nativePickerAvailable}
                title={nativePickerAvailable ? "Choose a folder" : "Available in the Electron app"}
                onClick={() => void chooseScanRoot()}
              >
                <span className="flex items-center gap-2">
                  <FolderOpen size={18} />
                  Choose
                </span>
              </button>
              <label className="flex flex-col gap-2">
                <span className="text-sm font-medium text-slate-300">Depth</span>
                <input
                  className="rounded-2xl border border-white/10 bg-slate-950 px-4 py-3 text-slate-100 outline-none ring-cyan-300/40 transition focus:ring-4"
                  min={0}
                  max={32}
                  type="number"
                  value={scanDepth}
                  onChange={(event) => setScanDepth(clampDepth(Number(event.target.value)))}
                />
              </label>
              <button
                className="self-end rounded-2xl bg-cyan-300 px-6 py-3 font-semibold text-slate-950 transition hover:bg-cyan-200 disabled:cursor-not-allowed disabled:opacity-60"
                disabled={state === "loading" || isScanBusy}
                onClick={() => void runScan()}
              >
                {isScanBusy ? (
                  <span className="flex items-center gap-2">
                    <Loader2 className="animate-spin" size={18} />
                    Scanning
                  </span>
                ) : (
                  "Scan"
                )}
              </button>
            </div>
            <ScanProgressPanel job={scanJob} onCancel={() => void cancelScan()} />
            {lastCollection ? (
              <div className="mt-6 rounded-2xl border border-cyan-300/20 bg-cyan-300/10 p-4 text-sm text-cyan-50">
                <p>
                  Last run: {lastCollection.events_collected} events from{" "}
                  {lastCollection.collectors.join(", ")}.
                </p>
                {lastCollection.warnings.length > 0 ? (
                  <ul className="mt-2 list-inside list-disc text-amber-200">
                    {lastCollection.warnings.map((warning) => (
                      <li key={warning}>{warning}</li>
                    ))}
                  </ul>
                ) : null}
              </div>
            ) : null}
          </div>

          <div className="rounded-3xl border border-white/10 bg-white/[0.04] p-6">
            <div className="flex items-center gap-3">
              <ShieldCheck className="text-emerald-300" />
              <div>
                <h2 className="text-2xl font-semibold">Collector safety</h2>
                <p className="text-sm text-slate-400">Capabilities are explicit before each scan.</p>
              </div>
            </div>
            <div className="mt-5 space-y-4">
              {collectors.map((collector) => (
                <article key={collector.name} className="rounded-2xl bg-slate-950/70 p-4">
                  <div className="flex items-center justify-between gap-4">
                    <h3 className="font-semibold">{collector.name}</h3>
                    <div className="flex flex-wrap justify-end gap-2">
                      <span className="rounded-full bg-white/10 px-3 py-1 text-xs">
                        v{collector.version}
                      </span>
                      <span className="rounded-full bg-white/10 px-3 py-1 text-xs">
                        {collector.origin}
                      </span>
                      {collector.origin === "plugin" ? (
                        <span
                          className={`rounded-full px-3 py-1 text-xs ${
                            collector.loaded
                              ? "bg-emerald-300/15 text-emerald-200"
                              : "bg-amber-300/15 text-amber-100"
                          }`}
                        >
                          {collector.enabled
                            ? collector.trusted
                              ? collector.loaded
                                ? "trusted"
                                : "load issue"
                              : "not trusted"
                            : "disabled"}
                        </span>
                      ) : null}
                    </div>
                  </div>
                  <p className="mt-2 text-sm text-slate-300">{collector.description}</p>
                  {collector.load_error ? (
                    <p className="mt-2 text-xs text-amber-200">Plugin gate: {collector.load_error}</p>
                  ) : null}
                  {collector.package_name ? (
                    <p className="mt-2 text-xs text-slate-500">
                      Package: {collector.package_name}
                      {collector.package_version ? `@${collector.package_version}` : ""}
                    </p>
                  ) : null}
                  <div className="mt-3 space-y-2 rounded-2xl border border-white/10 bg-white/[0.03] p-3 text-xs text-slate-400">
                    <p className="font-semibold text-slate-300">Runtime boundary</p>
                    <p>
                      Execution: {collector.execution_model}; OS/container sandbox:{" "}
                      {collector.sandboxed ? "yes" : "no"}.
                    </p>
                    <p>
                      Sandbox backend: {collector.sandbox_backend}; available:{" "}
                      {formatVerification(collector.sandbox_backend_available)};
                      OS-enforced:{" "}
                      {formatVerification(collector.sandbox_backend_os_enforced)};
                      required: {formatVerification(collector.sandbox_required)}.
                    </p>
                    {collector.sandbox_failure_reason ? (
                      <p className="text-amber-200">
                        Sandbox gate: {collector.sandbox_failure_reason}.
                      </p>
                    ) : null}
                    <p>
                      Sandbox availability evidence:{" "}
                      {formatPolicyList(collector.sandbox_backend_availability_evidence)}.
                    </p>
                    <p>
                      Boundary: {collector.isolation_boundary}; host access:{" "}
                      {collector.host_access}.
                    </p>
                    <p>Runtime policy: {collector.runtime_policy}.</p>
                    <p>Filesystem: {collector.filesystem_read_boundary}.</p>
                    <p>
                      Network: {collector.network_boundary}; subprocess:{" "}
                      {collector.subprocess_boundary}.
                    </p>
                    <p>Imports: {collector.import_boundary}.</p>
                    <p>Integrity: {collector.integrity_boundary}.</p>
                    <p>Identity: {collector.identity_boundary}.</p>
                    <p>Environment: {collector.environment_boundary}.</p>
                    <p>Path scopes: {formatPolicyList(collector.allowed_path_scopes)}.</p>
                    <p>Denied operations: {formatPolicyList(collector.denied_operations)}.</p>
                    <p>Bypass resistance: {collector.bypass_resistance}.</p>
                    {collector.residual_risks.length > 0 ? (
                      <p>Residual risks: {formatPolicyList(collector.residual_risks)}.</p>
                    ) : null}
                    {collector.sandbox_upgrade_requirements.length > 0 ? (
                      <p>
                        Sandbox upgrade requirements:{" "}
                        {formatPolicyList(collector.sandbox_upgrade_requirements)}.
                      </p>
                    ) : null}
                    {collector.origin === "plugin" ? (
                      <div className="space-y-1 border-t border-white/10 pt-2">
                        <p className="font-semibold text-slate-300">Plugin provenance</p>
                        {collector.provenance_scope ? (
                          <p>Provenance scope: {collector.provenance_scope}.</p>
                        ) : null}
                        <p>
                          Publisher sidecar HMAC:{" "}
                          {formatVerification(collector.publisher_statement_hmac_verified)};
                          external publisher identity:{" "}
                          {formatVerification(collector.publisher_identity_verified)};
                          registry verification:{" "}
                          {formatVerification(collector.external_registry_verified)}.
                        </p>
                        {collector.publisher_id ? (
                          <p>
                            Publisher: {collector.publisher_name ?? collector.publisher_id} (
                            {collector.publisher_id}).
                          </p>
                        ) : null}
                        {collector.distribution_name ? (
                          <p>
                            Distribution: {collector.distribution_name}
                            {collector.distribution_version
                              ? `@${collector.distribution_version}`
                              : ""}
                            ; trust scope: {collector.distribution_trust_scope ?? "none"}.
                          </p>
                        ) : null}
                        {collector.package_file_count !== null ? (
                          <p>Signed package files: {collector.package_file_count}.</p>
                        ) : null}
                        {collector.package_manifest_sha256 ? (
                          <p className="break-all">
                            Package manifest SHA-256: {collector.package_manifest_sha256}.
                          </p>
                        ) : null}
                      </div>
                    ) : null}
                  </div>
                  <div className="mt-3 flex flex-wrap gap-2">
                    {collector.capabilities.map((capability) => (
                      <span
                        className="rounded-full border border-white/10 px-3 py-1 text-xs text-cyan-200"
                        key={capability}
                      >
                        {capability}
                      </span>
                    ))}
                  </div>
                </article>
              ))}
            </div>
          </div>
        </section>

        <BrowserHistoryPanel
          profiles={browserProfiles}
          root={browserRoot}
          maxEventsPerProfile={browserMaxEventsPerProfile}
          state={browserState}
          message={browserMessage}
          nativePickerAvailable={nativePickerAvailable}
          onDiscoverProfiles={() => void discoverBrowserProfiles()}
          onChooseRoot={() => void chooseBrowserRoot()}
          onRootChange={setBrowserRoot}
          onMaxEventsPerProfileChange={(value) =>
            setBrowserMaxEventsPerProfile(clampBrowserMaxEvents(value))
          }
          onApproveProfile={approveBrowserProfile}
          onCollect={() => void collectBrowserHistory()}
        />

        <AnalyticsDashboard
          timeline={analyticsTimeline}
          loading={analyticsLoading}
          error={analyticsError}
          onRefresh={() => void loadAnalyticsTimeline()}
        />

        <SemanticSearchPanel
          client={client}
          onSelectEvent={handleSelectEventFromOrigin}
          selectedEventId={selectedEventId}
        />

        <GraphIndexPanel
          client={client}
          refreshKey={`${summary.events}:${summary.entities}:${summary.relationships}`}
        />

        <ReportGenerationPanel
          client={client}
          onPersisted={refreshAfterReportGeneration}
          onSelectEvent={handleSelectEventFromOrigin}
          selectedEventId={selectedEventId}
        />

        <section className="grid gap-6 lg:grid-cols-[0.85fr_1.15fr]">
          <EventBrowser
            collectors={collectors}
            events={events}
            filters={eventFilterDraft}
            appliedFilters={eventFilters}
            hasMore={eventHasMore}
            limit={EVENT_PAGE_SIZE}
            loading={eventsLoading}
            offset={eventOffset}
            total={eventTotal}
            error={eventsError}
            selectedEventId={selectedEventId}
            onApplyFilters={() => void applyEventFilters()}
            onClearFilters={() => void clearEventFilters()}
            onFilterDraftChange={setEventFilterDraft}
            onPageChange={(nextOffset) => void loadEventPage(nextOffset, eventFilters)}
            onSelect={(eventId) => selectEvent(eventId, null)}
          />
          <EventDetail
            detailRef={eventDetailRef}
            detailState={detailState}
            isInCurrentPage={selectedEventInCurrentPage}
            onRetry={retryEventDetail}
            onReturnToOrigin={handleReturnToOrigin}
            selectionOrigin={selectionOrigin}
          />
        </section>
      </section>
    </main>
  );
}

function EventDetail({
  detailRef,
  detailState,
  selectionOrigin,
  isInCurrentPage,
  onRetry,
  onReturnToOrigin,
}: {
  detailRef: RefObject<HTMLDivElement>;
  detailState: EventDetailState;
  selectionOrigin: EventSelectionOrigin | null;
  isInCurrentPage: boolean;
  onRetry: () => void;
  onReturnToOrigin: () => void;
}) {
  const originBanner =
    selectionOrigin && selectionOrigin.source !== "event_browser" ? (
      <SelectionOriginBanner onReturn={onReturnToOrigin} origin={selectionOrigin} />
    ) : null;

  if (detailState.status === "idle") {
    return (
      <div
        className="rounded-3xl border border-white/10 bg-white/[0.04] p-6 focus:outline-none focus:ring-2 focus:ring-cyan-300/60"
        id="event-detail-panel"
        ref={detailRef}
        tabIndex={-1}
      >
        <h2 className="text-2xl font-semibold">Event detail</h2>
        <p className="mt-3 text-sm text-slate-400">
          Select or collect an event to inspect its source, graph entities, relationships, and
          privacy notes.
        </p>
      </div>
    );
  }

  if (detailState.status === "loading") {
    return (
      <div
        className="rounded-3xl border border-white/10 bg-white/[0.04] p-6 focus:outline-none focus:ring-2 focus:ring-cyan-300/60"
        id="event-detail-panel"
        ref={detailRef}
        tabIndex={-1}
      >
        {originBanner}
        <div className="flex items-center gap-3 text-cyan-200">
          <Loader2 className="animate-spin" size={20} />
          <h2 className="text-2xl font-semibold text-slate-100">Loading event detail</h2>
        </div>
        <p className="mt-3 break-all text-sm text-slate-400">
          Fetching full evidence for event ID{" "}
          <span className="font-mono text-slate-200">{detailState.eventId}</span>...
        </p>
      </div>
    );
  }

  if (detailState.status === "not_found") {
    return (
      <div
        className="rounded-3xl border border-amber-300/30 bg-amber-300/10 p-6 focus:outline-none focus:ring-2 focus:ring-cyan-300/60"
        id="event-detail-panel"
        ref={detailRef}
        tabIndex={-1}
      >
        {originBanner}
        <div className="flex items-center gap-3 text-amber-200">
          <AlertTriangle size={20} />
          <h2 className="text-2xl font-semibold text-amber-50">Event not found (404)</h2>
        </div>
        <p className="mt-3 break-all text-sm text-amber-100">
          No persisted event matched ID <span className="font-mono">{detailState.eventId}</span>.
        </p>
        <p className="mt-2 text-xs text-amber-200/80">{detailState.errorMessage}</p>
      </div>
    );
  }

  if (detailState.status === "error") {
    return (
      <div
        className="rounded-3xl border border-rose-300/30 bg-rose-300/10 p-6 focus:outline-none focus:ring-2 focus:ring-cyan-300/60"
        id="event-detail-panel"
        ref={detailRef}
        tabIndex={-1}
      >
        {originBanner}
        <div className="flex items-center gap-3 text-rose-200">
          <AlertTriangle size={20} />
          <h2 className="text-2xl font-semibold text-rose-50">Unable to load event detail</h2>
        </div>
        <p className="mt-3 break-all text-sm text-rose-100">
          Event ID: <span className="font-mono">{detailState.eventId}</span>
        </p>
        <p className="mt-2 text-sm text-rose-200">{detailState.errorMessage}</p>
        <button
          className="mt-4 inline-flex items-center gap-2 rounded-2xl border border-rose-200/40 px-4 py-2 text-sm font-semibold text-rose-50 transition hover:bg-rose-200/10"
          onClick={onRetry}
          type="button"
        >
          <RefreshCw size={15} />
          Retry
        </button>
      </div>
    );
  }

  const event = detailState.event;
  const privacyNotes = privacyNotesForEvent(event);
  return (
    <div
      className="rounded-3xl border border-white/10 bg-white/[0.04] p-6 focus:outline-none focus:ring-2 focus:ring-cyan-300/60"
      id="event-detail-panel"
      ref={detailRef}
      tabIndex={-1}
    >
      {originBanner}
      {!isInCurrentPage ? (
        <div className="mb-4 rounded-2xl border border-cyan-300/25 bg-cyan-300/10 px-4 py-3 text-xs text-cyan-100">
          This event is outside the current list page or active filters. The event list stays in
          place while you inspect it.
        </div>
      ) : null}
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div>
          <p className="text-sm uppercase tracking-[0.2em] text-cyan-300">{event.event_type}</p>
          <h2 className="mt-2 text-2xl font-semibold">{event.title}</h2>
          <p className="mt-2 text-sm text-slate-300">{event.summary}</p>
        </div>
        <span className="rounded-full bg-emerald-300/10 px-3 py-1 text-sm text-emerald-100">
          {formatConfidence(event.confidence)}
        </span>
      </div>

      <div className="mt-6 grid gap-4 md:grid-cols-2">
        <DetailCard title="Source evidence">
          <KeyValue label="Source URI" value={event.source.source_uri} />
          <KeyValue label="Collector" value={event.source.collector} />
          <KeyValue label="Observed" value={formatDate(event.source.observed_at)} />
          <KeyValue label="Evidence confidence" value={formatConfidence(event.source.confidence)} />
          <JsonBlock title="Attributes" value={event.source.attributes} />
        </DetailCard>

        <DetailCard title="Privacy notes">
          <ul className="space-y-2 text-sm text-slate-300">
            {privacyNotes.map((note) => (
              <li className="rounded-2xl bg-slate-950/70 p-3" key={note}>
                {note}
              </li>
            ))}
          </ul>
        </DetailCard>
      </div>

      <div className="mt-4 grid gap-4 md:grid-cols-2">
        <DetailCard title={`Entities (${event.entities.length})`}>
          {event.entities.length === 0 ? <EmptyDetail text="No entities asserted." /> : null}
          <div className="space-y-2">
            {event.entities.map((entity) => (
              <div className="rounded-2xl bg-slate-950/70 p-3 text-sm" key={entity.key}>
                <div className="font-semibold text-slate-100">{entity.label}</div>
                <div className="mt-1 text-xs text-slate-400">
                  {entity.kind} · {entity.key}
                </div>
              </div>
            ))}
          </div>
        </DetailCard>

        <DetailCard title={`Relationships (${event.relationships.length})`}>
          {event.relationships.length === 0 ? (
            <EmptyDetail text="No relationships asserted." />
          ) : null}
          <div className="space-y-2">
            {event.relationships.map((relationship, index) => (
              <div
                className="rounded-2xl bg-slate-950/70 p-3 text-sm"
                key={`${relationship.source.key}-${relationship.relationship_type}-${relationship.target.key}-${index}`}
              >
                <div className="font-semibold text-slate-100">
                  {relationship.source.label} → {relationship.target.label}
                </div>
                <div className="mt-1 text-xs text-slate-400">
                  {relationship.relationship_type} · {formatConfidence(relationship.confidence)}
                </div>
              </div>
            ))}
          </div>
        </DetailCard>
      </div>

      <DetailCard className="mt-4" title="Collector metadata">
        <JsonBlock value={event.metadata} />
      </DetailCard>
    </div>
  );
}

function SelectionOriginBanner({
  origin,
  onReturn,
}: {
  origin: EventSelectionOrigin;
  onReturn: () => void;
}) {
  return (
    <div className="mb-4 flex flex-wrap items-center justify-between gap-3 rounded-2xl border border-white/10 bg-slate-950/70 px-4 py-3 text-xs text-slate-200">
      <span className="min-w-0 truncate" title={origin.label}>
        Opened from: <span className="font-semibold text-cyan-100">{origin.label}</span>
      </span>
      {origin.returnTargetId ? (
        <button
          className="inline-flex items-center gap-1.5 rounded-2xl border border-cyan-300/40 px-3 py-1.5 font-semibold text-cyan-100 transition hover:bg-cyan-300/10"
          onClick={onReturn}
          type="button"
        >
          <ArrowLeft size={14} />
          {origin.returnLabel ?? "Back to source"}
        </button>
      ) : null}
    </div>
  );
}

function DetailCard({
  title,
  children,
  className = "",
}: {
  title: string;
  children: React.ReactNode;
  className?: string;
}) {
  return (
    <section className={`rounded-2xl border border-white/10 bg-slate-950/50 p-4 ${className}`}>
      <h3 className="mb-3 text-sm font-semibold uppercase tracking-[0.16em] text-slate-400">
        {title}
      </h3>
      {children}
    </section>
  );
}

function KeyValue({ label, value }: { label: string; value: string }) {
  return (
    <div className="mb-3 text-sm">
      <div className="text-xs uppercase tracking-[0.16em] text-slate-500">{label}</div>
      <div className="mt-1 break-words text-slate-200">{value}</div>
    </div>
  );
}

function JsonBlock({ title, value }: { title?: string; value: Record<string, JsonValue> }) {
  return (
    <div>
      {title ? <div className="text-xs uppercase tracking-[0.16em] text-slate-500">{title}</div> : null}
      <pre className="mt-2 max-h-56 overflow-auto rounded-2xl bg-slate-950 p-3 text-xs leading-relaxed text-slate-300">
        {JSON.stringify(value, null, 2)}
      </pre>
    </div>
  );
}

function EmptyDetail({ text }: { text: string }) {
  return <p className="rounded-2xl bg-slate-950/70 p-3 text-sm text-slate-500">{text}</p>;
}

function StatusCard({
  state,
  health,
  message,
}: {
  state: LoadState;
  health: HealthResponse | null;
  message: string;
}) {
  const tone =
    state === "ready"
      ? "border-emerald-300/30 bg-emerald-300/10"
      : "border-amber-300/30 bg-amber-300/10";
  return (
    <aside className={`max-w-md rounded-3xl border p-5 ${tone}`}>
      <div className="flex items-center gap-3">
        <Activity className="text-cyan-200" />
        <div>
          <p className="text-sm uppercase tracking-[0.2em] text-slate-300">Local API</p>
          <p className="text-lg font-semibold">{health?.service ?? "chroniclex-api"}</p>
        </div>
      </div>
      <p className="mt-4 text-sm text-slate-200">{message}</p>
      {health ? (
        <p className="mt-3 text-xs uppercase tracking-[0.18em] text-slate-300">
          Durable events: {health.persisted_events.toLocaleString()}
        </p>
      ) : null}
    </aside>
  );
}

function ScanProgressPanel({
  job,
  onCancel,
}: {
  job: ScanJob | null;
  onCancel: () => void;
}) {
  if (!job) {
    return null;
  }

  const active = job.status === "queued" || job.status === "running";
  return (
    <div className="mt-6 rounded-2xl border border-white/10 bg-slate-950/70 p-4 text-sm text-slate-200">
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex items-center gap-2 font-semibold text-cyan-100">
          {active ? <Loader2 className="animate-spin" size={18} /> : null}
          Scan job {job.status}
        </div>
        <span className="rounded-full bg-white/10 px-3 py-1 text-xs uppercase tracking-[0.16em]">
          {job.stage}
        </span>
      </div>
      <dl className="mt-4 grid gap-3 md:grid-cols-3">
        <ProgressDatum label="Visited" value={job.visited_paths.toLocaleString()} />
        <ProgressDatum label="Events" value={job.events_collected.toLocaleString()} />
        <ProgressDatum label="Collector" value={job.current_collector ?? "pending"} />
      </dl>
      {job.current_path ? (
        <p className="mt-3 truncate text-xs text-slate-400" title={job.current_path}>
          Current path: {job.current_path}
        </p>
      ) : null}
      {job.error ? <p className="mt-3 text-rose-200">{job.error}</p> : null}
      {active ? (
        <button
          className="mt-4 rounded-2xl border border-rose-300/40 px-4 py-2 font-semibold text-rose-100 transition hover:bg-rose-300/10"
          onClick={onCancel}
        >
          Cancel scan
        </button>
      ) : null}
      {job.warnings.length > 0 ? (
        <ul className="mt-3 list-inside list-disc text-amber-200">
          {job.warnings.map((warning) => (
            <li key={warning}>{warning}</li>
          ))}
        </ul>
      ) : null}
    </div>
  );
}

function ProgressDatum({ label, value }: { label: string; value: string }) {
  return (
    <div className="rounded-2xl bg-white/[0.04] p-3">
      <dt className="text-xs uppercase tracking-[0.16em] text-slate-500">{label}</dt>
      <dd className="mt-1 font-semibold text-slate-100">{value}</dd>
    </div>
  );
}

function MetricCard({ icon, label, value }: { icon: React.ReactNode; label: string; value: number }) {
  return (
    <article className="rounded-3xl border border-white/10 bg-white/[0.04] p-6">
      <div className="flex items-center justify-between">
        <div className="text-cyan-300">{icon}</div>
        <span className="text-3xl font-semibold">{value.toLocaleString()}</span>
      </div>
      <p className="mt-4 text-sm uppercase tracking-[0.2em] text-slate-400">{label}</p>
    </article>
  );
}

function delay(milliseconds: number) {
  return new Promise((resolve) => {
    window.setTimeout(resolve, milliseconds);
  });
}

function clampDepth(value: number) {
  if (!Number.isFinite(value)) {
    return 0;
  }
  return Math.min(32, Math.max(0, value));
}

function clampBrowserMaxEvents(value: number) {
  if (!Number.isFinite(value)) {
    return 1;
  }
  return Math.min(5000, Math.max(1, Math.trunc(value)));
}

function privacyNotesForEvent(event: LifeEvent) {
  const notes = [
    "This detail view shows collector metadata and graph assertions, not file contents.",
  ];
  if (event.source.source_uri.startsWith("file://")) {
    notes.push("The source URI is a local path and may reveal sensitive folder names.");
  }
  if (event.source.attributes.metadata_only === true) {
    notes.push("The collector marked this evidence as metadata-only.");
  }
  if (event.relationships.length > 0) {
    notes.push("Relationships are assertions from this event and should remain traceable here.");
  }
  return notes;
}

function jobStatusToScanState(status: ScanJob["status"]): ScanState {
  if (status === "succeeded" || status === "failed") {
    return status;
  }
  return status;
}

function messageForJob(job: ScanJob) {
  if (job.status === "queued") {
    return "Scan job queued locally.";
  }
  if (job.status === "cancelled") {
    return "Scan job cancelled.";
  }
  if (job.status === "failed") {
    return job.error ?? "Scan job failed.";
  }
  if (job.status === "succeeded") {
    return `Collected ${job.events_collected} events.`;
  }
  const collector = job.current_collector ?? "collector";
  return `${collector} scanned ${job.visited_paths.toLocaleString()} paths and emitted ${job.events_collected.toLocaleString()} events.`;
}

function collectionFromJob(job: ScanJob): CollectionResponse {
  return {
    collectors: job.collectors,
    events_collected: job.events_collected,
    warnings: job.warnings,
    stats: job.stats,
  };
}

function isAbortError(error: unknown): boolean {
  return error instanceof Error && error.name === "AbortError";
}
