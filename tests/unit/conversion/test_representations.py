from io import BytesIO
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PIL import Image

from wild_catalog.conversion.preview import EmbeddedPreview, PreviewUnavailableError
from wild_catalog.conversion.representations import ImageAsset, RepresentationProvider
from wild_catalog.core.errors import PayloadTooLargeError
from wild_catalog.core.settings import Settings


def _asset(*, develop_id=None, filename="bird.ARW", content=b"raw"):
    return ImageAsset("source-1", "repr-1", filename, content, develop_id)


def test_embedded_preview_does_not_call_full_converter():
    conversion = Mock()
    paths = []

    def extract(path, **kwargs):
        assert path.read_bytes() == b"raw"
        paths.append(path)
        return EmbeddedPreview(Image.new("RGB", (160, 100)), False)

    provider = RepresentationProvider(Settings(), conversion=conversion, preview_extractor=extract)
    result = provider.embedded_preview(_asset(), min_short_side=50)
    assert result.dimensions == (160, 100)
    assert result.coordinate_space == "repr-1:embedded_preview"
    assert not paths[0].exists()
    conversion.process_and_extract_metadata.assert_not_called()
    result.image.close()


def test_unavailable_preview_requires_explicit_full_quality_escalation():
    conversion = Mock()
    conversion.process_and_extract_metadata.return_value = SimpleNamespace(
        image=Image.new("RGB", (400, 300)),
    )
    extractor = Mock(side_effect=PreviewUnavailableError("missing"))
    provider = RepresentationProvider(
        Settings(), conversion=conversion, preview_extractor=extractor,
    )
    with pytest.raises(PreviewUnavailableError):
        provider.embedded_preview(_asset())
    conversion.process_and_extract_metadata.assert_not_called()
    full = provider.full_quality(_asset())
    assert full.coordinate_space == "repr-1:full_quality"
    assert full.dimensions == (400, 300)
    conversion.process_and_extract_metadata.assert_called_once()
    full.image.close()


def test_edited_raw_requires_rendition():
    conversion = Mock()
    extractor = Mock()
    provider = RepresentationProvider(
        Settings(), conversion=conversion, preview_extractor=extractor,
    )
    with pytest.raises(PreviewUnavailableError, match="Edited"):
        provider.embedded_preview(_asset(develop_id="edit-2"))
    with pytest.raises(PreviewUnavailableError, match="Edited"):
        provider.full_quality(_asset(develop_id="edit-2"))
    conversion.process_and_extract_metadata.assert_not_called()
    extractor.assert_not_called()


def test_supplied_preview_can_preserve_develop_identity():
    conversion = Mock()
    conversion.process_and_extract_metadata.return_value = SimpleNamespace(
        image=Image.new("RGB", (120, 80)),
    )
    provider = RepresentationProvider(Settings(), conversion=conversion)
    preview = provider.supplied_preview(
        _asset(develop_id="edit-2", filename="render.jpg", content=b"\xff\xd8\xff"),
    )
    assert preview.develop_id == "edit-2"
    assert preview.coordinate_space == "repr-1:supplied_preview"
    preview.image.close()


def test_small_preview_and_byte_limit():
    image = Image.new("RGB", (10, 10))
    extractor = Mock(return_value=EmbeddedPreview(image, False))
    conversion = Mock()
    provider = RepresentationProvider(
        Settings(max_upload_bytes=3), conversion=conversion, preview_extractor=extractor,
    )
    with pytest.raises(PreviewUnavailableError, match="small"):
        provider.embedded_preview(_asset(), min_short_side=11)
    with pytest.raises(PayloadTooLargeError):
        provider.full_quality(_asset(content=b"large"))
    conversion.process_and_extract_metadata.assert_not_called()

def test_jpeg_planning_decodes_at_reduced_scale_and_preserves_original_orientation():
    with Image.new("RGB", (4096, 2048), "gray") as image, BytesIO() as stream:
        exif = image.getexif()
        exif[274] = 6
        image.save(stream, "JPEG", exif=exif)
        content = stream.getvalue()
    provider = RepresentationProvider(Settings())
    asset = _asset(filename="preview.jpg", content=content)
    planning = provider.jpeg_planning_preview(asset)
    try:
        assert planning.original_dimensions == (2048, 4096)
        assert planning.reduced
        assert planning.image.size == (256, 512)
    finally:
        planning.image.close()


def test_jpeg_planning_checks_original_pixel_limit_before_scaling():
    with Image.new("RGB", (1024, 1024)) as image, BytesIO() as stream:
        image.save(stream, "JPEG")
        content = stream.getvalue()
    provider = RepresentationProvider(Settings(max_image_pixels=65536))
    with pytest.raises(PreviewUnavailableError, match="pixel"):
        provider.jpeg_planning_preview(_asset(filename="preview.jpg", content=content))


def test_jpeg_planning_rejects_invalid_and_non_jpeg_input():
    provider = RepresentationProvider(Settings())
    for content in (b"not jpeg", b"\xff\xd8\xff"):
        with pytest.raises(PreviewUnavailableError):
            provider.jpeg_planning_preview(_asset(filename="preview.jpg", content=content))
