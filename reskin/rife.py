"""Local, full-resolution RIFE inference. The two upstream modules and weights are hash pinned."""
from __future__ import annotations

import hashlib
import os
import sys
import types
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

from reskin.common import log, sha

REVISION = "3488617283db7c428a83ba4a19382285da698b6a"
MODEL = "4.26"
NETWORK = "IFNet_HDv3_v" + MODEL.replace(".", "_") + ".py"
WEIGHTS = f"flownet_v{MODEL}.pkl"
HASHES = {
    NETWORK: "822e04b96fcb121a742eeedc848488279eb93ae7658d958c8275293bf6358b60",
    "warplayer.py": "f17b5aea73676c059b4c155852217c954d5b4eb19cc08eff40b43edd6055ab73",
    WEIGHTS: "45c7f74156704769dc9f85cfcaf8552e1e926f9399dcfa3a553dee88fac6f53f",
}


def assets():
    folder = Path(os.getenv("RESKIN_RIFE_DIR", Path.home() / ".cache" / "video-reskin" / REVISION))
    folder.mkdir(parents=True, exist_ok=True)
    for name, checksum in HASHES.items():
        target = folder / name
        if not target.is_file():
            url = ("https://github.com/HolyWu/vs-rife/releases/download/model/" if name == WEIGHTS else
                   f"https://raw.githubusercontent.com/HolyWu/vs-rife/{REVISION}/vsrife/")
            log(f"Downloading {name} to {folder}")
            with TemporaryDirectory(dir=folder) as work:
                temp = Path(work) / name
                with urllib.request.urlopen(url + name, timeout=120) as response:
                    temp.write_bytes(response.read())
                if sha(temp) != checksum:
                    raise ValueError(f"unexpected download checksum for {name}")
                temp.replace(target)
        if sha(target) != checksum:
            raise ValueError(f"unexpected checksum for {target}")
    return folder


def network(folder):
    # Load only the pinned network and its warp operator. No VapourSynth runtime required.
    package = "_reskin_rife"
    sys.modules[package] = types.ModuleType(package)
    sys.modules[package].__path__ = []
    for name in ("warplayer.py", NETWORK):
        key = package + "." + Path(name).stem
        data = (folder / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != HASHES[name]:
            raise ValueError(f"unexpected RIFE module {name}")
        module = types.ModuleType(key)
        module.__package__ = package
        sys.modules[key] = module
        exec(compile(data, str(folder / name), "exec"), module.__dict__)
    return module.IFNet()


class Rife:
    def __init__(self):
        try:
            import torch
        except ImportError as exc:
            raise RuntimeError("install CUDA-enabled PyTorch, then run reskin runtime --feature interpolation") from exc

        if not torch.cuda.is_available():
            raise RuntimeError("48 fps delivery requires CUDA PyTorch and an NVIDIA GPU")
        self.torch = torch
        folder = assets()
        net = network(folder)
        state = torch.load(folder / WEIGHTS, map_location="cpu", weights_only=True)
        state = {k.removeprefix("module."): v for k, v in state.items()}
        net.load_state_dict({k: state[k] for k in net.state_dict()})
        self.net = net.eval().requires_grad_(False).half().to("cuda", memory_format=torch.channels_last)

    def configure(self, width, height, matrix, full):
        torch = self.torch
        self.w, self.h = width, height
        w, h = (n + 63 for n in (width, height))
        w, h = (w // 64) * 64, (h // 64) * 64
        self.pad = (0, w - width, 0, h - height)
        self.div = torch.tensor([(w-1)/2, (h-1)/2], device="cuda")
        x, y = [torch.linspace(-1, 1, n, device="cuda") for n in (w, h)]
        self.grid = torch.stack(torch.meshgrid(x, y, indexing="xy"))[None]
        self.step = torch.empty((1, 1, h, w), dtype=torch.float16, device="cuda")
        self.kr, self.kb = {"bt709": (.2126, .0722), "bt2020nc": (.2627, .0593)}.get(matrix, (.299, .114))
        self.y0, self.ys, self.cs = (0, 255, 255) if full else (16, 219, 224)

    def prepare(self, frame):
        """Keep source YUV frames intact. Only synthesized frames go through RGB conversion."""
        torch = self.torch
        fn = torch.nn.functional
        raw = torch.frombuffer(bytearray(frame), dtype=torch.uint8).to("cuda", dtype=torch.float32)
        h, w = self.h, self.w
        y = (raw[:h*w].view(h, w) - self.y0) / self.ys
        chroma = (raw[h*w:].view(1, 2, h//2, w//2) - 128) / self.cs
        u, v = fn.interpolate(chroma, scale_factor=2, mode="bilinear", align_corners=False)[0]
        kr, kb = self.kr, self.kb
        r, b = y + 2*(1-kr)*v, y + 2*(1-kb)*u
        g = (y - kr*r - kb*b) / (1 - kr - kb)
        rgb = torch.stack((r, g, b), dim=-1).permute(2, 0, 1)[None].half().clamp_(0, 1)
        padded = fn.pad(rgb, self.pad, mode="replicate")
        return padded, self.net.encode(padded)

    def predict(self, left, right, position):
        torch = self.torch
        rgb = self.net(left[0], right[0], self.step.fill_(position), self.div, self.grid, left[1], right[1])
        r, g, b = rgb[0, :, :self.h, :self.w].float().clamp_(0, 1)
        kr, kb = self.kr, self.kb
        y = kr*r + (1-kr-kb)*g + kb*b
        uv = torch.stack(((b-y)/(2*(1-kb)), (r-y)/(2*(1-kr))))
        uv = torch.nn.functional.avg_pool2d(uv, 2)
        data = torch.cat(((y*self.ys + self.y0).flatten(), (uv*self.cs + 128).flatten()))
        return data.round_().clamp_(0, 255).byte().cpu().numpy()
