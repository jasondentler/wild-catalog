# Wild Catalog feature wishlist

This is a proposed feature backlog, not a release commitment. **P0: Burst sequence intelligence — optimize for identification throughput as well as accuracy.** Keep Wild Catalog independent of Lightroom; Crush Catalog owns Lightroom-specific catalog operations.

## Overriding product principle — simplicity

Wild Catalog and Crush Catalog are for photographers, including people with
little or no computer literacy. The ordinary workflow must not require
terminal commands, technical configuration, tokens, JSON, storage paths, or
knowledge of networking. Choose safe defaults, negotiate capabilities
automatically, recover transparently, and present plain-language actionable
errors only when intervention is necessary. Developer and administrative
diagnostics must not burden the normal user workflow.

## Detailed specifications

- [Feature requirements index](requirements/README.md) — one document per feature (WC-F001–WC-F064).
- [Implementation plan: current codebase to WC-F001](requirements/implementation-plan-WC-F001.md).

## Identifier convention

- `WC-Fnnn`: independently trackable feature or epic. IDs are permanent and do not encode priority or implementation order.
- `WC-Fnnn.Rnn`: implementation requirement belonging to a feature.
- `WC-Fnnn.Ann`: acceptance or validation criterion belonging to a feature.
- `WC-Cnnn`: cross-cutting constraint that applies to multiple features, not a standalone deliverable.
- Category headings and roadmap phases organize the backlog; they are not features. Cross-references do not create duplicate features.

## P0 — Lead features

### WC-F001 — Burst-aware wildlife identification (P0)

#### Goal

Avoid running expensive detection and classification independently on every near-identical photograph in a wildlife burst. Exploit complementary views to improve identification while reducing total inference, decode and transfer work. Batching alone is not sufficient: the system must be able to skip redundant model inputs safely.

Today, IdentifyPipeline handles a single image, invokes detection, deduplicates detections, and runs DetectionProcessingPipeline for each subject (crop, classify, GPS conditioning, taxonomy). Preserve that API and stage boundaries.

#### Requirements

- [ ] **WC-F001.A01** — Establish independent-frame baseline and labeled burst fixtures before optimization.
- [ ] **WC-F001.R01** — Group photos by client-supplied burst/sequence IDs, camera/session, precise capture timestamps (EXIF subseconds), sequence numbers and inexpensive visual similarity. Time proximity alone is insufficient; handle missing metadata, multiple cameras, pauses and scene changes.
- [ ] **WC-F001.R02** — Manifest-first burst/batch operation (WC-F041) with stable frame IDs and ordered metadata. Consider a two-phase protocol that requests low-resolution previews first and full-resolution keyframes/crops only as needed. Avoid full RAW decoding, JPEG rendition generation and full-resolution uploads for every frame where possible.
- [ ] **WC-F001.R03** — Select representative frames using inexpensive blur, visibility, diversity of pose and optional client-supplied quality scores. Do not assume the first frame is best.
- [ ] **WC-F001.R04** — Detect/classify representative frames with the existing pipeline; associate subjects across frames using lightweight tracking, motion, appearance and uncertainty. Support multiple individuals/species, entry/exit, occlusion and re-entry. Similar backgrounds or same species alone do not establish subject identity.
- [ ] **WC-F001.R05** — Propagate track-level species hypotheses only to verified track members. Preserve per-frame presence and bounding-box provenance separately from taxonomy; never invent boxes or imply that a subject exists in an unverified frame.
- [ ] **WC-F001.R06** — Selectively re-detect/reclassify new subjects, broken tracks, ambiguous matches, scene changes, conflicting visual evidence, poor coverage and low-confidence results. Support independent-frame fallback and force reanalysis.
- [ ] **WC-F001.R07** — Fuse evidence from complementary views; correlated near-duplicate frames must not artificially inflate confidence. Support uncertain and unknown outcomes and taxonomic fallback.
- [ ] **WC-F001.R08** — Reuse compatible geographic/seasonal priors and taxonomy lookups; cache raw inference separately (WC-F043) from context conditioning and language-dependent enrichment. Invalidate by image/develop digest, model/configuration, dataset version, and relevant context. GPS/date changes must not reuse incompatible conditioned scores.
- [ ] **WC-F001.R09** — Vectorize/batch selected keyframes (WC-F040) and crops, with bounded GPU/CPU memory/concurrency. Measure skipped inference inputs separately from batching.
- [ ] **WC-F001.R10** — Support resumable, cancellable jobs (WC-F042), progress, incremental bursts as new frames arrive, partial results and speed/accuracy profiles.
- [ ] **WC-F001.R11** — Return per-frame results and burst summaries: frame IDs, sequence-local track IDs, boxes and uncertainty, species predictions, direct vs propagated status, evidence frame IDs, counts and review flags.
- [ ] **WC-F001.R12** — Crush Catalog integration (WC-F064): confirm a track once, apply to verified frames only, support reversible corrections, avoid redundant Lightroom renditions. Keep catalog writes client-owned.
- [ ] **WC-F001.R13** — Optional wildlife-specific burst frame ranking (WC-F039) by eye sharpness, pose, visibility and behavioral significance.

