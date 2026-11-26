# API Layer

The API layer has the following endpoints:

* `GET /health`
* `GET /openapi.json`
* `POST /identify`
* `GET /search?q=<string>`

## GET /health

The health endpoint returns a lightweight service status for deployment checks,
load balancers, and smoke tests. It does not run the image identification
pipeline or verify that ML models and spatial data have been loaded.

### Response Example

```http
HTTP/1.1 200 OK
Content-Type: application/json
```

```json
{
  "status": "ok"
}
```

## GET /openapi.json

FastAPI serves the generated OpenAPI document at `GET /openapi.json`. This
endpoint is useful for client generation, API inspection, and automated contract
checks.

### Response Reference

#### HTTP Status Codes

* **200 OK**: Returns the generated OpenAPI JSON document.

#### Response Content-Type

* `application/json`

## POST /identify

The API gateway's primary endpoint is `POST /identify`.

Send an image to be processed in one of two request shapes:

* Direct upload: send the image bytes in the request body.
* Multipart upload: send `multipart/form-data` with an `image` part and an optional `payload` part containing JSON.

Supported direct upload formats:

* Standard image formats handled by Pillow:
  * JPEG / JPG: `Content-Type: image/jpeg`
  * PNG: `Content-Type: image/png`
  * WebP: `Content-Type: image/webp`
* RAW image formats handled by `rawpy`:
  * Use `Content-Type: application/octet-stream`
  * Adobe Digital Negative (`.dng`)
  * Canon: `.cr3`, `.cr2`, `.crw`
  * DJI: `.dng`
  * Fujifilm: `.raf`
  * GoPro: `.gpr`
  * Hasselblad: `.3fr`, `.fff`
  * Kodak: `.dcr`, `.k25`, `.kdc`
  * Leaf: `.mos`
  * Nikon: `.nef`, `.nrw`
  * OM System / Olympus: `.orf`
  * Panasonic / Lumix: `.rw2`
  * Pentax: `.pef`
  * Sony: `.arw`, `.srf`, `.sr2`
  * Phase One: `.iiq`

For direct image uploads, also include:

* `x-filename` (optional): the original filename to use if the upload is not multipart. If omitted, the server will fall back to the multipart filename when available or leave it unset.
* `accept-language`: optional, language for common names
* `content-length`: required for `POST`, `PUT`, and `PATCH` requests so the upload size limiter can reject oversized requests before image parsing begins

`accept-language` accepts a language tag or comma-separated weighted list. The highest-weight tag is used when no `common_name_language` is supplied in the multipart payload. When unavailable, the scientific name is reused.

You may also send a `multipart/form-data` request containing these parts:

1. an image as above
2. an optional `payload` form field containing JSON

### Payload Size Limit Middleware

`POST /identify` is protected by an HTTP middleware that checks the request
`Content-Length` header before the request body is handed to the route handler.
This keeps oversized uploads out of the image parsing and conversion path.

The limit is configured by `WILD_CATALOG_MAX_UPLOAD_BYTES`. If the environment
variable is not set, the default is `100000000` bytes.

The middleware applies to `POST`, `PUT`, and `PATCH` requests. It does not run
for methods that normally do not carry a request body, such as `GET`.

#### Middleware Rejections

* Missing `Content-Length`: rejected as `400 Bad Request`.
* Non-numeric `Content-Length`: rejected as `400 Bad Request`.
* `Content-Length` greater than `WILD_CATALOG_MAX_UPLOAD_BYTES`: rejected as `413 Payload Too Large`.

The middleware checks only the declared `Content-Length` value. It does not
perform content negotiation or image format detection; those remain downstream
API and conversion concerns.

### JSON Request Payload Reference

The request body must be a JSON object containing information about the media upload, metadata overrides, and processing preferences.

#### Property Details

