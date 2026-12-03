"""Draft jobs are separate from the editor's run cache and from input execution."""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from secrets import compare_digest
from time import time
from uuid import uuid4

from fastapi import APIRouter, HTTPException
from pydantic import Field, StringConstraints
from starlette.responses import JSONResponse
from typing import Annotated, Any

import ai_provider
import ai_settings
import appconfig
import vision
from appversion import VERSION
from ai_drafts import CATALOG, DraftError, Plan, SharedContext, Strict, compile_plan

router = APIRouter(prefix='/ai')
MAX_JOBS = 16


class ShareRequest(Strict):
    context: SharedContext | None = None


class GenerateRequest(Strict):
    prompt: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=6000)]
    context: SharedContext = Field(default_factory=SharedContext)


class McpRequest(Strict):
    enabled: bool
    rotate: bool = False


class Job:
    def __init__(self, source: str):
        self.id = uuid4().hex
        self.created = time()
        self.source = source
        self.status = 'generating'
        self.revision = 0
        self.error = ''
        self.changed = []
        self.changed_edges = []
        self.warnings = []
        self.flow = None
        self.task = None

    def publish(self, plan: Plan, context: SharedContext):
        flow, warnings = compile_plan(plan, context)
        old = {n['id']:n['data'] for n in self.flow['nodes']} if self.flow else {}
        old_edges = {e['id'] for e in self.flow['edges']} if self.flow else set()
        self.changed = [n['id'] for n in flow['nodes'] if old.get(n['id']) != n['data']]
        self.changed_edges = [e['id'] for e in flow['edges'] if e['id'] not in old_edges]
        self.flow, self.warnings = flow, warnings
        self.revision += 1

    def snapshot(self, after: int = -1):
        result = {'id':self.id, 'source':self.source, 'created':self.created, 'status':self.status,
                  'revision':self.revision, 'name':self.flow['name'] if self.flow else 'AI 草稿',
                  'has_flow':self.flow is not None, 'error':self.error}
        if after < self.revision and self.flow is not None:
            result.update(flow=self.flow, warnings=self.warnings, changed=self.changed, changed_edges=self.changed_edges)
        return result


class DraftJobs:
    def __init__(self):
        self.jobs: OrderedDict[str, Job] = OrderedDict()
        self.shared = SharedContext()

    def add(self, source, *, job=None):
        if len(self.jobs) >= MAX_JOBS:
            for ident, oldest in self.jobs.items():
                if oldest.status != 'generating':
                    self.jobs.pop(ident)
                    break
            else:
                raise DraftError('已有太多待处理草稿')
        job = job or Job(source)
        self.jobs[job.id] = job
        return job

    def active(self):
        return next((job for job in self.jobs.values() if job.source == 'app' and job.status == 'generating'), None)

    def get(self, ident):
        job = self.jobs.get(ident)
        if job is None:
            raise HTTPException(404, '找不到草稿，可能已被关闭或程序已重启')
        return job

    async def generate(self, job, config, request, context, tools):
        try:
            async with asyncio.timeout(110):
                await ai_provider.generate(config, request.prompt, context, lambda plan:job.publish(plan, context),
                                           use_tools=tools)
            job.status = 'ready'
        except asyncio.CancelledError:
            job.status = 'cancelled'
            raise
        except TimeoutError:
            job.status, job.error = 'failed', '生成超时，请缩短需求或检查模型服务'
        except (ai_provider.ProviderError, DraftError) as e:
            job.status, job.error = 'failed', str(e)
        except Exception:
            # Do not propagate provider bodies, prompts, headers or credentials into logs.
            job.status, job.error = 'failed', '生成失败，请检查模型配置后重试'

    async def shutdown(self):
        pending = [job.task for job in self.jobs.values() if job.task and not job.task.done()]
        for task in pending:
            task.cancel()
        await asyncio.gather(*pending, return_exceptions=True)


jobs = DraftJobs()


def _valid_context(context: SharedContext):
    actual_ids = {t['id'] for t in vision.list_templates()} if context.template_ids else set()
    return context.model_copy(update={'template_ids':[t for t in context.template_ids if t in actual_ids]})


@router.get('/settings')
async def get_settings():
    try:
        return await asyncio.to_thread(ai_settings.public_settings)
    except ai_settings.SettingsError as e:
        raise HTTPException(503, str(e)) from None


@router.post('/settings/model')
async def save_settings_model(settings: ai_settings.ModelSettings):
    try:
        return await asyncio.to_thread(ai_settings.save_model, settings)
    except ai_settings.SettingsError as e:
        raise HTTPException(400, str(e)) from None


@router.post('/settings/test')
async def test_settings_model(settings: ai_settings.ModelSettings):
    try:
        config = await asyncio.to_thread(ai_settings.configured_model, settings)
        async with asyncio.timeout(18):
            await ai_provider.test_provider(config)
        return {'ok': True}
    except (ai_settings.SettingsError, ai_provider.ProviderError) as e:
        raise HTTPException(400, str(e)) from None
    except TimeoutError:
        raise HTTPException(504, '模型连接测试超时') from None


@router.post('/settings/mcp')
async def save_settings_mcp(request: McpRequest):
    try:
        result = await asyncio.to_thread(ai_settings.configure_mcp, request.enabled, request.rotate)
        if not request.enabled:
            jobs.shared = SharedContext()
        return result
    except ai_settings.SettingsError as e:
        raise HTTPException(503, str(e)) from None