#### Acceptance criteria

- [ ] **WC-F001.A02** — Measure end-to-end wall time, images/sec, first-result latency, detector/classifier invocations AND frames/crops actually inferred, upload/decode bytes, peak memory and fallback rate. Include warm/cold caches, CPU, Apple Silicon/MPS and CUDA where available.
- [ ] **WC-F001.A03** — Compare per-frame and burst-level identification accuracy, detection recall, wrong-track propagation, false presence, missed new subjects and calibration against independent-frame baseline on held-out labeled bursts; split by encounter to prevent leakage.
- [ ] **WC-F001.A04** — Cover single-subject, mixed-species and multiple-subject bursts, entering/leaving subjects, occlusion, moving backgrounds, low light, scene cuts and missing/incorrect metadata.
- [ ] **WC-F001.A05** — Demonstrate meaningful speedup on redundant bursts without material loss of accuracy or recall (define tolerances after baseline). Show whether multi-view evidence improves hard cases. Report non-burst overhead and worst-case fallback.
- [ ] **WC-F001.A06** — Exploratory stretch targets, not promised results: at least 5x fewer expensive classifier inputs and 2–5x end-to-end throughput on highly redundant bursts. No fixed keyframe ratio for heterogeneous sequences.
- [ ] **WC-F001.A07** — All inherited identifications auditable; uncertainty triggers independent analysis or review. Never silently skip a newly appearing animal.

Example: a 100-frame burst of a heron should not require 100 full classifier passes if a few representative views and lightweight verification suffice. A second bird or newly visible prey must trigger additional analysis. In the worst case, analyze every frame independently rather than sacrificing correctness.

### WC-F002 — RAW-first preview and adaptive decoding (P0)

**Constraint:** WC-C001 (RAW-first workload).

#### Requirements

Approximately 99% of expected source photographs are camera RAW files, not JPEG originals. Design and benchmark the burst pipeline around RAW photography rather than treating RAW as an exceptional format. A JPEG rendition or embedded JPEG preview is a derived representation of a RAW source, not a change in the source-format assumption.

- [ ] **WC-F002.R01** — For both local and remote workflows, prefer the smallest suitable representation for grouping, tracking and classification: existing supported Lightroom previews/renditions, embedded RAW previews (when accessible and adequate), or selectively decoded RAW pixels. Evaluate preview resolution and subject detail; escalate to full-resolution RAW decoding or an edited rendition when needed.
- [ ] **WC-F002.R02** — For verified local access, inspect RAW metadata and embedded previews directly without demosaicing every source file. Use lazy full-resolution decode for selected frames or subjects when necessary; avoid unnecessary RAW-to-JPEG conversion and redundant copies.
- [ ] **WC-F002.R03** — For remote inference, do not default to uploading every full RAW file. Send metadata and lightweight previews first where possible, then transmit requested high-detail renditions/crops or original RAW files when needed and supported. Preserve existing direct RAW upload and JPEG rendition compatibility.
- [ ] **WC-F002.R04** — Respect orientation, color handling, embedded-preview dimensions and crop/coordinate transforms; distinguish camera-generated previews from Lightroom-developed pixels. For edited images and virtual copies, use the appropriate representation and maintain source/develop identity.
- [ ] **WC-F002.A01** — Benchmark on real RAW-heavy wildlife bursts (including Sony ARW, Canon CR3 and Nikon NEF where test assets are available), not only JPEG fixtures. Measure metadata extraction, preview extraction, RAW demosaic, rendition encoding, disk/network bytes, peak memory, inference and end-to-end throughput separately. Test missing/low-resolution embedded previews, tiny subjects, offline originals and decode failures. Compare identification and localization accuracy against full-quality reference inputs.

### WC-F003 — Verified local-file transport (P0)

**Constraint:** WC-C002 (independent-machine deployment).

#### Requirements

Wild Catalog and Crush Catalog **must continue to support independent machines**. A Lightroom workstation may send work to a more powerful inference server on the LAN or elsewhere. Neither burst processing nor any optimization may require shared storage, a common OS, or access to the Lightroom catalog. Preserve the current upload API as a supported fallback.

