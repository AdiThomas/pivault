"""Metadata extraction and thumbnails: pure functions over files, safe to run in a thread."""

import json
import subprocess
import tempfile
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from PIL import ExifTags, Image, ImageOps
from pillow_heif import register_heif_opener

register_heif_opener()  # lets Pillow open iPhone .heic files

SIZES = {"thumb": 320, "preview": 1440}


@dataclass
class MediaInfo:
    width: int | None = None
    height: int | None = None
    taken_at: datetime | None = None
    duration_s: float | None = None
    lat: float | None = None
    lon: float | None = None


def _parse_exif_date(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        # EXIF has no timezone; treat as UTC until offset tags are handled.
        return datetime.strptime(value.strip(), "%Y:%m:%d %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None


def _gps_to_float(dms, ref) -> float | None:
    try:
        deg = float(dms[0]) + float(dms[1]) / 60 + float(dms[2]) / 3600
    except (TypeError, ValueError, IndexError, ZeroDivisionError):
        return None
    return -deg if ref in ("S", "W") else deg


def image_info(path: Path) -> MediaInfo:
    with Image.open(path) as img:
        img = ImageOps.exif_transpose(img)
        info = MediaInfo(width=img.width, height=img.height)
        exif = img.getexif()
    sub = exif.get_ifd(ExifTags.IFD.Exif)
    info.taken_at = _parse_exif_date(sub.get(ExifTags.Base.DateTimeOriginal) or exif.get(306))
    gps = exif.get_ifd(ExifTags.IFD.GPSInfo)
    if gps:
        info.lat = _gps_to_float(gps.get(2), gps.get(1))
        info.lon = _gps_to_float(gps.get(4), gps.get(3))
    return info


def make_image_thumbs(src: Path, outputs: dict[str, Path]) -> None:
    with Image.open(src) as img:
        img = ImageOps.exif_transpose(img).convert("RGB")
        for size, dest in outputs.items():
            dest.parent.mkdir(parents=True, exist_ok=True)
            copy = img.copy()
            copy.thumbnail((SIZES[size], SIZES[size]), Image.Resampling.LANCZOS)
            copy.save(dest, "WEBP", quality=80, method=4)


def video_info(path: Path) -> MediaInfo:
    out = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-print_format",
            "json",
            "-show_format",
            "-show_streams",
            "-select_streams",
            "v:0",
            str(path),
        ],
        capture_output=True,
        check=True,
        text=True,
        timeout=60,
    )
    data = json.loads(out.stdout)
    stream = (data.get("streams") or [{}])[0]
    fmt = data.get("format", {})
    info = MediaInfo(width=stream.get("width"), height=stream.get("height"))
    if dur := fmt.get("duration"):
        info.duration_s = round(float(dur), 2)
    created = (fmt.get("tags") or {}).get("creation_time")
    if created:
        try:
            info.taken_at = datetime.fromisoformat(created.replace("Z", "+00:00"))
        except ValueError:
            pass
    return info


def make_video_thumbs(src: Path, outputs: dict[str, Path], duration_s: float | None) -> None:
    seek = "1" if (duration_s or 0) > 2 else "0"
    with tempfile.TemporaryDirectory() as tmp:
        poster = Path(tmp) / "poster.jpg"
        subprocess.run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-ss",
                seek,
                "-i",
                str(src),
                "-frames:v",
                "1",
                "-q:v",
                "3",
                str(poster),
            ],
            check=True,
            timeout=120,
        )
        make_image_thumbs(poster, outputs)
