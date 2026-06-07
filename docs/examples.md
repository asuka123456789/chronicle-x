# Examples

## Scan a local project directory

```powershell
python -m chroniclex.cli scan-files --root E:\example --max-depth 3
python -m chroniclex.cli scan-dev --root E:\example --max-depth 4
python -m chroniclex.cli scan-documents --root E:\example --content-preview-bytes 512
python -m chroniclex.cli scan-documents --root E:\example --content-preview-bytes 512 --redaction-policy strict
python -m chroniclex.cli scan-photos --root E:\example
python -m chroniclex.cli collectors
python -m chroniclex.cli scan-collector filesystem --root E:\example
```

The first command emits file and directory events. The second command emits project and technology events when repositories or package manifests are found. The document command emits `DocumentObserved` events for PDF, DOCX, PPTX, TXT, and Markdown files. It is metadata-only unless `--content-preview-bytes` is greater than zero, and previews are capped per document. The photo command emits JPEG/PNG/TIFF/HEIC/HEIF `PhotoCaptured` events from bounded container/EXIF metadata and omits precise GPS coordinates unless `--include-geolocation` is explicitly provided.

Scan an explicit browser profile root safely:

```powershell
python -m chroniclex.cli scan-browser `
  --root "$env:LOCALAPPDATA\Google\Chrome\User Data\Default" `
  --max-events-per-profile 100
```

The browser collector copies the SQLite history database to a temporary file before opening it read-only. It emits URL metadata as `WebsiteVisited` events and does not read cookies, passwords, sessions, cache entries, or page contents.

Preview installed collector plugins without importing untrusted code:

```powershell
$env:CHRONICLEX_TRUSTED_COLLECTOR_PLUGINS = "journal_plugin"
$env:CHRONICLEX_COLLECTOR_PLUGIN_PROVENANCE_KEY = "<local-hmac-key-used-to-sign-sidecars>"
python -m chroniclex.cli collectors
python -m chroniclex.cli scan-collector journal_plugin --trust journal_plugin --root E:\example
```

Installed entry points in `chroniclex.collectors` are listed by metadata first. A plugin runs only
when its entry-point name or `package:name` is trusted, not disabled, and backed by a signed
`.chroniclex-plugin.json` sidecar whose entry-module and package-file SHA-256 hashes still match.
Schema v3 sidecars can also expose signed local publisher/distribution diagnostics in the catalog;
when installed distribution metadata is available, the sidecar also binds a local distribution
metadata SHA-256 fingerprint. These are local HMAC-protected statements with
`external_verification: "none"`, not external registry attestations. Plugin code runs in a
separate Python process after child-side provenance and distribution-metadata revalidation, but that
process is not an OS sandbox. During `collect()`, Chronicle X applies Python runtime guards that allow common file
APIs only under explicit roots plus the signed plugin package, deny socket creation, and deny common
subprocess launch APIs; the plugin still has the same OS user privileges, so treat this as a guardrail
rather than full confinement. Use
`CHRONICLEX_DISABLED_COLLECTOR_PLUGINS` or `--disable` to keep a trusted package installed but
unregistered.

## Start the local API

```powershell
$env:CHRONICLEX_DB = "$PWD\.chroniclex\chroniclex.sqlite3"
python -m chroniclex.cli serve-api --port 8000
```

If `CHRONICLEX_DB` is unset, Chronicle X uses `CHRONICLEX_HOME` or the platform per-user data directory described in [`docs/distribution.md`](distribution.md).

For hot-reload development, use the same explicit loopback bind host:

```powershell
uvicorn chroniclex.api.main:app --reload --host 127.0.0.1 --port 8000
```

Optional network-boundary environment variables are fail-closed: `CHRONICLEX_API_BIND_HOST` accepts only loopback hosts (`127.0.0.1`, `localhost`, or `::1`), `CHRONICLEX_API_ALLOWED_HOSTS` accepts exact loopback Host values plus `testserver` for tests, and `CHRONICLEX_API_ALLOWED_ORIGINS` accepts only explicit loopback `http(s)` origins with no path, query, fragment, wildcard, LAN, or public host.

