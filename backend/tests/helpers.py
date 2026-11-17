import io
import subprocess
import tempfile
from pathlib import Path

from PIL import Image


def jpeg_bytes(
    color=(200, 80, 40), size=(1200, 800), exif_date="2025:07:14 18:30:00", gps=True
) -> bytes:
    img = Image.new("RGB", size, color)
    exif = Image.Exif()
    exif[306] = exif_date  # DateTime (fallback)
    exif.get_ifd(0x8769)[36867] = exif_date  # DateTimeOriginal
    if gps:
        exif.get_ifd(0x8825).update({1: "N", 2: (43.0, 32.0, 24.0), 3: "W", 4: (80.0, 14.0, 52.0)})
    buf = io.BytesIO()
    img.save(buf, "JPEG", exif=exif)
    return buf.getvalue()


def mp4_bytes(seconds: int = 3) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "clip.mp4"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-f",
                "lavfi",
                "-i",
                f"testsrc=duration={seconds}:size=320x240:rate=24",
                "-pix_fmt",
                "yuv420p",
                str(out),
            ],
            check=True,
        )
        return out.read_bytes()
