"""Offline controls for small colour jumps that can disappear inside a coarse motion grid."""
from importlib.util import find_spec
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from reskin import delivery, happywan, happywan_finish, happywan_repair, surfaces
from reskin.common import DELIVERY_CODEC, FFMPEG, read, run, sha, video_info


@unittest.skipUnless(find_spec("cv2") and find_spec("numpy"), "needs OpenCV and NumPy")
class SurfaceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def clip(self, name, graph="null", *, size="192x108", duration=2, fps=24):
        path = self.root / f"{name}.mp4"
        run([FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"color=0xdca98e:s={size}:r={fps}:d={duration}",
             "-f", "lavfi", "-i", f"sine=frequency=560:duration={duration}", "-vf", graph, *DELIVERY_CODEC,
             "-color_range", "tv", "-colorspace", "bt709", "-color_trc", "bt709", "-color_primaries", "bt709", path])
        return path

    def fixtures(self, *, with_mask=False):
        src = self.clip("original")
        movie = self.clip("edit", "drawbox=x=12:y=12:w=50:h=48:c=0x1144cb:t=fill:enable='lt(n,40)',"
                          "drawbox=x=94:y=48:w=25:h=32:c=0xd09d82:t=fill:enable='between(n,18,20)'")
        take = self.root / "take.mp4"
        run([FFMPEG, "-v", "error", "-i", movie, "-an", "-frames:v", "40", "-c:v", "libx264", take])
        plan = {"source": str(src), "element": "fish", "replacement": "duck", "actions": ["carry"],
                "destination": str(self.root / "delivery.mp4"), "parts": [{"range": [0, 40], "raw": str(take)}]}
        if with_mask:
            plan["foreground_mask"] = str(self.clip("mask", "drawbox=c=black:t=fill,"
                                                   "drawbox=x=0:y=0:w=80:h=108:c=white:t=fill"))
        return src, movie, plan

    def test_colour_without_a_brightness_step_and_no_reflection_at_frame_edge(self):
        import numpy as np
        import cv2 as cv
        src = np.full((54, 96, 3), 133, np.uint8)
        a = surfaces.sample(src, src)
        for width, expected in ((3, False), (12, True)):
            edited = src.copy()
            edited[20:35, :width] = (148, 130, 133)
            self.assertEqual(int(cv.cvtColor(edited, cv.COLOR_BGR2GRAY)[25, 1]), 133)
            score, *_ = surfaces.changes(a, surfaces.sample(src, edited))
            self.assertEqual(score >= surfaces.MIN_PIXELS, expected)

    def test_source_motion_stable_cast_and_changed_subject_are_not_flicker(self):
        import numpy as np
        src = np.full((60, 120, 3), 156, np.uint8)
        moved = src.copy()
        moved[10:44, 50:82] = 128
        other = moved.copy()
        other[20:48, 70:105] = (8, 140, 250)
        for edit, offset in ((moved, 12), (other, 4)):
            old = surfaces.sample(src, src - offset)
            self.assertEqual(surfaces.changes(old, surfaces.sample(moved, edit - offset))[0], 0)

    def test_background_tolerance_covers_a_compressed_edge_without_recolouring_the_subject(self):
        import numpy as np
        src = np.full((60, 120, 3), (146, 169, 220), np.uint8)
        edit = src.copy()
        edit[:, :48] -= 31
        edit[24:40, :44] = (108, 130, 181)
        edit[43:, :44] = (108, 195, 181)
        edit[:, 62:82] = (40, 78, 213)
        src[:, 90:] = (205, 180, 131)
        edit[:, 90:] = src[:, 90:] - 11
        palette = surfaces._lookup(surfaces._index(src[0, :1]).tolist())
        raw = surfaces.background(src, edit, palette)
        protected = surfaces.background(src, edit, palette, foreground=True)
        self.assertAlmostEqual(float(raw[10, 10]), 1)
        self.assertLess(protected[10, 10], raw[10, 10])
        focused = surfaces.background(src, edit, palette, focus=np.ones(src.shape[:2], np.float32))
        self.assertLess(raw[30, 10], focused[30, 10])
        self.assertAlmostEqual(float(focused[30, 10]), 1)
        self.assertLess(focused[50, 10], .5)
        self.assertEqual(raw[10, 72], 0)
        self.assertEqual(raw[10, 115], 0)

    def test_refinement_covers_both_ticks_and_tapers_at_the_canvas_boundary(self):
        samples = [[t, 0, 0, 0] for t in range(40)]
        samples[12] = [12, 39, 0, 12]
        samples[13] = [13, 44, 64, 55]
        def focus(t):
            return surfaces._focus(samples, t, (60, 68))
        self.assertEqual(focus(11)[12, 0], 1)
        self.assertEqual(focus(12)[55, 64], 1)
        self.assertEqual(focus(12)[12, 0], 1)
        self.assertEqual(focus(12)[20, 32], 0)
        self.assertTrue(0 < focus(12)[12, 13] < 1)
        self.assertTrue(0 < focus(7)[12, 0] < 1)
        self.assertIsNone(focus(24))

    def test_only_refine_remaining_faults_from_the_initial_bytes_and_reject_new_defects(self):
        def report(name, ticks):
            return {"candidate": name, "surface_report": name + ".json", "final_flags": [],
                    "repairs": [{"id": "floor", "kind": "surface", "blocked": [[1, ticks+1]]}] if ticks else []}
        original, first, fixed = report("old", 4), report("first", 1), report("second", 0)
        for new_defect in (False, True):
            fixed["final_flags"] = [{"kind": "seam-jump"}] if new_defect else []
            results = iter([first, fixed])
            with patch.object(surfaces, "repair_export") as repair:
                chosen, log = delivery.repair_surfaces(original, self.root, lambda _: next(results))
            self.assertIs(chosen, first if new_defect else fixed)
            self.assertEqual([v["improved"] for v in log], [True, not new_defect])
            self.assertEqual(repair.call_count, 2)
            self.assertIs(repair.call_args.args[0], original)
            self.assertIs(repair.call_args.kwargs["recheck"], first)

    def test_bound_evidence_alignment_and_foreground_mask(self):
        src, movie, plan = self.fixtures(with_mask=True)
        before = surfaces.scan(src, movie, self.root)
        report = self.root / "surface.json"
        self.assertEqual(before["blocked"], [[18, 19], [21, 22]])
        self.assertEqual(len(read(report)["samples"]), 48)
        out = self.root / "repaired.mp4"
        with self.assertRaisesRegex(ValueError, "matching"):
            surfaces.restore(src, src, report, out)
        with self.assertRaisesRegex(ValueError, "separate"):
            surfaces.restore(src, movie, report, movie)
        for invalid in (self.clip("short", duration=1), self.clip("different", size="128x96"),
                        self.clip("bad-clock", fps=30)):
            with self.assertRaises(ValueError):
                surfaces.restore(src, movie, report, out, mask=invalid)
        self.assertFalse(out.exists())
        surfaces.restore(src, movie, report, out, mask=plan["foreground_mask"], card=40)
        self.assertFalse(surfaces.scan(src, out, self.root / "verified")["blocked"])
        self.check_output(src, movie, out)

    def check_output(self, src, movie, output):
        import numpy as np
        self.assertEqual(video_info(output)["frames"], 48)
        def audio(path):
            return run([FFMPEG, "-v", "error", "-i", path, "-map", "0:a", "-c:a", "copy",
                        "-f", "adts", "-"], binary=True)
        self.assertEqual(audio(output), audio(movie))
        with surfaces.pairs(src, output) as images, surfaces.pairs(src, movie) as prior:
            for (t, base, fixed), (_, _, edit) in zip(images, prior):
                # Check all three channels. A wrongly tagged raw mask can turn opaque blue translucent.
                self.assertLess(np.max(np.abs(edit[27, 26].astype(float) - fixed[27, 26])), 5)
                self.assertLess(np.max(np.abs(base[60, 106].astype(float) - fixed[60, 106])), 5)
                if t >= 40:
                    self.assertLess(np.mean(np.abs(base.astype(float) - fixed)), 2)

    def test_happywan_repairs_full_encode_without_optional_mask_or_generation(self):
        src, movie, plan = self.fixtures()
        folder = self.root / "review"
        plan["postprocess"] = "user-requested"
        first = happywan_finish.finish(plan, folder, candidate=movie)
        self.assertEqual(first["diagnosis"]["decision"], "repair")
        self.assertEqual(first["diagnosis"]["region_checks"], 0)
        # The old broad check can still see the planned end-card transition at tick 40.
        self.assertFalse(any(f["frame"] in (18, 21) for f in first["final_flags"]))
        self.assertEqual(first["repairs"][0]["kind"], "surface")
        with self.assertRaisesRegex(ValueError, "defects remain"):
            delivery.validate_review(first, {"summary": "unchecked"})
        Path(first["surface_report"]).unlink()
        with patch.object(happywan, "edit") as edit:
            final = happywan_repair.repair(plan, folder, candidate=movie)
            edit.assert_not_called()
        self.assertTrue(Path(first["surface_report"]).exists())
        self.assertFalse(final["repairs"])
        self.assertNotEqual(first["review_id"], final["review_id"])
        self.assertFalse(Path(plan["destination"]).exists())
        self.assertEqual(sha(Path(final["candidate"])), read(folder / "pending.json")["sha256"])
        self.assertTrue(read(folder / "repair-history.json")["trials"][0]["improved"])
        self.check_output(src, movie, Path(final["candidate"]))

    def test_changing_mask_invalidates_review_and_style_does_not_run_the_detector(self):
        _, movie, plan = self.fixtures(with_mask=True)
        folder = self.root / "review"
        plan["postprocess"] = "user-requested"
        happywan_finish.finish(plan, folder, movie)
        self.clip("mask", "drawbox=c=white:t=fill")
        with self.assertRaisesRegex(ValueError, "changed"):
            happywan_finish.finish(plan, folder, review={})
        for key in ("foreground_mask", "element", "replacement"):
            del plan[key]
        with patch.object(surfaces, "scan") as detector:
            style = happywan_finish.finish(plan, folder, movie)
        detector.assert_not_called()
        self.assertNotIn("surface_report", style)

    def test_element_assembly_repairs_once_and_caches_only_the_chosen_export(self):
        src, movie, _ = self.fixtures()
        folder = self.root / "review"
        def stage():
            return delivery.stage(folder, src, "elements", lambda out: out.write_bytes(movie.read_bytes()), None,
                                  size=(192, 108), audio_tracks=1, actions=["fish"], flags={}, card_seconds=40/24,
                                  surface_check=True, postprocess="user-requested")
        selected = stage()
        self.assertTrue(selected["surface_repair"]["improved"])
        self.assertFalse(selected["repairs"])
        self.check_output(src, movie, Path(selected["candidate"]))
        with patch.object(surfaces, "restore") as restore:
            self.assertEqual(stage(), selected)
            restore.assert_not_called()
        self.assertEqual(selected["sha256"], read(folder / "pending.json")["sha256"])

    def test_native_first_even_for_repair_and_after_cached_postprocessing(self):
        _, movie, plan = self.fixtures()
        folder = self.root / "review"
        with patch.object(surfaces, "repair_export") as repair:
            native = happywan_finish.finish(plan, folder)
            self.assertTrue(native["repairs"])
            self.assertNotIn("surface_repair", native)
            result = happywan_repair.repair(plan, folder)
            self.assertEqual(result["sha256"], native["sha256"])
            with self.assertRaisesRegex(ValueError, "postprocess"):
                happywan_repair.repair(plan, folder, candidate=movie)
            repair.assert_not_called()
        clean = happywan_finish.finish({**plan, "postprocess": "user-requested"}, folder)
        self.assertFalse(clean["repairs"])
        self.assertEqual(happywan_finish.finish(plan, folder)["sha256"], native["sha256"])

    def test_retry_exception_checks_ledger_and_selected_take(self):
        from reskin.common import write
        _, _, plan = self.fixtures()
        parts = plan["parts"]
        raw = Path(parts[0]["raw"])
        rows = [{"status": "failed", "generation_id": str(i)} for i in range(happywan.MAX_RETRIES)]
        def check(option):
            write(raw.parent / "attempts.json", rows)
            return delivery.postprocess_reason(option, parts, happywan_finish.exhausted)
        with self.assertRaisesRegex(ValueError, "retry budget"):
            check("exhausted:1")
        rows.append({"status": "submitted", "generation_id": "last"})
        with self.assertRaisesRegex(ValueError, "retry budget"):
            check("exhausted:1")
        rows[-1].update(status="succeeded", raw_sha256=sha(raw))
        self.assertEqual(check("exhausted:1"), "exhausted:1")
        rows[0]["timed_out"] = True
        with self.assertRaisesRegex(ValueError, "retry budget"):
            check("exhausted:1")
        del rows[0]["timed_out"]
        rows.reverse()
        with self.assertRaisesRegex(ValueError, "retry budget"):
            check("exhausted:1")
        rows.reverse()
        for invalid in ("exhausted:0", "exhausted:2", "repair", True):
            with self.assertRaises(ValueError):
                check(invalid)
        parts.append(parts[0])
        with self.assertRaisesRegex(ValueError, "only within"):
            check("exhausted:1")
        raw.write_bytes(b"different")
        with self.assertRaisesRegex(ValueError, "retry budget"):
            check("exhausted:1,2")

    def test_surface_failure_tries_another_native_take_before_local_repair(self):
        _, _, plan = self.fixtures()
        alternate = self.clip("clean-take", "drawbox=x=12:y=12:w=50:h=48:c=0x1144cb:t=fill", duration=40/24)
        plan["parts"][0]["alternatives"] = [str(alternate)]
        with patch.object(surfaces, "repair_export") as repair:
            chosen = happywan_repair.repair(plan, self.root / "review")
            repair.assert_not_called()
        self.assertFalse(chosen["repairs"])
        self.assertIsNone(chosen["postprocess"])
        self.assertEqual(read(chosen["selected_plan"])["parts"][0]["raw"], str(alternate))

    def test_explicit_exception_allows_foreground_mask(self):
        _, _, plan = self.fixtures(with_mask=True)
        folder = self.root / "review"
        with self.assertRaisesRegex(ValueError, "foreground_mask"):
            happywan_finish.finish(plan, folder)
        plan["postprocess"] = "user-requested"
        result = happywan_finish.finish(plan, folder)
        self.assertFalse(result["repairs"])
        self.assertTrue(result["surface_repair"]["improved"])
        before = read(result["surface_repair"]["before"])
        after = read(result["surface_repair"]["after"])
        self.assertEqual(before["reference_sha256"], after["reference_sha256"])
        self.assertEqual(after["sha256"], result["sha256"])
        self.assertFalse(Path(plan["destination"]).exists())

    def test_rendered_shadow_needs_local_refinement_after_the_first_encode(self):
        src = self.clip("original")
        movie = self.clip("edit", "drawbox=x=12:y=12:w=50:h=48:c=0x1144cb:t=fill:enable='lt(n,40)',"
                          "drawbox=x=94:y=48:w=25:h=32:c=0xd09d82:t=fill:enable='between(n,10,12)',"
                          "drawbox=x=140:y=60:w=12:h=12:c=0xb68368:t=fill:enable='between(n,26,28)'")
        # The larger neutral change falls outside the first near-colour band.
        # Correcting only part of it creates a new, detectable colour step.
        result = delivery.stage(self.root / "stage", src, "shadow", lambda p: p.write_bytes(movie.read_bytes()),
                                None, size=(192, 108), audio_tracks=1, actions=["fish"], flags={},
                                card_seconds=40/24, surface_check=True, postprocess="user-requested")
        history = result["surface_repair"]
        self.assertFalse(result["repairs"])
        self.assertTrue(history["improved"])
        self.assertEqual([t["strategy"] for t in history["trials"]], ["surface", "surface-refine"])
        self.assertEqual([t["improved"] for t in history["trials"]], [False, True])
        self.assertEqual(read(history["after"])["sha256"], result["sha256"])
        self.check_output(src, movie, Path(result["candidate"]))
