# Implementation plan — current codebase to WC-F001

**Audience:** local Codex/Luna implementation agent working in the Wild Catalog repository.
**Status:** experimental implementation candidate; synthetic/HTTP gate passed, real-data and release gates blocked.
**Objective:** ship an opt-in, remote-compatible burst identification backend that reduces expensive inference and RAW/transport work, while maintaining identification accuracy and detection recall relative to independent-frame processing.

## 1. Agent execution contract

Read this file, [WC-F001](WC-F001.md), the [wishlist](../wishlist.md), and the five prerequisite specifications before editing. Read repository AGENTS.md instructions if present (including parent and nested instructions), CONTRIBUTING.md, makefile, pyproject.toml and relevant tests. Current source and tests take precedence over stale descriptions of current implementation; requirements take precedence for intended behavior. Report genuine conflicts rather than silently redefining scope.

Execute work packages WP-00 through WP-11 in order, subject to the dependency table. Implement one coherent package at a time: inspect current code, add targeted tests, implement, run targeted tests, run repository checks, review diff, record evidence, and continue. Do not stop after writing another plan or pseudocode. Do not mark a gate complete without its evidence. If a real-data or device blocker exists, implement and test independent work, keep the affected gate explicitly blocked, and do not represent the release as validated.

- Preserve unrelated working-tree and staged changes. The earlier inspection found user changes to uv.lock and docs/wishlist.md; recheck rather than assuming they remain. Never reset, stash, overwrite or commit unrelated work. Use an isolated feature branch/worktree according to CONTRIBUTING.md if safe; preserve access to uncommitted requirements. Do not automatically push or open a PR.
- Python 3.13 development runtime; use existing typed Python, dependency injection, small modules and current pytest/Ruff conventions. Reuse existing detector, classifier, taxonomy, conversion and settings implementations. Do not add another ML framework or new model weights to achieve the first release.
- **Do not run bare make or make clean.** The default target runs clean, which removes .venv and data/ (including downloaded models/datasets). Reuse the existing environment and assets. If provisioning is required, inspect available disk/network and use targeted make venv, make install, or make preop only as needed. Do not regenerate uv.lock merely because it is dirty.
- Do not add new Makefile test targets. Place unit tests under tests/unit/ and real-model integration tests under tests/integration/, mirroring source modules. Use stubs/fakes in fast tests; maintain the repository's 80% coverage requirement.
- No private photographs, GPS, absolute personal paths, secrets, large model weights, or unlicensed datasets in committed fixtures/reports. Use authorized read-only RAW files referenced by local manifests outside Git; do not mutate source photos or Lightroom catalogs.
- Do not add unrestricted path-taking HTTP endpoints. WC-C002 requires remote operation and WC-C001 assumes approximately 99% RAW sources. Neither same-host deployment nor Lightroom is required. Local-file transport is WC-F003, out of the critical path.
- Do not implement the other wishlist features just because they are referenced by WC-F001. Implement only the minimum capabilities described here. Keep their IDs/statuses unchanged until separately accepted. Distinguish proposed settings from measured results.

### Working commands (macOS/Linux)

Run from the repository root, using the existing environment:

```sh
git status --short --branch
git diff --stat
git diff --cached --stat
git rev-parse HEAD
.venv/bin/python --version
make lint
make test-fast
```

For a focused test while iterating, use `.venv/bin/pytest --no-cov tests/unit/<relevant_path> -q` (replace the path with actual tests). This is only a development loop, not an acceptance substitute. For final validation run:

```sh
make lint
make test-fast
# If durable assets are missing, provision only what is needed:
# make preop
make test
```

On Windows use the make targets or .venv/Scripts equivalents. If dependencies actually change, follow CONTRIBUTING.md for uv.lock, pip check, license-check and third-party notices; prefer no dependency change. Do not use make pr as a shortcut if it would unnecessarily reinstall dependencies. Record exact command, exit code, passed/failed/skipped tests and coverage.

## 2. Scope and dependencies

Five hard prerequisites, with minimum scopes defined here and in the wishlist:

| Feature | Required deliverable |
| --- | --- |
| [WC-F018](WC-F018.md) | Labeled burst fixture schema, independent-frame scientific baseline, comparison harness |
| [WC-F048](WC-F048.md) | Reproducible current-pipeline performance baseline with stage and inference counts |
| [WC-F002](WC-F002.md) | RAW metadata/preview extraction, adaptive full-quality fallback, coordinate mapping |
| [WC-F013](WC-F013.md) | Valid canonical taxon identity, including unresolved state |
| [WC-F041](WC-F041.md) | Bounded multi-image manifest and selective asset input contract, independent reference execution |

WC-F001 minimum release includes grouping, keyframe selection, verified per-frame presence, selective classification, conservative evidence reuse and fallback, per-frame/track results, measured performance and compatibility. It must do less expensive work than a loop over independent images on redundant bursts.

