
from _support import IsolatedCETestCase, SCRIPTS, ledger
import json
import subprocess
import sys

class AutoEvidenceTests(IsolatedCETestCase):
    def rpc(self, *messages, workspace=None):
        argv=[sys.executable,str(SCRIPTS/'ce_evidence_mcp.py'),
              '--data-dir',str(self.data),'--workspace',str(workspace or self.root),'--session-id',self.session_id]
        result=subprocess.run(argv,input=''.join(json.dumps(m)+'\n' for m in messages),
                              text=True,capture_output=True,timeout=8)
        self.assertEqual(result.returncode,0,result.stderr)
        return [json.loads(x) for x in result.stdout.splitlines()]
    def call(self, args=None, **kw):
        return self.rpc({'jsonrpc':'2.0','id':1,'method':'tools/call',
                         'params':{'name':'validation_evidence','arguments':args or {}}},**kw)[0]
    def seed(self):
        self.event('UserPromptSubmit',prompt='Investigate dashboard')
        self.task(goal='Find dashboard problem',acceptance_criteria=['Validate routing','Validate storage','Validate rendering'])
        ids=[row['id'] for row in self.task('report')['criteria']]
        with ledger.session_transaction(self.session_id,self.data) as s:
            ledger.record_verification(s,True,'confirmed by machine',cwd=str(self.root),criterion_ids=[ids[0]])
            ledger.record_verification(s,True,'manual_claim',cwd=str(self.root),criterion_ids=[ids[1]],kind='manual')
        return ids
    def test_readonly_scoped_and_optional(self):
        self.seed()
        before={p.name:p.read_bytes() for p in (self.data/'sessions').iterdir() if p.is_file()}
        response=self.call()['result']['structuredContent']
        self.assertEqual(response['status'],'available')
        self.assertEqual([r['state'] for r in response['criteria']],['tool_pass','manual_pass','unknown'])
        self.assertEqual(response['next_unresolved']['criterion'],'Validate storage')
        self.assertEqual(before,{p.name:p.read_bytes() for p in (self.data/'sessions').iterdir() if p.is_file()})
        self.assertNotIn('manual_claim',json.dumps(response))
        self.assertEqual(self.call({'session_id':'other'})['error']['code'],-32602)
        self.assertEqual(self.call(workspace=self.data)['result']['structuredContent']['status'],'unavailable')
        self.assertEqual(self.event('Stop'),{})
    def test_corrupt_ledger_does_not_get_renamed(self):
        self.seed()
        path=next((self.data/'sessions').glob('*.json'))
        path.write_text('{')
        self.assertEqual(self.call()['result']['structuredContent']['status'],'unavailable')
        self.assertEqual(path.read_text(),'{')
    def test_mcp_discovery_registers_one_readonly_tool(self):
        req=lambda i,m,p: {'jsonrpc':'2.0','id':i,'method':m,'params':p}
        init, tools=self.rpc(req(1,'initialize',{'protocolVersion':'2025-06-18'}),
                            req(2,'tools/list',{}))
        self.assertEqual(init['result']['protocolVersion'],'2025-06-18')
        tool,=tools['result']['tools']
        self.assertEqual(tool['name'],'validation_evidence')
        self.assertTrue(tool['annotations']['readOnlyHint'])

