"""Transport-neutral image access for the new burst path.

The caller supplies authorized bytes, never an arbitrary HTTP filesystem path.
Preview and full-quality geometry use distinct coordinate spaces by design.
"""

from collections.abc import Callable
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Literal

from PIL import Image, ImageOps

from wild_catalog.conversion.format_sniffing import RAW_FORMATS, ImageFormat, sniff_image_format
from wild_catalog.conversion.preview import (
    EmbeddedPreview,
    PreviewUnavailableError,
    extract_embedded_preview,
)
from wild_catalog.conversion.service import ImageConversionService, extract_metadata_from_bytes
from wild_catalog.conversion.types import ExtractedMetadata
from wild_catalog.core.errors import PayloadTooLargeError
from wild_catalog.core.settings import Settings
from wild_catalog.core.types import GpsCoordinates

RepresentationKind = Literal["embedded_preview", "supplied_preview", "full_quality"]


@dataclass(frozen=True, slots=True)
class ImageAsset:
    """Resolved bytes; source and develop IDs are opaque caller-supplied identities."""

    source_id: str
    representation_id: str
    filename: str
    content: bytes
    develop_id: str | None = None
    read_source_metadata: bool = True


@dataclass(frozen=True, slots=True)
class ImageRepresentation:
    source_id: str
    representation_id: str
    develop_id: str | None
    kind: RepresentationKind
    image: Image.Image
    gps_coordinates: GpsCoordinates | None = None

    @property
    def coordinate_space(self) -> str:
        # No implicit mapping to the original or to other renditions.
        return f"{self.representation_id}:{self.kind}"

    @property
    def dimensions(self) -> tuple[int, int]:
        return self.image.size


@dataclass(frozen=True, slots=True)
class PlanningPreview:
    """Grouping-only pixels; never used for detection or result coordinates."""

    image: Image.Image
    original_dimensions: tuple[int, int]

    @property
    def reduced(self) -> bool:
        return self.image.size != self.original_dimensions


class RepresentationProvider:
    def __init__(
        self,
        settings: Settings,
        *,
        conversion: ImageConversionService | None = None,
        preview_extractor: Callable[..., EmbeddedPreview] = extract_embedded_preview,
    ) -> None:
        self._settings = settings
        self._conversion = conversion or ImageConversionService(settings)
        self._preview_extractor = preview_extractor

    def inspect(self, asset: ImageAsset) -> ExtractedMetadata:
        """Extract metadata without decoding image pixels."""
        self._validate_asset(asset)
        return extract_metadata_from_bytes(asset.content)

    def embedded_preview(
        self, asset: ImageAsset, *, min_short_side: int = 1,
    ) -> ImageRepresentation:
        """Request a camera-generated preview. No automatic full RAW demosaic."""
        self._validate_asset(asset)
        if min_short_side < 1:
            raise ValueError("Minimum preview dimension must be positive")
        if asset.develop_id is not None:
            raise PreviewUnavailableError("Edited asset requires a matching rendition")
        image_format = sniff_image_format(asset.content, asset.filename)
        if image_format not in RAW_FORMATS:
            raise PreviewUnavailableError("Source is not a supported RAW file")
        # Stage already-authorized bytes. Never use client filenames as paths.
        with TemporaryDirectory(prefix="wildcatalog-preview-") as directory:
            path = Path(directory) / f"source.{image_format.value}"
            path.write_bytes(asset.content)
            preview = self._preview_extractor(
                path,
                max_pixels=self._settings.max_image_pixels,
                max_bytes=self._settings.max_upload_bytes,
            )
        if min(preview.image.size) < min_short_side:
            preview.image.close()
            raise PreviewUnavailableError("Embedded preview is too small")
        return self._representation(asset, preview.image, "embedded_preview")

    def supplied_preview(self, asset: ImageAsset) -> ImageRepresentation:
        """Decode a client-supplied preview; reject accidental full RAW inputs."""
        self._validate_asset(asset)
        if sniff_image_format(asset.content, asset.filename) in RAW_FORMATS:
            raise PreviewUnavailableError("A supplied preview must be a rendered image")
        return self._decode(asset, "supplied_preview")

    def jpeg_planning_preview(self, asset: ImageAsset) -> PlanningPreview:
        """Use decoder-level scaling for grouping, not full-resolution inference."""
        self._validate_asset(asset)
        if sniff_image_format(asset.content, asset.filename) != ImageFormat.JPEG:
            raise PreviewUnavailableError("Planning preview requires JPEG bytes")
        try:
            with Image.open(BytesIO(asset.content)) as source:
                if source.format != "JPEG":
                    raise PreviewUnavailableError("Invalid JPEG preview")
                width, height = source.size
                if width * height > self._settings.max_image_pixels:
                    raise PreviewUnavailableError("Preview exceeds pixel limit")
                orientation = source.getexif().get(274, 1)
                dimensions = (height, width) if orientation in (5, 6, 7, 8) else (width, height)
                # Retain enough detail for the 64px grouping descriptor, while
                # allowing libjpeg to decode at up to 1/8 resolution per axis.
                source.draft("RGB", (max(256, width // 8), max(256, height // 8)))
                with ImageOps.exif_transpose(source) as oriented:
                    return PlanningPreview(oriented.convert("RGB"), dimensions)
        except PreviewUnavailableError:
            raise
        except Exception as exc:
            raise PreviewUnavailableError("Unable to decode planning preview") from exc

    def full_quality(self, asset: ImageAsset) -> ImageRepresentation:
        """Explicit escalation to full-quality pixels using existing conversion."""
        self._validate_asset(asset)
        if (
            asset.develop_id is not None
            and sniff_image_format(asset.content, asset.filename) in RAW_FORMATS
        ):
            raise PreviewUnavailableError("Edited asset requires a matching rendition")
        return self._decode(asset, "full_quality")

    def _decode(self, asset: ImageAsset, kind: RepresentationKind) -> ImageRepresentation:
        converted = self._conversion.process_and_extract_metadata(
            BytesIO(asset.content), original_filename=asset.filename,
            read_source_metadata=asset.read_source_metadata,
        )
        return self._representation(
            asset, converted.image, kind, getattr(converted, "gps_coordinates", None),
        )

    def _validate_asset(self, asset: ImageAsset) -> None:
        if not asset.source_id or not asset.representation_id:
            raise ValueError("Source and representation IDs are required")
        if len(asset.content) > self._settings.max_upload_bytes:
            raise PayloadTooLargeError(self._settings.max_upload_bytes)

    @staticmethod
    def _representation(
        asset: ImageAsset, image: Image.Image, kind: RepresentationKind,
        gps_coordinates: GpsCoordinates | None = None,
    ) -> ImageRepresentation:
        return ImageRepresentation(
            source_id=asset.source_id,
            representation_id=asset.representation_id,
            develop_id=asset.develop_id,
            kind=kind,
            image=image,
            gps_coordinates=gps_coordinates,
        )
