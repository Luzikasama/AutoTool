"""Compile the AI's limited, declarative plan into an ordinary AutoTool graph."""
from __future__ import annotations

import re
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

MAX_STEPS = 120
Label = Annotated[str, StringConstraints(strip_whitespace=True, max_length=100)]
Ms = Annotated[int, Field(ge=0, le=60000)]
Coord = Annotated[int, Field(ge=-32768, le=32767)]
Button = Literal['left', 'right', 'middle']


class Strict(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, allow_inf_nan=False)


class Action(Strict):
    label: Label = ''


class Delay(Action):
    kind: Literal['delay']
    ms: Ms


class Key(Action):
    kind: Literal['key']
    keys: Annotated[str, StringConstraints(strip_whitespace=True, to_lower=True, min_length=1, max_length=48)]
    hold_ms: Ms = 30


class Click(Action):
    kind: Literal['click']
    x: Coord | None = None
    y: Coord | None = None
    button: Button = 'left'


class ClickMatch(Action):
    kind: Literal['click_match']
    button: Button = 'left'


class Find(Action):
    kind: Literal['find_image']
    template: Label = ''
    timeout_ms: Ms = 3000
    threshold: Annotated[float, Field(ge=0.3, le=1)] = 0.85
    found: list['Step'] = Field(default_factory=list, max_length=MAX_STEPS)
    missing: list['Step'] = Field(default_factory=list, max_length=MAX_STEPS)


class Ocr(Action):
    kind: Literal['ocr']
    contains: Label = ''
    found: list['Step'] = Field(default_factory=list, max_length=MAX_STEPS)
    missing: list['Step'] = Field(default_factory=list, max_length=MAX_STEPS)


class Repeat(Action):
    kind: Literal['repeat']
    count: Annotated[int, Field(ge=1, le=100)]
    steps: list['Step'] = Field(min_length=1, max_length=MAX_STEPS)


class Track(Strict):
    name: Label = ''
    start_ms: Ms = 0
    steps: list['Step'] = Field(min_length=1, max_length=MAX_STEPS)


class Parallel(Action):
    kind: Literal['parallel']
    tracks: list[Track] = Field(min_length=2, max_length=8)


class Recording(Action):
    kind: Literal['recording']


class End(Action):
    kind: Literal['end']


Step = Annotated[Delay | Key | Click | ClickMatch | Find | Ocr | Repeat | Parallel | Recording | End,
                 Field(discriminator='kind')]


class Plan(Strict):
    name: Label = 'AI 生成的脚本'
    steps: list[Step] = Field(min_length=1, max_length=MAX_STEPS)


class RecordedEvent(Strict):
    type: Literal['keydown', 'keyup', 'mousedown', 'mouseup', 'mousemove', 'scroll']
    t: Annotated[float, Field(ge=0, le=3_600_000)]
    key: Annotated[str, StringConstraints(max_length=48)] | None = None
    button: Button | None = None
    x: Coord | None = None
    y: Coord | None = None
    dx: Coord | None = None
    dy: Coord | None = None

    @model_validator(mode='after')
    def verify_fields(self):
        if self.type in ('keydown', 'keyup'):
            if not self.key:
                raise ValueError('录制的键盘事件缺少按键')
        elif self.x is None or self.y is None:
            raise ValueError('鼠标事件缺少位置')
        return self


class RecordingSource(Strict):
    name: Label = '选中的录制'
    speed: Annotated[float, Field(ge=.05, le=20)] = 1
    repeat: Annotated[int, Field(ge=1, le=1000)] = 1
    events: list[RecordedEvent] = Field(min_length=1, max_length=3000)

    def summary(self):
        return {'name': self.name, 'events': len(self.events), 'repeat': self.repeat,
                'duration_ms': round(max(event.t for event in self.events) / self.speed)}


class SharedContext(Strict):
    name: Label = ''
    nodes: list[Label] = Field(default_factory=list, max_length=80)
    recording: RecordingSource | None = None
    template_ids: list[Label] = Field(default_factory=list, max_length=100)

    def summary(self):
        return {'name': self.name, 'nodes': self.nodes, 'template_ids': self.template_ids,
                'recording': self.recording.summary() if self.recording else None}


