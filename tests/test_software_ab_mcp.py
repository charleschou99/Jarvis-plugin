import asyncio
import json
import sys
import tempfile
import unittest
import zipfile
from clients.claude.build_bundle import build
from pathlib import Path
from contextlib import closing
import sqlite3
from tests.fixtures import history
from mcp import Client
from mcp.client.stdio import StdioServerParameters
ROOT = Path(__file__).resolve().parents[1]
AB_REQUEST = json.loads((ROOT/'examples/software-ab-request.json').read_text(encoding='utf-8'))

class SoftwareABAcceptance(unittest.TestCase):

    def test_old_profile_brief_remains_bound(self):
        from kit import profiles
        with tempfile.TemporaryDirectory() as root:
            profile = profiles.get_profile(root, history.restore(root)['themes']['draft']['profile_id'])
            old_brief = profiles.frame(profile, legacy=True)['brief']
            self.assertEqual(profiles.bound_profile(profile, old_brief), profile)
            altered = {**old_brief, 'question': 'A different question'}
            with self.assertRaises(ValueError):
                profiles.bound_profile(profile, altered)

    def test_stdio_workflow(self):
        """The saved A/B study reads as before over MCP, from source and from the bundle. New work is refused."""
        async def run(root, server_root):
            state = Path(root)/'state'
            ids = history.restore(state)
            old = ids['study']
            def rows():
                with closing(sqlite3.connect(state/'journal.sqlite3')) as db:
                    return [db.execute(f'SELECT count(*) FROM {table}').fetchone()[0] for table in ('runs', 'events', 'dataset_splits')]
            before = rows()
            params = StdioServerParameters(command=sys.executable, args=['-B', str(server_root/'server.py')], cwd=root,
                                            env={'JARVIS_STATE_DIR':str(Path(root)/'state')})
            async with Client(params) as client:
                async def call(name, **args):
                    response = await client.call_tool(name, args)
                    self.assertFalse(response.is_error, response.content)
                    return response.structured_content
                async def refused(name, **args):
                    response = await client.call_tool(name, args)
                    self.assertTrue(response.is_error, name)
                    return response.content[0].text
                await refused('jarvis_get_example', topic='software-ab')
                for request in (AB_REQUEST, history.THEMES):
                    self.assertIn('finance-only scope', await refused('jarvis_frame_brief', request=request))
                    for topic in ('software-ab', 'general', 'equity-events'):
                        self.assertIn('finance-only scope', await refused('jarvis_frame_brief', request=request, topic=topic))
                draft = ids['draft']['draft']
                self.assertIn('finance-only scope', await refused('jarvis_approve_brief', draft_id=draft['run_id'], brief_sha256=draft['brief_sha256']))
                self.assertIn('finance-only scope', await refused('jarvis_create_work_order', approval_id=ids['approval']['approval']))
                self.assertIn('finance-only scope', await refused('jarvis_run_study', order_id=ids['order']['order'], dataset_id='synthetic-software-ab'))
                self.assertIn('finance-only scope', await refused('jarvis_split_dataset', dataset_id='synthetic-software-ab', **history.SPLIT))
                await refused('jarvis_split_dataset', dataset_id='synthetic-software-ab', user_column='user_id', training_through='2020-01-01')
                for percentage in ('70', True, 0, 100):
                    await refused('jarvis_split_dataset', dataset_id='synthetic-software-ab', user_column='user_id', training_percent=percentage)
                self.assertEqual(rows(), before)
                async def shown(run_id):
                    return {'run_id': run_id, 'output': (await call('jarvis_get_run', run_id=run_id))['output']}
                training, holdout = await shown(old['training']), await shown(old['holdout'])
                self.assertEqual(training['output']['unit'], 'percentage points')
                self.assertEqual(holdout['output']['unit'], 'percentage points')
                profile = old['draft']['profile_id']
                recall = await call('jarvis_recall', profile_id=profile)
                self.assertEqual({f['run_id'] for f in recall['findings']}, {training['run_id'], holdout['run_id']})
                self.assertTrue(all(f['evidence_status'] == 'verified' for f in recall['findings']))
                view = await call('jarvis_view_evidence', profile_id=profile)
                self.assertEqual(view['selected_view'], 'generic_metrics')
                self.assertEqual({r['partition'] for r in view['runs']}, {'training', 'holdout'})
                self.assertTrue(all(r['evidence_status'] == 'verified' for r in view['runs']))
                self.assertIn('GenericMetrics', view['openui_lang'])
                displayed = view['view_spec']['generic_metrics']['runs']
                self.assertEqual({r['run_id'] for r in displayed}, {training['run_id'], holdout['run_id']})
                self.assertEqual((training['output']['n'], holdout['output']['n']), (62, 38))
                self.assertEqual((training['output']['groups']['A']['conversions'], training['output']['groups']['B']['conversions']), (8, 9))
                self.assertEqual((holdout['output']['groups']['A']['conversions'], holdout['output']['groups']['B']['conversions']), (2, 7))
                self.assertAlmostEqual(float(training['output']['metrics'][2]['value']), 3.22580645)
                self.assertAlmostEqual(float(holdout['output']['metrics'][2]['value']), 26.31578947)
                self.assertTrue(view['text_fallback'])
        with tempfile.TemporaryDirectory() as root:
            asyncio.run(run(root, ROOT))
            archive = build(Path(root) / "jarvis.mcpb")
            bundled = Path(root) / "bundle"
            with zipfile.ZipFile(archive) as zip_file:
                zip_file.extractall(bundled)
            with tempfile.TemporaryDirectory() as isolated:
                asyncio.run(run(isolated, bundled))
