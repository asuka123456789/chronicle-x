import assert from "node:assert/strict";
import { mkdtempSync, rmSync } from "node:fs";
import os from "node:os";
import path from "node:path";
import { after, before, test } from "node:test";
import { setTimeout as waitMs } from "node:timers/promises";
import { fileURLToPath, pathToFileURL } from "node:url";

import { build } from "esbuild";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const frontendRoot = path.resolve(__dirname, "..");

let tempDir;
let createEventSelectionController;
let ApiRequestError;

function makeSyntheticEvent(index, overrides = {}) {
  const id = `evt-synth-${String(index).padStart(3, "0")}`;
  return {
    schema_version: 1,
    id,
    event_type: index % 2 === 0 ? "WebsiteVisited" : "DocumentObserved",
    occurred_at: `2026-01-${String(((index - 1) % 28) + 1).padStart(2, "0")}T12:00:00Z`,
    title: `Synthetic event ${index}`,
    summary: `Summary for ${id}`,
    source: {
      source_uri: `file:///synthetic/${id}.md`,
      collector: index % 2 === 0 ? "browser_history" : "filesystem",
      observed_at: "2026-01-01T12:00:00Z",
      confidence: 0.92,
      attributes: { metadata_only: true },
    },
    metadata: { synthetic: true, index },
    entities: [{ kind: "document", key: `doc:${id}`, label: `Doc ${index}` }],
    relationships: [],
    confidence: 0.92,
    ...overrides,
  };
}

const pageOneEvents = Array.from({ length: 12 }, (_, idx) => makeSyntheticEvent(idx + 1));
const pageTwoEvents = Array.from({ length: 12 }, (_, idx) => makeSyntheticEvent(idx + 13));
const pageThreeEvents = [makeSyntheticEvent(25)];
const allSyntheticEvents = new Map(
  [...pageOneEvents, ...pageTwoEvents, ...pageThreeEvents].map((event) => [event.id, event]),
);

function flushMicrotasks() {
  return waitMs(0);
}

before(async () => {
  tempDir = mkdtempSync(path.join(os.tmpdir(), "chroniclex-selection-test-"));
  const testBundle = path.join(tempDir, "selection-under-test.mjs");

  await build({
    stdin: {
      contents: `
        export { createEventSelectionController } from "./src/hooks/useEventSelection.ts";
        export { ApiRequestError } from "./src/api/client.ts";
      `,
      resolveDir: frontendRoot,
      loader: "ts",
    },
    bundle: true,
    format: "esm",
    platform: "node",
    plugins: [
      {
        name: "stub-react",
        setup(buildApi) {
          buildApi.onResolve({ filter: /^react$/ }, () => ({
            path: "react",
            namespace: "stub-react",
          }));
          buildApi.onLoad({ filter: /.*/, namespace: "stub-react" }, () => ({
            contents:
              "export const useCallback = (fn) => fn; export const useEffect = () => {}; export const useRef = (v) => ({ current: v }); export const useState = (v) => [typeof v === 'function' ? v() : v, () => {}];",
            loader: "js",
          }));
        },
      },
    ],
    outfile: testBundle,
  });

  const mod = await import(pathToFileURL(testBundle).href);
  createEventSelectionController = mod.createEventSelectionController;
  ApiRequestError = mod.ApiRequestError;
});

after(() => {
  if (tempDir) {
    rmSync(tempDir, { recursive: true, force: true });
  }
});

test("cross-page selection fetches target event by ID without falling back to page 1 first item", async () => {
  const requestedIds = [];
  const controller = createEventSelectionController(
    {
      event: async (eventId) => {
        requestedIds.push(eventId);
        const found = allSyntheticEvents.get(eventId);
        if (!found) {
          throw new ApiRequestError(404, "Not Found", "event not found");
        }
        return found;
      },
    },
    pageOneEvents,
  );

  controller.seedInitialSelection(pageOneEvents[0]);
  assert.equal(controller.getSnapshot().selectedEventId, "evt-synth-001");
  assert.equal(controller.getSnapshot().detailState.status, "ready");

  const origin = {
    source: "semantic_search",
    label: "Semantic search · Synthetic event 15",
    returnLabel: "Back to semantic search",
    returnTargetId: "semantic-hit-evt-synth-015",
  };
  controller.selectEvent("evt-synth-015", origin);

  // Immediately enters loading with event === null (no stale evt-synth-001 ghosting)
  const loadingSnapshot = controller.getSnapshot();
  assert.equal(loadingSnapshot.selectedEventId, "evt-synth-015");
  assert.equal(loadingSnapshot.detailState.status, "loading");
  assert.equal(loadingSnapshot.detailState.event, null);
  assert.deepEqual(loadingSnapshot.selectionOrigin, origin);

  await flushMicrotasks();

  const readySnapshot = controller.getSnapshot();
  assert.deepEqual(requestedIds, ["evt-synth-015"]);
  assert.equal(readySnapshot.selectedEventId, "evt-synth-015");
  assert.equal(readySnapshot.detailState.status, "ready");
  assert.equal(readySnapshot.detailState.event.id, "evt-synth-015");
  // Page 1 items do not include evt-synth-015, so EventBrowser highlights nothing
  assert.equal(
    pageOneEvents.some((event) => event.id === readySnapshot.selectedEventId),
    false,
  );

  controller.dispose();
});

