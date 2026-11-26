from io import BytesIO

import rawpy
from PIL import Image

from wild_catalog.conversion.converters.converter import Converter
from wild_catalog.conversion.exceptions import InvalidImageError


class RawConverter(Converter):
    def convert(self, file_bytes: bytes) -> Image.Image:
        try:
            # rawpy supports a binary file-like object. Avoid writing a second
            # complete RAW file just to pass already-authorized bytes to LibRaw.
            with BytesIO(file_bytes) as stream, rawpy.imread(stream) as raw:
                rgb_array = raw.postprocess(use_camera_wb=True)

            return Image.fromarray(rgb_array).convert("RGB")
        except Exception as exc:
            raise InvalidImageError("Unable to decode RAW image.") from exc