- [ ] **WC-F003.R01** — Negotiate capabilities and input transport at session/job creation. Support remote uploads (including manifest-first selective previews/keyframes), and an optional verified local-file transport. Choose transport independently of the inference pipeline; the same burst logic and result contract apply to both.
- [ ] **WC-F003.R02** — Automatically enable direct-file transport only when the client and server can verify a private, same-user, OS-local rendezvous and access to the requested source file. Support local disks, external drives, and mounted NAS shares without configuration. Loopback addresses alone do not establish trust. Use a one-use, batch-bound file ticket and verify the file identity and bounded samples. Different machines/users, unverified paths, and failures use HTTP uploads.
- [ ] **WC-F003.R03** — For verified local access, pass stable frame IDs and authorized file references rather than uploading image bytes. Let Wild Catalog read existing previews or original images directly, use embedded RAW previews when suitable, and lazily decode full-resolution keyframes/crops only when needed. Do not force full RAW decoding merely to avoid a JPEG upload.
- [ ] **WC-F003.R04** — Prefer suitable existing Lightroom-generated renditions/previews when available through supported client interfaces. For original-file processing, account for Lightroom edits (crop, rotation, masking, exposure, virtual copies) and coordinate transforms; never silently substitute the unedited original for an edited rendition if that changes the identification or bounding-box contract. Use the rendition path when required; include content/develop identity in caching.
- [ ] **WC-F003.R05** — Local access is read-only and scoped to batch-authorized file tickets: validate file identity, type and path, prevent unauthorized reads via HTTP, and never write to originals or Lightroom databases. Do not expose source paths or ticket contents over HTTP. Expire session capabilities and remove temporary tickets.
- [ ] **WC-F003.R06** — Automatically fall back to HTTP uploads for each file when local verification fails or the client and server run on different machines/users. No technical setup or user intervention is required. Retain force-upload controls internally for testing and diagnostics.
- [ ] **WC-F003.A01** — Test native same-host, separate machines, containers with and without explicit mounts, loopback through a tunnel, offline originals, permission failures, edited/virtual copies and mixed local/remote availability. Benchmark identical workloads independently for local-file transport and remote upload, including avoided rendition generation, upload bytes, storage reads, decode time, inference and total latency. Verify result equivalence for equivalent pixel inputs and per-frame fallback correctness.

## Cross-cutting constraints (not features)

- **WC-C001 — RAW-first workload.** Approximately 99% of source photographs are camera RAW files. JPEG renditions and embedded previews are derived representations, not JPEG originals. Design and benchmark accordingly (WC-F001, WC-F002, WC-F003).
- **WC-C002 — Independent-machine deployment.** Wild Catalog and Crush Catalog may run on separate computers. Never require co-location, shared storage, common OS or Lightroom catalog access. Verified local transport is optional; remote upload remains supported (WC-F001, WC-F003, WC-F041, WC-F064).
- **WC-C003 — Scientific provenance and uncertainty.** External biological data requires source attribution, dataset version and provenance. Do not invent observations or claim unwarranted certainty; support unknowns (WC-F009, WC-F012, WC-F014).
- **WC-C004 — Compatibility and ownership.** Maintain backward-compatible single-image API and preserve Wild Catalog's independence from Lightroom. Crush Catalog owns catalog writes. Local access is read-only, authorized and scoped (WC-F003, WC-F064).

## Identification accuracy and scientific reliability

- [ ] **WC-F004 — Seasonal occurrence and date-aware priors.** Seasonal occurrence, migration, breeding/wintering ranges and date-aware priors. Capture time is already extracted but not passed to classification.
- [ ] **WC-F005 — Specialist classifier ensembles.** Specialist classifier ensembles and taxon-aware routing for birds, mammals, reptiles, amphibians, insects, arachnids and other groups.
- [ ] **WC-F006 — Multi-scale wildlife detection.** Multi-scale tiled detection and overlap merging for distant/small subjects.
- [ ] **WC-F007 — Nested subject detection.** Nested subject detection (prey, parasites, insects on animals).
- [ ] **WC-F008 — Hierarchical confidence fallback.** Aggregate confidence at genus, family, order and class when species-level identification is unreliable.
- [ ] **WC-F009 — Open-set unknown-species detection.** Recognize subjects outside supported classifier classes; return unknown when appropriate.
- [ ] **WC-F010 — Geographic range uncertainty and rare species handling.** Distinguish species absent from known range, unknown range and missing range data; preserve plausible vagrants and strong visual candidates. Model range-boundary uncertainty.
- [ ] **WC-F011 — Explainable predictions.** Expose raw visual and conditioned scores, geographic/seasonal evidence and alternative hypotheses.
- [ ] **WC-F012 — Confidence calibration.** Calibrate confidence against labeled observations, including contextual conditioning.
- [ ] **WC-F013 — Stable taxonomic identifiers.** Expose stable taxon and accepted taxon IDs.
- [ ] **WC-F014 — Model and dataset provenance.** Expose model versions/checksums, dataset versions and provenance.
- [ ] **WC-F015 — User correction feedback.** Capture confirmed and rejected identifications.
- [ ] **WC-F016 — Active learning.** Identify useful uncertain samples for labeling and model refinement; use feedback (WC-F015).
- [ ] **WC-F017 — Visual embeddings and similarity.** Support similarity comparisons and classification refinement.
- [ ] **WC-F018 — Scientific benchmarking framework.** Benchmark by taxon, geography, subject size and image quality.

