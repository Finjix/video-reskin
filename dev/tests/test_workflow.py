"""Regression coverage for local runs, sparse edits and the compact delivery review."""
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from reskin import codex_image, delivery, element_render, job, pipeline, screening
from reskin.common import probe, run, sha, video_info, write


class LocalWorkflowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def test_offline_cli_with_no_service_or_login_packages(self):
        env = {**os.environ, "PYTHONPATH": ""}
        def cli(*args):
            return subprocess.run([sys.executable, "-B", "-S", "-m", "reskin", *args], check=True,
                                  env=env, capture_output=True, text=True, encoding="utf-8").stdout
        self.assertIn("--reviewed", cli("--help"))
        source = self.root / "source.mp4"
        source.touch()
        sibling = self.root / "other.mp4"
        sibling.touch()
        order = write(self.root / "order.json", {"style": "dark", "sources": [str(source), str(sibling)]})
        job_dir = self.root / "work"
        cli("init", "--work-order", order, "--job-dir", job_dir)
        sibling.unlink()
        result = json.loads(cli("status", "--job-dir", job_dir, "--only", "S01"))
        self.assertEqual(result["result"]["next"], "survey")
        with self.assertRaises(subprocess.CalledProcessError):
            cli("status", "--job-dir", job_dir, "--only", "S03")

    def test_compact_work_order_preserves_gaps_and_shrinks_inactive_lead_and_tail(self):
        source = self.root / "long.mp4"
        source.touch()
        order = {"style": "elements", "sources": str(source), "variants": [{
            "name": "竹子", "targets": [
                {"element": "wood", "replacement": "bamboo", "ranges": [[270, 294], [309, 330]]}]}]}
        with patch("reskin.elements.packet_times", return_value=[i/30 for i in range(600)]), \
                patch("reskin.elements.video_info", return_value={"duration": 20}):
            _, state = job.init(order, self.root / "job")
        plan = state["variants"][0]["happywan"]
        [segment] = plan["segments"]
        self.assertEqual(segment["range"], [255, 345])
        self.assertEqual(len(plan["image_tasks"]), 2)
        a, b = segment["prompt"].splitlines()[1:]
        self.assertIn("0.5000s to 1.3000s", a)
        self.assertIn("bamboo", a)
        self.assertIn("1.8000s to 2.5000s", b)
        self.assertIn("bamboo", b)

    def test_window_keeps_entire_target_inside_native_cut(self):
        rng = random.Random(741)
        for fps in (23.976, 24, 30, 60, 120):
            times = [i / fps for i in range(int(60 * fps))]
            for _ in range(120):
                lo, hi = sorted(rng.sample(range(len(times)), 2))
                a = rng.randrange(lo, hi)
                b = rng.randrange(a + 1, hi + 1)
                start, end = element_render.edit_window(times, lo, hi, [{"range": [a, b]}])
                self.assertTrue(lo <= start <= a < b <= end <= hi)
                self.assertGreaterEqual(times[end] - times[start] + 1e-8, min(2, times[hi]-times[lo]))

    def test_reference_failure_is_reported_once_without_automatic_second_image(self):
        with patch.object(codex_image, "_generate_once", side_effect=codex_image.ImageFailed("failed")) as generate:
            with self.assertRaisesRegex(codex_image.ImageFailed, "failed"):
                codex_image.generate("prompt", self.root / "image.png")
        generate.assert_called_once()

    def test_review_page_groups_same_frame_without_losing_links(self):
        from reskin.review_page import write_page
        page = self.root / "review.html"
        report = {"source": "sample.mp4", "review_page": str(page), "review_id": "test", "frames": 48,
                  "actions": ["crate <test>"], "planned_card_frame": None, "boundary_sheets": [],
                  "strips": [], "sheets": [], "final_flags": [{"frame": 6, "id": "FINAL-F01", "kind": "flicker"}],
                  "segment_flags": {"K01-F01": {"seconds": .25, "id": "K01-F01", "kind": "flicker",
                                                 "strip": str(self.root / "K01-F01.jpg")}}}
        write_page(report, [])
        html = page.read_text(encoding="utf-8")
        self.assertEqual(html.count('data-frame="6"'), 1)
        self.assertIn('href="strips/FINAL-F01.jpg"', html)
        self.assertIn('href="K01-F01.jpg"', html)
        self.assertIn("crate &lt;test&gt;", html)

    def test_sparse_frames_use_a_single_decode_and_keep_their_indices(self):
        video = self.root / "pattern.mp4"
        pipeline.ff(["-f", "lavfi", "-i", "testsrc2=s=96x54:r=30:d=16", "-c:v", "libx264"], video)
        indices = random.Random(29).sample(range(480), 180)
        with patch.object(screening, "run", wraps=run) as decode:
            frames = screening.extract_frames(video, indices + indices[:5], self.root / "all")
        decode.assert_called_once()
        self.assertEqual(list(frames), sorted(indices))
        for n in indices[:3]:
            single = screening.extract_frames(video, [n], self.root / str(n))
            self.assertEqual(sha(frames[n]), sha(single[n]))

    def test_style_delivery_keeps_all_audio_and_source_color_and_recovers_cached_candidate(self):
        source = self.root / "音轨 & sample.mp4"
        pipeline.ff(["-f", "lavfi", "-i", "testsrc2=s=160x90:r=30:d=2", "-f", "lavfi", "-i",
                     "sine=frequency=330:duration=2", "-f", "lavfi", "-i", "sine=frequency=770:duration=2",
                     "-map", "0:v", "-map", "1:a", "-map", "2:a", "-c:v", "libx264", "-colorspace", "bt709",
                     "-color_trc", "bt709", "-color_primaries", "bt709", "-c:a", "aac"], source)
        folder, state = job.init({"style": "dark", "sources": [str(source)]}, self.root / "job")
        from argparse import Namespace
        args = Namespace(input=write(self.root / "survey.json", {"end_card_start": 1.5}), candidate=None)
        def command(name):
            return pipeline.source_command(name, folder, state, "S01", args, [])
        plan = command("plan")
        self.assertEqual(plan["segments"][0]["frames"], [0, 36])
        pipeline.ff(["-i", pipeline.working(folder, "S01"), "-frames:v", "36", *pipeline.codec()],
                    folder / "ai/S01-K01.mp4")
        pipeline.put(folder, "state/S01-K01", {"status": "done", "generation_id": "mock",
                                               "model": "happywan", "generation_mode": "edit"})
        self.assertEqual(command("status")["next"], "assemble")
        with patch.object(pipeline, "target_size", return_value=(160, 90)):
            report = command("assemble")
            Path(report["review_page"]).unlink()
            with patch.object(delivery, "inspect_encode", side_effect=AssertionError("encoded twice")):
                self.assertEqual(command("assemble"), report)
            self.assertTrue(Path(report["review_page"]).is_file())
            candidate = Path(report["candidate"])
            candidate.write_bytes(b"damaged")
            self.assertEqual(command("status")["next"], "assemble")
            self.assertEqual(command("assemble")["sha256"], report["sha256"])
        self.assertEqual(command("status")["next"], "publish")
        streams = probe(candidate)["streams"]
        self.assertEqual(streams[0]["color_space"], "bt709")
        self.assertEqual(video_info(candidate)["audio_tracks"], 2)
        self.assertEqual([s["sample_rate"] for s in streams[1:]], ["44100", "44100"])
        self.assertEqual(video_info(candidate)["frames"], 48)
        page = Path(report["review_page"]).read_text(encoding="utf-8")
        self.assertIn("音轨 &amp; sample", page)
        self.assertIn('data-frame="36"', page)
        self.assertIn(report["review_id"], page)
        args.input = None
        args.reviewed, args.reason, args.card_frame = report["review_id"], "测试双音轨和切点", 35
        with self.assertRaisesRegex(ValueError, "card-frame"):
            command("publish")
        args.card_frame = 36
        path = Path(command("publish"))
        self.assertEqual(sha(path), report["sha256"])
        self.assertEqual(video_info(path)["fps"], 24)
        self.assertEqual(command("status")["next"], "done")
        with patch.object(delivery.shutil, "copyfile", side_effect=AssertionError("copied twice")):
            self.assertEqual(command("publish"), str(path))

        # An older export with its own valid receipt must still match the reviewed bytes.
        receipt = folder / "final-review/S01/delivery.json"
        note = json.loads(receipt.read_text(encoding="utf-8"))
        self.assertEqual((note["sha256"], note["fps"]), (report["sha256"], 24))
        path.write_bytes(b"older export")
        write(receipt, {**note, "sha256": sha(path)})
        self.assertEqual(command("status")["next"], "publish")
        command("publish")
        self.assertEqual(sha(path), report["sha256"])