## Start the desktop technical preview

On Windows, after installing the backend and frontend dependencies from the README quick start, run:

```powershell
.\scripts\start-desktop-preview.ps1
```

The launcher is a source-tree technical preview, not an installer. It starts the local API on
loopback if needed, sets `CHRONICLEX_API_BASE_URL` for the Electron shell, keeps backend stdout and
stderr under the Chronicle X per-user data root, and cleans up only the API process it started. Use
`.\scripts\start-desktop-preview.ps1 -DryRun` to inspect the exact commands and paths without
starting the API or Electron. Use
`.\scripts\start-desktop-preview.ps1 -SmokeTest -ApiPort 0` to start only the API on a temporary
loopback port, wait for `/health`, and clean it up without opening Electron.
Pass `-DataRoot <path>` to override the preview data root without changing global environment
variables.

Then query:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/collectors
```

Run a built-in or explicitly trusted plugin through the generic collector endpoint:

```powershell
Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8000/collectors/filesystem/collect `
  -ContentType "application/json" `
  -Body '{"roots":["E:\\example"],"max_depth":2,"max_events_per_source":100}'
```

Collect an explicit root and verify durable events:

```powershell
Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8000/collect/filesystem `
  -ContentType "application/json" `
  -Body '{"roots":["E:\\example"],"max_depth":2,"include_development_sources":false}'

Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/graph/summary
Invoke-RestMethod "http://127.0.0.1:8000/events?limit=20&offset=0"
Invoke-RestMethod "http://127.0.0.1:8000/events/search?collector=filesystem&limit=20&offset=0"
Invoke-RestMethod "http://127.0.0.1:8000/events/search?event_type=FileObserved&source_contains=example&min_confidence=0.75"

$event = @(Invoke-RestMethod "http://127.0.0.1:8000/events?limit=1")[0]
Invoke-RestMethod "http://127.0.0.1:8000/events/$($event.id)"
```

Restarting the API with the same `CHRONICLEX_DB` rehydrates `/graph/summary` from persisted events.
`/events/search` is the preferred browsing endpoint for desktop clients because it returns `items`, `limit`, `offset`, `total`, and `has_more` metadata while keeping filters repository-backed and bounded. Datetime filters such as `occurred_after` and `occurred_before` must include a timezone, for example `2026-01-01T00:00:00Z`.

Build an auditable yearly analytics timeline from persisted events:

```powershell
Invoke-RestMethod `
  -Method Get `
  -Uri "http://127.0.0.1:8000/analytics/timeline?max_source_events=5000&top_limit=8"
```

The analytics endpoint does not read new local artifacts or persist inferred conclusions. It excludes inferred events by default and returns yearly buckets, top projects, top interests, collector counts, event-type counts, confidence summaries, and source event IDs so dashboard trends remain traceable to evidence.

Search persisted evidence with local embeddings:

```powershell
python -m chroniclex.cli semantic-search `
  --database .chroniclex\chroniclex.sqlite3 `
  --query "Atlas recall notes" `
  --limit 8 `
  --min-score 0.05

python -m chroniclex.cli semantic-index-health `
  --database .chroniclex\chroniclex.sqlite3

python -m chroniclex.cli semantic-index-rebuild `
  --database .chroniclex\chroniclex.sqlite3

Invoke-RestMethod `
  -Method Get `
  -Uri "http://127.0.0.1:8000/search/semantic?query=Atlas%20recall%20notes&limit=8&min_score=0.05"

Invoke-RestMethod `
  -Method Get `
  -Uri "http://127.0.0.1:8000/search/semantic/index/health"

Invoke-RestMethod `
  -Method Post `
  -Uri "http://127.0.0.1:8000/search/semantic/index/rebuild"