Not required: WC-F003 local file access; WC-F040 vectorized GPU batching; WC-F043 persistent caches; WC-F042 durable async jobs; WC-F017 new embedding service; WC-F011 separate explainability feature; WC-F012 full calibration system; WC-F014 public provenance API; WC-F004 seasonal priors; WC-F008/009 full taxonomic/unknown classification features; WC-F044 profile system; WC-F039 culling; WC-F064 Lightroom plugin changes. In-epic abstention, evidence IDs, reproducible benchmark provenance, bounded execution and transient safe reuse are still mandatory. WC-F001.R08–R10, R12–R13 describe broader related scope: do not gate the minimum backend release on those separately tracked features.

## 3. Current code map (verify before edits)

Paths are relative to src/wild_catalog/ unless noted. Proposed new paths in work packages can be adjusted to fit existing patterns; do not create redundant abstractions.

| Existing source | Observed behavior / implication |
| --- | --- |
| conversion/service.py | Reads complete upload, sniffs format, extracts metadata, converts and enforces pixel limits. |
| conversion/converters/raw_converter.py | Writes temporary file and runs raw.postprocess(use_camera_wb=True); full demosaic per RAW. |
| conversion/exif.py; conversion/types.py | GPS and capture timestamp at whole-second precision; add precision/offset metadata without breaking legacy. |
| identify_pipeline/identify_pipeline.py | Single image, buffer, conversion, detection, deduplication, per-detection processing. |
| detection_processing_pipeline/detection_processing_pipeline.py | Crop, classify, geographic prior, taxonomy enrichment; extract reusable operations only as needed. |
| species_classifier/birder_species_classifier.py | Existing raw/class probability interface and class mapping; audit fallback class IDs. |
| identify_pipeline/prediction.py; taxonomy/taxonomy_service.py; taxonomy/taxonomy_store.py | Existing taxon_id and accepted_taxon_id, lineage lookup; do not create parallel taxonomy store. |
| wildlife_detection/; deduplicate_detections/; image_cropper/ | Reuse existing detection, geometry and crop boundaries. |
| api/app.py; api/dependencies.py; api/request_models.py; api/response_mapper.py | Existing single-image API, response/archive, upload middleware and DI. IDs not exposed in existing mapper. |
| core/settings.py | Extend only when necessary; retain defaults for legacy calls. |
| tests/unit/, tests/integration/, tests/support/ | Existing fixture conventions and stubs; integration tests opt in via make test. |

## 4. Stable contracts for implementation

### Frame and representation model

Introduce small immutable typed domain models (dataclasses are suitable; Pydantic at HTTP boundary). Suggested names, not requirements to preserve exact spelling:

- FrameManifest: unique opaque frame_id within request, ordered index, optional client burst/camera/session hints, captured_at (offset if known), timestamp precision, optional GPS override, source identity, develop identity where applicable, and representation descriptors.
- ImageRepresentation: representation_id, source/develop identity, kind (embedded preview, rendered preview, full RAW, full rendition), dimensions, orientation, declared coordinate space, transform if known, content digest when computed, pixel/byte limits.
- RepresentationProvider: inspect metadata, obtain preview, obtain full-quality representation on demand; return typed unavailable/error rather than silent substitution. The transport-neutral core takes resolved bytes/streams or safe provider handles, not HTTP requests or arbitrary host paths.
- FrameResult: frame_id, status (identified / no_detection / uncertain / failed), coordinate-space descriptor, zero or more object results, explicit error when applicable.
- ObjectResult: frame-specific geometry, geometry provenance (detected/tracked/verified), sequence-local track_id, canonical taxon hypotheses, direct versus propagated identification, evidence frame IDs, confidence/uncertainty and review flag.
- TrackResult: track_id, verified member frame/object IDs, canonical hypotheses, evidence observations and uncertainty. A track is not a global individual identity or a census.

Never collapse multiple distinct source/develop versions into one frame. Never invent an offset, subsecond precision, geometry, or observation. Boxes are only in a stated, valid image coordinate space. If preview-to-original mapping cannot be established, return preview-space geometry with explicit space or escalate to the correct rendition; do not mislabel it as original coordinates. Camera previews are not Lightroom-developed pixels.

### Remote API minimum contract (proposed concrete shape)

Prefer a new versioned route group, leaving POST /identify unchanged. An implementation may choose equivalent names consistent with current API, but document them and test the following lifecycle.

