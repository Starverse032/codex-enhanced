
"""Native metadata routing; model arguments never select a conversation."""
from _support import IsolatedCETestCase, SCRIPTS, ledger
from concurrent.futures import ThreadPoolExecutor
import json
import os
import subprocess
import sys

A='01942f2d-1111-7abc-8ab0-111111111111'
B='01942f2d-2222-7abc-8ab0-222222222222'
N='01942f2d-3333-7abc-8ab0-333333333333'

class HostBinding(IsolatedCETestCase):
    def seed(self,sid,title):
        self.event('UserPromptSubmit',session_id=sid,prompt='Investigate fixture')
        with ledger.session_transaction(sid,self.data) as session:
            session['task']['status']='active'
            session['task']['acceptance_criteria']=[title]
    def receipt(self,sid,call):
        return self.event("PreToolUse",session_id=sid,tool_name="mcp__ce_evidence__validation_evidence",tool_use_id=call,tool_input={})
    def request(self, meta=None, arguments=None, *,data=True):
        params={'name':'validation_evidence','arguments':{} if arguments is None else arguments}
        if meta is not None: params['_meta']=meta
        msg={'jsonrpc':'2.0','id':1,'method':'tools/call','params':params}
        env=dict(os.environ)
        if data: env['PLUGIN_DATA']=str(self.data)
        process=subprocess.run([sys.executable,'-I','-B',str(SCRIPTS/'ce_evidence_mcp.py'),'--native'],
                               env=env,input=json.dumps(msg)+'\n',text=True,
                               capture_output=True,check=True,timeout=8)
        return json.loads(process.stdout)
    def auto(self, sid):
        return self.request({'sessionId':sid,'threadId':sid,'callId':'call-'+sid,'x-codex-turn-metadata':{'turn_id':'test-turn'}})['result']['structuredContent']
    def test_concurrent_threads_with_identical_workspace(self):
        self.seed(A,'Validate routing A')
        self.seed(B,'Validate storage B')
        self.assertEqual(self.receipt(A,'call-'+A),{})
        self.assertEqual(self.receipt(B,'call-'+B),{})
        with ThreadPoolExecutor(max_workers=4) as pool:
            jobs=[pool.submit(self.auto,sid) for sid in (A,B)*3]
            for i,job in enumerate(jobs):
                v=job.result()
                self.assertEqual(v['criteria'][0]['criterion'],'Validate storage B' if i%2 else 'Validate routing A')
                self.assertNotIn(A,json.dumps(v))
                self.assertNotIn(B,json.dumps(v))
    def test_missing_mismatched_forged_arguments_and_unknown_fail_closed(self):
        self.seed(A,'Validate routing A')
        self.seed(B,'Validate storage B')
        for meta in [None,{}, {'threadId':A}, {'sessionId':A}, {'threadId':A,'sessionId':B},
                     {'threadId':'../../x','sessionId':'../../x'}, {'threadId':N,'sessionId':N}]:
            self.assertEqual(self.request(meta)['result']['structuredContent']['status'],'unavailable')
        self.assertEqual(self.request({'threadId':A,'sessionId':A},{'_meta':{'threadId':B,'sessionId':B}})['error']['code'],-32602)
        self.assertEqual(self.request({'threadId':A,'sessionId':A},data=False)['result']['structuredContent']['status'],'unavailable')


    def test_envelope_ids_alone_or_closed_receipt_cannot_read(self):
        self.seed(A,'Validate routing A')
        self.assertEqual(self.auto(A)['status'],'unavailable')
        self.assertEqual(self.receipt(A,'call-'+A),{})
        self.assertEqual(self.auto(A)['status'],'available')
        self.event('PostToolUse',session_id=A,tool_name='mcp__ce_evidence__validation_evidence',
                   tool_use_id='call-'+A, tool_input={}, tool_response={})
        self.assertEqual(self.auto(A)['status'],'unavailable')

    def test_receipt_matches_worktree_attempt_and_ages_out(self):
        self.seed(A,'Validate routing A')
        call='call-'+A
        self.event('PreToolUse',session_id=A,tool_name='mcp__other__validation_evidence',
                   tool_use_id=call,tool_input={})
        self.assertEqual(self.auto(A)['status'],'unavailable')
        self.event('PreToolUse',session_id=A,tool_name='mcp__ce_evidence__validation_evidence',
                   tool_use_id=call,tool_input={},cwd=str(self.data))
        self.assertEqual(self.auto(A)['status'],'unavailable')
        self.assertEqual(self.receipt(A,call),{})
        self.assertEqual(self.auto(A)['status'],'available')
        with ledger.session_transaction(A,self.data) as s:
            for row in s['_evidence_mcp_calls'].values():
                row['at']-=301
        self.assertEqual(self.auto(A)['status'],'unavailable')
        self.event('PreToolUse',session_id=A,tool_name='mcp__ce_evidence__validation_evidence',
                   tool_use_id=call,tool_input={},agent_id='other-agent')
        self.assertEqual(self.auto(A)['status'],'unavailable')
        with ledger.session_transaction(A,self.data) as s:
            s['task']['acceptance_revision']+=1
        self.assertEqual(self.auto(A)['status'],'unavailable')
        self.event('PreToolUse',session_id=A,tool_name='mcp__ce_evidence__validation_evidence',
                   tool_use_id=call,tool_input={},turn_id='new-turn')
        self.assertEqual(self.auto(A)['status'],'unavailable')