* `original_filename` (string, required): The exact name of the uploaded file.
* `exif_override` (object, optional): Metadata values to supplement or replace the file's original data.
  * `gps_coordinates` (object or string, optional): Prefer an object with `latitude` and `longitude` numbers. String values may use decimal degrees or degrees/minutes/seconds. A comma between latitude and longitude is optional when the two coordinates can be separated by whitespace and/or cardinal directions.
  * `captured_at` (string, optional): The date and time the photo was taken in ISO 8601 format.
* `return_detected_images` (boolean, optional): Set to `true` to include cropped images of detected subjects in the response. Defaults to `false`.
* `common_name_language` (string, optional): Locale code for returned common names. Defaults to `en-US`.

---

### JSON Schema

```json
{
  "\$schema": "https://json-schema.org",
  "title": "MediaUploadPayload",
  "type": "object",
  "properties": {
    "original_filename": {
      "type": "string"
    },
    "exif_override": {
      "type": "object",
      "properties": {
        "gps_coordinates": {
          "oneOf": [
            {
              "type": "object",
              "properties": {
                "latitude": {
                  "type": "number"
                },
                "longitude": {
                  "type": "number"
                }
              },
              "required": ["latitude", "longitude"]
            },
            {
              "type": "string",
              "examples": [
                "37.7749,-122.4194",
                "37.7749 -122.4194",
                "37°46'29.6\"N 122°25'9.8\"W"
              ]
            }
          ]
        },
        "captured_at": {
          "type": "string",
          "format": "date-time"
        }
      },
      "required": ["gps_coordinates", "captured_at"]
    },
    "return_detected_images": {
      "type": "boolean",
      "default": false
    },
    "common_name_language": {
      "type": "string",
      "default": "en-US"
    }
  },
  "required": ["original_filename"]
}
```

Note: the JSON schema above mirrors the example payload shape used in the OpenAPI document. In practice, `original_filename` is required when the JSON payload is provided, but direct uploads can also supply the filename through `x-filename` or multipart filename metadata.

---

### Request Example

```json
{
  "original_filename": "dsc_0432.jpg",
  "exif_override": {
    "gps_coordinates": {
      "latitude": 37.7749,
      "longitude": -122.4194
    },
    "captured_at": "2026-06-02T05:39:00Z"
  },
  "return_detected_images": true,
  "common_name_language": "es-MX"
}
```

### Response Reference

#### HTTP Status Codes
*   **200 OK**: Processing completed successfully. Returns data according to the request configuration.

#### Response Content-Type Behavior
* If `return_detected_images` is `true`: the API returns `multipart/mixed` when the client's `Accept` header allows it. The first part is always the JSON payload, followed by cropped JPEG image parts when available.
* If `return_detected_images` is `false`: the API honors the client's `Accept` header.
  * `application/json`: Returns only the JSON payload. This is the default when `Accept` is absent.
  * `multipart/mixed`: Returns a multipart package containing only the JSON payload part.

---

### Response Property Details (JSON Payload)

The root response payload is a JSON object.

* `gps_coordinates` (object or null): Decimal latitude and longitude used for the request, after applying any EXIF override. This is `null` when coordinates are unknown.
  * `latitude` (number): Decimal latitude.
  * `longitude` (number): Decimal longitude.
* `results` (array): Zero or more detected object structures.
* `results[].bounding_box` (object): Coordinates for the exact entity boundary in the original image.
  * `xmin`, `ymin`, `xmax`, `ymax`, `height`, `width` (integer): Pixel coordinates and dimensions.
* `results[].bounding_box_with_margin` (object): Coordinates for the boundary after margin padding is applied.
  * `xmin`, `ymin`, `xmax`, `ymax`, `height`, `width` (integer): Pixel coordinates and dimensions.
