# Feature requirements index

One specification per permanent wishlist feature ID. All documents are proposed requirements, not implementation status. Each identifies hard dependencies (or none), scope, implementation boundaries and acceptance criteria. Cross-cutting constraints WC-C001–WC-C004 are defined in [the wishlist](../wishlist.md). Conditional dependencies gate only the corresponding sub-capability, never the entire unrelated feature. Optional enhancements are not hard dependencies.

## Current implementation target

[Implementation plan: current codebase to WC-F001](implementation-plan-WC-F001.md)

The five hard prerequisites for WC-F001 are WC-F002, WC-F013, WC-F018, WC-F041 and WC-F048, limited to minimum scopes specified in [WC-F001](WC-F001.md) and the wishlist. The graph in the wishlist is authoritative for this target. Local-file transport is optional; separate-machine deployment remains mandatory. The requirements documents for later features define additional feature-specific gates, not additional prerequisites for WC-F001.

## Lead features

| Feature | Specification |
| --- | --- |
| WC-F001 | [Burst-aware wildlife identification](WC-F001.md) |
| WC-F002 | [RAW-first preview and adaptive decoding](WC-F002.md) |
| WC-F003 | [Verified local-file transport](WC-F003.md) |

## Identification accuracy and scientific reliability

| Feature | Specification |
| --- | --- |
| WC-F004 | [Seasonal occurrence and date-aware priors](WC-F004.md) |
| WC-F005 | [Specialist classifier ensembles](WC-F005.md) |
| WC-F006 | [Multi-scale wildlife detection](WC-F006.md) |
| WC-F007 | [Nested subject detection](WC-F007.md) |
| WC-F008 | [Hierarchical confidence fallback](WC-F008.md) |
| WC-F009 | [Open-set unknown-species detection](WC-F009.md) |
| WC-F010 | [Geographic range uncertainty and rare species handling](WC-F010.md) |
| WC-F011 | [Explainable predictions](WC-F011.md) |
| WC-F012 | [Confidence calibration](WC-F012.md) |
| WC-F013 | [Stable taxonomic identifiers](WC-F013.md) |
| WC-F014 | [Model and dataset provenance](WC-F014.md) |
| WC-F015 | [User correction feedback](WC-F015.md) |
| WC-F016 | [Active learning](WC-F016.md) |
| WC-F017 | [Visual embeddings and similarity](WC-F017.md) |
| WC-F018 | [Scientific benchmarking framework](WC-F018.md) |

## Biological intelligence

| Feature | Specification |
| --- | --- |
| WC-F019 | [Sex identification](WC-F019.md) |
| WC-F020 | [Age and life-stage identification](WC-F020.md) |
| WC-F021 | [Plumage and morphology](WC-F021.md) |
| WC-F022 | [Behavior recognition](WC-F022.md) |
| WC-F023 | [Interspecies relationship recognition](WC-F023.md) |
| WC-F024 | [Population counting](WC-F024.md) |
| WC-F025 | [Hybrid identification](WC-F025.md) |
| WC-F026 | [Subspecies identification](WC-F026.md) |

## Ecological and conservation enrichment

| Feature | Specification |
| --- | --- |
| WC-F027 | [Conservation status enrichment](WC-F027.md) |
| WC-F028 | [Regional native status](WC-F028.md) |
| WC-F029 | [Habitat classification](WC-F029.md) |
| WC-F030 | [Migration and residency classification](WC-F030.md) |
| WC-F031 | [Captivity detection](WC-F031.md) |
| WC-F032 | [Ecological relationship enrichment](WC-F032.md) |
| WC-F033 | [Taxonomic cross-references](WC-F033.md) |
| WC-F034 | [Sensitive-species location protection](WC-F034.md) |

## Photographic intelligence

| Feature | Specification |
| --- | --- |
| WC-F035 | [Anatomical landmark detection](WC-F035.md) |
| WC-F036 | [Subject-specific sharpness](WC-F036.md) |
| WC-F037 | [Pose and orientation recognition](WC-F037.md) |
| WC-F038 | [Subject segmentation](WC-F038.md) |
| WC-F039 | [Wildlife-specific burst frame ranking](WC-F039.md) |

## Performance, interfaces and operations

| Feature | Specification |
| --- | --- |
| WC-F040 | [Batched model inference](WC-F040.md) |
| WC-F041 | [Batch identification API](WC-F041.md) |
| WC-F042 | [Asynchronous job API](WC-F042.md) |
| WC-F043 | [Content-addressed inference caching](WC-F043.md) |
| WC-F044 | [Configurable processing profiles](WC-F044.md) |
| WC-F045 | [Client-supplied bounding boxes](WC-F045.md) |
| WC-F046 | [Model registry](WC-F046.md) |
| WC-F047 | [Model readiness endpoint](WC-F047.md) |
| WC-F048 | [Hardware benchmarking](WC-F048.md) |
| WC-F049 | [Client SDK](WC-F049.md) |
| WC-F050 | [Identification CLI](WC-F050.md) |
| WC-F051 | [MCP server](WC-F051.md) |
| WC-F052 | [Offline operation](WC-F052.md) |
| WC-F053 | [Video identification](WC-F053.md) |
| WC-F054 | [Pipeline documentation maintenance](WC-F054.md) |

## Metadata and integrations

| Feature | Specification |
| --- | --- |
| WC-F055 | [Confidence-aware metadata generation](WC-F055.md) |
| WC-F056 | [IPTC/XMP export](WC-F056.md) |
| WC-F057 | [iNaturalist observation preparation](WC-F057.md) |
| WC-F058 | [eBird observation preparation](WC-F058.md) |
| WC-F059 | [GBIF occurrence enrichment](WC-F059.md) |
| WC-F060 | [Darwin Core export](WC-F060.md) |
| WC-F061 | [GeoJSON export](WC-F061.md) |
| WC-F062 | [Camera trap workflows](WC-F062.md) |
| WC-F063 | [Other digital asset manager integrations](WC-F063.md) |
| WC-F064 | [Crush Catalog client integration](WC-F064.md) |
