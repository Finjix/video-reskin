"""System packages, FFmpeg from PATH, and cross-process locks. Importing this module never installs anything.

Python packages are installed into the system Python from the repository's requirements.txt; FFmpeg and FFprobe
come from the system PATH."""
from __future__ import annotations

import hashlib
import importlib.metadata
import importlib.util
import os
import shutil
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = {"base": ("lumos-api",), "media": ("pillow",), "login": ("lumos-api", "playwright", "pillow"),
            "interpolation": ("numpy", "torch")}
PIP_INSTALL = "python -m pip install -r requirements.txt"


class RuntimeFailure(RuntimeError):
    """Unavailable runtime; retry the original command after fixing the reported cause."""


def require_lumos():
    """Only remote operations need the shared client. Local jobs also work on a review machine."""
    try:
        from lumos_api import lumos, net
    except ModuleNotFoundError as exc:
        raise RuntimeFailure(f"missing {exc.name} for Lumos: {PIP_INSTALL}") from exc
    return lumos, net


@contextmanager
def locked(name: str):
    """OS locks are released on crashes, so abandoned setup cannot block future runs."""
    folder = Path(tempfile.gettempdir()) / "video-reskin-locks"
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (hashlib.sha256(name.encode()).hexdigest() + ".lock")
    with path.open("a+b") as stream:
        # Windows byte-range locking permits locking beyond EOF. Writing a marker
        # before taking the lock can race with another caller that already owns it.
        deadline = time.monotonic() + 1800
        while True:
            try:
                stream.seek(0)
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() > deadline:
                    raise RuntimeFailure(f"Timed out waiting for {name}; retry the command")
                time.sleep(.1)
        try:
            yield
        finally:
            stream.seek(0)
            if os.name == "nt":
                msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(stream, fcntl.LOCK_UN)


def binary(name: str) -> Path:
    """FFmpeg tool from the system PATH."""
    found = shutil.which(name)
    if not found:
        raise RuntimeFailure(f"{name} not found on PATH; install FFmpeg system-wide and add its bin folder to PATH")
    return Path(found)


class Executable(os.PathLike):
    """Resolve only when a command is actually constructed, never during module import."""
    def __init__(self, name):
        self.name = name

    def __fspath__(self):
        return str(binary(self.name))

    def __str__(self):
        return self.__fspath__()


def status(feature="base") -> dict:
    """Inspect only: no network, no import of optional libraries."""
    packages = {}
    for package in PACKAGES.get(feature, ()):
        try:
            packages[package] = importlib.metadata.version(package)
        except importlib.metadata.PackageNotFoundError:
            # A source checkout on PYTHONPATH has no wheel metadata.
            packages[package] = ("source" if package == "lumos-api" and importlib.util.find_spec("lumos_api") else None)
    missing = [name for name, version in packages.items() if version is None]
    tools = {}
    if feature in ("media", "interpolation"):
        for name in ("ffmpeg", "ffprobe"):
            tools[name] = shutil.which(name)
            if not tools[name]:
                missing.append(name)
    return {"feature": feature, "python": sys.executable, "packages": packages, "tools": tools, "missing": missing}


def verify(feature="base") -> dict:
    """Repository files plus the selected capability."""
    failures = [f"missing repository file: {name}" for name in
                ("assets/prompts.json", "requirements.txt") if not (ROOT / name).is_file()]
    if sys.version_info < (3, 11) or sys.maxsize <= 2**32:
        failures.append("64-bit Python 3.11 or newer required")
    try:
        info = status(feature)
        failures.extend("install CUDA-enabled PyTorch for 48 fps delivery" if name == "torch" else
                        f"not installed: {name} ({PIP_INSTALL})" if name in PACKAGES.get(feature, ())
                        else f"not on PATH: {name} (install FFmpeg system-wide)" for name in info["missing"])
        if feature == "interpolation" and "torch" not in info["missing"]:
            import torch
            if torch.cuda.is_available():
                info["gpu"] = torch.cuda.get_device_name()
                info["cuda"] = torch.version.cuda
            else:
                failures.append("48 fps delivery requires CUDA-enabled PyTorch and an NVIDIA GPU")
    except (OSError, ValueError, KeyError, RuntimeFailure) as exc:
        info = {}
        failures.append(str(exc))
    return {"decision": "reject" if failures else "pass", "failures": failures, "runtime": info}