## Biological intelligence

- [ ] **WC-F019 — Sex identification.** Return male, female, unknown or not visually distinguishable; use taxon-appropriate evidence.
- [ ] **WC-F020 — Age and life-stage identification.** Identify life stages including eggs, hatchlings, larvae, juveniles, adults and other taxon-specific stages; explicit unknown/not visually distinguishable.
- [ ] **WC-F021 — Plumage and morphology.** Plumage, molt, breeding/nonbreeding state, color morphs, leucism, melanism and albinism.
- [ ] **WC-F022 — Behavior recognition.** Controlled observable behavior vocabulary: flight, perching, swimming, diving, feeding, foraging, nesting, preening, mating, fighting.
- [ ] **WC-F023 — Interspecies relationship recognition.** Inter-object relationships (predation, parasitism, pollination); subject IDs and uncertainty.
- [ ] **WC-F024 — Population counting.** Counts by species and uncertainty for dense flocks/herds.
- [ ] **WC-F025 — Hybrid identification.** Hybrid candidates where visually supported.
- [ ] **WC-F026 — Subspecies identification.** Subspecies candidates where visually supported.

## Ecological and conservation enrichment

- [ ] **WC-F027 — Conservation status enrichment.** IUCN status and assessment date; regional/federal protection.
- [ ] **WC-F028 — Regional native status.** Native, introduced, endemic and invasive status.
- [ ] **WC-F029 — Habitat classification.** Habitat information.
- [ ] **WC-F030 — Migration and residency classification.** Migration/residency status.
- [ ] **WC-F031 — Captivity detection.** Visible evidence suggesting captivity; distinguish evidence from certainty.
- [ ] **WC-F032 — Ecological relationship enrichment.** Host/prey/pollinator information from external data, distinct from visually observed interactions (WC-F023).
- [ ] **WC-F033 — Taxonomic cross-references.** iNaturalist, GBIF, eBird and other taxonomic cross-references.
- [ ] **WC-F034 — Sensitive-species location protection.** Sensitive-species location disclosure recommendations; external datasets subject to WC-C003.

## Photographic intelligence

- [ ] **WC-F035 — Anatomical landmark detection.** Anatomical landmarks: eyes, head, beak, wings, tail, feet and other taxon-appropriate features.
- [ ] **WC-F036 — Subject-specific sharpness.** Subject/eye/head/body-specific sharpness; avoid confusing sharp background with sharp subject.
- [ ] **WC-F037 — Pose and orientation recognition.** Pose, orientation, head angle, eye contact and wing position.
- [ ] **WC-F038 — Subject segmentation.** Pixel-level subject segmentation and overlapping-animal separation.
- [ ] **WC-F039 — Wildlife-specific burst frame ranking.** Rank frames by eye sharpness, pose, visibility and behavioral significance; build on WC-F001, WC-F035–WC-F037.

## Performance, interfaces and operations

- [ ] **WC-F040 — Batched model inference.** Batched classification and selected keyframe/crop inference; distinguish throughput from skipped inference (WC-F001).
- [ ] **WC-F041 — Batch identification API.** Identify multiple photographs per request, including unrelated images; support burst manifests (WC-F001).
- [ ] **WC-F042 — Asynchronous job API.** Progress, cancellation, partial results and resumability for large jobs.
- [ ] **WC-F043 — Content-addressed inference caching.** Exact content-addressed and stage-level caches; optional near-duplicate hashes/embeddings (WC-F017).
- [ ] **WC-F044 — Configurable processing profiles.** Fast/balanced/maximum-accuracy processing profiles.
- [ ] **WC-F045 — Client-supplied bounding boxes.** Allow trusted client-supplied subject boxes to bypass localization when appropriate.
- [ ] **WC-F046 — Model registry.** Configure and select alternative models.
- [ ] **WC-F047 — Model readiness endpoint.** Report model and dataset availability.
- [ ] **WC-F048 — Hardware benchmarking.** Measure CPU, Apple Silicon/MPS and CUDA performance where available.
- [ ] **WC-F049 — Client SDK.** Provide a standalone programmatic client.
- [ ] **WC-F050 — Identification CLI.** Standalone identification CLI independent of Lightroom.
- [ ] **WC-F051 — MCP server.** Expose identification and taxonomy operations to MCP clients.
- [ ] **WC-F052 — Offline operation.** Support inference and taxonomy operations without network requests after assets are installed.
- [ ] **WC-F053 — Video identification.** Identify and track wildlife across video frames.
- [ ] **WC-F054 — Pipeline documentation maintenance.** Update stale pipeline documentation; API compatibility is governed by WC-C004.

