"""Repository paths and the small file, hash, process and logging helpers shared by every module."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
import time
from fractions import Fraction
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
from reskin import runtime
FFMPEG = runtime.Executable("ffmpeg")
FFPROBE = runtime.Executable("ffprobe")
FPS = 24
VIDEO_MIN_SECONDS = 2
DELIVERY_FPS_FILTER = f"fps={FPS}:eof_action=pass"
DELIVERY_CODEC = (
    "-fps_mode:v", "passthrough",
    "-c:v", "libx264", "-profile:v", "high", "-pix_fmt", "yuv420p", "-preset", "medium", "-crf", "22",
    "-c:a", "aac", "-profile:a", "aac_low", "-ar", "44100", "-ac", "2", "-b:a", "192k",
    "-movflags", "+faststart",
)
_DIGESTS: dict[tuple, str] = {}


def desktop() -> Path:
    """The user's Desktop folder, honouring OneDrive/folder redirection."""
    try:
        import ctypes
        buffer = ctypes.create_unicode_buffer(260)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x10, None, 0, buffer) == 0 and buffer.value:
            return Path(buffer.value)
    except (AttributeError, OSError):
        pass
    return Path.home() / "Desktop"


def read(path: Path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write(path: Path, value) -> Path:
    """Atomic UTF-8 JSON write."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + f".{os.getpid()}.partial")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    os.replace(temporary, path)
    return path


def sha(path: Path) -> str:
    """SHA-256 of a file, cached per process while path, size and mtime are unchanged."""
    path = Path(path)
    stat = path.stat()
    key = (str(path.resolve()), stat.st_size, stat.st_mtime_ns)
    if key not in _DIGESTS:
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
                digest.update(block)
        _DIGESTS[key] = digest.hexdigest()
    return _DIGESTS[key]


def digest(value) -> str:
    """SHA-256 of canonical JSON."""
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


def run(command: list, *, binary: bool = False, cwd: Path | None = None, input: bytes | None = None):
    """Run a command and return its stdout; raise with the stderr tail on failure."""
    result = subprocess.run([str(part) for part in command], capture_output=True, cwd=cwd, input=input,
                            creationflags=0x08000000 if os.name == "nt" else 0)
    if result.returncode:
        detail = result.stderr[-3000:].decode("utf-8", errors="replace")
        raise RuntimeError(f"command failed ({result.returncode}): {detail.strip()}")
    return result.stdout if binary else result.stdout.decode("utf-8", errors="replace")


def probe(path: Path) -> dict:
    return json.loads(run([FFPROBE, "-v", "error", "-show_streams", "-show_format", "-of", "json", path]))


def color_args(streams):
    """Carry the source's declared colour space through transcoding."""
    video = next(s for s in streams["streams"] if s["codec_type"] == "video")
    return [arg for field, flag in (("color_range", "-color_range"), ("color_space", "-colorspace"),
                                    ("color_primaries", "-color_primaries"), ("color_transfer", "-color_trc"))
            if video.get(field) and video[field] != "unknown" for arg in (flag, video[field])]


def packet_times(path):
    """Presentation-order timestamps including irregular spacing and independent of B-frame coding order."""
    data = json.loads(run([FFPROBE, "-v", "error", "-select_streams", "v:0", "-show_entries",
                           "stream=time_base:packet=pts,flags", "-of", "json", path]))
    base = Fraction(data["streams"][0]["time_base"])
    pts = sorted(int(p["pts"]) for p in data["packets"] if "D" not in p.get("flags", ""))
    if not pts:
        raise ValueError(f"no playable video frames: {path}")
    return [float((t - pts[0]) * base) for t in pts]


def video_info(path: Path, data=None) -> dict:
    """Width, height, frame rate, duration and audio presence of a media file."""
    data = data or probe(path)
    video = next((s for s in data["streams"] if s.get("codec_type") == "video"), None)
    if video is None:
        raise ValueError(f"no video stream: {path}")
    num, den = (int(x) for x in (video.get("avg_frame_rate") or video.get("r_frame_rate") or "0/1").split("/"))
    if not num or not den:
        num, den = (int(x) for x in video["r_frame_rate"].split("/"))
    rotation = 0
    for side in video.get("side_data_list") or []:
        if "rotation" in side:
            rotation = int(side["rotation"])
    width, height = int(video["width"]), int(video["height"])
    if rotation % 180:
        width, height = height, width
    duration = float(video.get("duration") or data["format"].get("duration") or 0)
    return {"width": width, "height": height, "fps": num / den, "fps_fraction": f"{num}/{den}",
            "duration": duration, "frames": int(video.get("nb_frames") or round(duration * num / den)),
            "audio": any(s.get("codec_type") == "audio" for s in data["streams"]),
            "audio_tracks": sum(s.get("codec_type") == "audio" for s in data["streams"]),
            "codec": video.get("codec_name"), "size": int(data["format"].get("size") or 0)}


_STARTED = time.monotonic()


def log(message: str) -> None:
    """One progress line for the agent on stderr; results go to stdout."""
    print(f"[{time.monotonic() - _STARTED:6.1f}s] {message}", file=sys.stderr, flush=True)