* `results[].predictions` (array): Classification hypotheses for the bounding box.
  * `confidence` (number): Prediction score from `0.0` to `1.0`.
  * `is_present` (boolean): Indicates whether the prediction is considered present.
  * `taxonomy` (array of strings): Scientific taxonomic lineage ordered from highest rank to lowest rank.
  * `taxonomy_rank_names` (array of strings): Taxonomic rank names matching the taxonomy array.
  * `taxonomy_common_names` (array of strings): Localized common names matching the taxonomy ranks.

---

### Response Example: `application/json`

```json
{
  "gps_coordinates": {
    "latitude": 37.7749,
    "longitude": -122.4194
  },
  "results": [
    {
      "bounding_box": {
        "xmin": 120,
        "ymin": 340,
        "xmax": 450,
        "ymax": 680,
        "width": 330,
        "height": 340
      },
      "bounding_box_with_margin": {
        "xmin": 100,
        "ymin": 320,
        "xmax": 470,
        "ymax": 700,
        "width": 370,
        "height": 380
      },
      "predictions": [
        {
          "confidence": 0.982,
          "is_present": true,
          "taxonomy": [
            "Animalia",
            "Chordata",
            "Aves",
            "Passeriformes",
            "Corvidae",
            "Cyanocitta",
            "Cyanocitta cristata"
          ],
          "taxonomy_rank_names": [
            "kingdom",
            "phylum",
            "class",
            "order",
            "family",
            "genus",
            "species"
          ],
          "taxonomy_common_names": [
            "Animals",
            "Chordates",
            "Birds",
            "Perching Birds",
            "Crows and Jays",
            "Blue Jays",
            "Blue Jay"
          ]
        },
        {
          "confidence": 0.015,
          "is_present": true,
          "taxonomy": [
            "Animalia",
            "Chordata",
            "Aves",
            "Passeriformes",
            "Mimidae",
            "Mimus",
            "Mimus polyglottos"
          ],
          "taxonomy_rank_names": [
            "kingdom",
            "phylum",
            "class",
            "order",
            "family",
            "genus",
            "species"
          ],
          "taxonomy_common_names": [
            "Animals",
            "Chordates",
            "Birds",
            "Perching Birds",
            "Mockingbirds and Thrashers",
            "Northern Mockingbirds",
            "Northern Mockingbird"
          ]
        }
      ]
    }
  ]
}
```

---

### Response Example: `multipart/mixed`

```http
HTTP/1.1 200 OK
Content-Type: multipart/mixed; boundary=detection_boundary

--detection_boundary
Content-Type: application/json

{
  "gps_coordinates": {
    "latitude": 37.7749,
    "longitude": -122.4194
  },
  "results": [
    {
      "bounding_box": {
        "xmin": 120,
        "ymin": 340,
        "xmax": 450,
        "ymax": 680,
        "width": 330,
        "height": 340
      },
      "bounding_box_with_margin": {
        "xmin": 100,
        "ymin": 320,
        "xmax": 470,
        "ymax": 700,
        "width": 370,
        "height": 380
      },
      "predictions": [
        {
          "confidence": 0.982,
          "is_present": true,
          "taxonomy": [
            "Animalia",
            "Chordata",
            "Aves",
            "Passeriformes",
            "Corvidae",
            "Cyanocitta",
            "Cyanocitta cristata"
          ],
          "taxonomy_rank_names": [
            "kingdom",
            "phylum",
            "class",
            "order",
            "family",
            "genus",
            "species"
          ],
          "taxonomy_common_names": [
            "Animals",
            "Chordates",
            "Birds",
            "Perching Birds",
            "Crows and Jays",
            "Blue Jays",
            "Blue Jay"
          ]
        },
        {
          "confidence": 0.015,
          "is_present": true,
          "taxonomy": [
            "Animalia",
            "Chordata",
            "Aves",
            "Passeriformes",
            "Mimidae",
            "Mimus",
            "Mimus polyglottos"
          ],
          "taxonomy_rank_names": [
            "kingdom",
            "phylum",
            "class",
            "order",
            "family",
            "genus",
            "species"
          ],
          "taxonomy_common_names": [
            "Animals",
            "Chordates",
            "Birds",
            "Perching Birds",
            "Mockingbirds and Thrashers",
            "Northern Mockingbirds",
            "Northern Mockingbird"
          ]
        }
      ]
    }
  ]
}
--detection_boundary
Content-Type: image/jpeg
Content-Disposition: attachment; filename="detection_1.jpg"

[... Binary JPEG Data for the Crop with Margin ...]
--detection_boundary--
```

