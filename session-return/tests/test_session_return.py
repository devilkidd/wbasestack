import concurrent.futures
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

PACKAGE = Path(os.getenv('SESSION_RETURN_PACKAGE') or Path(__file__).resolve().parents[1] / 'skills/session-return')
SCRIPT = PACKAGE/'scripts/session_return.py'


class ReturnTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name).resolve()
        self.root = self.work/'Global'
        self.idx = self.root/'index/sessions.jsonl'
        self.project = self.work/'有 空格的项目'
        self.project.mkdir()
        self.sample = json.loads((PACKAGE/'assets/example.json').read_text('utf-8'))

    def call(self, action='save', data=None, args=(), expected='success'):
        run = subprocess.run([sys.executable,'-B',str(SCRIPT),action,'--root',str(self.root),*args],
                             input=json.dumps(self.sample if data is None else data), capture_output=True, text=True)
        self.assertTrue(run.stdout, run.stderr)
        result = json.loads(run.stdout)
        self.assertEqual(result['return_status'], expected, result.get('error'))
        self.assertEqual(run.returncode, 0 if expected in ('success','preview') else 2)
        return result

    def rows(self):
        return [json.loads(x) for x in self.idx.read_text('utf-8').splitlines()]

    def test_missing_project_registry(self):
        self.call(args=['--project',self.project])
        (self.root/'index/projects.json').unlink()
        original = self.idx.read_bytes()
        self.call('rebuild',expected='failed')
        self.assertEqual(original, self.idx.read_bytes())

    def test_pending_tasks_block_delete(self):
        self.call()
        self.call(data=dict(self.sample,disposition='delete',value=1,candidates=[]),expected='failed')
        self.assertEqual(self.rows()[0]['disposition'],'archive')

    def test_identity_by_report_id(self):
        first=self.call(data=dict(self.sample,source={}))
        second=self.call(data=dict(self.sample,source={},id=first['id'],body='继续后的新结果'))
        self.assertEqual(first['path'],second['path'])
        self.assertEqual(second['revision'],2)

    def test_preview_no_writes(self):
        self.assertIn('返回值',self.call('preview',expected='preview')['markdown'])
        self.assertFalse(self.root.exists())

    def test_global_empty_result(self):
        result=self.call(data=dict(self.sample,outputs=[],candidates=[],value=1,disposition='delete'))
        self.assertTrue(Path(result['path']).is_relative_to(self.root/'inbox'))
        self.assertFalse(self.rows()[0]['has_output'])
        self.assertFalse(self.rows()[0]['disposition_applied'])
        self.call('validate',args=['--report',result['path']])

    def test_project_and_rebuild(self):
        p=self.call(args=['--project',self.project])
        self.assertEqual(Path(p['path']).parent,self.project/'.sessions')
        self.assertEqual(self.rows()[0]['location']['scope'],'project')
        self.call(data=dict(self.sample,source={},related_projects=[self.rows()[0]['project_id']]))
        original=self.idx.read_bytes()
        self.idx.unlink()
        self.call(expected='failed')
        self.assertEqual(self.call('rebuild')['records'],2)
        self.assertEqual(self.idx.read_bytes(),original)

    def test_temporary_fallback(self):
        self.assertTrue(self.call(args=['--project',self.work/'missing'])['classification_pending'])
        self.assertEqual(self.rows()[0]['location']['scope'],'global')

    def test_offline_preserved(self):
        self.call(args=['--project',self.project])
        self.project.rename(self.work/'moved')
        before=self.rows()
        self.call('rebuild',expected='partial')
        self.assertEqual(before,self.rows())

    def test_revision_and_preserve_processing(self):
        a=self.call()
        self.assertTrue(self.call()['unchanged'])
        p=Path(a['path'])
        p.write_text(p.read_text('utf-8').replace('"knowledge": "pending"','"knowledge": "done"'),encoding='utf-8')
        self.call('rebuild')
        b=self.call(data=dict(self.sample,body='新的结果',status='completed'))
        self.assertEqual((a['id'],2),(b['id'],b['revision']))
        self.assertEqual(len(self.rows()),1)
        self.assertEqual(self.rows()[0]['processing']['knowledge'],'done')

    def test_keep_manual_changes(self):
        p=Path(self.call()['path'])
        with p.open('a',encoding='utf-8') as f:
            f.write('人工调整')
        self.call(expected='failed')
        self.assertTrue(p.read_text('utf-8').endswith('人工调整'))

    def test_invalid_inputs(self):
        for diff in [dict(status='ok'),dict(value=8),dict(sanitized=False),dict(body='password=DEMO_ONLY'),
                     dict(tags=['sk-'+'x'*25]),dict(disposition='delete',has_open_tasks=True),
                     dict(disposition='delete',value=1,candidates=[],source={'completeness':'partial'})]:
            self.call(data=dict(self.sample,**diff),expected='failed')
        self.assertFalse(self.idx.exists())

    def test_restricted_index(self):
        a=self.call(data=dict(self.sample,privacy='restricted'))
        self.assertNotIn(self.sample['title'],a['path']+self.idx.read_text('utf-8'))

    def test_concurrent(self):
        def make(i):
            return self.call(data=dict(self.sample,source=dict(self.sample['source'],session_id=str(i%6))))
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(make,range(12)))
        self.assertEqual(len(self.rows()),6)
        self.assertEqual(len(list(self.root.rglob('*.md'))),6)
        self.assertTrue(all(x['revision']==1 for x in self.rows()))

    def test_duplicate_report(self):
        p=Path(self.call()['path'])
        p.with_name('duplicate.md').write_bytes(p.read_bytes())
        before=self.idx.read_bytes()
        self.call('rebuild',expected='failed')
        self.assertEqual(self.idx.read_bytes(),before)

    def test_corrupt_index(self):
        a=self.call()
        self.idx.write_bytes(b'{bad json')
        self.call('rebuild')
        self.assertEqual(self.rows()[0]['id'],a['id'])

    def test_no_side_effects(self):
        d=dict(self.sample,candidates=['memory','profile','skill','rule','project'],outputs=['action'],has_open_tasks=True,new_session=True)
        self.call(data=d)
        self.assertTrue(all(self.rows()[0]['processing'][k]=='pending' for k in d['candidates']))
        self.assertEqual({x.name for x in self.work.iterdir()},{self.root.name,self.project.name})


if __name__=='__main__':
    unittest.main()
