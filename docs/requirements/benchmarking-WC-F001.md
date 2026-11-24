# WC-F001 benchmark workflow and RAW-preview validation

This document covers the benchmark harness and preview primitives used by WP-01, WP-02 and WP-10. Development benchmarks on real RAW inputs have been run; no scientific holdout gate is complete. The original patch was additive. Subsequent foundational EXIF and taxonomic-identity integration changes preserve the single-image wire contract and existing full-quality decode path; the pre-cleanup full regression passed 549 tests with 93.51% coverage; repeat after cleanup. No model or dependency changes are required.

## Reference benchmark

Create an authorized local JSON manifest outside Git. Coordinates must match the normalized full-image pixel coordinate space used by the current independent pipeline; boxes are [xmin, ymin, xmax, ymax] with exclusive maximum coordinates. Use actual accepted iNaturalist taxon IDs or null for unidentified truth; track IDs are local to an encounter. Empty subjects explicitly label a frame with no animals. Do not place the original RAW files, GPS, or private paths in Git. Each encounter belongs to one split, and IDs should be opaque.

Example schema (illustrative; files and labels are placeholders):

```json
{
  "schema_version": 1,
  "frames": [
    {
      "frame_id": "f001",
      "encounter_id": "e001",
      "split": "holdout",
      "path": "example.ARW",
      "captured_at": "2026-01-01T12:00:00.123-06:00",
      "subjects": [{"box": [10, 20, 100, 150], "accepted_taxon_id": null, "track_id": "t1"}]
    }
  ]
}
```

Run the validation-only mode before loading models:

```sh
.venv/bin/python scripts/benchmark_bursts.py --manifest "$WILD_CATALOG_BURST_MANIFEST" --output "$WILD_CATALOG_BENCHMARK_DIR/manifest-check.json" --validate-only
```

Prepare existing model and dataset assets as needed with the repository's preop commands. Then run the reference baseline (output must not already exist):

```sh
.venv/bin/python scripts/benchmark_bursts.py --manifest "$WILD_CATALOG_BURST_MANIFEST" --mode independent --repeat 3 --output "$WILD_CATALOG_BENCHMARK_DIR/baseline.json"
```

The runner calls the existing independent pipeline and evaluates one-to-one geometric matches at configurable IoU. It counts failed frames in recall/identification denominators and reports inclusive adapter timings and input counts, not exact internal neural-network forward counts. First trial and repeated trials reuse a single initialized pipeline: they are not equivalent to a cold-start comparison. Model initialization time is excluded. Exact peak memory, client transfer/rendition metrics, model/dataset hashes, track-level candidate metrics, benchmark confidence intervals and complete stage-level instrumentation remain to be implemented. Do not declare G0 complete from this first runner. The runner now uses canonical_taxon.accepted_id only when explicit mapping provenance and local taxonomy/name verification establish identity. Legacy accepted_taxon_id values remain available to existing code but are not treated as verified identity for benchmark scoring. Validate coverage against actual classifier classes before interpreting scores. The generic labeled-manifest adapter has not been validated on an independently annotated holdout; a separate local development runner has exercised the installed models and burst engine.

## RAW preview primitives

`conversion.capture_time.parse_capture_time` parses EXIF date/subseconds/offset separately, preserving unknown timezone and precision. `conversion.preview.extract_embedded_preview` uses rawpy's thumbnail interface, without calling postprocess, and exposes a separate preview pixel coordinate space. It accepts a caller-authorized local path only; do not expose this helper as an HTTP path API. Camera preview orientation is not a proof of alignment with an edited Lightroom rendition or the demosaiced original. Missing/invalid preview raises a typed error, allowing a later representation provider to request full-quality fallback.

The precision-aware metadata is now integrated in ExtractedMetadata and ConvertedImage without altering the legacy captured_at value. RepresentationProvider accepts resolved bytes, supports embedded or supplied previews and explicit full-quality escalation, and rejects unedited RAW pixels for edited asset identities. Coordinate spaces are intentionally distinct; cross-representation transforms, independently verified source/representation binding and broader format coverage remain outstanding. The batch contract now supports bounded representation uploads and explicit fallback. The preview tests use a fake rawpy reader with genuine JPEG/bitmap data; they do not validate rawpy itself.

## Checks