@router.post('/settings/mcp/token')
async def read_settings_mcp_token():
    if not appconfig.get('ai_mcp_enabled', False):
        raise HTTPException(409, '请先启用本机 MCP')
    try:
        token = await asyncio.to_thread(ai_settings.mcp_token)
        if not token:
            raise HTTPException(409, 'MCP 密钥缺失，请在设置中重新生成')
        return JSONResponse({'token':token}, headers={'Cache-Control':'no-store'})
    except ai_settings.SettingsError as e:
        raise HTTPException(503, str(e)) from None


@router.post('/generate')
async def start_generation(request: GenerateRequest):
    try:
        config, use_tools = await asyncio.to_thread(ai_settings.generation_profile)
        context = await asyncio.to_thread(_valid_context, request.context)
        if jobs.active():
            raise HTTPException(409, '已有生成任务，请先停止或等待完成')
        job = jobs.add('app')
        job.task = asyncio.create_task(jobs.generate(job, config, request, context, use_tools))
        return job.snapshot()
    except (ai_settings.SettingsError, DraftError) as e:
        raise HTTPException(400, str(e)) from None


@router.get('/drafts')
async def list_drafts():
    return {'drafts':[job.snapshot(after=job.revision) for job in reversed(jobs.jobs.values())],
            'shared': jobs.shared != SharedContext()}


@router.get('/drafts/{ident}')
async def get_draft(ident: str, after: int = -1):
    return jobs.get(ident).snapshot(after)


@router.post('/drafts/{ident}/cancel')
async def cancel_draft(ident: str):
    job = jobs.get(ident)
    if job.task and not job.task.done():
        job.task.cancel()
        job.status = 'cancelled'
        await asyncio.gather(job.task, return_exceptions=True)
    return job.snapshot(after=job.revision)


@router.delete('/drafts/{ident}')
async def delete_draft(ident: str):
    await cancel_draft(ident)
    jobs.jobs.pop(ident, None)
    return {'ok':True}


@router.post('/share')
async def share(request: ShareRequest):
    candidate = await asyncio.to_thread(_valid_context, request.context) if request.context else SharedContext()
    if request.context and not appconfig.get('ai_mcp_enabled', False):
        raise HTTPException(409, '请先在设置中启用本机 MCP')
    jobs.shared = candidate
    return {'shared': request.context is not None}


def mount_mcp(app):
    from mcp.server import MCPServer
    from mcp.types import ToolAnnotations
    from starlette.routing import Route

    server = MCPServer('AutoTool', instructions=(
        '只负责查询已授权的上下文、生成和校验编辑草稿；不会执行流程。'
        '先查询节点格式，再提交符合格式的草稿；用户在 AutoTool 内审核。'),
        version=VERSION, subscriptions=False)
    readonly = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)

    @server.tool(annotations=readonly, structured_output=True)
    def node_catalog() -> dict[str, Any]:
        """返回支持的动作与整体草稿格式。"""
        return {'format': '{"name":"脚本名称","steps":[...]}', 'actions': CATALOG, 'plan_schema': Plan.model_json_schema()}

    @server.tool(annotations=readonly, structured_output=True)
    def shared_context() -> dict[str, Any]:
        """只读取用户主动分享的节点、模板 ID 和录制摘要。无截图、没有原始录制事件。"""
        return jobs.shared.summary()

    @server.tool(annotations=readonly, structured_output=True)
    async def validate_draft(plan: Plan) -> dict[str, Any]:
        """仅校验这份草稿，不写入工作区。"""
        try:
            flow, warnings = compile_plan(plan, _valid_context(jobs.shared))
            return {'valid':True, 'nodes':len(flow['nodes']), 'warnings':warnings}
        except DraftError as e:
            return {'valid':False, 'error':str(e)}

    @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False),
                 structured_output=True)
    async def submit_draft(plan: Plan) -> dict[str, Any]:
        """提交独立草稿，AutoTool 侧栏确认后才可导入；不覆盖或运行当前工程。"""
        try:
            job = Job('mcp')
            job.publish(plan, _valid_context(jobs.shared))
            job.status = 'ready'
            jobs.add('mcp', job=job)
            return job.snapshot(after=job.revision)
        except DraftError as e:
            return {'valid':False, 'error':str(e)}

    transport = server.streamable_http_app(streamable_http_path='/mcp', json_response=True, stateless_http=True,
                                            max_request_body_size=192 * 1024)

    class External:
        async def __call__(self, scope, receive, send):
            if not appconfig.get('ai_mcp_enabled', False):
                await JSONResponse({'detail':'MCP 未启用'}, 404)(scope, receive, send)
                return
            headers = dict(scope['headers'])
            if headers.get(b'origin') not in (None,b'http://127.0.0.1:8765',b'http://localhost:8765'):
                await JSONResponse({'detail':'Forbidden origin'}, 403)(scope, receive, send)
                return
            try:
                token = await asyncio.to_thread(ai_settings.mcp_token)
            except ai_settings.SettingsError:
                token = ''
            if not token or not compare_digest(headers.get(b'authorization', b''), ('Bearer '+token).encode('ascii')):
                await JSONResponse({'detail':'Unauthorized'}, 401)(scope, receive, send)
                return
            await transport(scope, receive, send)

    app.router.routes.append(Route('/mcp', External(), methods=['GET','POST','DELETE']))
    return server
