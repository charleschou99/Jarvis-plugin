"""Independent checks for the frozen retrieval grader (no MCP required)."""
import copy
import unittest
from collections import Counter
from unittest.mock import patch
from benchmark.retrieval import check_floors, load_floors, load_pack, score
from kit import retrieval


class RetrievalPackTests(unittest.TestCase):
    def test_pack_is_unique_and_has_frozen_strata(self):
        cases=load_pack()
        self.assertEqual(len(cases), 100)
        self.assertEqual(len({row['id'] for row in cases}), 100)
        self.assertEqual(len({row['prompt'] for row in cases}), 100)
        self.assertEqual(Counter(row['expected_class'] for row in cases),
            {'exact':20, 'equivalent':25, 'related':25, 'new':20, 'ambiguous':10})

    def test_duplicate_requires_first_candidate_and_verified_run(self):
        case={'expected_class':'equivalent','expected_designs':['x'],'differences':[]}
        identities={'x':'profile'}; runs={'x':'run'}
        self.assertTrue(score(case,{'match_class':'exact','candidates':[{'profile_id':'profile','run_id':'run'}]},identities,runs)['pass'])
        self.assertFalse(score(case,{'match_class':'exact','candidates':[{'profile_id':'other','run_id':'z'},{'profile_id':'profile','run_id':'run'}]},identities,runs)['pass'])
        self.assertFalse(score(case,{'match_class':'exact','candidates':[{'profile_id':'profile','run_id':'wrong'}]},identities,runs)['pass'])

    def test_related_difference_must_belong_to_candidate(self):
        case={'expected_class':'related','expected_designs':['x'],'differences':['window']}
        identities={'x':'profile'}
        bad={'match_class':'related','candidates':[{'profile_id':'profile','differences':[]}, {'profile_id':'other','differences':['window']}]}
        self.assertFalse(score(case,bad,identities)['pass'])
        bad['candidates'][0]['differences']=['window']
        self.assertTrue(score(case,bad,identities)['pass'])

    def test_new_cannot_silently_suppress_prior(self):
        case={'expected_class':'new','expected_designs':[],'differences':[]}
        self.assertTrue(score(case,{'match_class':'new','candidates':[]},{})['pass'])
        self.assertFalse(score(case,{'match_class':'new','candidates':[{'profile_id':'x'}]}, {})['pass'])

    def test_added_packs_keep_their_hashes_and_heldout_is_distinct(self):
        frozen=load_pack()
        near=load_pack('nearmiss')
        held=load_pack('heldout')
        self.assertEqual(len(frozen), 100)
        self.assertGreaterEqual(len(near), 1)
        self.assertGreaterEqual(len(held), 60)
        self.assertEqual(len({row['id'] for row in held}), len(held))
        self.assertEqual(len({row['prompt'] for row in held}), len(held))
        frozen_prompts={row['prompt'] for row in frozen}
        near_prompts={row['prompt'] for row in near}
        held_prompts={row['prompt'] for row in held}
        self.assertFalse(frozen_prompts & held_prompts)
        self.assertFalse(near_prompts & held_prompts)

    def test_floors_fail_closed(self):
        floors=load_floors()
        self.assertEqual(floors['frozen']['min_passed'], 64)
        self.assertEqual(floors['frozen']['min_new_passed'], 20)
        self.assertEqual(floors['nearmiss']['max_false_equivalent'], 0)
        ok = {'no_research_writes': True, 'reproduction': {'pass': True},
              'packs': {'frozen': {'passed': 97, 'false_exact': 0, 'false_equivalent': 0,
                                   'candidate_diagnostics': {'duplicate_total': 45,
                                                             'recall_counts': {'verified_run': {'3': 45}}},
                                   'per_class': {'new': {'passed': 20}, 'exact': {'passed': 19, 'total': 20},
                                                 'equivalent': {'passed': 24, 'total': 25}, 'related': {'passed': 25}}},
                        'nearmiss': {'false_exact': 0, 'false_equivalent': 0}}}
        self.assertEqual(check_floors(ok), [])
        self.assertEqual(check_floors(ok, floors), [])
        diagnostic = copy.deepcopy(ok)
        diagnostic['packs']['frozen']['per_class']['equivalent']['passed'] = 12
        diagnostic['packs']['frozen']['passed'] = 85
        self.assertEqual(check_floors(diagnostic), [])
        for change in ('error', 'write', 'reproduction', 'total', 'new', 'duplicate', 'related', 'false_exact', 'false_equivalent', 'missing'):
            bad = copy.deepcopy(ok)
            if change == 'error':
                bad['packs']['nearmiss']['results'] = [{'error': 'tool failed'}] * 38
            elif change == 'write':
                bad['no_research_writes'] = False
            elif change == 'reproduction':
                bad['reproduction']['pass'] = False
            elif change == 'total':
                bad['packs']['frozen']['passed'] = 63
            elif change == 'new':
                bad['packs']['frozen']['per_class']['new']['passed'] = 19
            elif change == 'duplicate':
                bad['packs']['frozen']['candidate_diagnostics']['recall_counts']['verified_run']['3'] = 44
            elif change == 'related':
                bad['packs']['frozen']['per_class']['related']['passed'] = 23
            elif change == 'false_exact':
                bad['packs']['frozen']['false_exact'] = 1
            elif change == 'false_equivalent':
                bad['packs']['nearmiss']['false_equivalent'] = 1
            else:
                del bad['packs']['nearmiss']
            self.assertTrue(check_floors(bad), change)

    def test_injected_fixtures_hold_the_recorded_floors(self):
        """Same designs the benchmark seeds, including a holdout run and a second revision."""
        pool, identities, runs=_fixture_pool()
        coverage={'unavailable_findings':0,'unreadable_revisions':[],'unknown_profile_findings':0}
        frozen=_grade(load_pack(), pool, identities, runs, coverage)
        near=_grade(load_pack('nearmiss'), pool, identities, runs, coverage)
        self.assertGreaterEqual(frozen['passed'], 64)
        self.assertEqual(frozen['per_class']['new']['passed'], 20)
        self.assertEqual(frozen['per_class']['new']['total'], 20)
        self.assertEqual(frozen['false_exact'], 0)
        self.assertEqual(frozen['false_equivalent'], 0)
        self.assertEqual(near['false_equivalent'], 0)
        self.assertEqual(near['false_exact'], 0)
        self.assertEqual(near['passed'], near['count'])


