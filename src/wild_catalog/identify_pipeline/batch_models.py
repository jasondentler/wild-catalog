"""Versioned, transport-independent batch contract.

These models describe uploaded representations; they never contain server paths.
The order of frames in the manifest is the order of results.
"""

from datetime import datetime
from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from wild_catalog.identify_pipeline.prediction import Prediction

MAX_BATCH_FRAMES = 256
Identifier = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[a-zA-Z0-9][a-zA-Z0-9_.-]*$"),
]
AssetRole = Literal["preview", "full", "rendered"]
FrameStatus = Literal["identified", "no_detection", "uncertain", "failed"]


class BatchModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class BatchGPS(BatchModel):
    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)


class RepresentationSpec(BatchModel):
    representation_id: Identifier
    role: AssetRole
    filename: str = Field(min_length=1, max_length=255)
    byte_count: int | None = Field(default=None, gt=0)
    sha256: str | None = Field(default=None, pattern=r"^[0-9a-f]{64}$")
    width: int | None = Field(default=None, gt=0)
    height: int | None = Field(default=None, gt=0)

    @field_validator("filename")
    @classmethod
    def safe_filename(cls, value: str) -> str:
        if any(char in value for char in ("/", "\\", "\x00")) or value in {".", ".."}:
            raise ValueError("Filename must be a basename")
        return value

    @model_validator(mode="after")
    def check_dimensions(self) -> Self:
        if (self.width is None) != (self.height is None):
            raise ValueError("Specify both dimensions or neither")
        return self


class FrameSpec(BatchModel):
    frame_id: Identifier
    source_id: Identifier
    develop_id: Identifier | None = None
    camera_id: Identifier | None = None
    session_id: Identifier | None = None
    burst_id: Identifier | None = None
    captured_at: datetime | None = None
    fractional_digits: int | None = Field(default=None, ge=0, le=6)
    gps: BatchGPS | None = None
    gps_absent: bool = False
    common_name_language: str = Field(default="en-US", min_length=1, max_length=64)
    representations: tuple[RepresentationSpec, ...] = Field(min_length=1, max_length=3)

    @field_validator("captured_at", mode="before")
    @classmethod
    def explicit_timestamp(cls, value):
        if value is not None and not isinstance(value, (str, datetime)):
            raise ValueError("Capture timestamp must be an ISO 8601 datetime")
        return value

    @model_validator(mode="after")
    def check_representations(self) -> Self:
        roles = [item.role for item in self.representations]
        ids = [item.representation_id for item in self.representations]
        if roles.count("full") != 1 or len(set(roles)) != len(roles):
            raise ValueError(
                "One full representation and at most one of each fallback role required",
            )
        if any(
            item.role == "rendered" and not item.filename.lower().endswith((".jpg", ".jpeg"))
            for item in self.representations
        ):
            raise ValueError("Rendered fallback must be JPEG")
        if len(set(ids)) != len(ids):
            raise ValueError("Representation IDs must be unique within a frame")
        if self.gps is not None and self.gps_absent:
            raise ValueError("GPS coordinates and explicit GPS absence are mutually exclusive")
        if self.captured_at is None and self.fractional_digits is not None:
            raise ValueError("Timestamp precision requires a timestamp")
        return self

    def preview_spec(self) -> RepresentationSpec | None:
        return next((item for item in self.representations if item.role == "preview"), None)

    def rendered_spec(self) -> RepresentationSpec | None:
        return next((item for item in self.representations if item.role == "rendered"), None)

    def full_spec(self) -> RepresentationSpec:
        return next(item for item in self.representations if item.role == "full")


class BatchManifest(BatchModel):
    schema_version: Literal[1] = 1
    include_review_images: bool = False
    include_review_groups: bool = False
    compact_progress: bool = False
    archive_evidence: bool = False
    archive_run_id: Identifier | None = None
    execution_mode: Literal["independent", "burst"] = "independent"
    burst_min_detection_confidence: float = Field(default=0.0, ge=0, le=1)
    burst_min_crop_detail: float = Field(default=0.0, ge=0, le=1)
    frames: tuple[FrameSpec, ...] = Field(min_length=1, max_length=MAX_BATCH_FRAMES)

    @model_validator(mode="after")
    def check_frame_ids(self) -> Self:
        if self.execution_mode != "burst" and (
            self.burst_min_detection_confidence != 0 or self.burst_min_crop_detail != 0
        ):
            raise ValueError("Detection filters require burst mode")
        if len({item.frame_id for item in self.frames}) != len(self.frames):
            raise ValueError("Frame IDs must be unique")
        return self


class AssetRequest(BatchModel):
    frame_id: Identifier
    representation_id: Identifier
    role: AssetRole


class TaxonHypothesis(BatchModel):
    confidence: float = Field(allow_inf_nan=False)
    taxonomy: tuple[str, ...]
    common_names: tuple[str, ...]
    canonical_namespace: str | None = None
    canonical_taxon_id: int | None = None
    taxonomy_rank_names: tuple[str, ...] = ()
    is_present: bool = False

    @classmethod
    def from_prediction(cls, prediction: Prediction) -> Self:
        taxon = prediction.canonical_taxon
        return cls(
            confidence=prediction.confidence,
            taxonomy=prediction.taxonomy,
            common_names=prediction.taxonomy_common_names,
            canonical_namespace=taxon.namespace if taxon else None,
            canonical_taxon_id=taxon.accepted_id if taxon else None,
            taxonomy_rank_names=prediction.taxonomy_rank_names,
            is_present=prediction.is_present,
        )


class BatchObject(BatchModel):
    bounding_box: tuple[int, int, int, int]
    predictions: tuple[TaxonHypothesis, ...]
    geometry_provenance: Literal["detected"] = "detected"
    geometry_clipped: bool = False
    identification_provenance: Literal["direct", "propagated"] = "direct"
    track_id: str | None = None
    review_track_id: str | None = None
    review_group_id: str | None = None
    detection_confidence: float | None = None
    evidence_frame_ids: tuple[str, ...] = ()
    conflict_evidence_frame_ids: tuple[str, ...] = ()
    review_required: bool = False
    reason: str | None = None


class BatchFrameResult(BatchModel):
    frame_id: Identifier
    status: FrameStatus
    coordinate_space: str | None = None
    width: int | None = None
    height: int | None = None
    objects: tuple[BatchObject, ...] = ()
    error_code: str | None = None
    fallback_reason: str | None = None
    suppressed_detections: int = 0
    suppressed_low_confidence: int = 0
    suppressed_low_detail: int = 0
    review_group_boundary: str | None = None


class BatchOperationCounts(BatchModel):
    received_bytes: int = 0
    preview_decode_attempts: int = 0
    reduced_preview_decodes: int = 0
    full_decode_attempts: int = 0
    detector_inputs: int = 0
    classifier_inputs: int = 0
    reused_classifier_inputs: int = 0
    fallback_frames: int = 0


class BatchProgress(BatchModel):
    batch_id: str
    status: Literal["need_input", "completed"]
    requested: tuple[AssetRequest, ...] = ()
    results: tuple[BatchFrameResult, ...] = ()
    provisional_frame_ids: tuple[str, ...] = ()
    finalized_frame_count: int | None = Field(default=None, ge=0)
    operation_counts: BatchOperationCounts | None = None