1. POST /v1/batches — bounded JSON manifest, execution_mode independent or burst, returns opaque batch_id plus requested representations. Validate unique frame IDs, count/byte limits, metadata, ownership and duplicate input; no paths.
2. PUT /v1/batches/{batch_id}/frames/{frame_id}/representations/{representation_id} — bounded binary upload for a declared frame/representation; idempotent retry of identical bytes; reject conflicting replacement, unrequested assets or invalid identity. Record actual bytes and enforce aggregate limits in addition to current per-request limit.
3. POST /v1/batches/{batch_id}/advance — synchronous bounded step; returns need_input with specific representation requests, completed with ordered frame/track results, or explicit failure. Repeated advance without new required inputs must not rerun expensive inference. Limit each step and permit partial frame failure.
4. DELETE /v1/batches/{batch_id} — release session resources; expiry cleans abandoned temporary assets. Unpredictable capability ID or existing auth mechanism scopes access; do not expose uploaded assets across sessions.

Minimal bounded in-process sessions with expiry are acceptable if the server clearly documents single-worker/session-affinity and restart loss. Do not introduce durable queues, databases, remote path transport, or distributed state just for WC-F001. Session storage should spool authorized bytes rather than retain all decoded images. Avoid holding a lock across expensive work unless required to serialize that session; reject concurrent advance safely. Ensure cleanup on errors and expiry. Use the same domain engine for independent and burst modes. A client with no shared filesystem must be able to complete the entire lifecycle.

## 5. Work packages

Status for every package is initially NOT STARTED. Record actual progress and evidence in section 8. Targeted test paths below refer to files to create or extend; use current repo naming conventions if they differ.

### WP-00 — Preflight and establish reference

**Dependencies:** none. **Features:** WC-F018, WC-F048.

- Inspect current branch/status, existing agent instructions, assets, device support and sample-images inventory (file names/metadata only as needed). Record current source revision and dependency/model/data fingerprints; distinguish dirty files.
- Run initial lint and fast tests. Record pre-existing failures rather than quietly changing unrelated code. Verify model data presence before real-model tests.
- Identify authorized RAW fixture sources; do not recursively scan private photo storage without permission. Ask for fixture paths/labels only if necessary; otherwise proceed with synthetic tests and mark real validation blocked.
- Create local benchmark output directory outside Git or use an existing ignored directory. Verify ignore rules before writing. Never erase existing data/.

**Done:** reproducible environment and baseline test results recorded, real-data availability known. No optimization yet.

### WP-01 — Scientific and performance harness; freeze baseline

**Dependencies:** WP-00. **Features:** WC-F018, WC-F048.

**Suggested files:** scripts/benchmark_bursts.py, src/wild_catalog/benchmarking/ (only if reusable library code needed), tests/unit/benchmarking/, tests/integration/benchmarking/, docs/requirements/benchmarking-WC-F001.md.

- Define a versioned JSON/JSONL manifest with encounter ID, split (development/holdout), ordered frame IDs, authorized local image reference, expected subjects, boxes and canonical species labels, track membership and explicit unknown/empty frames. Track fixture provenance and source format. Store private paths and labels locally, commit only synthetic/example fixtures.
- Implement a runner invoking the existing independent IdentifyPipeline for each frame with equivalent metadata and pixel representation; record results, failures and metrics. Do not optimize the reference mode. Instrument timing via injectable no-op/default metrics sink or wrappers; counters count both model invocations and images/crops actually inferred. Record upload bytes/client rendition time only when observable, otherwise unavailable.
- Measure metadata read, preview extraction when applicable, demosaic, conversion, detection, crop, classification, priors, taxonomy, serialization, end-to-end time, first result, throughput, peak host/device memory when supported and errors. Synchronize GPU timing correctly; distinguish cold startup and warm trials; record repeat counts, median/tail and fixture/model/config hashes.
- Scientific evaluator: match predictions to annotated objects with a documented IoU/matching rule; report detection recall/precision, top-k identification accuracy, coverage/abstention, incorrect track propagation, false presence and missed newly visible subjects; stratify by subject size, taxon, light and source format. Split by encounter, not adjacent frames.
- Provide a documented CLI, e.g. after implementing it:
  ` .venv/bin/python scripts/benchmark_bursts.py --manifest "$WILD_CATALOG_BURST_MANIFEST" --mode independent --output "$WILD_CATALOG_BENCHMARK_DIR/baseline.json" `
  Choose exact flag names once and test help/argument validation; environment variables are proposed local configuration, not assumed existing.
- Run and freeze baseline before changing inference paths. Capture source revision and device. Set evaluation thresholds before candidate evaluation; if owner approval or labeled data unavailable, record blocked gate, never invent scores or silently set generous tolerances.

**Tests:** deterministic fake-stage timing/counters, empty and failed frames, matching, repeated runs, split leakage rejection, metric denominators. Real integration test with locally available RAW/model assets.

**Gate G0:** real RAW independent baseline and frozen holdout manifest, performance/scientific results and agreed tolerances. A stub-only baseline is not G0. If blocked, subsequent code work may proceed but G3/G4 remain blocked until baseline from original pipeline is captured (preserve original revision/reference).