class DraftError(ValueError):
    pass


def valid_key(value: str) -> bool:
    # Only known single keys/chords; never treat labels or model text as key names.
    parts = [part.strip() for part in value.lower().split('+')]
    special = {
        'space', 'enter', 'tab', 'esc', 'backspace', 'delete',
        'home', 'end', 'page_up', 'page_down', 'up', 'down', 'left', 'right',
        'shift', 'ctrl', 'alt', 'win',
    }
    return len(parts) <= 5 and len(set(parts)) == len(parts) and all(
        p in special or re.fullmatch(r'[a-z0-9.,;:/\[\]\\\-_=\x60]|f(?:[1-9]|1[0-2])', p)
        for p in parts)


def parse_plan(value: str | dict) -> Plan:
    try:
        if isinstance(value, str):
            if len(value) > 100_000:
                raise DraftError('草稿太大')
            return Plan.model_validate_json(value)
        return Plan.model_validate(value)
    except ValidationError as e:
        problem = e.errors(include_url=False, include_input=False)[0]
        path = ' / '.join(str(item) for item in problem['loc'])
        raise DraftError(f'草稿结构错误：{path}（{problem["type"]}）') from None


CATALOG = {
    'delay': '{kind:"delay",ms}', 'key': '{kind:"key",keys:"w",hold_ms?:30}',
    'click': '{kind:"click",x?,y?,button?:"left"}；没有明确坐标时留空',
    'find_image': '{kind:"find_image",label?,template?,timeout_ms?,threshold?,found:[steps],missing:[steps]}',
    'click_match': '{kind:"click_match",button?:"left"}；只用于找到图片的分支',
    'ocr': '{kind:"ocr",contains?:"文字",found:[steps],missing:[steps]}',
    'repeat': '{kind:"repeat",count,steps:[steps]}；固定次数 1–100',
    'parallel': '{kind:"parallel",tracks:[{name?,start_ms?,steps:[steps]}]}；至少两轴',
    'recording': '{kind:"recording",label?}；必须已有用户选择的录制，不要重写事件',
    'end': '{kind:"end",label?}；只允许作为该分支最后一步',
}
LABELS = {'delay':'延时','keyboard':'键盘按键','mouse':'鼠标操作','find_image':'图像识别',
          'ocr':'文字识别','judge':'判断','loop':'循环','parallel':'并行分支','join':'汇合',
          'record':'键鼠录制','terminate':'结束','scope':'作用域'}


