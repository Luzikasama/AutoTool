"""有界的本机运行记录。画面只在主动启用时，保存实际匹配的失败帧。"""
from __future__ import annotations

import asyncio
from collections import deque
from contextlib import suppress
from io import BytesIO
import json
from pathlib import Path
import platform
import re
import time
from zipfile import ZipFile, ZIP_DEFLATED

import apppaths
import enginelog

KEEP_RUNS = 20
MAX_FRAMES = 3
_ID = re.compile(r'[a-f0-9]{32}')


def _root() -> Path:
    return apppaths.app_dir() / 'runs'


def _report_path(run_id: str) -> Path:
    if not _ID.fullmatch(run_id):
        raise ValueError('无效的运行编号')
    return _root() / f'{run_id}.json'


class RunReport:
    def __init__(self, run_id, name, frames=False):
        self.run_id = run_id
        self.name = enginelog.redact(name)[:120] or '未命名脚本'
        self.started_at = time.time()
        self.logs = deque(maxlen=400)
        self.vision = deque(maxlen=30)
        self.frame_names = []
        self.capture_frames = frames
        self.errors = 0
        self._frame_lock = asyncio.Lock()

    def note_log(self, entry):
        if entry['level'] == 'error':
            self.errors += 1
        self.logs.append({**entry, 'message': enginelog.redact(entry['message'])[:1600]})

    async def note_vision(self, entry, frame):
        async with self._frame_lock:
            await asyncio.to_thread(self._note_vision, entry, frame)

    def _note_vision(self, entry, frame):
        entry = dict(entry)
        if frame is not None and self.capture_frames and len(self.frame_names) < MAX_FRAMES:
            try:
                from vision import frame_to_jpeg

                path = _report_path(self.run_id).with_suffix(f'.frame{len(self.frame_names) + 1}.jpg')
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(frame_to_jpeg(frame, quality=85))
                self.frame_names.append(path.name)
                entry['frame_file'] = path.name
            except Exception as e:
                enginelog.warn('保存识图失败帧失败：%s', e)
        self.vision.append(entry)

    def write(self, version, status, trace=None):
        try:
            path = _report_path(self.run_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            info = {
                'run_id': self.run_id, 'name': self.name, 'started_at': self.started_at,
                'status': status, 'errors': self.errors, 'version': version,
                'ended_at': time.time() if status != 'running' else None,
                'windows': platform.version(), 'architecture': platform.machine(),
            }
            ctx = trace or {}
            # 保留流程发出的输入的诊断信息，不记录全局监听或文本内容。
            relevant = [e for e in ctx.get('events', ()) if e.get('kind') in
                        ('down', 'up', 'input_error', 'input_shared', 'post_click', 'text')]
            info.update(logs=list(self.logs), vision=list(self.vision),
                        input=relevant[-1500:], input_omitted=max(0, len(relevant) - 1500) + ctx.get('dropped', 0),
                        active_elapsed_ms=ctx.get('active_elapsed_ms'), frames=self.frame_names)
            temp = path.with_suffix('.tmp')
            temp.write_text(enginelog.redact(json.dumps(info, ensure_ascii=False, indent=2)), encoding='utf-8')
            temp.replace(path)
            reports = (p for p in path.parent.glob('*.json') if _ID.fullmatch(p.stem))
            old = sorted(reports, key=lambda p: p.stat().st_mtime, reverse=True)[KEEP_RUNS:]
            for item in old:
                with suppress(OSError):
                    item.unlink()
                for index in range(1, MAX_FRAMES + 1):
                    with suppress(OSError):
                        item.with_suffix(f'.frame{index}.jpg').unlink()
        except Exception as e:
            enginelog.warn('保存运行记录失败：%s', e)


def list_runs(active_id=''):
    out = []
    for path in _root().glob('*.json'):
        if not _ID.fullmatch(path.stem):
            continue
        try:
            row = json.loads(path.read_text(encoding='utf-8'))
            summary = {k: row[k] for k in ('run_id', 'name', 'started_at', 'status', 'errors', 'version')}
            summary['has_frames'] = any(path.with_suffix(f'.frame{i}.jpg').is_file() for i in range(1, MAX_FRAMES + 1))
            if summary['status'] == 'running' and path.stem != active_id:
                summary['status'] = 'interrupted'
            out.append(summary)
        except (OSError, ValueError, TypeError, KeyError, AttributeError):
            continue
    return sorted(out, key=lambda row: row['started_at'], reverse=True)[:KEEP_RUNS]


def export(run_id: str, include_frames: bool, active_id='') -> bytes:
    path = _report_path(run_id)
    report = json.loads(path.read_text(encoding='utf-8'))
    if report['status'] == 'running' and run_id != active_id:
        report['status'] = 'interrupted'
    out = BytesIO()
    selected = []
    with ZipFile(out, 'w', ZIP_DEFLATED) as archive:
        if include_frames:
            for index in range(1, MAX_FRAMES + 1):
                image = path.with_suffix(f'.frame{index}.jpg')
                if image.is_file():
                    archive.write(image, image.name)
                    selected.append(image.name)
        report['frames'] = selected
        if not include_frames:
            for row in report['vision']:
                row.pop('frame_file', None)
        archive.writestr('run.json', enginelog.redact(json.dumps(report, ensure_ascii=False, indent=2)))
    return out.getvalue()
