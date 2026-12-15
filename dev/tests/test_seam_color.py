import unittest
from pathlib import Path
from tempfile import TemporaryDirectory

import numpy as np

from reskin import elements, happywan_finish as finish, pipeline, seam_color
from reskin.common import FFMPEG, run, video_info


class SeamColorTests(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def clip(self, name, y, u=128, v=128, seconds=2):
        path = self.root / (name + ".mp4")
        run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"color=black:s=128x80:r=24:d={seconds}",
             "-vf", f"lutyuv=y={y}:u={u}:v={v}", "-c:v", "libx264", path])
        return path

    def test_overlap_matches_all_planes_without_spilling_or_retiming(self):
        a = self.clip("left", 100, 120, 127)
        b = self.clip("right", 130, 110, 141)
        parts = [dict(raw=str(a), range=[0, 48]), dict(raw=str(b), range=[36, 84], dissolve=[40, 4])]
        filters, seams = finish.graph(parts, (128, 80))
        self.assertEqual(seams, [40, 42, 44])
        output = self.root / "joined.mp4"
        finish.compose(self.clip("source", 90, seconds=4), parts, filters, (128, 80), output)
        self.assertEqual(video_info(output)["frames"], 96)
        frames = seam_color.sample(output, 0, 96)[:, :, 24, 24]
        for interval, expected in ((frames[:28], [100, 120, 127]), (frames[40:44], [115, 115, 134]),
                                   (frames[56:84], [130, 110, 141]), (frames[84:], [90, 128, 128])):
            self.assertTrue(np.allclose(interval, expected, atol=1))
        self.assertLessEqual(abs(np.diff(frames[:84], axis=0)).max(), 3)

    def test_hard_cut_and_actual_source_change_are_preserved(self):
        a, b = self.clip("a", 90), self.clip("b", 120)
        parts = [dict(raw=str(a), range=[0, 48]), dict(raw=str(b), range=[48, 96], hard_cut=True)]
        filters, seams = finish.graph(parts, (128, 80))
        self.assertEqual(seams, [])
        self.assertNotIn("geq", "".join(filters))
        source = self.root / "cut.mp4"
        finish.compose(a, parts, filters, (128, 80), source)
        clips = [(a, 48, 0, False), (b, 48, 48, True)]
        self.assertEqual(seam_color.cut_filters(clips, source), ["", ""])
        steady = self.clip("steady", 90, seconds=4)
        self.assertTrue(all("geq" in f for f in seam_color.cut_filters(clips, steady)))
        self.assertEqual(seam_color.cut_filters([clips[0], (b, 48, 48, False)], steady), ["", ""])

    def test_style_and_element_assembly_match_a_continuous_cut(self):
        (self.root / "ai").mkdir()
        a = self.clip("ai/S01-K01", 90)
        b = self.clip("ai/S01-K02", 120)
        source = self.clip("source", 90, seconds=4)
        state = dict(sources=[dict(id="S01", path=str(source))])
        pipeline.put(self.root, "catalog/S01", video_info(source))
        plan = dict(total=96, originals=[], segments=[dict(id="K01", frames=[0, 48], continuous=False),
                                                     dict(id="K02", frames=[48, 96], continuous=True)])
        style = pipeline.assemble(self.root, state, "S01", plan)
        takes = [dict(raw=str(p), range=s["frames"], raw_duration=2, width=128, height=80,
                      input_frames_24fps=48) for p, s in zip((a, b), plan["segments"])]
        variant = dict(happywan=dict(segments=plan["segments"]), ranges=[[0, 96]])
        exports = [style]
        for delivery in (True, False):
            output = self.root / f"elements-{delivery}.mp4"
            elements.compose(state["sources"][0], variant, takes, output, delivery=delivery)
            exports.append(output)
        for output in exports:
            values = seam_color.sample(output, 0, 96)[:, 0, 24, 24]
            self.assertTrue(np.allclose(values[[0, 47, 48, 95]], [90, 105, 105, 120], atol=1))

    def test_motion_outlier_and_single_flash_do_not_drive_correction(self):
        left = np.full((5, 3, 64, 96), 100, dtype=np.float32)
        right = left.copy()
        right[0] += 60
        right[:, :, 20:35, 25:45] += 50
        self.assertEqual(seam_color.estimate(left, right), (0, 0, 0))
        self.assertEqual(seam_color.estimate(left, right + 80), (24, 12, 12))
