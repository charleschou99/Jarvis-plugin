import asyncio
import sys
import tempfile
import unittest
import zipfile
from clients.claude.build_bundle import build
from pathlib import Path
from mcp import Client
from mcp.client.stdio import StdioServerParameters
ROOT = Path(__file__).resolve().parents[1]

class SoftwareABAcceptance(unittest.TestCase):

    def test_old_profile_brief_remains_bound(self):
        from kit import profiles
        with tempfile.TemporaryDirectory() as root:
            request = {'question': 'What themes recur?', 'hypothesis': 'Shared themes recur.',
                       'universe': 'Interviews', 'window': 'During interviews', 'metric': 'Theme frequency',
                       'benchmark_description': 'Compare participants', 'test': 'Code transcripts',
                       'deliverable': 'Themes'}
            profile = profiles.create_profile(root, 'general', request, 'old-profile')
            old_brief = profiles.frame(profile, legacy=True)['brief']
            self.assertEqual(profiles.bound_profile(profile, old_brief), profile)
            altered = {**old_brief, 'question': 'A different question'}
            with self.assertRaises(ValueError):
                profiles.bound_profile(profile, altered)

    def test_stdio_workflow(self):
        async def run(root, server_root):
            params = StdioServerParameters(command=sys.executable, args=['-B', str(server_root/'server.py')], cwd=root,
                                            env={'JARVIS_STATE_DIR':str(Path(root)/'state')})
            async with Client(params) as client:
                async def call(name, **args):
                    response = await client.call_tool(name, args)
                    self.assertFalse(response.is_error, response.content)
                    return response.structured_content
                example = await call('jarvis_get_example', topic='software-ab')
                draft = await call('jarvis_frame_brief', request=example['request'])
                self.assertEqual(draft['output']['brief']['topic_id'], 'software-ab')
                neutral = await call('jarvis_frame_brief', request={'question':'What themes occur in these interviews?', 'hypothesis':'Participants describe common themes.', 'universe':'Interview transcripts', 'deliverable':'A thematic summary'})
                self.assertEqual(neutral['output']['brief']['topic_id'], 'general')
                self.assertEqual(neutral['output']['execution_readiness'], 'Analysis method needs implementation.')
                self.assertFalse(neutral['output']['brief']['test_calculation'].get('open_choices'))
                self.assertEqual(draft['output']['readiness'], 'review', draft)
                self.assertEqual(draft['output']['execution_readiness'], 'ready', draft)
                decision = await call('jarvis_approve_brief', draft_id=draft['run_id'], brief_sha256=draft['output']['brief_sha256'], reviewer='SYNTHETIC FIXTURE DECISION')
                invalid = await client.call_tool('jarvis_split_dataset', {'dataset_id':example['dataset_id'], 'user_column':'user_id','training_through':'2020-01-01'})
                self.assertTrue(invalid.is_error)
                for percentage in ('70', True, 0, 100):
                    bad = await client.call_tool('jarvis_split_dataset', {'dataset_id': example['dataset_id'], 'user_column': 'user_id', 'training_percent': percentage})
                    self.assertTrue(bad.is_error, percentage)
                await call('jarvis_split_dataset', dataset_id=example['dataset_id'], **example['split'])
                order = await call('jarvis_create_work_order', approval_id=decision['approval_id'])
                training = await call('jarvis_run_study', order_id=order['run_id'], dataset_id=example['dataset_id'])
                await call('jarvis_freeze_training', training_run_id=training['run_id'])
                holdout = await call('jarvis_run_study', order_id=order['run_id'], dataset_id=example['dataset_id'], partition='holdout')
                self.assertEqual(training['output']['unit'], 'percentage points')
                self.assertEqual(holdout['output']['unit'], 'percentage points')
                profile = draft['output']['profile_id']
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