```

Semantic search does not read new local artifacts or call a remote embedding service. It builds or reuses rebuildable persisted vector rows from persisted events with the built-in deterministic hashing provider. Inferred events are excluded unless `--include-inferred` or `include_inferred=true` is provided. Document previews are embedded only when the event records redaction before storage, an acceptable `default` or `strict` policy, no arbitrary custom regexes, complete parser provenance, and valid preview byte bounds. Vector rows store provider/config metadata, canonical payload hashes, indexed text hashes, field names, preview-gate diagnostics, and vectors; they do not store raw indexed text or document preview bodies. Each result preserves the hit `event_id`, `source_event_ids`, collector, source/event confidence, indexed fields, vector-index diagnostics, and the document-preview gate decision.

Browse normalized graph indexes without scanning event JSON in the client:

```powershell
Invoke-RestMethod `
  -Method Get `
  -Uri http://127.0.0.1:8000/graph/index/health

Invoke-RestMethod `
  -Method Get `
  -Uri "http://127.0.0.1:8000/graph/entities?kind=Project&limit=20"

$entityKey = [uri]::EscapeDataString("project:/example/app")
Invoke-RestMethod `
  -Method Get `
  -Uri "http://127.0.0.1:8000/graph/entities/$entityKey/events?include_relationships=true"

Invoke-RestMethod `
  -Method Get `
  -Uri "http://127.0.0.1:8000/graph/entities/$entityKey/relationships?relationship_type=has_technology"
```

Graph index tables are derived from canonical persisted events. `event_graph_indexes` records expected per-event direct-entity and relationship row counts so startup can detect stale/missing rows and rebuild from `events.payload`. Entity event pages include events that directly mention the entity plus events whose relationship rows touch it, preserving evidence for relationship-only collector outputs.

Generate a local documentary-style report with citations:

```powershell
python -m chroniclex.cli generate-report `
  --database .chroniclex\chroniclex.sqlite3 `
  --title "Local evidence report" `
  --max-citations 40

Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8000/generate/report `
  -ContentType "application/json" `
  -Body '{"title":"Local evidence report","max_citations":40,"persist":false}'
```

Report generation is deterministic and local. It reads persisted event payloads only, excludes inferred chapter/project-dormancy/narrative events unless `--include-inferred` or `include_inferred=true` is provided, and renders Markdown where generated claims cite explicit keys such as `[E1]`. The response includes a citation appendix with event IDs, source URIs, source/event confidence, referenced fields, source event IDs, omission records, and a `NarrativeGenerated` event preview. Set `--persist` or `"persist":true` to save that narrative event. Document preview bodies are omitted by default; `--include-document-preview-snippets` quotes only bounded snippets that pass the recorded redaction/provenance/byte gate.

Preview or persist explainable life chapters from already persisted events:

```powershell
python -m chroniclex.cli detect-chapters `
  --database .chroniclex\chroniclex.sqlite3 `
  --no-persist

Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8000/infer/chapters `
  -ContentType "application/json" `
  -Body '{"max_source_events":5000,"min_events_per_chapter":2,"max_gap_days":14,"persist":true}'
```

Chapter detection does not read new local artifacts. It segments persisted source events using deterministic density gaps, project transitions, and topic transitions. Every `LifeChapterDetected` event records `source_event_ids`, start/end timestamps, primary project/topic signals, boundary reasons, detector configuration, and confidence so narrative layers remain tied to evidence.

Preview or persist explainable project dormancy states from already persisted events:

```powershell
python -m chroniclex.cli detect-project-dormancy `
  --database .chroniclex\chroniclex.sqlite3 `
  --reference-at 2026-06-01T00:00:00Z `
  --dormant-after-days 90 `
  --abandoned-after-days 365 `
  --no-persist

Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8000/infer/projects/dormancy `
  -ContentType "application/json" `
  -Body '{"reference_at":"2026-06-01T00:00:00Z","dormant_after_days":90,"abandoned_after_days":365,"persist":true}'