___Note:___ The JSON responses above were pretty-printed. Whitespace may be omitted in the actual HTTP response. 


## GET /search

This endpoint searches the taxonomy data. Results are limited to the top 20
matches.

### Query String Parameters

| Name           | Required? |             | Description                     |
|----------------|-----------|-------------|---------------------------------|
| query, q       | Required  | string      | The string to find              |
| field, f       | Optional  | string enum | `common` or `scientific`        |
| latitude, lat  | Optional  | float       | GPS latitude to filter results  |
| longitude, lng | Optional  | float       | GPS longitude to filter results |

* Specify either `query` or `q`, not both. 
* Specify either `field` or `f`, not both.
* Specify either `latitude` or `lat`, not both.
* Specify either `longitude` or `lng`, not both.
* Supplying both aliases for the same parameter returns `400 Bad Request`.
* Sending a latitude without a longitude or a longitude without a latitude returns `400 Bad Request`.

### Headers

| Name            | Required? | Description                                           |
|-----------------|-----------|-------------------------------------------------------|
| accept-language | Optional  | Common-name search and response language preferences. |

`accept-language` accepts a language tag or comma-separated weighted list. When
it is not set, the API uses `en-US`. Scientific-name searching is unaffected by
the language header.

### Examples

`/search?query=osprey` searches common names and scientific names for the string `osprey`.

`/search?query=osprey&field=common` searches only common names for the string `osprey`.

`/search?q=Corvidae&field=scientific` searches scientific names for `corvidae`

`/search?q=cormorant` with `Accept-Language: es-MX, en-US;q=0.8` searches
Spanish and English common names, plus scientific names.

`/search?q=cormorant&lat=37.7749&lng=-122.4194` searches for cormorants around San Francisco. Results are filtered by known range presence at the exact coordinate; taxa that are not present near the coordinates are not returned.

### Response Example

```json
{
  "total_items": 2,
  "items": [
    {
      "taxonomy": [
        "Animalia",
        "Chordata",
        "Aves",
        "Passeriformes",
        "Mimidae",
        "Mimus",
        "Mimus polyglottos"
      ],
      "taxonomy_rank_names": [
        "kingdom",
        "phylum",
        "class",
        "order",
        "family",
        "genus",
        "species"
      ],
      "taxonomy_common_names": [
        "Animals",
        "Chordates",
        "Birds",
        "Perching Birds",
        "Mockingbirds and Thrashers",
        "Northern Mockingbirds",
        "Northern Mockingbird"
      ]
    },
    {
      "taxonomy": [
        "Animalia",
        "Chordata",
        "Aves",
        "Passeriformes",
        "Corvidae",
        "Cyanocitta",
        "Cyanocitta cristata"
      ],
      "taxonomy_rank_names": [
        "kingdom",
        "phylum",
        "class",
        "order",
        "family",
        "genus",
        "species"
      ],
      "taxonomy_common_names": [
        "Animals",
        "Chordates",
        "Birds",
        "Perching Birds",
        "Crows and Jays",
        "Blue Jays",
        "Blue Jay"
      ]
    }
  ]
}
```

## Versioned batch identification API (WC-F041 and experimental WC-F001)

The new API is additive; POST /identify remains unchanged. No client filesystem
is required. A manifest declares stable frame/source/develop IDs and one full
representation plus an optional preview per frame. Independent mode requests only
full representations, in windows of four frames by default. Explicitly select
execution_mode=burst for the experimental preview-first sequence engine.
Burst windows default to 16 frames; track evidence is isolated per window.

