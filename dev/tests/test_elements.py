"""Native-clock editing, review and publication with real media and a simulated HappyWan service."""
import shutil
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from PIL import Image

from lumos_api import lumos, net
from reskin import codex_image, element_render, elements, job, pipeline
from reskin.common import FFMPEG, probe, read, run, sha, video_info, write


class ElementTests(unittest.TestCase):
    def setUp(self):
        # These tests compare the exact 24 fps review bytes, including the original x264 settings.
        self.enterContext(patch.dict("os.environ", RESKIN_DELIVERY_FPS="24"))
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.original = self.root / "original.mp4"
        self.reference = self.root / "crate.png"
        pipeline.ff(["-f", "lavfi", "-i", "color=black:s=64x48:r=30:d=1", "-f", "lavfi", "-i",
                     "sine=frequency=330:duration=1", "-c:v", "libx264", "-c:a", "aac"], self.original)
        Image.new("RGB", (64, 48), "blue").save(self.reference)
        self.order = {"style": "elements", "sources": [str(self.original)], "output_root": str(self.root / "delivery"),
                      "variants": [
                          self.variant("蓝箱", "blue case", [[3, 6], [10, 20]], "BLUE_CASE"),
                          self.variant("红箱.mp4", "red case", [[2, 15]], "RED_CASE")]}
        self.folder, self.state = job.init(self.order, self.root / "run" / "temp")
        self.requests = {}
        self.enterContext(patch.object(lumos, "upload", side_effect=self.upload))
        self.submit = self.enterContext(patch.object(lumos, "submit_happywan_video", side_effect=self.submit_generation))
        self.enterContext(patch.object(lumos, "wait", side_effect=self.wait_generation))
        self.enterContext(patch.object(net, "download", side_effect=self.download_generation))

    def variant(self, name, replacement, ranges, prompt):
        return {"name": name, "element": "crate", "replacement": replacement, "ranges": ranges,
                "happywan": {"segments": [self.segment(span, prompt) for span in ranges]}}

    def segment(self, span, prompt):
        return {"range": span, "references": [str(self.reference)], "prompt": prompt}

    def upload(self, path, generation_type):
        path = Path(path)
        self.assertTrue(path.is_file())
        return {"media_id": str(path), "media_path": str(path), "media_url": path.as_uri(), "reference_type": "BASE"}

    def submit_generation(self, prompt, videos, *, images, **kwargs):
        [video] = videos
        self.assertEqual(kwargs, {"mode": "edit", "resolution": "1080P", "generate_audio": False})
        self.assertTrue(images)
        generation_id = f"generation-{len(self.requests) + 1}"
        self.requests[generation_id] = (video["media_path"], prompt)
        return {"generation_id": generation_id, "status": "Pending"}

    def wait_generation(self, generation_id, **kwargs):
        return {"generation_id": generation_id, "status": "Succeeded",
                "generation_config": {"model": lumos.HAPPYWAN_MODEL, "generation_mode": "edit"},
                "generations": {"media_result": [{"media_url": "https://test.invalid/" + generation_id}]}}

    def download_generation(self, url, destination, **kwargs):
        # Only the service is simulated. Upload clips, native-clock cuts, audio, previews and delivery are real.
        uploaded, prompt = self.requests[url.rsplit("/", 1)[-1]]
        destination = Path(destination)
        destination.parent.mkdir(parents=True, exist_ok=True)
        if "UNCHANGED" in prompt:
            filters = "null"
        elif "FLASH" in prompt:
            # A steady replacement with one bright picture in the middle of the generated clip.
            filters = ("drawbox=x=0:y=0:w=iw:h=ih:c=red:t=fill,"
                       "drawbox=x=0:y=0:w=iw:h=ih:c=white:t=fill:enable='eq(n,12)'")
        elif "LEFT_ONLY" in prompt:
            filters = "drawbox=x=0:y=0:w=iw/2:h=ih:c=red:t=fill"
        else:
            color = "blue" if "BLUE_CASE" in prompt else "red"
            filters = f"drawbox=x=0:y=0:w=iw:h=ih:c={color}:t=fill"
        pipeline.ff(["-i", uploaded, "-vf", filters, "-an", "-c:v", "libx264"], destination)
        return destination

    def action(self, cmd, index=0, at=None, **options):
        return elements.command(cmd, self.folder, self.state, self.state["variants"][index], at, **options)

    def approve(self, index=0):
        """Approve every segment, giving the synthetic footage's reason where screening flags a segment."""
        variant = self.state["variants"][index]
        report = read(self.folder / "elements" / variant["id"] / "check.json")
        for row in report["segments"]:
            note = "Synthetic test fills: the instant color swaps are the intended replacement." if row["flags"] else None
            self.action("approve", index, segment=f"{variant['id']}:{row['id']}", reason=note)
        return self.action("approve", index)

    def reviewed(self, report):
        notes = read(Path(report["template"]))
        notes.update(watched_full_speed=True, playback_and_audio="Continuous colour transitions and source tone.",
                     protected_content="The original black surround is stable.", boundary_observation="No end card.",
                     source_card_frame=report["frames"], candidate_card_frame=report["frames"])
        for action in notes["actions"]:
            notes["actions"][action] = "The synthetic colour appears and leaves in the target interval."
        for group in notes["flag_groups"]:
            group["disposition"] = "intended_change"
            group["reason"] = "The synthetic fill switches at the planned cut."
        return notes

    def deliver(self, index=0):
        report = self.action("assemble", index)
        return self.action("publish", index, final_review=self.reviewed(report))

    def plan(self, variants):
        args = Namespace(command="plan", only=None, segment=None, input=write(self.root / "plan.json",
                         {"variants": variants}), accept=None, covers=[], reason=None, redo=False, generation_id=None, at=None)
        output = StringIO()
        with redirect_stdout(output):
            elements.dispatch(args, self.folder, self.state)
        self.state = job.load(self.folder)
        return output.getvalue()

    @staticmethod
    def pixels(path, *filters):
        return run([FFMPEG, "-v", "error", "-i", path, "-map", "0:v:0", *filters, "-pix_fmt", "rgb24",
                    "-f", "rawvideo", "-"], binary=True)

    @staticmethod
    def pixel(rgb, width, height, frame, x, y):
        pos = ((frame * height + y) * width + x) * 3
        return rgb[pos:pos + 3]

    def test_model_segments_native_frame_ranges_original_audio_names_and_approval(self):
        for index in range(2):
            with self.subTest(index=index):
                variant = self.state["variants"][index]
                receipt = self.action("render", index)
                self.assertEqual([g["range"] for g in receipt["generations"]], [[0, 30]])
                for generation in receipt["generations"]:
                    self.assertEqual(generation["model"], lumos.HAPPYWAN_MODEL)
                    self.assertIn(generation["generation_id"], self.requests)
                    self.assertEqual(len(generation["raw_sha256"]), 64)
                with self.assertRaisesRegex(ValueError, "check"):
                    self.action("approve", index)
                self.assertEqual(self.action("check", index, at=0.2)["frames"], [6])
                report = self.action("check", index)
                self.assertTrue(all(Path(p).is_file() for p in report["sheets"]))
                self.assertIn(29, report["frames"])
                self.assertEqual([r["frames"] for r in report["motion_clips"].values()], [[0, 30]])
                self.approve(index)
                render = Path(receipt["video"])
                if index == 0:
                    # Older versions published the native-clock review render and recorded its hash.
                    legacy = Path(self.state["delivery_dir"]) / (variant["name"] + ".mp4")
                    legacy.parent.mkdir(exist_ok=True)
                    shutil.copyfile(render, legacy)
                    write(render.parent / "delivery.json", {"path": str(legacy), "sha256": sha(legacy)})
                report = self.action("assemble", index)
                self.assertTrue(Path(report["candidate"]).is_relative_to(self.folder))
                destination = Path(self.state["delivery_dir"]) / (variant["name"] + ".mp4")
                if index == 0:
                    self.assertEqual(sha(destination), sha(render))
                else:
                    self.assertFalse(destination.exists())
                notes = self.reviewed(report)
                delivery = Path(self.action("publish", index, final_review=notes))
                self.assertEqual(delivery.parent, Path(self.order["output_root"]).resolve())
                self.assertEqual(delivery.name, ("蓝箱.mp4", "红箱.mp4")[index])
                self.assertEqual(self.action("publish", index, final_review=notes), str(delivery))
                self.assertEqual(sha(delivery), report["sha256"])
                self.assertEqual(elements.packet_times(delivery), [n / 24 for n in range(24)])
                video, sound = probe(delivery)["streams"]
                self.assertEqual((video["codec_name"], sound["codec_name"], sound["sample_rate"], sound["channels"]),
                                 ("h264", "aac", "44100", 2))
                self.assertIn(b"crf=22.0", delivery.read_bytes())
                audio = ["-map", "0:a:0", "-c", "copy", "-f", "hash", "-"]
                self.assertEqual(run([FFMPEG, "-v", "error", "-i", render, *audio]),
                                 run([FFMPEG, "-v", "error", "-i", self.original, *audio]))
                rgb = self.pixels(render)
                for frame in range(30):
                    edited = any(a <= frame < b for a, b in variant["ranges"])
                    channel = 2 if index == 0 else 0
                    self.assertEqual(self.pixel(rgb, 64, 48, frame, 20, 10)[channel] > 180, edited, frame)
                rgb = self.pixels(delivery)
                expected = self.pixels(render, "-vf", "fps=24")
                for frame in range(24):
                    self.assertEqual(self.pixel(rgb, 64, 48, frame, 20, 10)[channel] > 180,
                                     self.pixel(expected, 64, 48, frame, 20, 10)[channel] > 180)

    def test_delivery_samples_raw_motion_once_on_the_24fps_clock(self):
        pipeline.ff(["-f", "lavfi", "-i", "color=black:s=64x48:r=60:d=4",
                     "-c:v", "libx264"], self.original)
        raw = self.root / "numbered.mkv"
        pipeline.ff(["-f", "lavfi", "-i", "color=black:s=64x48:r=24",
                     "-vf", "geq=lum=16+2*N:cb=128:cr=128", "-frames:v", "94", "-c:v", "ffv1"], raw)
        result = self.root / "delivery.mp4"
        generation = {"range": [0, 240], "raw": str(raw), "width": 64, "height": 48,
                      "raw_duration": 94 / 24, "input_frames_24fps": 96}
        elements.compose({"path": str(self.original)}, {"ranges": [[0, 240]]}, [generation], result, delivery=True)
        def levels(path):
            pixels = self.pixels(path)
            return [pixels[i] for i in range(0, len(pixels), 64 * 48 * 3)]
        expected = levels(raw)
        matched = [min(range(94), key=lambda n: abs(expected[n] - level)) for level in levels(result)]
        self.assertEqual(len(matched), 96)
        self.assertEqual(sorted(set(matched)), list(range(94)))
        self.assertEqual(matched, sorted(matched))

    def test_first_generated_picture_is_visible_on_a_cut_rounded_to_an_earlier_tick(self):
        pipeline.ff(["-f", "lavfi", "-i", "color=black:s=64x48:r=60:d=1", "-c:v", "libx264"], self.original)
        raw = self.root / "white.mp4"
        pipeline.ff(["-f", "lavfi", "-i", "color=white:s=64x48:r=24:d=1", "-c:v", "libx264"], raw)
        output = self.root / "delivery.mp4"
        generation = {"range": [3, 33], "raw": str(raw), "width": 64, "height": 48,
                      "raw_duration": 1, "input_frames_24fps": 12}
        elements.compose({"path": str(self.original)}, {"ranges": [[3, 33]]}, [generation], output, delivery=True)
        pixels = self.pixels(output)
        white = [self.pixel(pixels, 64, 48, n, 20, 10)[0] > 200 for n in range(24)]
        self.assertEqual(white, [False] + [True] * 12 + [False] * 11)

    def test_creative_directions_are_not_rejected_by_keyword(self):
        first, second = self.order["variants"]
        self.plan([{**first, "element": "钞票旁边的车斗", "replacement": "机械风冰冻货箱"},
                   {**second, "element": "主角背上的货物", "replacement": "覆冰的机器人模型"}])
        self.assertEqual(len(self.state["variants"]), 2)
        self.assertEqual(self.action("render")["generations"][0]["generation_id"], "generation-1")
        prompt = self.requests["generation-1"][1]
        self.assertIn(element_render.CASH_GUIDANCE, prompt)
        self.assertIn(element_render.PROTAGONIST_GUIDANCE, prompt)

    def test_player_is_protected_in_targets_stages_and_reference_images(self):
        item = dict(name="队列", element="围栏外顾客", replacement="熊猫顾客", ranges=[[0, 30]])
        for actor in ("蓝衣主角", "所有人物", "the player", "main character"):
            with self.subTest(actor=actor), self.assertRaisesRegex(ValueError, "主角"):
                self.plan([{**item, "element": actor}])
        for key, prompt in [("prompt", "把输入视频中所有的人物统一替换为黑白大熊猫角色"),
                            ("prompt", "主角也换成熊猫"), ("reference_prompt", "Turn the player into a panda."),
                            ("reference_prompt", "替换蓝衣主角")]:
            stage = {"range": [0, 30], "prompt": "只换顾客", key: prompt}
            with self.subTest(prompt=prompt), self.assertRaisesRegex(ValueError, "主角"):
                self.plan([{**item, "happywan": {"stages": [stage]}}])
        self.submit.assert_not_called()
        self.plan([item])
        [image] = self.state["variants"][0]["happywan"]["image_tasks"].values()
        self.assertIn("Never replace the player", image["prompt"])

    def test_product_design_follows_raw_ingredient_through_reference_render_and_review(self):
        item = dict(name="菠萝", element="肉排", replacement="带绿叶的菠萝",
                    product="有圆孔的金黄烤菠萝圈", ranges=[[0, 30]])
        self.plan([item])
        variant = self.state["variants"][0]
        [task] = variant["happywan"]["image_tasks"].values()
        self.assertIn(item["product"], task["prompt"])
        self.assertIn(element_render.PRODUCT_GUIDANCE, task["prompt"])
        self.plan([{**item, "references": [str(self.reference)]}])
        self.action("render")
        prompt = self.requests["generation-1"][1]
        self.assertIn(item["product"], prompt)
        self.assertIn("order bubbles", prompt)
        report = self.action("assemble")
        self.assertTrue(any("主角" in action for action in report["actions"]))
        self.assertTrue(any(item["product"] in action for action in report["actions"]))
        self.assertTrue(any("订单" in action for action in report["actions"]))
        self.assertTrue(any("空台" in action and "售出" in action for action in report["actions"]))

    def test_product_must_be_consistent_in_custom_stages(self):
        variant = self.order["variants"][0]
        variant["product"] = "烤玉米"
        variant["happywan"]["segments"][1]["product"] = "牛排"
        with self.assertRaisesRegex(ValueError, "conflicting processed product"):
            self.plan([variant])
        self.submit.assert_not_called()

    def test_codex_reference_generation_and_reuse(self):
        variant = self.order["variants"][0]
        stage = variant["happywan"]["segments"][0]
        del stage["references"]
        stage.update(reference_frame=4, reference_prompt="Show the blue case.")
        self.plan([variant])
        def generate(prompt, dst, refs, aspect, on_thread):
            on_thread("image-1")
            shutil.copyfile(self.reference, dst)
            return dst
        with patch.object(codex_image, "generate", side_effect=generate) as submit:
            refs = self.action("refs")["references"]
            self.assertTrue(all(Path(p).is_file() for p in refs))
            self.action("refs")
            submit.assert_called_once()
            self.assertIn("Show the blue case.", submit.call_args.args[0])
            self.assertEqual(read(Path(refs[0]).parent / "request.json")["model"], pipeline.IMAGE_MODEL)
        self.submit.assert_not_called()

    def test_reject_second_target_before_two_stages_are_merged(self):
        variant = {"name": "fish", "element": "鱼", "replacement": "龙虾", "ranges": [[2, 18]],
                   "happywan": {"stages": [{"range": [2, 8], "prompt": "捞起"},
                                          {"range": [8, 18], "prompt": "入列",
                                           "target": {"element": "顾客", "replacement": "白熊"}}]}}
        with self.assertRaisesRegex(ValueError, "exactly one element"):
            self.plan([variant])
        self.submit.assert_not_called()

    def test_separate_intervals_cannot_change_targets_and_references_keep_one_design(self):
        variant = {"name": "two", "targets": [
            {"element": "crate", "replacement": "blue case", "ranges": [[2, 8]]},
            {"element": "cart", "replacement": "steel tray", "ranges": [[12, 20]]}],
            "happywan": {"stages": [{"range": [2, 8], "prompt": "case"}, {"range": [12, 20], "prompt": "tray"}]}}
        with self.assertRaisesRegex(ValueError, "exactly one element"):
            self.plan([variant])
        self.submit.assert_not_called()
        variant["targets"] = [{"element": "crate", "replacement": "blue case", "ranges": [[2, 8], [12, 20]]}]
        variant["happywan"]["stages"][1]["prompt"] = "case in transit"
        self.plan([variant])
        prompts = [task["prompt"] for task in self.state["variants"][0]["happywan"]["image_tasks"].values()]
        self.assertEqual(len(prompts), 2)
        self.assertTrue(all("blue case" in p and "steel tray" not in p and "queuing" in p for p in prompts))

    def test_several_variants_submit_before_any_waits(self):
        events = []
        self.submit.side_effect = lambda *a, **k: events.append("submit") or self.submit_generation(*a, **k)
        waiting = self.wait_generation
        with patch.object(lumos, "wait", side_effect=lambda gid, **k: events.append("wait") or waiting(gid)):
            args = Namespace(command="render", only=None, segment=None, input=None, accept=None, covers=[],
                             reason=None, redo=False, generation_id=None, at=None)
            with redirect_stdout(StringIO()):
                elements.dispatch(args, self.folder, self.state)
        self.assertEqual(events[:2], ["submit", "submit"])
        self.assertEqual(self.submit.call_count, 2)
        self.assertTrue(all(self.action("status", i)["rendered"] for i in range(2)))

    def test_uncertain_batch_post_is_not_retried_during_collection(self):
        def start(*args, **kwargs):
            if "BLUE_CASE" in args[0]:
                raise TimeoutError("no acknowledgement")
            return self.submit_generation(*args, **kwargs)

        self.submit.side_effect = start
        args = Namespace(command="render", only=None, segment=None, input=None, accept=None, covers=[],
                         reason=None, redo=False, generation_id=None, at=None)
        with redirect_stdout(StringIO()), self.assertRaisesRegex(ValueError, "V01: no acknowledgement"):
            elements.dispatch(args, self.folder, self.state)
        self.assertEqual(self.submit.call_count, 2)
        self.assertFalse(self.action("status", 0)["rendered"])
        self.assertTrue(self.action("status", 1)["rendered"])
        self.assertEqual(len(list((self.folder / "elements/clips").glob("*/original.mp4"))), 1)

    def test_submit_and_collect_then_publish_compact_review_without_separate_approval(self):
        with patch.object(lumos, "wait", side_effect=AssertionError("polled in submit-only")):
            first = self.action("render", submit_only=True)
            self.assertEqual(first["submitted"], ["generation-1"])
            self.assertEqual(self.action("render", submit_only=True), first)
        self.action("render")
        self.assertEqual(self.submit.call_count, 1)
        self.assertEqual(self.action("status")["next"], "assemble")
        report = self.action("assemble")
        self.assertTrue(self.action("status")["checked"])
        self.assertEqual(self.action("status")["next"], "publish")
        def publish(token, reason):
            return json.loads(run([sys.executable, "-B", "-m", "reskin", "publish", "--job-dir", self.folder,
                                   "--only", "V01", "--reviewed", token, "--reason", reason]))["result"]
        with self.assertRaisesRegex(RuntimeError, "different candidate"):
            publish("old", "测试")
        with self.assertRaisesRegex(RuntimeError, "explanation"):
            publish(report["review_id"], " ")
        reason = "测试色块与提示位置一致，切换符合预期。"
        output = Path(publish(report["review_id"], reason))
        self.assertEqual(sha(output), report["sha256"])
        self.assertEqual(self.action("status")["next"], "done")
        receipt = read(self.folder / "elements/V01/delivery.json")
        self.assertEqual(receipt["review"]["summary"], reason)
        self.assertEqual(set(receipt["review"]["flag_ids"]),
                         set(report["segment_flags"]) | {f["id"] for f in report["final_flags"]})
        Path(report["candidate"]).write_bytes(b"changed")
        with self.assertRaisesRegex(RuntimeError, "candidate changed"):
            publish(report["review_id"], reason)
        self.assertEqual(sha(output), receipt["sha256"])

    def test_many_action_notes_use_the_same_semantic_cuts_as_style_edits(self):
        times = [i / 30 for i in range(2101)]
        survey = {"non_game": [{"start": 7, "end": 9}], "end_card_start": 65,
                  "cuts": [{"time": 34, "kind": "hard_cut"}, {"time": 48, "kind": "action"}]}
        spans = [[0, 210], [270, 1950]]
        stages = [self.segment([a, min(a + 17, end)], f"stage at {a}") for start, end in spans
                  for a in range(start, end, 17)]
        planned = element_render.plan({"stages": stages}, spans, "V01", times, survey)["segments"]
        expected = pipeline.build_plan({"frames": 70 * 24}, survey)["segments"]
        self.assertEqual([row.get("continuous", False) for row in planned], [s["continuous"] for s in expected])
        self.assertEqual([row["range"] for row in planned],
                         [[round(x * 30 / 24) for x in s["frames"]] for s in expected])
        self.assertLess(len(planned), len(stages))
        self.assertTrue(all(len(s["references"]) == 1 for s in planned))

    def test_protected_delivery_and_reference_changes(self):
        self.action("render")
        self.action("check")
        self.approve()
        output = Path(self.state["delivery_dir"]) / "蓝箱.mp4"
        output.parent.mkdir(exist_ok=True)
        output.write_bytes(b"unrelated")
        with self.assertRaisesRegex(FileExistsError, "already occupied"):
            self.deliver()
        self.assertEqual(output.read_bytes(), b"unrelated")
        Image.new("RGB", (64, 48), "green").save(self.reference)
        with self.assertRaises(ValueError):
            self.action("assemble")

    def test_conflicting_variant_names_and_paths(self):
        for name in ("../unsafe", "蓝箱.MP4", "con", "NUL.mp4"):
            with self.subTest(name=name):
                self.order["variants"][1]["name"] = name
                with self.assertRaises(ValueError):
                    elements.variants_from_order(self.order, self.state["sources"], self.root / "delivery")

    def test_replanning_one_variant_preserves_sibling_and_blocks_stale_publication(self):
        for index in range(2):
            self.action("render", index)
            self.action("check", index)
            self.approve(index)
        before = self.state
        self.order["variants"][0] = self.variant("蓝箱", "blue case", [[7, 16]], "BLUE_CASE")
        self.plan(self.order["variants"])
        with self.assertRaises(ValueError):
            elements.command("assemble", self.folder, before, before["variants"][0])
        with self.assertRaises(ValueError):
            self.action("assemble", 0)
        self.assertTrue(Path(self.deliver(1)).is_file())

    def test_target_selection_and_named_motion_without_regeneration(self):
        before = self.action("render")
        self.action("check")
        self.approve()
        selection = {"reason": "The crate crosses the center repeatedly. The furnace stays at the edge.",
                     "frames": {"peak": 12, "early": 1, "repeat": [16, 18]}}
        variant = self.order["variants"][0]
        variant.update(target_selection=selection, review_frames=[24], motion_review={"crossing": [7, 13]})
        self.assertIn(selection["reason"], self.plan(self.order["variants"]))
        self.assertFalse(self.action("status")["approved"])
        self.assertTrue(self.action("status")["rendered"])
        num_calls = self.submit.call_count
        self.assertEqual(before, self.action("render"))
        self.assertEqual(num_calls, self.submit.call_count)
        page = self.action("check")
        self.assertTrue(page["approved"])
        self.assertEqual(page["target_selection"], selection)
        self.assertEqual(page["frames"][:4], [12, 1, 16, 18])
        self.assertIn(24, page["frames"])
        self.assertEqual(len(page["frames"]), len(set(page["frames"])))
        with Image.open(page["sheets"][0]) as sheet:
            self.assertGreater(sheet.getpixel((350, 50))[2], 200)
            self.assertLess(sheet.getpixel((1010, 50))[2], 30)
        clip = Path(page["motion_clips"]["crossing"]["video"])
        self.assertEqual([r["frames"] for r in page["motion_clips"].values()], [[0, 7], [7, 13], [13, 30]])
        self.assertEqual(video_info(clip)["frames"], 6)
        self.approve()
        clip.write_bytes(b"stale review media")
        with self.assertRaisesRegex(ValueError, "check"):
            self.action("approve")
        # Approval follows the generation, as for style segments: rebuilt evidence keeps it.
        self.assertTrue(self.action("check")["approved"])
        self.assertEqual(video_info(clip)["frames"], 6)

    def test_overlap_rejected_but_same_target_with_gaps_can_be_delivered(self):
        variant = {"name": "two-targets", "ranges": [[3, 11]],
                   "targets": [{"element": "left object", "replacement": "red case", "ranges": [[3, 11], [14, 18]],
                                "target_selection": {"frames": {"clear": 4}}},
                               {"element": "right object", "replacement": "blue pot",
                                "target_selection": {"frames": {"clear": 9}}}],
                   "happywan": {"segments": [self.segment([3, 11], "BOTH_OBJECTS"), self.segment([14, 18], "LEFT_ONLY")]},
                   "motion_review": {"交叠与退场": [2, 12], "第二次出现": [13, 19]}}
        with self.assertRaisesRegex(ValueError, "exactly one element"):
            self.plan([variant])
        self.submit.assert_not_called()
        variant["targets"].pop()
        variant["targets"][0]["target_selection"]["frames"]["clear"] = [4, 9]
        variant["happywan"]["segments"][0]["prompt"] = "LEFT_ONLY"
        self.plan([variant])
        spec = self.state["variants"][0]
        self.assertEqual(spec["ranges"], [[3, 11], [14, 18]])
        self.assertEqual(len(spec["targets"]), 1)
        receipt = self.action("render")
        self.assertEqual(len(receipt["generations"]), 1)
        report = self.action("check")
        self.assertEqual(report["targets"], spec["targets"])
        self.assertEqual(report["frames"][:2], [4, 9])
        self.assertEqual(read(self.folder / "elements/V01/check.json")["motion_clips"], report["motion_clips"])
        with patch.object(elements.review, "motion_clip", side_effect=AssertionError):
            self.assertEqual(self.action("check")["motion_clips"], report["motion_clips"])
        self.approve()
        delivery = Path(self.deliver())
        self.assertEqual(list(delivery.parent.glob("*.mp4")), [delivery])
        rgb = self.pixels(receipt["video"])
        for n in range(30):
            self.assertEqual(self.pixel(rgb, 64, 48, n, 8, 24)[0] > 128, 3 <= n < 11 or 14 <= n < 18)
            self.assertLess(self.pixel(rgb, 64, 48, n, 53, 24)[2], 30)
        for clip in report["motion_clips"].values():
            first, end = clip["frames"]
            media = Path(clip["video"])
            self.assertEqual(clip["sha256"], sha(media))
            self.assertEqual(video_info(media)["frames"], end - first)
            actual = self.pixels(media)
            for i, n in enumerate(range(first, end)):
                self.assertLess(max(self.pixel(actual, 128, 72, i, 8, 48)), 30)
                self.assertEqual(self.pixel(actual, 128, 72, i, 72, 48)[0] > 128, 3 <= n < 11 or 14 <= n < 18)
                self.assertLess(self.pixel(actual, 128, 72, i, 117, 48)[2], 30)

    def test_distinct_replacements_across_variants_including_singleton_targets(self):
        first, second = self.order["variants"]
        first["targets"] = [{"element": first.pop("element"), "replacement": "Steel Tray", "replacement_key": "Ｃool Box"}]
        first.pop("replacement")
        for name, key in (("别的描述", "coolbox"), ("steel   ＴＲＡＹ", None), ("CoolBox", None)):
            with self.subTest(name=name):
                second["replacement"] = name
                if key:
                    second["replacement_key"] = key
                else:
                    second.pop("replacement_key", None)
                notes = json.loads(self.plan(self.order["variants"]))["notes"]
                self.assertIn("V01", notes[0])
        second["replacement"] = "distinct basket"
        self.plan(self.order["variants"])
        self.assertEqual(len(self.state["variants"]), 2)

    def test_motion_intervals_use_valid_native_bounds(self):
        variant = self.order["variants"][0]
        for invalid in ({"action": [9, 9]}, {"action": [-1, 4]}, {"": [0, 5]}, [0, 5]):
            with self.subTest(invalid=invalid):
                variant["motion_review"] = invalid
                with self.assertRaisesRegex(ValueError, "motion_review"):
                    self.plan(self.order["variants"])
        variant["motion_review"] = {"past end": [24, 31]}
        with self.assertRaisesRegex(ValueError, "exceeds source"):
            self.plan(self.order["variants"])
        self.submit.assert_not_called()

    def test_source_first_survey_native_clock_and_full_vfr_motion_hold(self):
        pipeline.ff(["-f", "lavfi", "-i", "testsrc2=s=64x48:r=30:d=1", "-f", "lavfi", "-i",
                     "sine=frequency=330:duration=1", "-vf", r"select=not(between(n\,4\,10)),setpts=PTS+0.1/TB",
                     "-fps_mode:v", "passthrough", "-c:v", "libx264", "-c:a", "aac"], self.original)
        order = dict(self.order)
        del order["variants"]
        folder, state = job.init(order, self.root / "survey-first" / "temp")
        self.assertEqual(state["variants"], [])
        offset = float(probe(self.original)["streams"][0]["start_time"])
        self.assertGreater(offset, 0)
        times = elements.playback_times(self.original)
        self.assertAlmostEqual(times[0], offset, delta=.001)
        self.assertAlmostEqual(times[4] - times[3], 8 / 30, delta=.001)
        delivered = folder / "delivered.mp4"
        elements.compose({"path": str(self.original)}, {"ranges": []}, [], delivered, delivery=True)
        clock = elements.playback_times(delivered)
        self.assertAlmostEqual(clock[0], offset, delta=1/24)
        for prev, current in zip(clock, clock[1:]):
            self.assertAlmostEqual(current - prev, 1/24)
        intervals = {"irregular": [1, 4], "occlusion": [1, 4], "end": [len(times) - 2, len(times)]}
        with patch.object(elements.review, "motion_clip", wraps=elements.review.motion_clip) as make_clip:
            clips = elements.motion_evidence(self.original, self.original, intervals, times, video_info(self.original),
                                             folder, {})
        self.assertEqual(make_clip.call_count, 2)
        self.assertEqual(clips["irregular"], clips["occlusion"])
        for evidence in clips.values():
            start, end = evidence["frames"]
            got = elements.packet_times(evidence["video"])
            self.assertEqual(len(got), end - start)
            for expected, actual in zip(times[start:end], got):
                self.assertAlmostEqual(expected - times[start], actual, delta=.001)
            until = times[end] if end < len(times) else times[0] + video_info(self.original)["duration"]
            self.assertAlmostEqual(video_info(evidence["video"])["duration"], until - times[start], delta=.001)

    def screened(self, prompt):
        variant = self.variant("屏检", "screened case", [[0, 30]], prompt)
        self.plan([variant])
        self.action("render")
        return self.action("check")

    def test_screening_flags_a_one_frame_flash_with_strips_and_six_samples_per_second(self):
        report = self.screened("FLASH")
        [row] = report["segments"]
        self.assertEqual(row["id"], "K01")
        self.assertEqual(row["sample_fps"], 6)
        frames = 0
        for page in row["sheets"]:
            self.assertTrue(Path(page).is_file())
        self.assertEqual(len(row["sheets"]), 1)
        kinds = {flag["kind"] for flag in row["flags"]}
        self.assertIn("flicker", kinds)
        flash = next(flag for flag in row["flags"] if flag["kind"] == "flicker")
        self.assertIn(flash["frame"], range(13, 18))
        self.assertTrue(all(Path(p).is_file() for p in row["strips"]))
        self.assertTrue(any(flash["id"] in Path(p).stem for p in row["strips"]))
        self.assertTrue(Path(report["timeline"]).is_file())
        self.assertIn(flash["id"], report["open_flags"])
        with self.assertRaisesRegex(ValueError, "screening flagged V01:K01"):
            self.action("approve")
        self.assertTrue(self.action("approve", reason="拾取亮光与原片一致。")["approved"])
        self.assertTrue(read(self.folder / "elements/V01/approvals.json")["K01"]["flags"])
        self.assertTrue(Path(self.deliver()).is_file())

    def test_screening_flags_a_replacement_that_never_appears(self):
        report = self.screened("UNCHANGED")
        self.assertIn("unchanged", {flag["kind"] for flag in report["segments"][0]["flags"]})

    def test_assembly_recovers_older_incomplete_strips_without_resubmitting(self):
        report = self.screened("FLASH")
        [row] = report["segments"]
        self.assertTrue(row["flags"])
        for image in row["strips"]:
            Path(image).unlink()
        row["strips"] = []
        write(self.folder / "elements/V01/check.json", report)
        staged = self.action("assemble")
        self.assertTrue(staged["segment_flags"])
        for flag in staged["segment_flags"].values():
            self.assertTrue(Path(flag["strip"]).is_file())
        self.assertEqual(self.submit.call_count, 1)

    def test_cli_repair_requires_review_of_exact_bytes_and_every_flag(self):
        self.screened("FLASH")
        self.approve()
        review_file = self.root / "observations.json"
        def cli(command, *extra):
            result = run([sys.executable, "-m", "reskin", command, "--job-dir", self.folder,
                          "--only", "V01", *extra])
            return json.loads(result)["result"]

        write(review_file, {})
        with self.assertRaisesRegex(RuntimeError, "assemble a final candidate"):
            cli("publish", "--input", review_file)
        standard = cli("assemble")
        prior = self.reviewed(standard)
        repair = self.root / "repaired.mp4"
        pipeline.ff(["-i", standard["candidate"], "-vf", "hflip", "-c:v", "libx264", "-crf", "22",
                     "-c:a", "copy"], repair)
        with self.assertRaisesRegex(RuntimeError, "postprocess"):
            cli("assemble", "--candidate", repair)
        with self.assertRaisesRegex(RuntimeError, "retry budget"):
            cli("assemble", "--candidate", repair, "--postprocess", "exhausted:1")
        repaired = cli("assemble", "--candidate", repair, "--postprocess", "user-requested")
        self.assertEqual(repaired["postprocess"], "user-requested")
        self.assertEqual(sha(repair), repaired["sha256"])
        self.assertNotEqual(prior["sha256"], repaired["sha256"])
        write(review_file, prior)
        with self.assertRaisesRegex(RuntimeError, "different candidate"):
            cli("publish", "--input", review_file)
        write(review_file, read(repaired["template"]))
        with self.assertRaisesRegex(RuntimeError, "full-speed playback"):
            cli("publish", "--input", review_file)
        notes = self.reviewed(repaired)
        self.assertTrue(notes["flag_groups"])
        groups = notes.pop("flag_groups")
        write(review_file, {**notes, "flag_groups": groups[1:]})
        with self.assertRaisesRegex(RuntimeError, "missing"):
            cli("publish", "--input", review_file)
        combined = {"ids": [i for g in groups for i in g["ids"]], "reason": "Synthetic fill cuts."}
        notes["flag_groups"] = [combined]
        write(review_file, notes)
        with self.assertRaisesRegex(RuntimeError, "resolved disposition"):
            cli("publish", "--input", review_file)
        combined["disposition"] = "intended_change"
        write(review_file, {**notes, "candidate_card_frame": notes["source_card_frame"] - 2})
        with self.assertRaisesRegex(RuntimeError, "end-card frames"):
            cli("publish", "--input", review_file)
        write(review_file, notes)
        candidate = Path(repaired["candidate"])
        candidate.write_bytes(b"unreviewed replacement")
        with self.assertRaisesRegex(RuntimeError, "candidate changed"):
            cli("publish", "--input", review_file)
        dest = Path(self.state["delivery_dir"]) / (self.state["variants"][0]["name"] + ".mp4")
        self.assertFalse(dest.exists())
        shutil.copyfile(repair, candidate)
        # Migrate a repair published by an older script using the previous handoff's exact checksum.
        shutil.copyfile(standard["candidate"], dest)
        with self.assertRaisesRegex(RuntimeError, "already occupied"):
            cli("publish", "--input", review_file)
        notes["previous_delivery_sha256"] = standard["sha256"]
        write(review_file, notes)
        self.assertEqual(cli("publish", "--input", review_file), str(dest))
        self.assertEqual(sha(dest), repaired["sha256"])
        self.assertEqual(read(self.folder / "elements/V01/delivery.json")["review"], notes)

    def test_strips_cover_all_flags_and_all_joins_above_24(self):
        from reskin import screening
        flags = [{"id": f"K01-F{i:02d}", "frame": 2*i, "score": i} for i in range(1, 135)]
        seams = [*range(1, 61, 2), 64]
        stats = {"excess": [0] * 270, "excess_block": [0] * 270}
        events = screening.strip_events(flags, seams, stats, "K01-")
        self.assertTrue({f["id"] for f in flags} <= {e["id"] for e in events})
        self.assertTrue(set(seams) <= {e["frame"] for e in events})
        self.assertEqual(len(events), 134 + 30)

    def test_final_review_flags_two_original_gameplay_frames_before_card(self):
        from reskin import delivery
        source = self.root / "game-and-card.mp4"
        repaired = self.root / "early-cut.mp4"
        pipeline.ff(["-f", "lavfi", "-i", "color=black:s=160x96:r=24:d=2", "-vf",
                     "drawbox=color=white:t=fill:enable='gte(n,24)'", "-c:v", "libx264"], source)
        pipeline.ff(["-i", source, "-vf", "drawbox=color=red:t=fill:enable='lt(n,22)'",
                     "-c:v", "libx264", "-crf", "22"], repaired)
        report = delivery.stage(self.folder / "final-review", source, "test", None, repaired, size=(160, 96),
                                audio_tracks=0, actions=["opening"], flags={}, card_seconds=1.0, postprocess="user-requested")
        self.assertEqual(report["planned_card_frame"], 24)
        self.assertTrue(all(Path(p).is_file() for p in report["boundary_sheets"]))
        self.assertIn([22, 24], [f["frames"] for f in report["final_flags"] if f["kind"] == "early-return"])

    @patch.object(pipeline, "MAX_RETRIES", 2)
    def test_redo_then_select_best_of_three_generations(self):
        self.screened("BLUE_CASE")
        with self.assertRaisesRegex(ValueError, "explanation"):
            self.action("redo", segment="V01:K01", reason="  ")
        for attempt in (2, 3):
            result = self.action("redo", segment="V01:K01", reason=f"Attempt {attempt - 1} drifts at 0.4 s.")
            self.assertEqual(result["rejected"], f"generation-{attempt - 1}")
            with self.assertRaisesRegex(ValueError, "render"):
                self.action("check")
            self.assertEqual(self.action("render")["generations"][0]["generation_id"], f"generation-{attempt}")
        status = self.action("status")
        self.assertEqual(status["segments"][0]["retries"], 2)
        with self.assertRaisesRegex(ValueError, "3-submission"):
            self.action("redo", segment="V01:K01", reason="Still drifting.")
        with self.assertRaisesRegex(ValueError, "finished generations"):
            self.action("select-best", segment="V01:K01", generation_id="generation-9", reason="Best.")
        self.action("check")
        earlier = self.action("check", segment="V01:K01", generation_id="generation-1")
        self.assertFalse(earlier["current"])
        self.assertTrue(Path(earlier["video"]).is_file() and earlier["sheets"])
        calls = self.submit.call_count
        self.action("select-best", segment="V01:K01", generation_id="generation-1",
                    reason="The first version holds its shape best; slight edge shimmer remains.")
        self.assertEqual(self.action("render")["generations"][0]["generation_id"], "generation-1")
        self.assertEqual(self.submit.call_count, calls)
        self.assertTrue(self.action("assemble")["candidate"])
        self.assertTrue(self.action("check")["approved"])
        self.assertTrue(Path(self.deliver()).is_file())

    def test_select_best_can_undo_a_redo_before_a_new_submission(self):
        self.screened("BLUE_CASE")
        self.action("redo", segment="V01:K01", reason="货物变形")
        self.action("select-best", segment="V01:K01", generation_id="generation-1", reason="回看后保留第一版")
        self.assertEqual(self.action("render")["generations"][0]["generation_id"], "generation-1")
        self.assertEqual(self.submit.call_count, 1)
        self.assertTrue(self.action("check")["approved"])


if __name__ == "__main__":
    unittest.main()