### WP-02 — RAW metadata, previews and adaptive representation provider

**Dependencies:** WP-00; capture G0 first when available. **Feature:** WC-F002.

**Modify:** conversion/exif.py, conversion/types.py, conversion/service.py only as necessary. **Add:** conversion/representations.py (or equivalent), preview extraction adapter and corresponding tests.

- Preserve existing Convert/ConvertedImage contracts; add defaulted fields or separate domain metadata. Parse DateTimeOriginal with matching SubSecTimeOriginal/OffsetTimeOriginal when available; preserve naive timestamps and explicit precision when unknown. Validate malformed values and override precedence. Extract camera hints conservatively; don't rely on serial numbers where unavailable or expose them publicly.
- Use rawpy's supported embedded thumbnail extraction (verify installed API, handle JPEG and bitmap thumbnails, missing/unsupported/corrupt previews). Use EXIF/Pillow orientation appropriately and track actual dimensions. Separate metadata and preview extraction from full decode; avoid raw.postprocess for preview-only path. Keep upload/pixel limits, temporary-file cleanup and read-only originals.
- Represent source/preview/full-quality coordinate mapping explicitly. Handle rotations/crops and virtual copies; an unedited camera preview cannot stand in for edited crop geometry. Return unavailable or request correct rendition when mapping is unknown.
- Provide lazy full-quality access using existing converter for fallback; do not decode every RAW eagerly. Avoid extra copies where straightforward; bound memory and release resources.
- For remote mode allow lightweight supplied preview first, then request full RAW or suitable high-detail rendition only as needed. No assumption that client filesystem is server-readable.

**Tests:** tests/unit/conversion/ (metadata subsecond/offset, override, malformed EXIF; preview bytes/bitmap, missing/invalid preview, orientation and mapping, oversize, cleanup, postprocess spy verifies zero preview-path demosaics; fallback invokes full decode). Integration: authorized ARW/CR3/NEF as available, preview-vs-full localization and identification; report unsupported types honestly.

**Done:** compatible legacy tests pass; representative RAW preview path demonstrably skips full demosaic; fallback returns correct representation or explicit error.

### WP-03 — Canonical taxonomic identity

**Dependencies:** WP-00. **Feature:** WC-F013.

**Modify:** species_classifier/birder_species_classifier.py, identify_pipeline/prediction.py, taxonomy/taxonomy_service.py and/or taxonomy lookup as needed.

- Trace class-index mapping through classifier, geographic prior and taxonomy store. Distinguish classifier class_id from real namespaced taxon_id; existing numeric fallback must not be presented as verified taxon identity. Represent unmapped/unresolved as explicit unknown, without treating sentinel values as equal known taxa.
- Resolve accepted identity through existing taxonomy store; preserve observed/original ID and canonical accepted ID. Use accepted ID plus authority namespace for cross-frame comparison; preserve language independence. Do not change range conditioning semantics unintentionally; regression-test existing behavior and report any necessary mapping fixes.
- New batch result includes canonical identity; preserve legacy POST /identify response shape (additive changes only if confirmed compatible).

**Tests:** synonyms converge, accepted ID stable across locales, unknown/class-index collisions do not merge, taxonomy absent and missing lineage, existing geographic prior and response regression tests.

**Done:** verified identity available to burst engine; no forced species match for unknowns.

### WP-04 — Manifest and independent multi-frame runner

**Dependencies:** WP-00; use WP-02/WP-03 interfaces once available. **Feature:** WC-F041 minimum.

**Suggested files:** identify_pipeline/batch_models.py, identify_pipeline/batch_pipeline.py, api/batch_request_models.py, api/batch_response_models.py, api/batch_routes.py, api/batch_sessions.py; wire via existing api/app.py and dependencies.py.

- Implement domain models and provider interface from section 4. Validate stable frame IDs/order, metadata, representation identity, size limits, missing input and errors. Support unrelated photos without assuming same burst.
- Build bounded independent execution over existing pipeline/representation provider. Return per-frame outcomes even for partial failure; maintain output order and stable identifiers.
- Implement manifest-first remote API and synchronous advance lifecycle; request assets selectively, support idempotent uploads/advance, bounded spool and cleanup. Independent mode requests enough quality for reference execution; burst mode will use same contract in WP-09.
- Use existing error conventions, API dependencies and content-length middleware where appropriate. Ensure aggregate limits and actual streamed-byte limits, not just declared header. No arbitrary file references or remote read of server paths.
- Update OpenAPI and add curl examples. Keep legacy single-image JSON/multipart/crop archive behavior unchanged.

