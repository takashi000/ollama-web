"""Small valid media samples for attachment tests."""

import io
import wave

from PIL import Image, ImageDraw


def png_bytes() -> bytes:
    image = Image.new("RGB", (384, 384), "white")
    ImageDraw.Draw(image).rectangle((24, 24, 360, 360), fill="red")
    output = io.BytesIO()
    image.save(output, format="PNG")
    return output.getvalue()


def wav_bytes(samples: bytes = b"0123456789") -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(1)
        file.setframerate(8000)
        file.writeframes(samples)
    return output.getvalue()
