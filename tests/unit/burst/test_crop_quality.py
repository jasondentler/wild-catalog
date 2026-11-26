"""Focus scoring preserves local detail and suppresses high-frequency noise."""
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from wild_catalog.burst.crop_quality import crop_detail
from wild_catalog.core.types import BoundingBox


def test_sharp_local_detail_survives_blurred_background():
    box = BoundingBox(0, 0, 512, 512)
    with Image.new("L", (512, 512), 100) as sharp:
        draw = ImageDraw.Draw(sharp)
        for x in range(16, 112, 8):
            draw.rectangle((x, 16, x + 3, 112), fill=230)
        with sharp.filter(ImageFilter.GaussianBlur(16)) as blurred:
            focused = crop_detail(sharp, box)
            unfocused = crop_detail(blurred, box)
    assert focused is not None and unfocused is not None
    assert focused > 3 * unfocused


def test_invalid_and_tiny_boxes_are_unscored():
    with Image.new("RGB", (256, 256)) as image:
        assert crop_detail(image, BoundingBox(-1, 0, 128, 128)) is None
        assert crop_detail(image, BoundingBox(0, 0, 64, 64)) is None


def test_raw_noise_does_not_dominate_focus_score():
    rng = np.random.default_rng(42)
    values = np.clip(rng.normal(128, 18, (1024, 1024)), 0, 255).astype(np.uint8)
    box = BoundingBox(0, 0, 1024, 1024)
    with Image.fromarray(values) as noisy, Image.new("L", (1024, 1024), 40) as sharp:
        draw = ImageDraw.Draw(sharp)
        for x in range(0, 1024, 32):
            draw.rectangle((x, 0, x + 15, 1023), fill=220)
        noisy_score = crop_detail(noisy, box)
        sharp_score = crop_detail(sharp, box)
    assert noisy_score is not None and sharp_score is not None
    assert sharp_score > 3 * noisy_score