class Compiler:
    def __init__(self, context: SharedContext):
        self.context = context
        self.nodes = []
        self.edges = []
        self.warnings = []
        self.variables = []
        self.total = 0
        self.cost = 0
        self.budget_ms = 0
        self.used_recording = False
        self.row = 0

    def budget(self, ms, weight):
        self.budget_ms += ms * weight
        if self.budget_ms > 7_200_000:
            raise DraftError('草稿的累计时序超过 2 小时，请缩短延时或循环')

    def node(self, ident, kind, params, col, row, *, label='', missing=''):
        self.nodes.append({
            'id': ident, 'type': 'step', 'position': {'x': 80 + col * 254, 'y': 60 + row * 128},
            'data': {'nodeType': kind, 'label': label or LABELS[kind], 'params': params, 'once': False},
        })
        if missing:
            self.warnings.append({'node_id': ident, 'message': missing})
        return ident

    def edge(self, source, target, handle=None):
        if source and target:
            self.edges.append({'id': f'e-{source}-{handle or "out"}-{target}',
                               'source': source, 'target': target, 'sourceHandle': handle})

    def variable(self, ident, suffix, kind='auto'):
        name = ident.replace('-', '_') + '_' + suffix
        self.variables.append({'name': name, 'type': kind, 'value': ''})
        return name

    def branch_row(self):
        self.row += 1
        return self.row

    def seq(self, steps, prefix, col, row, after=None, matched=None, depth=0, weight=1, in_parallel=False):
        if depth > 5:
            raise DraftError('分支嵌套最多 5 层')
        next_id = after
        for index in range(len(steps) - 1, -1, -1):
            step = steps[index]
            self.total += 1
            if self.total > MAX_STEPS:
                raise DraftError(f'草稿最多 {MAX_STEPS} 个动作')
            if weight > 500:
                raise DraftError('嵌套循环的总次数太多')
            self.cost += weight
            if self.cost > 6000:
                raise DraftError('草稿展开后的动作太多，请减少循环次数')
            ident = f'{prefix}-{index + 1}'
            x = col + index * 3
            link = next_id
            if isinstance(step, Delay):
                self.budget(step.ms, weight)
                self.node(ident, 'delay', {'ms': step.ms}, x, row, label=step.label)
            elif isinstance(step, Key):
                self.budget(step.hold_ms, weight)
                if not valid_key(step.keys):
                    raise DraftError('键盘节点使用了未知按键，请用单键或 Ctrl+键等组合')
                keys = '+'.join(part.strip() for part in step.keys.split('+'))
                self.node(ident, 'keyboard', {'keys': keys, 'action': 'press', 'hold_ms': step.hold_ms}, x, row, label=step.label)
            elif isinstance(step, Click):
                is_missing = step.x is None or step.y is None
                p = {'action': 'click', 'button': step.button, 'x': step.x, 'y': step.y}
                self.node(ident, 'mouse', p, x, row, label=step.label,
                          missing='待填写点击坐标' if is_missing else f'固定坐标 ({step.x}, {step.y})，运行前请核对')
            elif isinstance(step, ClickMatch):
                if not matched:
                    raise DraftError('点击匹配位置必须放在找图的「找到」分支内')
                self.node(ident, 'mouse', {'action':'click', 'button':step.button, 'point_var':matched}, x, row, label=step.label)
            elif isinstance(step, (Find, Ocr)):
                is_image = isinstance(step, Find)
                flag = self.variable(ident, 'found')
                point = self.variable(ident, 'point', 'point') if is_image else None
                if is_image:
                    self.budget(step.timeout_ms, weight)
                    template = step.template if step.template in self.context.template_ids else ''
                    self.node(ident, 'find_image', {'template':template, 'timeout_ms':step.timeout_ms,
                              'threshold':step.threshold, 'scope':'auto', 'save_found':flag, 'save_point':point},
                              x, row, label=step.label, missing='待选择识图模板' if not template else '')
                    cond = {'left':flag, 'op':'==', 'right':'yes'}
                else:
                    text = self.variable(ident, 'text', 'string')
                    self.node(ident, 'ocr', {'source':'auto', 'join':'newline', 'save_found':flag, 'save_text':text},
                              x, row, label=step.label)
                    cond = {'left':text, 'op':'contains', 'right':step.contains} if step.contains else {'left':flag, 'op':'==','right':'yes'}
                judge = ident + '-judge'
                self.node(judge, 'judge', {'condition':cond, 'logic':'and'}, x + 1, row)
                self.edge(ident, judge)
                yes = self.seq(step.found, ident+'-yes', x+2, row, link, point or matched, depth+1, weight, in_parallel)
                no = self.seq(step.missing, ident+'-no', x+2, self.branch_row(), link, matched, depth+1, weight, in_parallel) if step.missing else link
                self.edge(judge, yes, 'yes')
                self.edge(judge, no, 'no')
                link = None
            elif isinstance(step, Repeat):
                self.node(ident, 'loop', {'mode':'times', 'times':step.count}, x, row, label=step.label)
                body = self.seq(step.steps, ident+'-body', x+1, self.branch_row(), ident, matched, depth+1, weight*step.count, in_parallel)
                self.edge(ident, body, 'body')
                self.edge(ident, link, 'next')
                link = None
            elif isinstance(step, Parallel):
                join = ident+'-join'
                tracks = [{'id': 'main' if i == 0 else f'side{i}', 'name': t.name or ('主轴' if i == 0 else f'副轴 {i}'),
                           'start_ms':t.start_ms, 'variables':[]} for i, t in enumerate(step.tracks)]
                self.node(ident, 'parallel', {'name':step.label or '并行执行', 'join_id':join, 'branches':tracks,
                          'primary_track':'main', 'repeat':1, 'duration_ms':0}, x, row)
                for i, track in enumerate(step.tracks):
                    self.budget(track.start_ms, weight)
                    branch = tracks[i]['id']
                    enter = self.seq(track.steps, ident+'-'+branch, x+1, row if i == 0 else self.branch_row(),
                                     join, matched, depth+1, weight, True)
                    self.edge(ident, enter, branch)
                self.node(join, 'join', {'fork_id':ident}, x+2, row)
                self.edge(join, link)
                link = None
            elif isinstance(step, Recording):
                rec = self.context.recording
                if rec is None:
                    raise DraftError('请先在画布选中录制节点并添加到本次上下文')
                if self.used_recording or weight * rec.repeat > 1000:
                    raise DraftError('每份草稿只能引用一次录制，且总回放不超过 1000 次')
                self.used_recording = True
                self.budget(rec.summary()['duration_ms'] * rec.repeat, weight)
                self.node(ident, 'record', {'events':[ev.model_dump(exclude_none=True) for ev in rec.events],
                          'speed':rec.speed, 'repeat':rec.repeat}, x, row, label=step.label or rec.name)
            elif isinstance(step, End):
                if index + 1 != len(steps):
                    raise DraftError('结束节点只能位于一个分支的最后')
                # In a parallel track, "end" completes that track, allowing other tracks to join.
                if in_parallel:
                    self.node(ident, 'delay', {'ms':0}, x, row, label=step.label or '结束本轴')
                else:
                    self.node(ident, 'terminate', {'level':'workflow','message':step.label}, x, row, label=step.label)
                    link = None
            self.edge(ident, link)
            next_id = ident
        return next_id

    def layout(self):
        # Use dependency depth for columns; loop-body back edges should not affect layout.
        by_id = {n['id']:n for n in self.nodes}
        links = [e for e in self.edges if not (
            e['source'].startswith(e['target']+'-body-')
            and by_id[e['target']]['data']['nodeType'] == 'loop')]
        depths = {nid:0 for nid in by_id}
        for _ in range(len(by_id)):
            changed = False
            for e in links:
                d = depths[e['source']] + 1
                if d > depths[e['target']]:
                    depths[e['target']] = d
                    changed = True
            if not changed:
                break
        for n in self.nodes:
            n['position']['x'] = 80 + 258 * depths[n['id']]


