# Detection Processing Pipeline

The detection processing pipeline accepts one deduplicated wildlife detection and the normalized image, crops the image around the detection, classifies the crop, and returns one identified object structure for the identify response.

The current implementation wires image cropping and Birder-backed species classification into this pipeline. The API dependency layer passes the same device selected for wildlife detection into the species classifier.

## Sequence reuse boundary

The per-detection classifier continues to own crop, direct prediction,
geographic conditioning, taxonomy enrichment and common-name normalization.
The burst engine decides whether this operation can be skipped; it does not
modify the underlying classifier or multiply confidence across frames.

Canonical taxon identity is distinct from the legacy model class/range ID.
Only verified canonical identity, sufficient confidence/margin, compatible
GPS/language/develop/pixel context and a conservative association with the
direct evidence anchor can authorize reuse. Fresh contradictory evidence
requires review. Every output box remains a detection from its own frame.
The geographic context can match across different GPS coordinates only when
both resolve to the same effective set of present taxa. Direct preview
classification uses that exact immutable snapshot for conditioning, including
empty sets. If unavailable, exact GPS comparison remains the fallback.
Existing geographic cache semantics are unchanged. No confidence or appearance
thresholds were relaxed. These criteria remain provisional pending independent
labeled RAW validation.