**Tests:** tests/unit/identify_pipeline/test_batch_pipeline.py, tests/unit/api/test_batch_api.py and tests/integration/api/; duplicate IDs, malformed manifests, wrong content identity, unrelated frames, missing/failed frames, per-request/aggregate limits, retry, cleanup/expiry, simultaneous advance, unauthorized access, remote no-shared-filesystem round trip, legacy regression.

**Gate G1:** WP-02, WP-03, WP-04 minimum contracts pass; WP-01 baseline requirement is either met or explicitly blocked. Do not implement durable async jobs or GPU batching.

### WP-05 — Candidate burst grouping and keyframe selection

**Dependencies:** WP-02, WP-04. **Feature:** WC-F001.R01–R03.

**Suggested files:** new burst/ package, grouping.py, keyframes.py, models.py; tests/unit/burst/.

- Group by explicit client hints, camera/session and timestamps/precision, with configurable maximum gap and lightweight preview evidence; treat timestamps and filenames as hints, not proof. Missing timestamps, different cameras, scene changes and ambiguous order fall back to separate/independent groups. Deterministic ordering/tie-breaks.
- Start with cheap image/crop similarity and quality scores available in Pillow/NumPy (e.g., thumbnails, intensity/color/edge descriptors, blur proxy); no new embedding model. Avoid relying solely on global similarity for subject identity.
- Select representative frames by visibility/quality and diversity; deterministic and bounded. Begin with configurable conservative policy; record reasons and request more detail if previews lack subject information. Avoid fixed ratio as correctness criterion.
- Unit-test grouping and selection without real models. Make all thresholds explicit, record effective values and tune only against development fixtures.

**Tests:** same burst, unrelated consecutive captures, multiple cameras, scene switch, timestamp ties/missing data, low-quality first frame, reordered input, duplicate previews; deterministic output.

**Done:** groups/keyframes and reasons are inspectable, no species labels propagated yet.

### WP-06 — Subject association and per-frame verification

**Dependencies:** WP-05, WP-03. **Feature:** WC-F001.R04–R06.

**Suggested files:** burst/tracking.py, burst/verification.py, burst/escalation.py.

- Start with correctness-first reference: run detection on adequate previews per frame, associate detected subjects with prior tracks using motion/geometry and cheap crop appearance; selectively skip classification when match is unique and supported. If preview cannot reliably reveal small/new subjects, request higher detail or independently detect. A low-cost detection pass on every frame is acceptable initially; do not claim detector-call reductions yet.
- Maintain track state (last verified frame/geometry, evidence IDs, active/lost, uncertainty). Use deterministic one-to-one matching with gating, not same species or background similarity; prevent track switches across crossing animals. Unmatched detections create new tracks; ambiguous or occluded matches trigger independent analysis. No positive presence on unverified or absent frame.
- Optimize detector skipping only after a safe verification/novelty mechanism is tested against baseline. Candidate path may track from keyframes with cheap whole-frame novelty and track-local checks plus periodic/uncertainty-triggered re-detection. If a new subject cannot reliably be ruled out, run detection; do not let tracker alone suppress new subjects. If skipping detector calls fails recall gate, retain per-preview detection.
- Geometry is frame-specific: use current detected or verified tracked boxes and provenance, not a copied keyframe box. Recheck coordinate transformations and fallback for edited renditions.

**Tests:** single animal moving; two similar animals crossing; new animal entering, leaving, occlusion and reappearance; mixed species; empty frames; changes in background; tiny/new prey; ambiguous association; fake detector verifies correct escalations. No unverified frame receives a positive propagated label.

**Done:** tracks and per-frame presence/geometry verified; independent fallback deterministic. Detection reduction is only reported if demonstrated.

### WP-07 — Selective classification and evidence fusion

**Dependencies:** WP-06, WP-03. **Feature:** WC-F001.R05–R09.

**Suggested files:** burst/evidence.py, burst/policy.py; reuse detection_processing_pipeline stages.

- Split or expose detection processing methods only as needed to obtain crop, classifier evidence and taxonomy without rerunning detection. Keep legacy path unchanged. Classify first trustworthy keyframe/track and informative complementary views; reuse hypothesis only for verified track members with compatible context.
- Reclassify new subject, weak/ambiguous association, conflicting evidence, insufficient crop detail, context change or uncertainty. Request full-quality representation when preview inadequate. Force independent mode bypasses reuse.
- Do not multiply probabilities for near-duplicate images. Start with deterministic conservative evidence selection or quality-weighted aggregation of distinct views; keep raw evidence, source frame IDs and reasons. If hypotheses disagree materially, return uncertain or independently classify. Never label an aggregate calibrated probability without validation.
- Reuse taxonomy and geographic computations within job only when keys/context match; current geographic prior remains available. Do not copy a GPS-conditioned score across differing effective geographic priors. Identical immutable present-taxon sets permit reuse under the existing prior model; otherwise independently classify. No persistent cache or seasonal-prior implementation required.
- Instrument direct model calls, actual classifier inputs, reused results, fallback reasons, decode counts and bytes. Keep sequential inference initially if sufficient.