def compile_plan(plan: Plan, context: SharedContext):
    # Python compiler is shared by the editor job and the external MCP endpoint.
    from executor import validate_flow
    from flatgraph import compile_flow
    from parallelflow import validate_parallel_regions
    from scriptgraph import validate_scripts

    c = Compiler(context)
    entry = c.seq(plan.steps, 'ai', 0, 0)
    c.layout()
    c.nodes.sort(key=lambda n: (n['id'] != entry, n['position']['x'], n['position']['y'], n['id']))
    nodes = [{'id': n['id'], 'type': n['data']['nodeType'], 'params': n['data']['params']} for n in c.nodes]
    graph = {'nodes': nodes, 'edges': c.edges, 'variables': c.variables, 'repeat': 1, 'scripts': {}}
    try:
        validate_flow(graph)
        lowered = compile_flow(graph)
        validate_flow(lowered)
        validate_parallel_regions(lowered['nodes'], {})
        if errors := validate_scripts(graph):
            raise ValueError('；'.join(errors))
    except ValueError as e:
        raise DraftError(f'流程校验失败：{e}') from None
    return {'format':'agflow', 'version':6, 'name':plan.name or 'AI 生成的脚本', 'repeat':1,
            'window':None, 'nodes':c.nodes, 'edges':c.edges, 'variables':c.variables, 'scripts':{}}, c.warnings
