"""Offline checks. HappyWan submissions are mocked even on a signed-in workstation."""
import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from reskin import continuity, delivery, happywan as hw, happywan_finish as hf, happywan_repair as repair, screening
from reskin.common import FFMPEG, read, run, sha, video_info, write


class HappyWanTests(unittest.TestCase):
    def test_customer_retry_cannot_expand_to_player_or_reuse_wrong_take(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.mp4"
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:s=120x72:r=24:d=2", src])
            args = dict(source=src, segment="K01", span=(0, 48), element="顾客", replacement="熊猫",
                        prompt="严禁替换围栏内的蓝衣主角。不要把主角换成熊猫。Do not change the player.", submit_only=True)
            client = Mock()
            client.submit_happywan_video.return_value = {"generation_id": "original"}
            with patch.object(hw.runtime, "require_lumos", return_value=(client, None)):
                with patch.object(hw, "guidance", return_value=hw.guidance(False).replace(
                        read(hw.ROOT / "assets/prompts.json")["protagonist"], hw._OLD_PLAYER)):
                    hw.edit(root, **args)
                self.assertEqual(hw.edit(root, **args)["generation_id"], "original")
                ledger = next(root.glob("*/attempts.json"))
                [receipt] = read(ledger)
                receipt.update(status="succeeded", raw=str(ledger.parent / "take-01.mp4"))
                write(ledger, [receipt])
                for prompt in ("把所有人物换成熊猫", "主角从第0帧开始就是熊猫", "Replace the hero with a panda"):
                    with self.subTest(prompt=prompt), self.assertRaisesRegex(ValueError, "主角"):
                        hw.edit(root, **{**args, "prompt": prompt}, retry="fix seam")
                self.assertEqual(read(ledger), [receipt])
                client.submit_happywan_video.assert_called_once()
                receipt["prompt"] = "把蓝衣主角也换成熊猫"
                write(ledger, [receipt])
                with self.assertRaisesRegex(ValueError, "主角"):
                    hf.finish({"source": str(src), "parts": [{"raw": receipt["raw"]}]}, root / "review")

    def test_product_is_locked_across_takes_and_old_submission_can_be_collected(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.mp4"
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:s=120x72:r=24:d=2", src])
            client = Mock()
            client.submit_happywan_video.return_value = {"generation_id": "one"}
            args = dict(source=src, segment="K01", span=(0, 48), prompt="follow the oven",
                        element="steak", replacement="watermelon", submit_only=True)
            with patch.object(hw.runtime, "require_lumos", return_value=(client, None)):
                row = hw.edit(root, **args, product="triangles with green rind")
                self.assertIn("triangles with green rind", row["prompt"])
                self.assertNotIn("order bubbles", hw.guidance(True))
                with self.assertRaisesRegex(ValueError, "exactly one"):
                    hw.edit(root, **{**args, "segment": "K02"}, product="steak")
                old = root / "old"
                suffix = " " + read(hw.ROOT / "assets/prompts.json")["product_flow"]
                previous = hw.guidance(False).removesuffix(suffix)
                with patch.object(hw, "guidance", return_value=previous):
                    hw.edit(old, **args)
                self.assertEqual(hw.edit(old, **args)["generation_id"], "one")
                self.assertEqual(client.submit_happywan_video.call_count, 2)

    def test_product_check_rejects_reversion_after_processing(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clip = root / "stack.mp4"
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=yellow:s=160x96:r=24:d=1",
                 "-vf", "drawbox=10:10:90:60:brown:fill:enable='between(n,7,12)'", "-c:v", "libx264", clip])
            spec = write(root / "plan.json", {"canvas": [160, 96], "checks": [
                {"kind": "product", "id": "cooked", "keys": [[0, 20, 20, 60, 30], [23, 20, 20, 60, 30]],
                 "hsv": [[[20, 120, 100], [36, 255, 255]]], "min": .1}]})
            [result] = continuity.audit(clip, spec, root)["checks"]
            self.assertEqual(result["blocked"], [[7, 13]])
            self.assertIn("handoff", result["next"])

    def test_counter_rejects_premature_stock_and_late_clear_with_visible_order(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clip = root / "counter.mp4"
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:s=160x96:r=24:d=1",
                 "-vf", "drawbox=20:4:60:18:yellow:fill,drawbox=20:40:60:30:yellow:fill:enable='between(n,5,18)'",
                 "-c:v", "libx264", clip])
            color = [[[20, 120, 100], [36, 255, 255]]]
            checks = [dict(id="order", kind="product", keys=[[0, 25, 6, 50, 14], [23, 25, 6, 50, 14]],
                           hsv=color, min=.5)]
            for name, start, end, empty in (("before", 0, 7, True), ("ready", 8, 15, False), ("sold", 16, 23, True)):
                checks.append(dict(id=name, kind="cleared" if empty else "product", hsv=color,
                                   keys=[[start, 25, 45, 50, 20], [end, 25, 45, 50, 20]],
                                   **({"max": .05} if empty else {"min": .5})))
            spec = write(root / "plan.json", {"canvas": [160, 96], "checks": checks})
            rows = continuity.audit(clip, spec, root)["checks"]
            self.assertEqual([r["blocked"] for r in rows], [[], [[5, 8]], [], [[16, 19]]])

    def test_new_request_cap_and_historical_take_assembly(self):
        hw.input_filter((0, 720))
        hw.input_filter((0, 805), 720)
        with self.assertRaises(ValueError):
            hw.input_filter((0, 721))
        with self.assertRaises(ValueError):
            hw.input_filter((0, 805), 721)
        info = dict(width=64, height=48, fps=24, duration=801/24, frames=801)
        self.assertIn("900/801", hf.normalize(0, info, 900, (64, 48), 801))

    @patch("reskin.happywan.time.sleep")
    def test_confirmed_failures_wait_and_stop_even_after_restart(self, sleep):
        from lumos_api import lumos
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.mp4"
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:s=120x72:r=24:d=2", src])
            args = (root, src, "K01", (0, 48), "night")
            client = Mock()
            client.GenerationFailed = lumos.GenerationFailed
            client.submit_happywan_video.side_effect = [{"generation_id": str(i)} for i in range(10)]
            client.wait.side_effect = [lumos.GenerationFailed({"status": "Failed", "generation_id": str(i)})
                                       for i in range(10)]
            with patch.object(hw.runtime, "require_lumos", return_value=(client, None)):
                with self.assertRaisesRegex(hw.ConfirmedFailure, "stopped K01.*generation_id=9"):
                    hw.edit(*args, style=True)
                with self.assertRaisesRegex(hw.ConfirmedFailure, "stopped K01.*generation_id=9"):
                    hw.edit(*args, style=True, retry="again")
                with self.assertRaisesRegex(hw.ConfirmedFailure, "stopped K01.*generation_id=9"):
                    hw.edit(root, src, "K02", (0, 48), "night", style=True)
            self.assertEqual(client.submit_happywan_video.call_count, 10)
            self.assertEqual(sleep.call_count, 9)
            self.assertTrue(all(179 < c.args[0] <= 180 for c in sleep.call_args_list))
            self.assertTrue(all(r["failed_at"] for r in read(next(root.glob("*/attempts.json")))))

    @patch("reskin.happywan.time.sleep")
    @patch("reskin.happywan.time.time", return_value=1000)
    def test_retry_only_waits_for_remaining_delay(self, now, sleep):
        hw.wait_for_retry(950)
        hw.wait_for_retry(800)
        sleep.assert_called_once_with(130)

    def test_wood_grain_and_disappearing_light_are_detected_across_a_gentle_fade(self):
        if not importlib.util.find_spec("cv2"):
            self.skipTest("optional opencv not installed")
        import numpy as np
        import cv2 as cv
        keys = [[0, 0, 0, 90, 60], [48, 0, 0, 90, 60]]
        grain, color, light = [continuity.metric({"kind": "material", "measure": name,
                                                    "max": .25, "keys": keys}, Path("."))
                               for name in ("grain", "color", "light")]
        x, y = np.meshgrid(np.arange(90), np.arange(60))
        def wood(sign):
            return np.repeat(np.where((x + sign*y) % 16 < 3, 85, 128).astype("uint8")[:, :, None], 3, axis=2)
        a, b = wood(1), wood(-1)
        self.assertEqual(grain(a), 0)
        self.assertEqual(color(a), 0)
        self.assertEqual(color(b), 0)
        self.assertGreater(color(b+55), .2)
        self.assertLess(grain(a+5), .01)
        torch = a.copy()
        torch[5:25, 5:25] = [100, 180, 255]
        self.assertEqual(light(torch), 0)
        self.assertGreater(light(a), .4)
        scores = [(i, grain(cv.addWeighted(a, 1-i/48, b, i/48, 0))) for i in range(49)]
        blocked, _ = continuity.violations(scores, 0, .25, 6)
        self.assertEqual(len(blocked), 1)
        self.assertEqual(blocked[0][1], 49)
        self.assertGreater(blocked[0][0], 2)

    def test_one_take_can_cover_an_unbroken_shot_and_restore_original_clock(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source, take, out = root / "source.mp4", root / "take.mp4", root / "out.mp4"
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=128x80:r=60:d=6", "-c:v", "libx264", source])
            run([FFMPEG, "-v", "error", "-i", source, "-vf", hw.input_filter((0, 120), 100), "-c:v", "libx264", take])
            self.assertEqual(video_info(take)["frames"], 100)
            parts = [{"range": [0, 120], "raw": str(take), "fit_frames": 100}]
            filters, seams = hf.graph(parts, (128, 80))
            self.assertEqual(seams, [])
            hf.compose(source, parts, filters, (128, 80), out)
            self.assertEqual(video_info(out)["frames"], 144)
            with self.assertRaisesRegex(ValueError, "duration"):
                hf.graph([{**parts[0], "fit_frames": 110}], (128, 80))
            for bad in (0, 47, 121, 1800, 99.2):
                with self.assertRaisesRegex(ValueError, "fit_frames"):
                    hw.input_filter((0, 120), bad)

    def test_non_target_change_is_detected_while_joining_queue(self):
        if not importlib.util.find_spec("cv2"):
            self.skipTest("optional opencv not installed")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source, changed = root / "source.mp4", root / "changed.mp4"
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=blue:s=160x96:r=24:d=1",
                 "-c:v", "libx264", source])
            run([FFMPEG, "-v", "error", "-i", source, "-vf",
                 "drawbox=48:12:90:70:white:fill:enable='gte(n,13)'", "-c:v", "libx264", changed])
            spec = write(root / "plan.json", {"canvas": [160, 96], "checks": [
                {"kind": "preserved", "id": "queue", "keys": [[0, 50, 15, 50, 50], [23, 73, 24, 50, 50]],
                 "delta": 24, "max": .05, "hold": 2}]})
            with self.assertRaisesRegex(ValueError, "reference"):
                continuity.audit(changed, spec, root)
            report = continuity.audit(changed, spec, root, reference=source)
            self.assertEqual(report["checks"][0]["blocked"], [[13, 24]])
            self.assertGreaterEqual(report["checks"][0]["worst_frame"], 13)
            self.assertEqual(continuity.audit(source, spec, root, reference=source)["decision"], "visual_review")

    def test_assembly_rejects_mixed_subjects_even_if_only_the_raw_path_was_supplied(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            first = {"element": "fish", "replacement": "lobsters"}
            second = {"element": "customers", "replacement": "bears"}
            parts = []
            for key, pair in (("a", first), ("b", second)):
                take = root / key / "shot"
                take.mkdir(parents=True)
                write(take / "attempts.json", [])
                write(take.parent / "target.json", pair)
                parts.append({"raw": str(take / "take.mp4")})
            plan = {"source": "unused.mp4", "parts": parts}
            with self.assertRaisesRegex(ValueError, "exactly one element"):
                hf.finish(plan, root)
            with self.assertRaisesRegex(ValueError, "exactly one element"):
                hf.finish({**plan, "parts": [{**parts[0], "target": second}]}, root)
            with self.assertRaisesRegex(ValueError, "exactly one element"):
                hf.finish({**plan, "parts": parts[:1], "targets": [first, second]}, root)

    def test_single_subject_required_across_segments_before_upload(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.mp4"
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:s=120x72:r=24:d=4",
                 "-c:v", "libx264", src])
            client = Mock()
            client.submit_happywan_video.return_value = {"generation_id": "first"}
            with patch.object(hw.runtime, "require_lumos", return_value=(client, Mock())):
                for element in (None, "fish + customers", "鱼和顾客", "鱼/人类", "fish and customers",
                                "fish&guests", "clownfish / penguins", ["fish", "guests"]):
                    with self.assertRaises(ValueError):
                        hw.edit(root, src, "a", (0, 48), "clownfish", element=element, replacement="小丑鱼", submit_only=True)
                client.upload.assert_not_called()
                row = hw.edit(root, src, "a", (0, 48), "movement", element="河里和网中的鱼",
                              replacement="小丑鱼", submit_only=True)
                self.assertIn("queuing", row["prompt"])
                for element, replacement in (("顾客", "企鹅"), ("河里和网中的鱼", "龙虾")):
                    with self.assertRaisesRegex(ValueError, "exactly one element"):
                        hw.edit(root, src, "b", (48, 96), "movement", element=element,
                                replacement=replacement, submit_only=True)
                self.assertEqual(client.upload.call_count, 1)
                self.assertEqual(client.submit_happywan_video.call_count, 1)

    def test_balanced_ranges_and_limit(self):
        for count in (48, 719, 720, 721, 1080, 1081, 1290, 3491, 7200):
            parts = hw.plan_ranges(count)
            self.assertEqual((parts[0][0], parts[-1][1]), (0, count))
            self.assertTrue(all(48 <= b-a <= 720 for a, b in parts))
            self.assertTrue(all(a[1]-b[0] == 48 for a, b in zip(parts, parts[1:])))
        with self.assertRaises(ValueError):
            hw.dissolve((0, 648), (648, 1290), 648, 8)

    def test_overlap_does_not_shorten_source_clock(self):
        with tempfile.TemporaryDirectory() as td:
            target = Path(td) / "out.mp4"
            graph = "[0:v]null[v0];[1:v]null[v1];" + hw.dissolve((0, 72), (48, 120), 54, 12)
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=red:s=128x80:r=24:d=3",
                 "-f", "lavfi", "-i", "color=blue:s=128x80:r=24:d=3", "-filter_complex", graph,
                 "-map", "[game]", "-c:v", "libx264", target])
            self.assertEqual(video_info(target)["frames"], 120)
            red = run([FFMPEG, "-v", "error", "-i", target, "-vf", "scale=1:1,format=rgb24",
                       "-f", "rawvideo", "-"], binary=True)[::3]
            self.assertGreater(red[53], 240)
            self.assertTrue(90 < red[60] < 170)
            self.assertLess(red[67], 10)

    def test_timeout_does_not_consume_retry_or_reuse_attempt_number(self):
        self.assertTrue(hw.is_timeout({"error_message": "Generation timed out"}))
        history = [{"status": "failed", "timed_out": i == 9} for i in range(10)]
        self.assertEqual(hw.reserve(history, "retry", "night", [0, 90])["attempt"], 11)

    def test_four_timeouts_stop_even_with_unused_normal_retries(self):
        history = [{"status": "failed", "timed_out": True}] * 3
        hw.reserve(history, "retry", "night", [0, 90])
        with self.assertRaisesRegex(ValueError, "timeout retries exhausted"):
            hw.reserve(history + [history[0]], "retry", "night", [0, 90])

    def test_retries_do_not_reset_on_prompt_or_range_changes(self):
        history = []
        for n in range(10):
            row = hw.reserve(history, "residue" if n else "", str(n), [n, n + 90])
            history.append({**row, "status": "failed" if n % 2 else "succeeded"})
        with self.assertRaisesRegex(ValueError, "9 retries"):
            hw.reserve(history, "bad", "changed", [0, 100])
        with self.assertRaisesRegex(ValueError, "defect"):
            hw.reserve(history[:1], "", "same", [0, 100])
        with self.assertRaisesRegex(ValueError, "pending"):
            hw.reserve([{"status": "submitting"}], "seam", "new", [0, 90])

    def test_finish_multiple_overlaps_and_card(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source, target = root / "input.mp4", root / "out.mp4"
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=blue:s=128x80:r=24:d=8",
                 "-f", "lavfi", "-i", "sine=d=8", "-c:v", "libx264", "-c:a", "aac", source])
            parts = []
            for i, color in enumerate(("red", "green", "yellow")):
                take = root / f"take{i}.mp4"
                run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=128x80:r=24:d=3",
                     "-frames:v", "69", "-c:v", "libx264", take])
                parts.append({"range": [48*i, 48*i + 72], "raw": str(take), "dissolve": [48*i+4, 12]})
            filters, seams = hf.graph(parts, (128, 80))
            self.assertEqual(seams, [52, 58, 64, 100, 106, 112])
            hf.compose(source, parts, filters, (128, 80), target)
            self.assertEqual(delivery.inspect_encode(target, source, (128, 80), 1)[0], 192)
            if not importlib.util.find_spec("numpy"):
                return
            parts[1].update(dissolve=["auto", 10], window=[49, 69])
            self.assertIn(hf.graph(parts, (128, 80))[1][0], range(49, 60))

    def test_submit_once_and_resume_no_fallback(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            src = root / "src.mp4"
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:s=120x72:r=24:d=2",
                 "-c:v", "libx264", src])
            client, net = Mock(), Mock()
            client.GenerationFailed = type("GenerationFailed", (RuntimeError,), {})
            client.submit_happywan_video.return_value = {"generation_id": "one"}
            config = {"model": "happywan", "generation_mode": "edit"}
            client.wait.return_value = {"generation_id": "one", "generation_config": config}
            client.result_urls.return_value = ["mock"]
            net.download.side_effect = lambda _, dest: dest.write_bytes(src.read_bytes())
            args = (root, src, "K01", (0, 48), "night")
            with patch.object(hw.runtime, "require_lumos", return_value=(client, net)):
                with self.assertRaisesRegex(ValueError, "no previous"):
                    hw.edit(*args, style=True, retry="wrong segment")
                hw.edit(*args, style=True, submit_only=True)
                client.wait.side_effect = TimeoutError("local timeout")
                with self.assertRaises(TimeoutError):
                    hw.edit(*args, style=True)
                client.wait.assert_called_once_with("one", timeout=None)
                with self.assertRaisesRegex(ValueError, "pending"):
                    hw.edit(*args, style=True, retry="still running")
                client.wait.side_effect = None
                row = hw.edit(*args, style=True)
                self.assertEqual(hw.edit(*args, style=True), row)
                self.assertEqual(row["status"], "succeeded")
                self.assertEqual(client.submit_happywan_video.call_count, 1)
                self.assertEqual(client.submit_happywan_video.call_args.kwargs["mode"], "edit")
                self.assertIn("silhouette", row["prompt"])
                with self.assertRaises(ValueError):
                    hw.verify({"generation_id": "one", "generation_config": {"model": "wrong"}}, "one")
                client.submit_happywan_video.side_effect = TimeoutError("ack lost")
                with self.assertRaises(TimeoutError):
                    hw.edit(*args, style=True, retry="geometry drift")
                with self.assertRaisesRegex(ValueError, "unacknowledged"):
                    hw.edit(*args, style=True)
                client.generation.return_value = {"generation_id": "two", "generation_config": {
                    **config, "prompt": row["prompt"]}}
                resumed = hw.edit(*args, style=True, recover_id="two", submit_only=True)
                self.assertEqual((resumed["attempt"], resumed["generation_id"]), (2, "two"))
                self.assertEqual(client.submit_happywan_video.call_count, 2)
                client.submit_happywan_video.side_effect = None
                client.submit_happywan_video.return_value = {"generation_id": "three"}
                image = root / "duck.png"
                image.write_bytes(b"mock reference")
                target = dict(element="fish", replacement="duck")
                hw.edit(root, src, "K02", (0, 48), "duck", references=[image], submit_only=True, **target)
                self.assertEqual(len(client.submit_happywan_video.call_args.kwargs["images"]), 1)
                image.write_bytes(b"changed")
                with self.assertRaisesRegex(ValueError, "images"):
                    hw.edit(root, src, "K02", (0, 48), "duck", references=[image], submit_only=True, **target)
                self.assertEqual(client.submit_happywan_video.call_count, 3)

    def test_broad_change_is_not_lost_below_local_threshold(self):
        stats = {"broad": [0.5] * 48, "excess_block": [0] * 48, "excess": [6] * 48}
        stats["broad"][24] = 5
        flags = screening.join_flags(stats, [0, 12, 24, 24, 48])
        self.assertEqual([f["kind"] for f in flags], ["join", "seam-jump"])
        inner = screening.join_flags(stats, [12, 20, 28], [(12, 28)])
        self.assertEqual([(r["frame"], r["kind"]) for r in inner],
                         [(12, "join"), (20, "join"), (24, "seam-jump"), (28, "join")])
        with self.assertRaisesRegex(ValueError, "seam-jump"):
            delivery.validate_review({"final_flags": flags, "review_id": "test", "sha256": "sum"},
                                     {"summary": "looks ok", "review_id": "test"})

    def test_motion_and_sustained_miss(self):
        self.assertEqual(continuity.box_at([[0, 0, 0, 10, 10], [2, 4, 6, 8, 8]], 1), [2, 3, 9, 9])
        self.assertEqual(continuity.violations(list(enumerate([0, 1, 0, 0, 1])), .5, 1, 2),
                         ([[2, 4]], [[0, 1], [2, 4]]))
        with self.assertRaisesRegex(ValueError, "repair"):
            delivery.validate_review({"repairs": ["fish"]}, {"summary": "ok"})

    def test_repair_targets_the_visible_take_and_never_swaps_defects(self):
        plan = {"parts": [{"range": [0, 80]}, {"range": [48, 128]}, {"range": [128, 200], "hard_cut": True}]}
        bad = {"id": "net", "blocked": [[51, 55], [66, 69], [73, 76]], "kind": "carried",
               "next": "recover shape", "crop": "crop.png"}
        report = {"repairs": [bad], "review_id": "id", "sha256": "x", "final_flags": []}
        work = repair.diagnose(plan, report, [60, 66, 72])
        self.assertEqual([task["parts"] for task in work["tasks"]], [[0], [0, 1], [1]])
        fixed = {**report, "repairs": []}
        self.assertTrue(repair.improves(report, fixed))
        self.assertFalse(repair.improves(report, {**fixed, "final_flags": [{"kind": "seam-jump"}]}))
        self.assertFalse(repair.improves(report, {**report, "repairs": [{**bad, "id": "coat"}]}))
        self.assertFalse(repair.improves(fixed, fixed))

    def test_local_repair_selects_a_verified_alternative_without_generation(self):
        if not importlib.util.find_spec("cv2"):
            self.skipTest("optional opencv not installed")
        with tempfile.TemporaryDirectory() as td, patch.object(hw, "edit") as edit:
            root = Path(td)
            source, wrong, correct = root / "source.mp4", root / "wrong.mp4", root / "correct.mp4"
            for file, color in ((source, "white"), (wrong, "black"), (correct, "silver")):
                run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=160x96:r=24:d=2",
                     "-c:v", "libx264", file])
            plan = {"source": str(source), "destination": str(root / "final.mp4"), "actions": ["coat"],
                    "parts": [{"range": [0, 48], "raw": str(wrong), "alternatives": [str(correct)]}]}
            write(root / "continuity-plan.json", {"canvas": [160, 96], "checks": [
                {"kind": "player", "id": "white", "keys": [[6, 0, 0, 72, 96]],
                 "hsv": [[[0, 0, 130], [179, 60, 255]]], "min": .1}]})
            fixed = repair.repair(plan, root)
            self.assertEqual(read(fixed["selected_plan"])["parts"][0]["raw"], str(correct))
            self.assertEqual(fixed["diagnosis"]["decision"], "visual_review")
            self.assertEqual(sha(Path(fixed["candidate"])), read(root / "pending.json")["sha256"])
            self.assertFalse((root / "final.mp4").exists())
            self.assertFalse(edit.called)

    def test_detect_residue_and_missing_costume(self):
        try:
            import cv2
        except ImportError:
            self.skipTest("optional opencv not installed")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            clip = root / "clip.mp4"
            run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "color=white:s=160x96:r=24:d=1",
                 "-vf", "drawbox=x=0:y=0:w=80:h=96:color=red:t=fill:enable='between(n,5,10)'",
                 "-c:v", "libx264", clip])
            spec = write(root / "plan.json", {"canvas": [160, 96], "checks": [
                {"kind": "player", "id": "coat", "keys": [[6, 0, 0, 72, 96]],
                 "hsv": [[[0, 0, 130], [179, 60, 255]]], "min": .1},
                {"kind": "cleared", "id": "empty", "keys": [[0, 0, 0, 80, 96], [23, 0, 0, 80, 96]],
                 "hsv": [[[0, 150, 100], [12, 255, 255]]], "max": .05, "hold": 4}]})
            audit = continuity.audit(clip, spec, root)
            self.assertEqual(audit["decision"], "repair")
            self.assertEqual([r["blocked"] for r in audit["checks"]], [[[6, 7]], [[5, 11]]])

    def test_real_stage_rejects_wrong_costume_and_invalidates_plan(self):
        if not importlib.util.find_spec("cv2"):
            self.skipTest("optional opencv not installed")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            source, wrong = root / "src.mp4", root / "wrong.mp4"
            for path, color in [(source, "white"), (wrong, "black")]:
                run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"color={color}:s=160x96:r=24:d=2",
                     "-c:v", "libx264", path])
            plan = {"source": str(source), "destination": str(root / "final.mp4"),
                    "parts": [{"range": [0, 48], "raw": str(wrong)}], "actions": ["coat"]}
            spec = write(root / "continuity-plan.json", {"canvas": [160, 96], "checks": [
                {"kind": "player", "id": "white", "keys": [[6, 0, 0, 72, 96]],
                 "hsv": [[[0, 0, 130], [179, 60, 255]]], "min": .1}]})
            report = hf.finish(plan, root)
            self.assertEqual(report["repairs"][0]["blocked"], [[6, 7]])
            self.assertEqual(delivery.progress(root, report["context"], root / "delivery.json")["next"], "repair")
            with self.assertRaisesRegex(ValueError, "continuity defects"):
                hf.finish(plan, root, review={"review_id": report["review_id"], "summary": "ok"})
            with self.assertRaisesRegex(ValueError, "postprocess"):
                hf.finish(plan, root, source)
            plan["postprocess"] = "user-requested"
            good = hf.finish(plan, root, source)
            self.assertNotEqual(report["review_id"], good["review_id"])
            self.assertFalse(good["repairs"])
            spec.unlink()
            with self.assertRaisesRegex(ValueError, "changed"):
                hf.finish(plan, root, review={"review_id": good["review_id"], "summary": "ok"})

    def test_crowd_requires_multiple_bills_not_one_good_duck(self):
        if not importlib.util.find_spec("cv2"):
            self.skipTest("optional opencv not installed")
        import numpy as np
        score = continuity.metric({"hsv": [[[4, 166, 133], [14, 255, 255]]],
                                   "relative_to": [[[16, 110, 110], [34, 255, 255]]],
                                   "components": {"aspect": [.54, 3.2], "min_area": 70, "count": 2}}, Path("."))
        crop = np.full((60, 60, 3), (0, 210, 240), dtype=np.uint8)
        orange = (0, 80, 240)
        crop[5:15, 5:20] = orange
        crop[50:54, :] = orange  # long straight edge
        self.assertEqual(score(crop), 0)
        crop[20:30, 35:50] = orange
        self.assertGreater(score(crop), .06)
