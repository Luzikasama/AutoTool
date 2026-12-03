"""跨尺寸识图、配置保留和诊断记录。只使用合成图像；不启动键鼠钩子。"""
import asyncio
from io import BytesIO
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
import appconfig
import runreports
import vision


class VisionTests(unittest.TestCase):
    def setUp(self):
        self.template = np.random.default_rng(271).integers(0, 255, (48, 52, 3), np.uint8)

    def test_2560x1600_to_1920x1080_preserves_template_aspect(self):
        w, h = 1920, 1080
        frame = np.zeros((h, w, 3), np.uint8)
        smaller = cv2.resize(self.template, (39, 36), interpolation=cv2.INTER_AREA)
        frame[100:136, 400:439] = smaller
        found, x, y, score, scale = vision.match_template_auto(
            frame, self.template, {'frame_w': 2560, 'frame_h': 1600, 'source': 'screen'}, .85,
            {'source': 'screen', 'dpi': 96})
        self.assertTrue(found)
        self.assertEqual((x, y, scale), (419, 118, .75))
        self.assertGreater(score, .99)

    def test_window_resize_does_not_force_a_resize_of_fixed_ui(self):
        frame = np.zeros((240, 320, 3), np.uint8)
        frame[10:58, 20:72] = self.template
        found, x, y, score, scale = vision.match_template_auto(
            frame, self.template, {'frame_w': 640, 'frame_h': 480, 'source': 'window'}, .85,
            {'source': 'window', 'dpi': 96})
        self.assertTrue(found)
        self.assertEqual((x, y, scale), (46, 34, 1))
        self.assertGreater(score, .99)

    def test_dpi_change_without_window_size_change(self):
        frame = np.zeros((240, 320, 3), np.uint8)
        enlarged = cv2.resize(self.template, (65, 60), interpolation=cv2.INTER_CUBIC)
        frame[100:160, 10:75] = enlarged
        found, x, y, score, scale = vision.match_template_auto(
            frame, self.template, {'frame_w': 320, 'frame_h': 240, 'source': 'window', 'dpi': 96},
            .85, {'source': 'window', 'dpi': 120})
        self.assertTrue(found)
        self.assertEqual((x, y, scale), (42, 130, 1.25))
        self.assertGreater(score, .99)

    def test_flat_template_not_always_found(self):
        uniform = np.zeros((9, 12, 3), np.uint8)
        unrelated = np.full((45, 40, 3), 255, np.uint8)
        self.assertFalse(vision.match_template_auto(unrelated, uniform, {}, .85)[0])


class ReportsTests(unittest.TestCase):
    def test_export_opt_in_and_interrupted_run(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(runreports.apppaths, 'app_dir', return_value=Path(tmp)):
            run_id = '1' * 32
            report = runreports.RunReport(run_id, '测试', frames=True)
            report.write('0.3.3', 'running')
            self.assertEqual(runreports.list_runs(active_id=run_id)[0]['status'], 'running')
            self.assertEqual(runreports.list_runs()[0]['status'], 'interrupted')
            frame = np.zeros((45, 40, 3), np.uint8)
            async def save():
                for _ in range(runreports.MAX_FRAMES + 2):
                    await report.note_vision({'score': .365, 'threshold': .4}, frame)
            asyncio.run(save())
            report.note_log({'level': 'error', 'message': 'OCR 引擎不可用 token=not-for-export', 'ts': 1})
            report.write('0.3.3', 'completed_with_errors')
            for include in (False, True):
                with ZipFile(BytesIO(runreports.export(run_id, include))) as zip_file:
                    data = zip_file.read('run.json')
                    self.assertNotIn(b'not-for-export', data)
                    row = json.loads(data)
                    self.assertEqual(row['errors'], 1)
                    self.assertEqual(len(row['frames']), runreports.MAX_FRAMES if include else 0)
                    self.assertEqual(len(zip_file.namelist()), len(row['frames']) + 1)
            with self.assertRaises(ValueError):
                runreports.export('../config', True)

    def test_diagnostic_settings_preserve_previous_config(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(appconfig.apppaths, 'app_dir', return_value=Path(tmp)):
            old = {'overlay': False, 'background_click': True, 'custom': {'keep': 42}}
            appconfig.config_path().write_text(json.dumps(old), encoding='utf-8')
            appconfig.update(close_action='exit')
            self.assertEqual(appconfig.load(), {**old, 'close_action': 'exit'})


if __name__ == '__main__':
    unittest.main(verbosity=2)