```

Project dormancy detection does not read repositories or file bodies. It groups persisted project entities and path-backed repository/file/document evidence, then emits `ProjectDormancyDetected` events with cautious `dormant` or `possibly_abandoned` states. Every event records source event IDs, first/latest activity timestamps, recency thresholds, evidence-kind counts, match reasons, detector configuration, and confidence so a project-cemetery view can be audited or tuned later.

Collect explicit browser history evidence:

```powershell
Invoke-RestMethod http://127.0.0.1:8000/collect/browser-history/profiles

Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8000/collect/browser-history `
  -ContentType "application/json" `
  -Body '{"roots":["C:\\Users\\you\\AppData\\Local\\Google\\Chrome\\User Data\\Default"],"max_events_per_profile":100}'
```

The profile preview endpoint returns candidate profile roots, history database paths, schema kind, file size, and modified time. It does not read history rows. Use a profile directory, profile parent directory, or direct history database path for collection. The API does not collect browser profiles without explicit roots.

Collect explicit document evidence with a bounded preview:

```powershell
Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8000/collect/documents `
  -ContentType "application/json" `
  -Body '{"roots":["E:\\example"],"max_depth":4,"content_preview_bytes":512,"max_documents":1000,"redaction_policy":"strict"}'
```

Set `content_preview_bytes` to `0` for metadata-only document events. Non-zero previews pass through the resolved redaction policy before storage. `redaction_policy` defaults to `default`, which redacts private keys, bearer/JWT tokens, secret assignments, and email addresses. Use `strict` to also redact URL credentials, sensitive URL query values, and long opaque tokens. Use `custom` with `redaction_rules`, such as `["email","bearer_token"]`, only when a narrower built-in policy is intentional; arbitrary custom regexes are not accepted. Each event records `content_preview_redaction_policy`, `content_preview_redaction_kinds`, `parser_provenance`, and `content_preview_parser` so downstream embedding code can enforce provenance and policy gates. Warnings report paths and parser failures, but not document body text.

Collect explicit photo metadata evidence without precise GPS coordinates:

```powershell
Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8000/collect/photos/exif `
  -ContentType "application/json" `
  -Body '{"roots":["E:\\example"],"max_depth":4,"include_geolocation":false,"max_photos":1000}'
```

Set `include_geolocation` to `true` only when exact EXIF GPS coordinates should be stored as event metadata and a `Location` graph entity. The collector records GPS presence/redaction flags either way, and each event includes parser provenance/read limits showing the JPEG/PNG/TIFF/HEIC/HEIF metadata boundary used for that file.

## Start a progress-reporting scan job

Desktop clients should prefer the asynchronous job API so users can see scan progress and cancel long runs:

```powershell
$job = Invoke-RestMethod `
  -Method Post `
  -Uri http://127.0.0.1:8000/collect/filesystem/jobs `
  -ContentType "application/json" `
  -Body '{"roots":["E:\\example"],"max_depth":4,"include_development_sources":true}'

do {
  Start-Sleep -Milliseconds 500
  $job = Invoke-RestMethod "http://127.0.0.1:8000/collect/filesystem/jobs/$($job.id)"
  "{0}: visited={1} events={2} collector={3} path={4}" -f `
    $job.status, `
    $job.visited_paths, `
    $job.events_collected, `
    $job.current_collector, `
    $job.current_path
} while ($job.status -in @("queued", "running"))

$job
```

Cancel an active or queued job:

```powershell
Invoke-RestMethod `
  -Method Delete `
  -Uri "http://127.0.0.1:8000/collect/filesystem/jobs/$($job.id)"
```

Scan jobs are live UI state: they are intentionally in-process and not durable across API restarts. Events already persisted by completed collector steps remain durable in the repository.

## Event payload shape

```json
{
  "id": "deterministic-uuid",
  "event_type": "FileObserved",
  "occurred_at": "2026-06-05T06:59:00+00:00",
  "title": "File observed: report.md",
  "summary": "A document file named report.md was observed.",
  "source": {
    "source_uri": "file:///example/report.md",
    "collector": "filesystem",
    "observed_at": "2026-06-05T06:59:00+00:00",
    "confidence": 1.0,
    "attributes": {
      "kind": "file",
      "metadata_only": true
    }
  },
  "metadata": {
    "category": "document",
    "size_bytes": 1204
  },
  "entities": [],
  "relationships": [],
  "confidence": 1.0
}
```
