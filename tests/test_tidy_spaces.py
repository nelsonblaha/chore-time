import time
import unittest
from test_chore_app import App


class RoomTidiness(unittest.TestCase):
    def setUp(self):
        self.app = App()
        self.app.s.HOUSE['tidy_spaces'] = [
            {'id':'kitchen', 'name':'Kitchen', 'map_rooms':['kitchen'], 'chores':['kitchen']},
            {'id':'study', 'name':'Study', 'map_rooms':['study'], 'chores':[], 'cooldown_h':72},
        ]

    def tearDown(self):
        self.app.close()

    def test_room_only_tidy_never_creates_jobs_points_or_robot_commands(self):
        before = self.app.s.derive()
        code, result = self.app.post('/api/space_tidy', {'space':'study','tidy':True,'by':'jordan'})
        self.assertEqual(code,200)
        self.assertTrue(result['ok'])
        after = self.app.s.derive()
        self.assertEqual(after['tidy_spaces']['study']['state'], 'tidy')
        self.assertEqual(after['tidy_spaces']['study']['tidiness'], 'adult_inspected')
        self.assertEqual(after['tidy_spaces']['study']['tidiness_rank'], 2)
        self.assertTrue(after['tidy_spaces']['study']['vacuum_safe'])
        self.assertEqual(after['config']['chores'], before['config']['chores'])
        self.assertEqual(after['balance'], before['balance'])
        self.assertEqual(after['board'], before['board'])
        self.assertEqual(self.app.calls, [])
        self.app.post('/api/space_tidy', {'space':'study','tidy':False,'by':'casey'})
        self.assertEqual(self.app.s.derive()['tidy_spaces']['study']['state'], 'untidy')
        self.assertEqual(self.app.s.derive()['tidy_spaces']['study']['tidiness'], 'vacuum_unsafe')

    def test_existing_room_job_uses_its_tidy_clock_without_points(self):
        before = self.app.s.derive()['balance']
        self.app.post('/api/space_tidy', {'space':'kitchen','tidy':True,'by':'jordan'})
        state = self.app.s.derive()
        self.assertEqual(state['tidy_spaces']['kitchen']['state'], 'tidy')
        self.assertGreater(state['board']['kitchen']['clean_until'], time.time())
        self.assertEqual(state['balance'], before)
        self.assertEqual(self.app.calls, [])

    def test_one_passed_chore_marks_every_covered_space_adult_inspected(self):
        self.app.s.HOUSE['tidy_spaces'] = [
            {'id':'kitchen_left', 'name':'Kitchen left', 'map_rooms':['left'], 'chores':['kitchen']},
            {'id':'kitchen_right', 'name':'Kitchen right', 'map_rooms':['right'], 'chores':['kitchen']},
        ]
        self.app.pass_report('zoe', 'kitchen', points=4)
        rows = self.app.s.derive()['tidy_spaces']
        self.assertEqual({sid: row['tidiness'] for sid, row in rows.items()},
                         {'kitchen_left': 'adult_inspected', 'kitchen_right': 'adult_inspected'})

    def test_no_room_condition_inferred_before_adult_checks_and_expiry(self):
        from tidy_spaces import space_states
        spaces = self.app.s.HOUSE['tidy_spaces'][1:]
        self.assertEqual(space_states(spaces,{}, {}, {}, [], 100)['study']['state'], 'unknown')
        event = {'type':'space_tidy','space':'study','tidy':True,'ts':100,'by':'jordan'}
        self.assertEqual(space_states(spaces,{}, {}, {}, [event], 100+72*3600)['study']['state'], 'untidy')

    def test_request_confirmation_respects_expiry_newer_manual_marks_and_inspections(self):
        from tidy_spaces import space_states
        spaces = self.app.s.HOUSE['tidy_spaces']
        ready = {'type':'vacuum_ready', 'spaces':['study','kitchen'], 'ts':100}
        board = {'kitchen': {'pending_by':['ava']}}
        def rows(events, now):
            return space_states(spaces, board, {}, {}, events, now)
        self.assertEqual(rows([ready], 101)['kitchen']['state'], 'waiting')
        self.assertEqual(rows([ready], 101)['study']['state'], 'tidy')
        self.assertEqual(rows([ready], 101)['study']['tidiness'], 'vacuum_ready')
        self.assertEqual(rows([ready], 100+72*3600)['study']['state'], 'untidy')
        self.assertEqual(rows([ready], 100+72*3600)['study']['tidiness'], 'vacuum_unsafe')
        manual = {'type':'space_tidy', 'space':'study', 'tidy':False, 'ts':101}
        self.assertEqual(rows([manual, ready], 102)['study']['state'], 'untidy')

    def test_ordered_levels_preserve_inspection_and_separate_workflow(self):
        from tidy_spaces import space_states
        spaces = self.app.s.HOUSE['tidy_spaces']
        adult = {'type':'space_tidy', 'space':'study', 'tidy':True, 'ts':100, 'by':'jordan'}
        ready = {'type':'vacuum_ready', 'spaces':['study'], 'ts':110}
        row = space_states(spaces, {}, {}, {}, [adult, ready], 120)['study']
        self.assertEqual((row['tidiness'], row['tidiness_rank']), ('adult_inspected', 2))
        unsafe = {'type':'space_tidy', 'space':'study', 'tidy':False, 'ts':130, 'by':'camera'}
        row = space_states(spaces, {}, {}, {}, [adult, ready, unsafe], 140)['study']
        self.assertEqual((row['tidiness'], row['vacuum_safe']), ('vacuum_unsafe', False))
        later_ready = {'type':'vacuum_ready', 'spaces':['study'], 'ts':150}
        row = space_states(spaces, {}, {}, {}, [adult, ready, unsafe, later_ready], 160)['study']
        self.assertEqual(row['tidiness'], 'vacuum_ready')

        board = {'kitchen': {'last_clean': 0, 'clean_until': 0, 'pending_by': ['ava']}}
        row = space_states(spaces, board, {}, {},
                           [{'type':'vacuum_ready', 'spaces':['kitchen'], 'ts':200}], 201)['kitchen']
        self.assertEqual(row['workflow_state'], 'waiting')
        self.assertEqual(row['tidiness'], 'vacuum_ready')

    def test_expired_adult_inspection_drops_directly_to_vacuum_unsafe(self):
        from tidy_spaces import space_states
        spaces = self.app.s.HOUSE['tidy_spaces'][1:]
        adult = {'type':'space_tidy', 'space':'study', 'tidy':True, 'ts':100, 'by':'jordan'}
        row = space_states(spaces, {}, {}, {}, [adult], 100 + 72 * 3600)
        self.assertEqual(row['study']['tidiness'], 'vacuum_unsafe')
        self.assertEqual(row['study']['tidiness_source'], 'expired')

    def test_room_controls_require_adult_and_known_room(self):
        for body in [{'space':'study','tidy':True,'by':'ava'}, {'space':'missing','tidy':True,'by':'jordan'}, {'space':'study','tidy':'yes','by':'jordan'}]:
            self.assertEqual(self.app.post('/api/space_tidy',body)[0],400)
        self.assertEqual(self.app.s.derive()['tidy_spaces']['study']['state'], 'unknown')

    def test_tidy_does_not_bypass_a_pending_inspection(self):
        self.app.post('/api/report', {'kid':'ava','chore':'kitchen','feeling':'ok'})
        before = self.app.s.derive()
        self.assertEqual(self.app.post('/api/space_tidy', {'space':'kitchen','tidy':True,'by':'jordan'})[0],409)
        self.assertEqual(self.app.post('/api/mark_clean', {'chore':'kitchen','by':'jordan'})[0],409)
        after = self.app.s.derive()
        self.assertEqual(after['board']['kitchen'],before['board']['kitchen'])
        self.assertEqual(after['balance'],before['balance'])
        self.assertEqual(after['tidy_spaces']['kitchen']['state'],'waiting')