| Endpoint | Behavior |
| --- | --- |
| POST /v1/batches | Create a session; returns batch_id, batch_token and requested representations |
| PUT /v1/batches/{batch_id}/frames/{frame_id}/representations/{representation_id} | Upload requested bytes, optionally check manifest size and SHA-256 |
| POST /v1/batches/{batch_id}/frames/{frame_id}/representations/{representation_id}/unavailable | Report that a requested representation cannot be supplied |
| POST /v1/batches/{batch_id}/advance | Execute the current window when all requested inputs are resolved; return cumulative results and next requests |
| DELETE /v1/batches/{batch_id} | Release session and temporary files |

Send the X-Batch-Token header with every operation after creation. The token is
separate from the URL ID. Treat it as a bearer secret, use TLS for remote
connections, and do not log or share the creation response. This is a
single-worker in-process session API, not a durable asynchronous job system:
sessions expire after 15 idle minutes and are lost on restart. The service should
be deployed behind the existing trusted-network/access controls; session tokens
are not general user authentication. Current defaults: 256 frames per manifest,
eight concurrent sessions, 32 GB cumulative accepted bytes per session, existing
per-upload byte/pixel limits, 1 MiB declared manifest limit. Asset uploads are
also checked by actual bytes, and processed uploads are removed from temporary
storage. An unavailable input yields failed rather than no_detection.

Result order matches manifest order, even if uploads arrive out of order.
need_input with an empty requested array means the current window is ready for
advance. Completed results are stable across repeated advance calls; identical
asset retries are idempotent, conflicting retries are rejected. Coordinate
space and normalized dimensions identify the actual image analyzed, not an
assumed original RAW or edited crop coordinate system. Taxonomy hypotheses
include a canonical namespace and taxon ID when verified, or null when unresolved.
Each hypothesis includes taxonomy, taxonomy_rank_names, common_names and
is_present (the existing classifier's geographic presence flag, not proof
of current-frame species presence).
The result is uncertain if detected objects lack a verified top hypothesis.

For interactive clients, the manifest may set `include_review_images: true`
(default false). Once the entire batch is finalized, an authenticated
`GET /v1/batches/{batch_id}/frames/{frame_id}/objects/{object_index}/review-image`
returns a JPEG crop of the detected bounding box in the exact analyzed
representation. Object indices are one-based. The response includes
`X-Frame-ID`, `X-Object-Index`, `X-Coordinate-Space`, and
`X-Bounding-Box` (JSON array) headers and `Cache-Control: no-store`.
No original metadata is embedded in the JPEG. Crops are capped at 1024 pixels
per side and 512 KiB each, with a 64 MiB / 2048-image limit per session.
Unavailable or budget-exhausted images return 404; an unfinished batch returns
409. Review image requests do not run detection or classification again.
The images are released on session deletion or expiration. A client must keep
the token-authenticated session alive until review completes.


Example manifest:

```json
{
  "schema_version": 1,
  "execution_mode": "independent",
  "frames": [
    {
      "frame_id": "frame-001",
      "source_id": "photo-001",
      "captured_at": "2026-11-24T07:15:00.123-06:00",
      "fractional_digits": 3,
      "representations": [
        {
          "representation_id": "full",
          "role": "full",
          "filename": "DSC00001.ARW"
        }
      ]
    }
  ]
}
```

### Experimental burst mode

Set execution_mode to burst. For each frame, declare a preview representation
(e.g. a camera-embedded JPEG extracted locally without RAW demosaic) and a full
representation (the original RAW or a matching edited rendition). Supply the
client's session identifier, precise capture metadata, and GPS coordinates or
gps_absent=true when absence is known. Camera identity is optional; a change in
supplied camera IDs splits the group. Both batch execution modes use the metadata
in the manifest, not source EXIF, for identification and grouping. Unknown GPS
remains unknown and triggers full-quality fallback in burst mode. Pixel decoders
may still interpret orientation metadata to render the image correctly.
The preview must represent the declared source/develop identity; the server
cannot independently verify that a client supplied an authentic matching preview.

