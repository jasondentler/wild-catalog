# Identify Pipeline Layer

The identify pipeline coordinates the various stages to process an image and return predictions about the wildlife species in the image.

## Stages

The pipeline has the following stages:

1. [Image Conversion](stage-image-conversion.md)
2. [Wildlife Detection](stage-wildlife-detection.md)
3. [Detection Deduplication](stage-detection-deduplication.md)
4. [Detection Processing Pipeline](detection-processing-pipeline.md)

## Pipeline Responsibility

The pipeline layer owns orchestration, not low-level decoding or HTTP concerns.

It is responsible for:

* streaming the uploaded bytes into the conversion stage
* carrying forward request metadata and overrides
* invoking downstream detection and classification work
* invoking the injected detection deduplication stage before object mapping
* invoking the injected detection processing pipeline after deduplication
* returning a structured `IdentifyResult` for the API layer to serialize

## Inputs

The pipeline starts with an `IdentifyCommand`.

That command carries:

* the original filename, when known
* the uploaded size, when known
* optional EXIF overrides
* the `return_detected_images` preference
* the desired common-name language

## Outputs

The pipeline returns an `IdentifyResult` containing:

* zero or more identified objects
* optional GPS coordinates from EXIF metadata or request override, when known
* the `return_detected_images` flag that tells the API whether cropped images should be included in the response

The current implementation has the image conversion, wildlife detection, detection deduplication, and detection processing pipeline stages wired. The API dependency layer assembles the concrete deduplicator and detection processing pipeline, then injects both into the identify pipeline constructor. The identify pipeline iterates over retained detections and invokes the detection processing pipeline once per detection. The detection processing pipeline crops each retained detection, classifies it, applies the available geographic prior, enriches taxonomy and normalizes common names.

## Design Boundary

This layer should remain free of:

* request parsing
* HTTP headers
* OpenAPI concerns
* multipart handling

That keeps the pipeline reusable from the API layer and easier to test in isolation.

## Experimental sequence execution

IdentifyPipeline.detect_pixels runs detection and deduplication without
classification. IdentifyPipeline.classify_detection runs the existing
per-detection processing on a supplied detection. identify_pixels combines
both, preserving the single-image behavior.

The bounded BurstWindow engine under burst/ groups manifest-adjacent frames,
plans from previews, selects keyframes and verifies detections on each frame.
SubjectTracker associates only current-frame observations; weak or ambiguous
evidence cannot authorize reuse. SelectiveClassifier can reuse a directly
classified anchor with a compatible context, unchanged score and explicit
evidence frame ID. New subjects are classified, uncertain previews request
full-quality analysis, and credible conflicts flag prior members for review.
The engine does not assume a preview box is an original RAW box.

The opt-in batch API orchestrates input requests, resumable escalation,
provisional results and per-window cleanup. Independent processing remains
the reference. Track state resets at window boundaries. See
[API contract](api-layer.md) and [benchmark workflow](requirements/benchmarking-WC-F001.md).
Native-resolution preview inference is preserved; only planning JPEG decode
is reduced. Minor coordinate overflow can be clipped and reported. Repeated
preview failure bypasses remaining previews in the group. Reuse may match
identical effective geographic prior sets even when coordinates differ.
The burst engine remains experimental pending independently labeled validation.