**Tests:** repeated confirmed subject skips classifier inputs; new species triggers classify; conflicting views escalate/abstain; correlated frames do not inflate confidence; missing/unresolved taxon not treated as equality; different GPS/locale/edited source not reused improperly; force-independent outputs match reference.

**Done:** deterministic fake-model burst demonstrates fewer expensive classifier inputs without missing annotated new subjects. Evidence and uncertainty inspectable.

### WP-08 — Adaptive asset requests and bounded sequence orchestration

**Dependencies:** WP-04–WP-07, WP-02. **Feature:** WC-F001.R02, R06, R10–R11 minimum.

**Suggested files:** burst/pipeline.py, burst/state.py; batch pipeline integration.

- Implement sequence orchestration around existing stage adapters. Use preview-first requests, run grouping/selection, then request only missing adequate keyframes/crops/full RAW or renditions. Resume same bounded session without repeating successful inference; retain only necessary metadata/evidence, release decoded pixels.
- Keep one result per manifest frame, independent fallback for unsafe groups and per-frame errors for missing inputs. Add explicit end conditions and bounded retries to avoid infinite need_input loops. Do not conflate missing image with no detection.
- Track requested/received representations and exact source/develop identity. Unrelated images use independent mode. Do not require all full-quality originals upfront.
- Return ordered frame and track results with audit fields in section 4, plus lightweight job metrics for validation. Do not expose sensitive filesystem paths.

**Tests:** preview-only manifest, full-quality escalation, out-of-order upload, resumed advance does not rerun models, missing/failed inputs, mixed burst/non-burst, bounded resource cleanup, all-independent fallback.

**Done:** end-to-end remote sequence can skip full-quality uploads and classifier inputs where safe, with complete result correlation.

### WP-09 — API wiring and compatibility regression

**Dependencies:** WP-08. **Feature:** WC-F001.R11 and WC-F041.

- Wire opt-in burst mode into batch routes and response mapper. Ensure capability/error/need_input/completed results documented; keep independent mode and legacy POST /identify unaffected.
- Add end-to-end fake-model API tests through HTTP uploads, not shared paths. Assert actual number of requested full-quality assets and detector/classifier inputs; inspect direct/propagated provenance and subject entry/exit.
- Run focused regression tests for existing API, conversion, taxonomy and model adapters. Document session expiry/restart/worker limitations and cleanup.

**Gate G2:** deterministic fake/stub tests verify reuse, fallback, new subject handling, reduced expensive work, remote contract and backward compatibility. No claim of real-model speedup yet.

### WP-10 — Real RAW validation and tuning

**Dependencies:** G0, G2. **Feature:** WC-F001.A02–A07.

- Run the frozen benchmark reference and candidate on identical held-out encounters, model/config/dataset versions, requested metadata and appropriate equivalent input quality. Measure client-side rendition/transfer time only if instrumented; report unavailable metrics rather than zero. Separate actual throughput improvement from fewer classifier inputs and from detector calls.
- Run development-set threshold tuning only; freeze thresholds then evaluate holdout. Include long redundant bursts, dissimilar/heterogeneous bursts, unrelated images, new subjects, low light, occlusion, tiny subject and worst-case independent fallback.
- Report end-to-end wall time, first result, images/sec, actual model inputs/calls, decode/upload bytes, peak memory, fallback and scientific metrics with denominators. Report CPU/MPS/CUDA results only for devices tested. Preserve non-burst overhead and cold/warm state.
- Explore 5x fewer expensive classifier inputs and 2–5x throughput for highly redundant bursts as stretch targets, not guarantees. If detector skipping harms recall, revert to per-preview detection. If preview lacks subject detail, escalate. If decode/transfer dominates, refine representation policy. If no measured meaningful improvement or accuracy gate fails, keep G3 blocked.
- Save local reports; add a redacted summary to repository documentation only when it contains no private data.

**Gate G3:** actual RAW benchmark shows meaningful speedup with agreed accuracy/recall tolerances, audited provenance and no material unacceptable regression. Missing data/device/labels or failed tolerances mean blocked, not complete.

### WP-11 — Documentation, final checks and handoff

**Dependencies:** G2; G3 required to call release validated.

- Update docs/api-layer.md, docs/identify-pipeline-layer.md, docs/stage-image-conversion.md, docs/detection-processing-pipeline.md and existing docs/curl-commands.md as applicable. Check exact filenames. Include burst modes, input contract, coordinate spaces, limitations, setup, benchmark reproduction and failure handling. Do not claim measured results that do not exist.
- Run make lint, make test-fast, make test with real assets available; record skipped integration tests and reason. Verify coverage >=80% through normal configuration. Review git diff and staged changes; verify no unrelated files or private assets.
- Update requirements status/checklists only for demonstrably completed scope; leave optional features unimplemented. Report exact tests/metrics, blocked gates, decisions, remaining work and how to run the feature. Do not push automatically.
- Release opt-in backend mode only after G3 and final checks pass; otherwise hand off as implementation candidate with explicit blockers.

