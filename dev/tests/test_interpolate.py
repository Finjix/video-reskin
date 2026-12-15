"""Real FFmpeg delivery and synthetic motion, with no CUDA or network required."""
import os
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import numpy as np

from reskin import delivery, interpolate as vfi, rife
from reskin.common import FFMPEG, read, run, sha, video_info, write


class LinearTestModel:
    def configure(self, *args):
        pass

    def prepare(self, data):
        return np.frombuffer(data, np.uint8).astype(float)

    def predict(self, left, right, position):
        return (left + (right-left)*position).round().astype(np.uint8)


class FrameInterpolationTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.enterContext(patch.dict(os.environ))
        os.environ.pop("RESKIN_DELIVERY_FPS", None)

    def render(self, values, cuts=()):
        preview = np.broadcast_to(np.array(values, np.uint8)[:, None, None], (len(values), 108, 192))
        source, output = BytesIO(bytes(values)), BytesIO()
        vfi.synthesize(source, output, LinearTestModel(), 1, vfi.cadence(preview, cuts))
        return list(output.getvalue())

    def test_two_times_duration_lock_and_short_repeat_recovery(self):
        self.assertEqual(self.render([0, 8, 8, 16]), [0, 4, 8, 10, 12, 14, 16, 16])
        self.assertEqual(self.render([0, 8, 8, 16], [3]), [0, 4, 8, 8, 8, 8, 16, 16])
        self.assertEqual(self.render([20, 200, 210]), [20, 20, 200, 205, 210, 210])
        self.assertEqual(self.render([8]*12), [8]*24)
        self.assertEqual(self.render([8]), [8, 8])
        self.assertEqual(self.render([4] + [8]*6 + [16]), [4, 6] + [8]*11 + [12, 16, 16])

    def test_model_hash_is_checked_before_loading(self):
        os.environ["RESKIN_RIFE_DIR"] = str(self.folder)
        (self.folder / rife.NETWORK).write_text("invalid")
        with self.assertRaisesRegex(ValueError, "checksum"):
            rife.assets()

    def test_cut_and_anchor_corruption_are_rejected(self):
        frames = np.broadcast_to(np.array([0, 200, 204], np.uint8)[:, None, None], (3, 108, 192))
        plan = list(vfi.cadence(frames))
        bad = np.repeat(frames, 2, axis=0)
        bad[1] = 100
        with self.assertRaisesRegex(ValueError, "crossed"):
            vfi.check_motion(frames, bad, plan)
        bad[1], bad[2] = 0, 170
        with self.assertRaisesRegex(ValueError, "alignment"):
            vfi.check_motion(frames, bad, plan)

    def test_verified_publish_cache_and_error_recovery(self):
        root = self.folder
        src, out, receipt = root / "master.mp4", root / "delivered.mp4", root / "receipt.json"
        run([FFMPEG, "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=128x80:r=24:d=1",
             "-f", "lavfi", "-i", "sine=duration=1", "-map", "0:v", "-map", "1:a", "-map", "1:a",
             "-c:a", "aac", "-c:v", "libx264", "-color_range", "tv", "-colorspace", "bt709",
             "-color_primaries", "bt709", "-color_trc", "iec61966-2-1", src])
        report = dict(candidate=str(src), context="ctx", review_id="rev", frames=24, sha256=sha(src),
                      continuity_key=delivery.continuity_key(root), source=str(src), postprocess=None,
                      planned_card_frame=18, segment_flags=[], final_flags=[])
        write(root / "pending.json", report)
        args = (root, "ctx", dict(review_id="rev", summary="checked", card_frame=18), out, receipt)
        with patch.dict(os.environ, RESKIN_DELIVERY_FPS="24"):
            delivery.publish(*args)
            self.assertEqual(sha(out), sha(src))
        self.assertEqual(delivery.progress(root, "ctx", receipt)["next"], "publish")
        with patch.object(rife, "Rife", side_effect=RuntimeError("GPU unavailable")):
            with self.assertRaisesRegex(RuntimeError, "GPU unavailable"):
                delivery.publish(*args)
            self.assertEqual(sha(out), sha(src))
        with patch.object(rife, "Rife", return_value=LinearTestModel()) as model:
            delivery.publish(*args, cuts=[10])
            delivery.publish(*args, cuts=[10])
            model.assert_called_once()
        self.assertEqual(delivery.progress(root, "ctx", receipt)["next"], "done")
        note = read(receipt)
        self.assertEqual(note["master_sha256"], sha(src))
        self.assertEqual(note["sha256"], sha(out))
        self.assertEqual(note["fps"], 48)
        self.assertEqual(video_info(out)["frames"], 48)
        self.assertEqual(vfi.audio_hash(src), vfi.audio_hash(out))
        self.assertTrue({10, 18}.issubset(note["interpolation"]["cuts"]))
        with self.assertRaisesRegex(ValueError, "24 fps"):
            vfi.convert(out, root / "again.mp4")