## Metadata and integrations

- [ ] **WC-F055 — Confidence-aware metadata generation.** Structured titles, descriptions, alt text and hierarchical keywords derived from observations; no unsupported factual claims.
- [ ] **WC-F056 — IPTC/XMP export.** Export structured photographic metadata and sidecars.
- [ ] **WC-F057 — iNaturalist observation preparation.** Human-reviewed iNaturalist observations.
- [ ] **WC-F058 — eBird observation preparation.** Human-reviewed eBird observation records and counts.
- [ ] **WC-F059 — GBIF occurrence enrichment.** Use occurrence information for ecological conditioning.
- [ ] **WC-F060 — Darwin Core export.** Interoperable biodiversity observation exports.
- [ ] **WC-F061 — GeoJSON export.** Observation and distribution map exports for GIS.
- [ ] **WC-F062 — Camera trap workflows.** Automated identification, counting and sequence grouping.
- [ ] **WC-F063 — Other digital asset manager integrations.** Standardized wildlife metadata exports for other digital asset managers.
- [ ] **WC-F064 — Crush Catalog client integration.** Extended biological keywords, track/group confirmation and reversible correction, subject-specific quality scores, transport negotiation and reduced rendition generation. Catalog writes remain client-owned; integrate WC-F001–WC-F003.

## Hard dependency graph

Only mandatory prerequisites are represented here. An edge points from a prerequisite to its dependent feature. Priority, convenience, potential speedups and optional enhancements do not establish dependencies.

### WC-F001 — Burst-aware wildlife identification

```mermaid
flowchart TD
    F018["WC-F018: Scientific benchmarking"] --> F001
    F048["WC-F048: Hardware benchmarking"] --> F001
    F002["WC-F002: RAW-first adaptive decoding"] --> F001
    F013["WC-F013: Stable taxonomic identifiers"] --> F001
    F041["WC-F041: Batch identification API"] --> F001
    F001["WC-F001: Burst-aware wildlife identification"]
```

| Prerequisite | Minimum required scope |
| --- | --- |
| WC-F018 | Labeled RAW burst fixtures and independent-frame accuracy/detection recall baseline before optimization (WC-F001.A01, A03–A05). |
| WC-F048 | Reproducible end-to-end and stage-level performance baseline on available hardware before optimization (WC-F001.A01–A02). Cross-platform benchmark coverage may follow. |
| WC-F002 | Metadata and suitable preview extraction, adaptive full-resolution fallback and coordinate handling for RAW sources. Does not require the local transport feature. |
| WC-F013 | Stable canonical taxon identifiers available to the burst pipeline for comparing and consolidating hypotheses. Full public API exposure need not precede internal development. |
| WC-F041 | Multi-image input contract with stable frame IDs, ordered capture metadata and a way to supply selected images. Full general-purpose batch functionality need not precede burst development. |

The five prerequisites can be developed independently. Only the minimum scopes above are required; completion of every requirement of each broader feature is not a gate. Baselines must be captured against the unoptimized pipeline before measuring the optimized version. No additional hard prerequisites are asserted for WC-F001.

## Roadmap (references, not new features)

1. **P0:** Satisfy WC-F001's hard prerequisites as specified in the dependency graph, then implement WC-F001. WC-F003 remains a separate local-transport optimization, not a prerequisite.
2. **Reliability and scale:** WC-F004–WC-F018, WC-F040–WC-F054; prioritize dependencies that improve WC-F001.
3. **Biological and ecological enrichment:** WC-F019–WC-F034.
4. **Photographic analysis and integrations:** WC-F035–WC-F039, WC-F055–WC-F064. Implement the portions of WC-F064 needed by P0 alongside the core features.

Implementation details, model selection, dataset licensing, numerical thresholds and API shapes require validation; these are wishlist items, not commitments.
