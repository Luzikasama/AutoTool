"""AI/MCP regression without cloud credentials or system-input events."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient
import httpx2

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'engine'))
import ai_api
import ai_provider
import ai_settings
from ai_drafts import DraftError, SharedContext, compile_plan, parse_plan


def plan(*steps):
    return {'name':'AI 测试草稿', 'steps':list(steps)}


def step(kind, **params):
    return {'kind':kind,**params}


class CompilerTests(unittest.TestCase):
    def test_find_output_connects_only_to_yes_branch(self):
        graph, warnings = compile_plan(parse_plan(plan(step(
            'find_image', template='confirm', found=[step('click_match')], missing=[step('end')]
        ))), SharedContext(template_ids=['confirm']))
        self.assertEqual(warnings, [])
        nodes = {n['id']:n['data'] for n in graph['nodes']}
        find = nodes['ai-1']['params']
        self.assertEqual(find['template'], 'confirm')
        yes = next(e['target'] for e in graph['edges'] if e.get('sourceHandle') == 'yes')
        no = next(e['target'] for e in graph['edges'] if e.get('sourceHandle') == 'no')
        self.assertEqual(nodes[yes]['params']['point_var'], find['save_point'])
        self.assertEqual(nodes[no]['nodeType'], 'terminate')
        self.assertTrue(any(v['name'] == find['save_point'] and v['type'] == 'point' for v in graph['variables']))
        self.assertIsNone(graph['window'])

    def test_unknown_template_or_coordinate_is_not_invented(self):
        graph, warnings = compile_plan(parse_plan(plan(step('find_image',template='unknown'),step('click'))),SharedContext())
        self.assertEqual(len(warnings),2)
        self.assertEqual(graph['nodes'][0]['data']['params']['template'],'')
        self.assertIsNone(next(n['data']['params']['x'] for n in graph['nodes'] if n['data']['nodeType']=='mouse'))

    def test_capabilities_cannot_be_smuggled_through_plan(self):
        for dangerous in (step('command',command='anything'),step('delay',ms=3,params={'source':'outside'}),
                          step('key',keys='notakey'),step('click_match')):
            with self.subTest(dangerous=dangerous),self.assertRaises(DraftError):
                compile_plan(parse_plan(plan(dangerous)),SharedContext())

    def test_parallel_fork_and_loop_are_valid(self):
        graph, _ = compile_plan(parse_plan(plan(
            step('parallel',tracks=[{'steps':[step('end')]},{'start_ms':35,'steps':[step('key',keys=' ctrl + a ')]}]),
            step('repeat',count=3,steps=[step('delay',ms=40)])
        )),SharedContext())
        nodes = {n['id']:n for n in graph['nodes']}
        fork = nodes['ai-1']['data']['params']
        join = fork['join_id']
        loop = 'ai-2'
        self.assertEqual(fork['branches'][1]['start_ms'],35)
        self.assertTrue(any(e['source']==join and e['target']==loop for e in graph['edges']))
        self.assertEqual(sum(e['target']==join for e in graph['edges']),2)
        self.assertTrue(any(e['source']==loop+'-body-1' and e['target']==loop for e in graph['edges']))
        self.assertEqual(nodes['ai-1-side1-1']['data']['params']['keys'],'ctrl+a')

    def test_recording_is_preserved_but_summary_has_no_raw_events(self):
        events = [{'type':'keydown','t':0,'key':'w'},
                  {'type':'keydown','t':15,'key':'a'},
                  {'type':'keyup','t':23,'key':'a'},
                  {'type':'keyup','t':90,'key':'w'}]
        ctx = SharedContext.model_validate({'recording':{'events':events}})
        graph, _ = compile_plan(parse_plan(plan(step('recording'))),ctx)
        self.assertEqual(graph['nodes'][0]['data']['params']['events'],events)
        self.assertEqual(ctx.summary()['recording']['events'],4)
        self.assertNotIn('keydown',str(ctx.summary()))


class SettingsTests(unittest.TestCase):
    @unittest.skipUnless(sys.platform == 'win32', 'Windows Credential Manager only')
    def test_windows_credential_round_trip(self):
        target = 'AutoTool/AI/test-' + uuid4().hex
        try:
            ai_settings._write_credential(target, 'test-secret-value')
            self.assertEqual(ai_settings._read_credential(target), 'test-secret-value')
        finally:
            ai_settings._write_credential(target, '')
        self.assertEqual(ai_settings._read_credential(target), '')

    def test_key_not_forwarded_to_new_provider(self):
        old={'base_url':'https://old.invalid/v1','model':'small'}
        new=ai_settings.ModelSettings(base_url='https://new.invalid/v1',model='small')
        with patch.object(ai_settings,'model_config',return_value=old), patch.object(ai_settings,'_read_credential') as read:
            self.assertEqual(ai_settings.configured_model(new),('https://new.invalid/v1','small',''))
            read.assert_not_called()
        for url in ('http://remote.invalid/v1','http://127.0.0.1:8765','https://name@remote.invalid/v1'):
            with self.subTest(url=url),self.assertRaises(ai_settings.SettingsError):
                ai_settings.base_url(url)


class ModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_streamed_tool_call_and_followup_publish_valid_revisions(self):
        snapshots = []
        test_id = 'tool-1'
        first = plan(step('delay',ms=30))
        second = plan(step('delay',ms=30),step('key',keys='w'))
        parts = [json.dumps(first)[:25],json.dumps(first)[25:]]
        payloads = [
            {'choices':[{'delta':{'tool_calls':[{'index':0,'id':test_id,'function':{'name':'submit_draft','arguments':parts[0]}}]}}]},
            {'choices':[{'delta':{'tool_calls':[{'index':0,'function':{'arguments':parts[1]}}]},'finish_reason':'tool_calls'}]},
        ]
        calls = []
        async def handle(request):
            body=json.loads(request.content)
            calls.append(body)
            self.assertEqual(str(request.url),'https://model.invalid/v1/chat/completions')
            self.assertNotIn('keydown',json.dumps(body))
            if len(calls)==1:
                stream=''.join('data: '+json.dumps(item)+'\n\n' for item in payloads)+'data: [DONE]\n\n'
                return httpx2.Response(200,headers={'Content-Type':'text/event-stream'},content=stream)
            return httpx2.Response(200,json={'choices':[{'message':{'content':json.dumps(second)},'finish_reason':'stop'}]})
        fake=httpx2.MockTransport(handle)
        with patch.object(ai_provider,'_client',side_effect=lambda _:httpx2.AsyncClient(transport=fake)):
            await ai_provider.generate(('https://model.invalid/v1','model',''),'wait then press',
                                      SharedContext(),lambda p:snapshots.append(compile_plan(p,SharedContext())[0]))
        self.assertEqual([len(s['nodes']) for s in snapshots],[1,2])
        self.assertEqual(calls[1]['messages'][-1]['role'],'tool')

    async def test_job_retains_last_good_snapshot_on_error_and_cancels(self):
        api=ai_api.DraftJobs()
        one=api.add('app')
        request=ai_api.GenerateRequest(prompt='test')
        async def worker(config,prompt,context,publish,**kw):
            publish(parse_plan(plan(step('delay',ms=20))))
            raise ai_provider.ProviderError('测试断线')
        with patch.object(ai_provider,'generate',new=worker):
            await api.generate(one,(),request,SharedContext(),True)
        self.assertEqual(one.status,'failed')
        self.assertEqual(one.revision,1)
        self.assertIn('flow',one.snapshot())
        self.assertNotIn('flow',one.snapshot(after=1))
        two=api.add('app')
        async def pending(*a,**kw):
            await asyncio.sleep(30)
        with patch.object(ai_provider,'generate',new=pending):
            two.task=asyncio.create_task(api.generate(two,(),request,SharedContext(),True))
            await asyncio.sleep(0)
            await api.shutdown()
        self.assertEqual(two.status,'cancelled')


class McpTests(unittest.TestCase):
    def test_external_client_discovers_only_draft_tools_and_submits_to_inbox(self):
        api=ai_api.DraftJobs()
        app=FastAPI(lifespan=lambda _:mcp.session_manager.run())
        app.include_router(ai_api.router)
        mcp=ai_api.mount_mcp(app)
        calls={'ai_mcp_enabled':False}
        secret='example-test-key'
        headers={'Authorization':'Bearer '+secret,'Accept':'application/json, text/event-stream'}
        with (patch.object(ai_api,'jobs',api), patch.object(ai_settings,'mcp_token',return_value=secret),
              patch.object(ai_api.appconfig,'get',side_effect=lambda k,d=None:calls.get(k,d)),
              TestClient(app,base_url='http://127.0.0.1:8765') as client):
            rpc={'jsonrpc':'2.0','id':1,'method':'tools/list','params':{}}
            self.assertEqual(client.post('/mcp',json=rpc,headers=headers).status_code,404)
            calls['ai_mcp_enabled']=True
            self.assertEqual(client.post('/mcp',json=rpc).status_code,401)
            self.assertEqual(client.post('/mcp',json=rpc,headers={**headers,'Origin':'https://outside.invalid'}).status_code,403)
            response=client.post('/mcp',json=rpc,headers=headers).json()['result']
            self.assertEqual({x['name'] for x in response['tools']},{'node_catalog','shared_context','validate_draft','submit_draft'})
            rpc.update(method='tools/call',params={'name':'submit_draft','arguments':{'plan':plan(step('delay',ms=40))}})
            result=client.post('/mcp',json=rpc,headers=headers).json()['result']
            self.assertFalse(result['isError'])
            self.assertEqual(result['structuredContent']['status'],'ready')
            entries=client.get('/ai/drafts').json()['drafts']
            self.assertEqual(len(entries),1)
            self.assertEqual((entries[0]['source'],entries[0]['status']),('mcp','ready'))
            self.assertEqual(client.get('/ai/drafts/'+entries[0]['id']).json()['flow']['nodes'][0]['data']['params']['ms'],40)


if __name__ == '__main__':
    unittest.main(verbosity=2)