**Gate G4:** documented opt-in backend, validated G3, regression tests and repository checks pass.

## 6. Execution order and dependencies

```mermaid
flowchart TD
    W00[WP-00 Preflight] --> W01[WP-01 Baselines]
    W00 --> W02[WP-02 RAW representations]
    W00 --> W03[WP-03 Taxon identity]
    W00 --> W04[WP-04 Batch contract]
    W02 --> W04
    W03 --> W04
    W02 --> W05[WP-05 Grouping/keyframes]
    W04 --> W05
    W05 --> W06[WP-06 Verification/tracking]
    W03 --> W06
    W06 --> W07[WP-07 Selective classification]
    W07 --> W08[WP-08 Orchestration]
    W04 --> W08
    W08 --> W09[WP-09 API regression]
    W01 --> W10[WP-10 Real RAW validation]
    W09 --> W10
    W10 --> W11[WP-11 Handoff]
```

This graph shows work-package execution dependencies, not extra feature prerequisites. Freeze baseline against original independent pipeline before optimizing; interface work can proceed in parallel. WP-02/03/04 may be designed independently; WP-04 integration uses their contracts. If real data unavailable, preserve original revision to run reference later and mark G0/G3/G4 blocked.

## 7. Definition of done

- [ ] G0 baseline measured on authorized representative RAW fixtures and tolerances agreed before held-out candidate evaluation.
- [ ] G1 minimum five prerequisite scopes delivered; no local transport dependency.
- [x] G2 fake-model and HTTP tests show correct per-frame presence, new-subject fallback, provenance, selective input requests and fewer classifier inputs.
- [ ] G3 real RAW data confirms meaningful end-to-end performance improvement at agreed accuracy/recall, with actual operation counts and failure cases reported.
- [ ] G4 lint, fast tests, full integration tests and >=80% coverage pass; API/docs updated and no unrelated changes.
- [ ] Single-image API compatibility, remote operation, read-only originals and RAW-first constraints verified.
- [ ] No wishlist feature beyond the six target/prerequisite IDs marked complete merely because it was referenced.

## 8. Agent progress ledger

Maintain this table as work proceeds. Record exact evidence paths/commands, test results and blockers. Do not replace it with a narrative alone.

| Package | Status | Evidence / blocker |
| --- | --- | --- |
| WP-00 | PARTIAL | Source inspected; original revision 1c6f26f1c269954970d06205b7810468e9e34c83. Existing staged wishlist and dirty uv.lock preserved. Owner-reported make test-fast: 376 passed, 57 skipped in 1.52s, before WP-04. Authorized real fixture availability not verified. |
| WP-01 | PARTIAL | Initial manifest/evaluation/metrics/reference runner and scripts/benchmark_bursts.py added. 12 isolated patch tests passed in sandbox; owner-reported fast suite passed after foundational integration. Real RAW baseline and complete stage instrumentation remain outstanding. |
| WP-02 | PARTIAL | Added capture_time.py, preview.py, representations.py; precision-aware EXIF integrated separately from legacy timestamp. Explicit full-quality escalation and edited-RAW guard; tests authored. Owner-reported fast suite passed. Real RAW validation and cross-representation coordinate transforms outstanding. |
| WP-03 | PARTIAL | Explicit mappings and names flow through direct and conditioned predictions; taxonomy validates canonical identity and distinguishes legacy fallback. Added regression tests. Owner-reported fast suite passed; actual model mapping audit outstanding. Canonical identities exposed by the new independent batch response, pending WP-04 validation. |
| WP-04 | IMPLEMENTED / FAST TESTS PASSED | Independent batch API and shared pixel execution added. Owner-reported make test-fast: 387 passed, 57 skipped in 1.69s after import formatting fix. Real RAW and full integration validation pending. |
| WP-05 | IMPLEMENTED / FAST TESTS PASSED | Standalone conservative grouping and keyframe selection. Missing timestamp diagnostic precedence fixed. Owner-reported make test-fast: 407 passed, 57 skipped in 1.69s. Provisional thresholds require validation. |
| WP-06 | IMPLEMENTED / FAST TESTS PASSED | Frame verification and conservative association plus detector-only pipeline entry point. Owner-reported make test-fast: 424 passed, 57 skipped in 1.76s. Real RAW verification pending. |
| WP-07 | IMPLEMENTED / FAST TESTS PASSED | Selective classification and evidence compatibility, conflict handling, direct classifier path and regression tests. Owner-reported make test-fast: 446 passed, 57 skipped in 1.80s. Empirical tuning pending. |
| WP-08 | IMPLEMENTED / FAST TESTS PASSED | Preview-first sequence orchestration and synthetic tests. Owner-reported make test-fast: 456 passed, 57 skipped in 2.15s, after N818 fix. Real RAW validation pending. |
| WP-09 | IMPLEMENTED / FAST TESTS PASSED | Experimental burst HTTP API integration and regression tests. Owner-reported make test-fast: 461 passed, 57 skipped in 2.30s. Real-data gate remains open. |
| WP-10 | PARTIAL / HOLDOUT BLOCKED | Candidate runner, separate preview truth, propagation diagnostics and CLI burst mode. Owner-reported make test-fast: 466 passed, 57 skipped in 2.29s after B023 fix. Per-encounter/first-seen-subject metrics and CR3/DNG smoke tests added afterward; execution pending. Selected real RAW development benchmarks now measured; see the benchmark record below. Independently labeled holdout and original-revision baseline remain unavailable. |
| WP-11 | PARTIAL / RELEASE BLOCKED | Updated API, identify pipeline, conversion, detection processing and curl documentation. Reviewed current architecture and status. Pre-cleanup full regression: 549 passed, 93.51% coverage, 69.66 s. Post-cleanup full regression: 549 passed, 93.67% coverage, 54.29 s. G3 remains required for release. |

