"""Small pure helpers: video-edit requests, sizes and HTTP encoding (credentials are tested in lumos-api)."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from lumos_api import net
from reskin import pipeline


class VideoEditRequestTests(unittest.TestCase):
    def test_edit_uses_input_video_length(self):
        from lumos_api import lumos
        with patch.object(lumos, 'call', return_value={'generation_id':'g1'}) as submit:
            pipeline.happywan.submit(lumos, {'path': 'clip.mp4'}, [], 'Edit materials')
        body = submit.call_args.args[2]
        self.assertEqual(body['generation_mode'], 'edit')
        self.assertEqual(body['model'], 'happywan')
        self.assertEqual(body['duration'], -1)
        self.assertEqual(body['resolution'], '1080P')
        self.assertFalse(body['generate_audio'])
        self.assertEqual(body['aspect_ratio'], 'adaptive')
        self.assertEqual(body['reference_videos'][0]['path'], 'clip.mp4')


class SizeTests(unittest.TestCase):
    def test_target_sizes(self):
        self.assertEqual(pipeline.target_size(1080, 1920), (1080, 1920))
        self.assertEqual(pipeline.target_size(1920, 1080), (1920, 1080))
        self.assertEqual(pipeline.target_size(3840, 2160), (1920, 1080))
        self.assertEqual(pipeline.target_size(1080, 1350), (1080, 1350))

    def test_image_aspects(self):
        self.assertEqual(pipeline.aspect_for(1920, 1080), "16:9")
        self.assertEqual(pipeline.aspect_for(1080, 1920), "9:16")
        self.assertEqual(pipeline.aspect_for(1080, 3000), "9:16")          # the nearest preset (4K needs one)


class StyleTests(unittest.TestCase):
    def test_work_order_style(self):
        from reskin import job
        with tempfile.TemporaryDirectory() as td:
            source = Path(td) / 'source.mp4'
            source.write_bytes(b'video')
            for style in ('realistic', 'dark'):
                _, state = job.init({'sources': [str(source)], 'style': style}, Path(td) / style / 'temp')
                self.assertEqual(state['style'], style)
            for index, order in enumerate(({}, {'style': ''}, {'style': 'cartoon'})):
                with self.assertRaisesRegex(ValueError, 'style must be one of realistic, dark'):
                    job.init({'sources': [str(source)], **order}, Path(td) / f'bad{index}' / 'temp')

    def test_every_style_has_its_prompts(self):
        for name, prompts in pipeline.prompt('styles').items():
            self.assertEqual(set(prompts), {'target', 'image', 'video'}, name)
            self.assertTrue(all(v.strip() for v in prompts.values()), name)


class NetTests(unittest.TestCase):
    def test_multipart(self):
        body, content_type = net.multipart([("model", "m"), ("image[]", ("a.png", b"\x89PNG", "image/png"))])
        boundary = content_type.split("boundary=")[1]
        self.assertIn(f"--{boundary}--".encode(), body)
        self.assertIn(b'name="image[]"; filename="a.png"', body)
        self.assertIn(b"\x89PNG", body)

    def test_double_encoded_error(self):
        inner = {"type": "error", "error": {"type": "permission_error", "message": "no"}}
        self.assertEqual(net.decode_json(json.dumps(json.dumps(inner)).encode()), inner)


if __name__ == "__main__":
    unittest.main()