test("pagination and filter updates preserve the selected cross-page event", async () => {
  const controller = createEventSelectionController(
    {
      event: async (eventId) => {
        const found = allSyntheticEvents.get(eventId);
        if (!found) {
          throw new ApiRequestError(404, "Not Found", "event not found");
        }
        return found;
      },
    },
    pageOneEvents,
  );

  controller.selectEvent("evt-synth-015", {
    source: "report_citation",
    label: "Report citation [C2]",
  });
  await flushMicrotasks();
  assert.equal(controller.getSnapshot().detailState.status, "ready");
  assert.equal(controller.getSnapshot().detailState.event.id, "evt-synth-015");

  // Simulate moving to page 2 and then applying a WebsiteVisited filter
  controller.setCurrentPageEvents(pageTwoEvents);
  controller.seedInitialSelection(pageTwoEvents[0]);
  assert.equal(controller.getSnapshot().detailState.event.id, "evt-synth-015");

  const filteredWebsiteEvents = pageOneEvents.filter((e) => e.event_type === "WebsiteVisited");
  controller.setCurrentPageEvents(filteredWebsiteEvents);
  controller.seedInitialSelection(filteredWebsiteEvents[0]);

  const snapshot = controller.getSnapshot();
  assert.equal(snapshot.selectedEventId, "evt-synth-015");
  assert.equal(snapshot.detailState.status, "ready");
  assert.equal(snapshot.detailState.event.id, "evt-synth-015");

  controller.dispose();
});

test("rapid consecutive selection aborts stale request and resolves strictly to latest target", async () => {
  const signals = new Map();
  const controller = createEventSelectionController(
    {
      event: async (eventId, signal) => {
        signals.set(eventId, signal);
        const delayMs = eventId === "evt-synth-015" ? 80 : 10;
        await waitMs(delayMs);
        return allSyntheticEvents.get(eventId);
      },
    },
    pageOneEvents,
  );

  controller.selectEvent("evt-synth-015", {
    source: "semantic_search",
    label: "First click",
  });
  controller.selectEvent("evt-synth-025", {
    source: "semantic_search",
    label: "Second click",
  });

  assert.equal(signals.get("evt-synth-015")?.aborted, true);
  assert.equal(signals.get("evt-synth-025")?.aborted, false);

  await waitMs(110);

  const snapshot = controller.getSnapshot();
  assert.equal(snapshot.selectedEventId, "evt-synth-025");
  assert.equal(snapshot.detailState.status, "ready");
  assert.equal(snapshot.detailState.event.id, "evt-synth-025");
  assert.equal(snapshot.selectionOrigin?.label, "Second click");

  controller.dispose();
});

test("404 response transitions to not_found with null event and never falls back to page 1", async () => {
  const controller = createEventSelectionController(
    {
      event: async (eventId) => {
        const found = allSyntheticEvents.get(eventId);
        if (!found) {
          throw new ApiRequestError(404, "Not Found", '{"detail":"event not found"}');
        }
        return found;
      },
    },
    pageOneEvents,
  );

  controller.seedInitialSelection(pageOneEvents[0]);
  assert.equal(controller.getSnapshot().detailState.event.id, "evt-synth-001");

  controller.selectEvent("evt-synth-missing", {
    source: "report_citation",
    label: "Report citation [C9]",
    returnTargetId: "report-citation-C9",
  });
  await flushMicrotasks();

  const snapshot = controller.getSnapshot();
  assert.equal(snapshot.selectedEventId, "evt-synth-missing");
  assert.equal(snapshot.detailState.status, "not_found");
  assert.equal(snapshot.detailState.eventId, "evt-synth-missing");
  assert.equal(snapshot.detailState.event, null);
  assert.equal(snapshot.selectionOrigin?.returnTargetId, "report-citation-C9");

  controller.dispose();
});

test("load failure transitions to error with null event and retry recovers", async () => {
  let attempts = 0;
  const controller = createEventSelectionController(
    {
      event: async (eventId) => {
        attempts += 1;
        if (attempts === 1) {
          throw new ApiRequestError(500, "Internal Server Error", "temporary database busy");
        }
        return allSyntheticEvents.get(eventId);
      },
    },
    pageOneEvents,
  );

  controller.seedInitialSelection(pageOneEvents[0]);

  controller.selectEvent("evt-synth-025", {
    source: "report_citation",
    label: "Report citation [C2]",
  });
  await flushMicrotasks();

  const errorSnapshot = controller.getSnapshot();
  assert.equal(errorSnapshot.selectedEventId, "evt-synth-025");
  assert.equal(errorSnapshot.detailState.status, "error");
  assert.equal(errorSnapshot.detailState.eventId, "evt-synth-025");
  assert.equal(errorSnapshot.detailState.event, null);
  assert.match(errorSnapshot.detailState.errorMessage, /500 Internal Server Error/);

  controller.retry();
  await flushMicrotasks();

  const recoveredSnapshot = controller.getSnapshot();
  assert.equal(attempts, 2);
  assert.equal(recoveredSnapshot.selectedEventId, "evt-synth-025");
  assert.equal(recoveredSnapshot.detailState.status, "ready");
  assert.equal(recoveredSnapshot.detailState.event.id, "evt-synth-025");
  assert.equal(recoveredSnapshot.selectionOrigin?.label, "Report citation [C2]");

  controller.dispose();
});