```sh
.venv/bin/pytest --no-cov tests/unit/benchmarking tests/unit/conversion/test_preview_and_capture_time.py -q
.venv/bin/pytest --no-cov tests/unit/conversion/test_sequence_metadata.py tests/unit/conversion/test_representations.py tests/unit/taxonomy/test_canonical_taxon.py tests/unit/species_classifier/test_classifier.py tests/unit/logit_conditioning/test_logit_conditioner.py -q
make lint
make test-fast
```

Run the full integration suite once assets are available. Do not use bare make or make clean on a provisioned repository.


## Compare the experimental burst engine against independent processing

The same manifest supports both modes. For every frame with a supplied camera
preview, add preview_path and preview_subjects. Annotate the actual decoded
preview pixels separately from the full-quality pixels. Track IDs and accepted
taxon IDs must agree between representations; include all the same subjects.
Do not derive truth by running the candidate classifier. For this harness,
previews that crop away annotated subjects are not eligible for preview scoring;
omit the preview and use full-quality fallback instead. This restriction limits
the coverage of the current benchmark and must be considered when selecting
fixtures. Record explicit negative frames, small and distant animals, overlap,
scene changes, re-entry, mixed species and difficult RAW formats.

Add genuine camera_id, session_id, optional burst_id, captured_at and
fractional_digits metadata. Do not generate these hints from truth encounter
IDs. Provide gps as a [latitude, longitude] pair if known, or gps_absent=true
only if absence has been independently established in the source metadata.
Otherwise the candidate requests full-quality data. For the reference mode,
gps_absent is an assertion about the original file; the legacy endpoint does
not override existing EXIF GPS with null.

Use an authorized private manifest and output directory, both outside Git.
Run development first, freeze thresholds and acceptance tolerances before
holdout. Use the same manifest and source revision for both modes:

```sh
mkdir -p "$WILD_CATALOG_BENCHMARK_DIR"
.venv/bin/python scripts/benchmark_bursts.py --manifest "$WILD_CATALOG_BURST_MANIFEST" --split development --validate-only --output "$WILD_CATALOG_BENCHMARK_DIR/dev-check.json"
.venv/bin/python scripts/benchmark_bursts.py --manifest "$WILD_CATALOG_BURST_MANIFEST" --split development --mode independent --repeat 3 --output "$WILD_CATALOG_BENCHMARK_DIR/dev-independent.json"
.venv/bin/python scripts/benchmark_bursts.py --manifest "$WILD_CATALOG_BURST_MANIFEST" --split development --mode burst --repeat 3 --output "$WILD_CATALOG_BENCHMARK_DIR/dev-burst.json"
```

Repeat with --split holdout and different output filenames only after the
development criteria are frozen. Validation-only checks the manifest schema and
file existence, not scientific correctness of labels or preview orientation.
Both modes record the manifest SHA-256 and a source working-tree SHA-256 in
addition to Git HEAD, so uncommitted implementation revisions are distinguishable.

The candidate uses the same BurstWindow engine as the server. It loads only
requested local files and measures accepted input bytes, full asset requests,
decode attempts, detector/classifier inputs, reused classifications, failures,
end-to-end top-1/top-k and geometry recall/precision. It also reports propagated
wrong taxa, unknown truth, false presence, mixed ground-truth tracks and
review-required objects. Both modes also report per-encounter counts/rates and
first-observed ground-truth subjects missed by detection. These counts are
diagnostics, not calibrated confidence.
Compare median wall time, operation counts, and per-encounter performance;
review all incorrect propagation cases. Both modes score uncertain predictions
as ranked hypotheses; review counts are separate from accuracy.

Scope limits: this comparison uses pre-extracted preview files and an in-process
runner rather than HTTP. Preview extraction/rendition creation, real network
transfer, upload retries, peak memory, model/dataset hashes, statistical confidence
intervals remain outstanding. New-subject metrics count first appearance per
encounter; they do not separately measure re-entry. Candidate
first-result latency is first finalized window with a successful result; reference
latency is first successful independent frame. These are different delivery
granularities. The candidate retains encoded input bytes for a bounded window;
the HTTP service uses a disk spool. Do not infer server memory or remote
end-to-end throughput from this harness. No original pre-optimization real RAW
baseline has been captured; the current independent execution is a reference,
not proof that the original revision has been measured.

The selected real RAW bird development benchmark achieved 2.39x in-process throughput with all 68 expected weak-reference labels retained. See the implementation plan for the measured results and difficult-subject findings. No independent scientific holdout or release acceptance is claimed until labeled RAW results and agreed tolerances are reviewed.