def _idea(profile_id, question, design, run_id, partition='training', revision=1, status='ok'):
    copied=dict(design)
    if partition:
        copied['partition']=partition
    return {'profile_id':profile_id,'revision':revision,'run_id':run_id,'question':question,'design':copied,
            'conclusion':'inconclusive' if status=='ok' else 'untested','study_status':status,
            'evidence_status':'verified' if status=='ok' else None,'differences':[]}


def _fixture_pool():
    matched={'kind':'matched_control','name':'matched peers','column':'sector_change'}
    common={'metric':'cumulative equity return',
            'hypothesis':'Issuer announcements are associated with equity return changes relative to their sectors.',
            'population':'equities eligible on each event date'}
    specs={
        'gap_matched':('Do overnight US equity gaps persist to the next close relative to matched controls?',
                       'US equities','all overnight gaps','next close',matched),
        'gap_earnings':('Do earnings-only overnight US equity gaps persist to the next close relative to matched controls?',
                        'US equities','earnings-only overnight gaps','next close',matched),
        'gap_zero':('Do overnight US equity gaps persist to the next close relative to zero?',
                    'US equities','all overnight gaps','next close',{'kind':'zero'}),
        'earnings':('How do US stock returns react to earnings announcements versus matched firms?',
                    'US equities','earnings announcements','next close',matched),
        'macro':('How do markets react to central bank interest-rate announcements?',
                 'US market','interest-rate announcement','next close',{'kind':'zero'}),
    }
    pool=[]
    for key,(question,universe,event,window,benchmark) in specs.items():
        design={'universe':universe,'event_definition':event,'window':window,'benchmark':benchmark,**common}
        pool.append(_idea(key, question, design, key+'-train'))
    hold=next(item for item in pool if item['profile_id']=='gap_matched')
    pool.append(_idea('gap_matched', hold['question'], {k:v for k,v in hold['design'].items() if k!='partition'},
                      'gap_matched-hold', 'holdout'))
    macro=next(item for item in pool if item['profile_id']=='macro')
    pool.append(_idea('macro', macro['question'], {k:v for k,v in macro['design'].items() if k!='partition'},
                      None, None, revision=2, status='untested'))
    options='How did one-month ATM implied volatility change around the published weights and the effective close relative to matched non-event observations?'
    pool.append(_idea('options_iv', options, {
        'universe':'Orion Index options with point-in-time membership',
        'window':'Matched daily closes around each event date in the supplied synthetic panel',
        'metric':'one-month ATM implied volatility',
        'benchmark':{'kind':'matched_control','name':'Matched non-event','column':'control_iv_change'},
        'event_definition':'Synthetic one-month ATM index-option events'}, 'options_iv-train'))
    identities={key:key for key in list(specs)+['options_iv']}
    runs={key:key+'-train' for key in identities}
    runs['gap_matched']='gap_matched-hold'
    return pool, identities, runs


def _grade(cases, pool, identities, runs, coverage):
    from benchmark.retrieval import summarize
    results=[]
    with patch.object(retrieval, '_collect', return_value=(pool, coverage)):
        for case in cases:
            response=retrieval.search('unused', query=case['prompt'])
            results.append({'id':case['id'],'expected_class':case['expected_class'],'first_response':response,
                            **score(case, response, identities, runs)})
    return summarize('frozen' if cases and cases[0]['id'].startswith('R') else 'nearmiss', cases, results)


if __name__=='__main__': unittest.main()