Gate status: G0 BLOCKED (original real labeled RAW baseline missing); G1 PARTIAL (real data, provenance and coordinate validation pending); G2 PASSED (owner-reported 461 and 466 fast-test passes, including synthetic reuse and HTTP tests); G3 BLOCKED (labeled RAW comparison and agreed tolerances); G4 BLOCKED (G3; post-cleanup full regression passed).

The original pre-optimization revision remains available as 1c6f26f1c269954970d06205b7810468e9e34c83. The original baseline was not measured before implementation; preserve that revision and document equivalent verified canonical scoring when comparing it. The current independent mode is a separate reference and is not proof that the original revision was measured. The current branch contains foundational metadata/identity changes, an independent batch API and standalone burst grouping, keyframe selection, per-frame subject association, selective classification and preview-first sequence execution. Burst execution is now explicitly opt-in through the experimental batch API; legacy and independent modes remain unchanged. Selected in-process real RAW benchmarks demonstrate a speedup, but do not satisfy independent scientific validation or remote end-to-end acceptance. Use the same canonical taxonomy evaluation policy for reference and candidate; do not equate a legacy numeric fallback with verified species identity. The 12 sandbox tests cover the original additive patch only, not later integration changes.

### Development benchmark record — 2026-11-24

A frozen historical-response/catalog export supplied weak reference labels for a selected 68-frame bird sample (six temporal sequences). Both modes used the current installed models and existing independent identification path, not a measured checkout of the original commit. The run order was independent first, with one run per mode.

| Version | Burst seconds | Classifier inputs | Reused inputs | RAW decodes |
| --- | ---: | ---: | ---: | ---: |
| P0 | 108.68 | 58 | 13 | 18 |
| P1 | 85.60 | 60 | 13 | 18 |
| P1b | 75.84 | 60 | 13 | 18 |
| P1c | 75.53 | 42 | 31 | 18 |

P1c independent reference: 180.62 s, 70 classifier inputs, 68 RAW decodes. Burst retained 68/68 expected labels at the 70% threshold; no processing failures. Effective input bytes decreased from 5.05 GB to 2.10 GB. Native-resolution preview decode attempts decreased from 125 to 57, with 68 reduced-resolution planning decodes. A visually inspected apparent missing secondary detection was consistent with an out-of-focus branch rather than a missed animal.

A separate 109-frame difficult-subject correction sample exposed invalid geometry and excessive RAW fallback. The P0 repair eliminated 21 frame failures but did not recover the intended species identifications. All 109 frames still escalated, and burst was slower than independent processing on that sample. This is a development finding, not a holdout evaluation.

No additional performance tuning is planned before broader validation. Local reports and original assets remain outside Git. The 2.39x P1c speedup is specific to the selected bird sample; it does not establish scientific accuracy, catalog-wide speedup, or remote throughput. G0/G3/G4 remain open. Full integration baseline before cleanup: 549 passed, no skips reported, 93.51% coverage. Post-cleanup: 549 passed, no skips reported, 93.67% coverage in 54.29 s.

## 9. Handoff report format

At the end of each work package and final session, report: package(s) completed; files changed; commands and actual outcomes; metrics if measured; remaining prerequisites; blockers and assumptions; next executable package. If fixture paths, licenses, evaluation tolerances or model assets need an owner decision, identify exactly what is needed and continue nonblocked work. Never invent benchmark results or mark a gate complete based only on code existence.