Follow the requested array after each response, uploading only requested
representations or declaring them unavailable. Call advance whenever requested
is empty, including on creation; it can discover new full-quality requests.
Continue until status=completed. Uploads of the same representation and digest
are idempotent, including after processing. Preview and full representation IDs
are distinct; geometry is always expressed in the coordinate space actually
analyzed, with no assumed mapping to original RAW coordinates.

Each response contains cumulative results. Results in provisional_frame_ids
may change review status while the current window is open. Replace earlier
provisional records with the latest returned results rather than append-only
merging. Never write final species keywords from provisional records.
Track IDs are scoped to the batch and window. An object includes
identification_provenance (direct or propagated), evidence_frame_ids,
review_required, geometry_clipped and any conflict_evidence_frame_ids. Minor
preview rounding overflow (up to two pixels) is clipped; larger overflow
requires full-quality analysis. Clipping never establishes a cross-image transform. Direct conflicting
observations can flag previously emitted members of a track for review.
The optional review_track_id identifies a geometry- and appearance-verified
subject independently of the predicted taxon, including consecutive RAW
fallbacks. It is scoped to a window and a consistent representation type;
missing observations, ambiguous associations and group boundaries break it.
It permits explicit human identification or rejection of the track, not
automatic classification reuse. RAW fallback predictions remain direct.

For review-image batches only, review_group_id additionally identifies related
image regions across processing windows. This is a human-review candidate, not
a claim of verified animal identity. Low-confidence and overlapping detector
boxes are retained; they can be reviewed together, including duplicate boxes
within one frame. Scene, sequence, adjacent capture gaps (3 seconds), and encounter span
(120 seconds) still limit grouping. Compatible preview/full renditions may
share a candidate region when aspect ratio and develop identity agree; each
crop retains its original coordinate space. Region candidates expire after
three frame intervals without a match. Grouping itself never changes
classifier inputs, predictions, or geometry. Frame results expose
review_group_boundary and detector confidence for diagnostics.

Optional burst_min_detection_confidence and burst_min_crop_detail fields
default to zero (disabled). The detail score measures local spatial gradients
after downsampling and smoothing, not a probability of animal presence.
A rejected preview candidate requests full-quality reanalysis before any
definitive filtering. Invalid or unscorable crop geometry is not rejected by
the detail filter. Full-quality results count suppressed_low_confidence and
suppressed_low_detail separately (confidence is evaluated first), and
suppressed_detections is their sum. A fully filtered frame has no_detection,
not a confirmed negative identification. Both thresholds can reduce recall
and are experimental. Independent and single-image behavior is unchanged.

Burst operation_counts report cumulative unique accepted upload bytes, preview
and full decode attempts (including reduced_preview_decodes as a subset of
preview_decode_attempts), detector and classifier input attempts, reused
classifier inputs for accepted preview results, and fallback frame count.
These are application adapter counters, not hardware model-forward counters.
Duplicate/rejected uploads are excluded from received_bytes; actual network
traffic may be larger. JPEG planning uses decoder-level scaling; inference
uses the native preview resolution. No decoded images are cached across calls.
After two consecutive preview escalations, subsequent frames in that group
request full-quality analysis directly. A new group resets this safeguard.

Independent mode remains available as the reference and force-independent
fallback. Burst mode is opt-in and experimental. Selected real RAW bird
sequences showed meaningful in-process speedup; independent labeled recall,
taxonomic accuracy and remote throughput validation remain outstanding. There is no guarantee of
speedup or unchanged detection recall; detection runs on each analyzed frame,
and difficult previews can require full-quality reanalysis. No filesystem
co-location, persistent job storage or Lightroom catalog writes are assumed.
