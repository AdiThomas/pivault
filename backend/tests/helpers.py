import base64
import io
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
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


def put_file(
    client: TestClient,
    headers: dict[str, str],
    name: str = "notes.txt",
    data: bytes | None = None,
    mime: str = "text/plain",
    **form: str,
) -> dict[str, Any]:
    """Upload through the plain multipart endpoint; random content unless given."""
    r = client.post(
        "/api/assets",
        headers=headers,
        files={"file": (name, data if data is not None else os.urandom(64), mime)},
        data=form,
    )
    assert r.status_code == 201, r.text
    return r.json()["asset"]


def put_photo(
    client: TestClient,
    headers: dict[str, str],
    name: str = "p.jpg",
    exif_date: str = "2025:07:14 18:30:00",
    gps: bool = True,
    **form: str,
) -> dict[str, Any]:
    color = tuple(os.urandom(3))
    data = jpeg_bytes(color=color, size=(64, 48), exif_date=exif_date, gps=gps)
    return put_file(client, headers, name, data, "image/jpeg", **form)


def tus_meta(**pairs: str) -> str:
    return ",".join(f"{k} {base64.b64encode(v.encode()).decode()}" for k, v in pairs.items())
