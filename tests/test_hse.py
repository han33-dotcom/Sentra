"""HSE logs + wellbeing insights (docs/hse-insights.md). Synthetic workers and readings only."""
from datetime import date, timedelta
import io
import re
import tempfile
import unittest
import zipfile

from sentra.hse import demo, engine
from sentra.hse.explain import Explainer, acceptable, template
from sentra.hse.imports import parse, read_table
from sentra.hse.logs import LOGS, template_csv, validate
from sentra.hse.rules import certificate, combine, evaluate, fitness_on, hours_context
from sentra.hse.store import Store
from sentra.hse.wellbeing import assess, day_score, series

TODAY = date(2026, 12, 7)


def person(days, *, base=True, start=TODAY - timedelta(days=1), **latest):
    """`days` board rows ending on `start`, normal unless overridden; the last rows take `latest` values."""
    rows = []
    for back in range(days - 1, -1, -1):
        row = {'d': (start - timedelta(days=back)).isoformat(), 'sleep_z': 0.1, 'rhr_z': 0.0, 'hrv_z': -0.1}
        if base:
            row.update(sleep_b=420, rhr_b=58.0, hrv_b=45.0)
        rows.append(row)
    return {'id': 'd99', 'device': 'Fitbit', 'days': rows}


def decline(p, nights, **values):
    for row in p['days'][-nights:]:
        row.update(values or {'sleep_z': -2.2, 'rhr_z': 1.8, 'hrv_z': -1.6})
    return p


def empty_logs(**changes):
    logs = {'shifts': [], 'tasks': [], 'trainings': [], 'incidents': [], 'fitness': []}
    logs.update(changes)
    return logs


def shifts(days, start='07:00', end='16:00'):
    return [{'date': (TODAY - timedelta(days=b)).isoformat(), 'start': start, 'end': end} for b in range(days)]


def task(kind='confined_space', risk='high', day=TODAY):
    return {'date': day.isoformat(), 'task_type': kind, 'risk_level': risk}


class BaselineTests(unittest.TestCase):
    def test_day_score_is_against_own_normal_and_board_flags_count(self):
        self.assertEqual(day_score({'sleep_z': -1.5, 'rhr_z': 1.5, 'hrv_z': -1.5}), (-1.5, True))
        score, below = day_score({'sleep_z': 0.2, 'rhr_z': 0.1, 'hrv_z': 0.0, 'f': ['short_sleep']})
        self.assertTrue(below)
        self.assertEqual(day_score({}), (None, False))  # no reading: no score, never "below"

    def test_extreme_values_are_clipped(self):
        self.assertEqual(day_score({'sleep_z': -40})[0], -3.0)

    def test_too_little_data_is_still_learning(self):
        self.assertEqual(assess(person(5), TODAY)['state'], 'learning')
        self.assertEqual(assess(person(20, base=False), TODAY)['state'], 'learning')
        self.assertEqual(assess(person(20), TODAY)['state'], 'doing_well')

    def test_streak_and_plain_phrases(self):
        result = assess(decline(person(20), 3), TODAY)
        self.assertEqual((result['state'], result['streak']), ('below_normal', 3))
        self.assertEqual(result['phrases'], ['sleeping less than usual and recovery lower than their normal for 3 nights'])
        only_sleep = assess(decline(person(20), 2, sleep_z=-2.0), TODAY)
        self.assertEqual(only_sleep['phrases'], ['sleeping less than usual for 2 nights'])

    def test_a_long_gap_stops_the_streak_and_old_data_is_not_recent(self):
        p = decline(person(20), 5)
        two_missing = {'days': p['days'][:-3] + p['days'][-1:]}  # 2 nights missing: allowed (max_gap_days)
        self.assertEqual(assess(two_missing, TODAY)['streak'], 3)
        three_missing = {'days': p['days'][:-4] + p['days'][-1:]}  # 3 nights missing: the streak stops
        self.assertEqual(assess(three_missing, TODAY)['streak'], 1)
        stale = person(20, start=TODAY - timedelta(days=6))
        self.assertEqual(assess(stale, TODAY)['state'], 'no_recent_data')
        self.assertEqual(assess(None, TODAY)['state'], 'no_device')

    def test_series_marks_missing_days_empty(self):
        p = person(10)
        del p['days'][-2]
        points = series(p, TODAY, 7)
        self.assertEqual(len(points), 7)
        self.assertIsNone(points[-1]['score'])  # today: data arrives the night after
        self.assertIsNone(points[-3]['score'])


class RuleTests(unittest.TestCase):
    def below(self, nights=3):
        return assess(decline(person(20), nights), TODAY)

    def rules(self, wellbeing, **logs):
        factors, _ = evaluate(wellbeing, empty_logs(**logs), TODAY)
        return {f['rule']: f for f in factors}

    def test_decline_and_high_risk_task_is_high(self):
        fired = self.rules(self.below(), tasks=[task()], trainings=[{'training_type': 'confined_space', 'expiry': '2027-06-01'}])
        self.assertEqual(fired['decline_high_risk']['priority'], 'high')
        self.assertEqual(combine(list(fired.values()), self.below())['priority'], 'high')

    def test_high_risk_task_alone_with_valid_certificate_fires_nothing(self):
        well = assess(person(20), TODAY)
        self.assertEqual(self.rules(well, tasks=[task()], trainings=[{'training_type': 'confined_space', 'expiry': '2027-06-01'}]), {})

    def test_decline_with_long_hours_or_many_days_is_medium(self):
        fired = self.rules(self.below(3), shifts=shifts(8))  # 8 days in a row, 9 h a day
        self.assertEqual(fired['decline_long_hours']['priority'], 'medium')
        self.assertNotIn('decline_long_hours', self.rules(self.below(2), shifts=shifts(8)))  # streak too short

    def test_decline_after_incident_is_medium(self):
        incident = {'date': (TODAY - timedelta(days=3)).isoformat(), 'incident_type': 'near_miss', 'severity': 'low'}
        fired = self.rules(self.below(2), incidents=[incident])
        self.assertEqual(fired['decline_after_incident']['phrase'], 'near miss 3 days ago')
        old = {**incident, 'date': (TODAY - timedelta(days=30)).isoformat()}
        self.assertNotIn('decline_after_incident', self.rules(self.below(2), incidents=[old]))

    def test_certificates_on_high_risk_tasks(self):
        well = assess(person(20), TODAY)
        self.assertEqual(self.rules(well, tasks=[task('lifting')])['expired_cert_high_risk']['detail']['state'], 'missing')
        expired = [{'training_type': 'lifting', 'expiry': '2026-12-01'}]
        self.assertEqual(self.rules(well, tasks=[task('lifting')], trainings=expired)['expired_cert_high_risk']['priority'], 'high')
        soon = [{'training_type': 'lifting', 'expiry': '2026-12-15'}]
        self.assertEqual(self.rules(well, tasks=[task('lifting')], trainings=soon)['expiring_cert_high_risk']['priority'], 'low')
        self.assertEqual(self.rules(well, tasks=[task('lifting', risk='medium')]), {})  # not high risk: no check

    def test_restricted_on_high_risk_task_is_high(self):
        well = assess(person(20), TODAY)
        status = [{'id': 1, 'date': '2026-11-01', 'status': 'fit'}, {'id': 2, 'date': '2026-12-05', 'status': 'restricted'}]
        fired = self.rules(well, tasks=[task('general', 'high')], fitness=status)
        self.assertEqual(fired['unfit_high_risk']['priority'], 'high')
        self.assertEqual(fitness_on(status, date(2026, 12, 1)), 'fit')

    def test_long_hours_alone_is_low_and_decline_alone_needs_two_days(self):
        self.assertEqual(self.rules(assess(person(20), TODAY), shifts=shifts(6, '06:00', '16:00'))['long_hours']['priority'], 'low')
        self.assertEqual(self.rules(self.below(1)), {})
        self.assertEqual(self.rules(self.below(2))['decline_only']['priority'], 'low')

    def test_hours_and_certificates(self):
        night = [{'date': TODAY.isoformat(), 'start': '22:00', 'end': '06:00'}]
        self.assertEqual(hours_context(night, TODAY)['hours_week'], 8)
        gap = shifts(3) + [{'date': (TODAY - timedelta(days=5)).isoformat(), 'start': '07:00', 'end': '16:00'}]
        self.assertEqual(hours_context(gap, TODAY)['consecutive_days'], 3)
        self.assertEqual(certificate([], 'hot_work', TODAY), ('missing', None))

    def test_factors_keep_what_triggered_them_and_no_identifiers(self):
        fired = self.rules(self.below(), tasks=[task()])
        item = combine(list(fired.values()), self.below())
        for factor in item['factors']:
            self.assertTrue({'rule', 'priority', 'phrase', 'detail'} <= set(factor))
        text = ' '.join(item['features'])
        self.assertNotRegex(text, r'd99|bpm|\d{4}-\d{2}-\d{2}')


class ExplainTests(unittest.TestCase):
    def item(self):
        wellbeing = assess(decline(person(20), 3), TODAY)
        factors, _ = evaluate(wellbeing, empty_logs(tasks=[task()]), TODAY)
        return combine(factors, wellbeing)

    def test_template_gives_sentence_reasons_and_action(self):
        text = template(self.item())
        self.assertIn('{name}', text['sentence'])
        self.assertTrue(2 <= len(text['reasons']) <= 3)
        self.assertEqual(text['action'], 'reassign')  # 3 nights below normal on a high-risk task
        self.assertTrue(acceptable(text))

    def test_model_answer_is_checked_and_falls_back(self):
        good = {'sentence': '{name} slept less than usual and has confined space work today.',
                'reasons': ['Sleeping less than usual', 'Confined space task today'], 'action': 'pair_up',
                'action_detail': 'Pair them with an experienced colleague.'}
        store = Store(tempfile.mktemp(suffix='.sqlite3'))
        calls = []
        explainer = Explainer(store, enabled=True, ask=lambda item: calls.append(item) or good)
        self.assertEqual(explainer(self.item())['source'], 'model')
        self.assertEqual(explainer(self.item())['source'], 'model')
        self.assertEqual(len(calls), 1)  # cached per feature set
        for bad in ({**good, 'sentence': '{name} may have a sleep disorder.'}, {**good, 'action': 'see a doctor'},
                    {**good, 'reasons': ['one']}, {**good, 'sentence': 'No placeholder.'}, None):
            self.assertEqual(Explainer(None, enabled=True, ask=lambda item, bad=bad: bad)(self.item())['source'], 'template')

        def broken(item):
            raise TimeoutError
        self.assertEqual(Explainer(None, enabled=True, ask=broken)(self.item())['source'], 'template')
        self.assertEqual(Explainer(None, enabled=False, ask=broken)(self.item())['source'], 'template')

    def test_only_derived_phrases_reach_the_model(self):
        seen = []
        Explainer(None, enabled=True, ask=lambda item: seen.append(item) or None)(self.item())
        self.assertEqual(set(seen[0]) >= {'priority', 'features'}, True)
        self.assertNotIn('worker', str(seen[0]).lower())


def xlsx(rows):
    """A minimal .xlsx with inline strings and numbers, as Excel writes them."""
    def cell(ref, value):
        if isinstance(value, (int, float)):
            return f'<c r="{ref}"><v>{value}</v></c>'
        return f'<c r="{ref}" t="inlineStr"><is><t>{value}</t></is></c>'
    body = ''.join(f'<row r="{i + 1}">' + ''.join(cell(f'{chr(65 + j)}{i + 1}', v) for j, v in enumerate(row)) + '</row>'
                   for i, row in enumerate(rows))
    out = io.BytesIO()
    with zipfile.ZipFile(out, 'w') as book:
        book.writestr('xl/worksheets/sheet1.xml', '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                      f'<sheetData>{body}</sheetData></worksheet>')
    return out.getvalue()


class LogTests(unittest.TestCase):
    sites, badges = {'riverside'}, {'RV-1'}

    def test_form_validation(self):
        clean, errors = validate(LOGS['shifts'], {'badge_id': 'RV-1', 'date': '07/12/2026', 'start': '7:00', 'end': '17:30'},
                                 sites=self.sites, badges=self.badges)
        self.assertEqual(errors, {})
        self.assertEqual((clean['date'], clean['start'], clean['overtime_hours']), ('2026-12-07', '07:00', None))
        _, errors = validate(LOGS['fitness'], {'badge_id': 'RV-9', 'date': 'soon', 'status': 'asthma'}, sites=self.sites, badges=self.badges)
        self.assertEqual(set(errors), {'badge_id', 'date', 'status'})
        clean, _ = validate(LOGS['fitness'], {'badge_id': 'RV-1', 'date': '2026-12-01', 'status': 'Fit with restrictions'},
                            sites=self.sites, badges=self.badges)
        self.assertEqual(clean['status'], 'restricted')

    def test_fitness_has_no_medical_field(self):
        self.assertEqual([f.key for f in LOGS['fitness'].fields], ['badge_id', 'date', 'status'])
        self.assertEqual(LOGS['fitness'].fields[2].choices, ('fit', 'restricted', 'unfit'))

    def test_csv_import_reports_every_row_problem(self):
        payload = ('badge_id,date,task_type,risk_level\nRV-1,2026-12-07,confined space,high\n'
                   'RV-2,2026-12-07,work_at_height,high\nRV-1,yesterday,juggling,extreme\n').encode()
        clean, errors = parse(LOGS['tasks'], read_table('tasks.csv', payload), sites=self.sites, badges=self.badges)
        self.assertEqual(len(clean), 1)
        self.assertEqual([(r, c) for r, c, _ in errors], [(3, 'badge_id'), (4, 'date'), (4, 'task_type'), (4, 'risk_level')])
        _, errors = parse(LOGS['tasks'], [['badge_id', 'date']], sites=self.sites, badges=self.badges)
        self.assertIn('Missing column', errors[0][2])

    def test_template_round_trips_and_excel_is_read(self):
        rows = read_table('t.csv', template_csv(LOGS['workers']))
        _, errors = parse(LOGS['workers'], rows, sites={'riverside'}, badges=set())
        self.assertEqual(errors, [])
        book = xlsx([['badge_id', 'date', 'start', 'end'], ['RV-1', 46363, 0.25, '16:30']])
        clean, errors = parse(LOGS['shifts'], read_table('s.xlsx', book), sites=self.sites, badges=self.badges)
        self.assertEqual(errors, [])
        self.assertEqual((clean[0]['date'], clean[0]['start']), ('2026-12-07', '06:00'))

    def test_duplicate_badges_in_one_file_are_refused(self):
        rows = [['badge_id', 'name', 'trade', 'site'], ['RV-5', 'A', 'B', 'riverside'], ['RV-5', 'C', 'D', 'riverside']]
        _, errors = parse(LOGS['workers'], rows, sites={'riverside'}, badges=set())
        self.assertEqual(errors[0][:2], (3, 'badge_id'))


class DemoScenarioTests(unittest.TestCase):
    """The seeded scenarios produce the intended insights through the real pipeline steps."""

    @classmethod
    def setUpClass(cls):
        cls.store = Store(tempfile.mktemp(suffix='.sqlite3'))
        demo.seed(cls.store, TODAY)
        cls.board = demo.synthetic_board(TODAY)
        cls.results = {site: engine.build(cls.store, cls.board, site, TODAY, Explainer(cls.store, enabled=False))
                       for site, _ in demo.SITES}

    def rules_for(self, name):
        for result in self.results.values():
            for status in result['statuses']:
                if status['worker']['name'] == name:
                    cards = [c for c in result['cards'] if c['name'] == name]
                    return status, {f['rule'] for c in cards for f in c['factors']}

    def test_board_uses_only_fields_each_device_returns(self):
        devices = {p['id']: p['device'] for p in self.board['people']}
        for p in self.board['people']:
            keys = {k for d in p['days'] for k in d}
            if devices[p['id']] == 'WHOOP':
                self.assertFalse(keys & {'steps', 'sleep_hr', 'wear'})
            else:
                self.assertFalse(keys & {'rec', 'strain', 'spo2'})
        self.assertTrue(all(p['id'].startswith('d') for p in self.board['people']))  # never real participant codes

    def test_scenarios(self):
        expected = {'Sam Haddad': 'decline_high_risk', 'Rami Khoury': 'decline_high_risk', 'Joseph Nassar': 'decline_long_hours',
                    'Ali Mansour': 'decline_after_incident', 'Karim Saad': 'expired_cert_high_risk',
                    'Fadi Azar': 'unfit_high_risk', 'Bassam Issa': 'decline_after_incident', 'Nour Atallah': 'decline_only',
                    'Ziad Hajj': 'expiring_cert_high_risk'}
        for name, rule in expected.items():
            with self.subTest(name=name):
                self.assertIn(rule, self.rules_for(name)[1])
        self.assertEqual(self.rules_for('Omar Ghanem')[0]['wellbeing']['state'], 'learning')
        self.assertEqual(self.rules_for('Walid Chehab')[0]['wellbeing']['state'], 'no_recent_data')
        self.assertEqual(self.rules_for('Hadi Salem')[0]['wellbeing']['state'], 'no_device')
        self.assertEqual(self.rules_for('Tony Daher'), (self.rules_for('Tony Daher')[0], set()))

    def test_short_ranked_list(self):
        for result in self.results.values():
            self.assertLessEqual(len(result['cards']), 7)
            order = [{'high': 0, 'medium': 1, 'low': 2}[c['priority']] for c in result['cards']]
            self.assertEqual(order, sorted(order))

    def test_feedback_is_stored_for_tuning(self):
        card = self.results['riverside']['cards'][0]
        self.store.feedback(card['id'], 'useful', 'manager@example.test')
        self.assertEqual(self.store.verdicts([card['id']]), {card['id']: 'useful'})
        self.assertEqual(self.store.feedback_summary()[card['factors'][0]['rule']]['useful'], 1)


class ParticipantRosterTests(unittest.TestCase):
    def test_participants_join_by_code_once_and_keep_a_recorded_name(self):
        store = Store(tempfile.mktemp(suffix='.sqlite3'))
        store.add_site('riverside', 'Site A')
        self.assertEqual(store.add_participants([('p91', 'riverside'), ('p92', 'riverside')]), 2)
        self.assertEqual(store.add_participants([('p91', 'riverside')]), 0)
        self.assertEqual({w['name'] for w in store.workers()}, {'p91', 'p92'})  # the code until a name is recorded
        store.save('workers', [{'badge_id': 'p91', 'name': 'Named Person', 'trade': 'Rigger', 'subcontractor': None,
                                'site': 'riverside', 'wearable_code': 'p91'}])
        store.add_participants([('p91', 'riverside')])
        self.assertEqual(sorted(w['name'] for w in store.workers()), ['Named Person', 'p92'])
        self.assertEqual(store.summary()['workers'], (2, None))

    def test_startup_renames_existing_sites_in_place(self):
        from sentra.webapp.app import hse_setup
        store = Store(tempfile.mktemp(suffix='.sqlite3'))
        store.add_site('riverside', 'Old name')
        store.add_participants([('p91', 'riverside')])
        hse_setup(store, demo=False)
        self.assertEqual({s['id']: s['name'] for s in store.sites()}, {'riverside': 'Site A', 'harbor': 'Site B'})
        self.assertEqual([w['site'] for w in store.workers()], ['riverside'])  # people stay at their site

    def test_live_compose_keeps_the_hse_store_on_its_own_volume(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        compose = (root / 'deploy/lightsail/docker-compose.yml').read_text(encoding='utf-8')
        self.assertIn('SENTRA_WEB_HSE_DB: /var/lib/sentra-hse/hse.sqlite3', compose)
        self.assertIn('- hse-data:/var/lib/sentra-hse', compose)
        dockerfile = (root / 'Dockerfile.web').read_text(encoding='utf-8')
        self.assertIn('chown sentra /var/lib/sentra-hse', dockerfile)
        # A literal "\n" inside a RUN line reaches the shell as an extra argument and breaks the build.
        self.assertNotIn('\\n', dockerfile)


class ChartTests(unittest.TestCase):
    def test_site_trend_counts_only_days_with_a_reading(self):
        people = {'a': {'days': [{'d': '2026-12-06', 'sleep_z': -2.0, 'rhr_z': 0, 'hrv_z': 0,
                                  'sleep_b': 400, 'rhr_b': 60, 'hrv_b': 50}]}}
        workers = [{'wearable_code': 'a'}, {'wearable_code': None}, {'wearable_code': 'gone'}]
        out = engine.site_trend(people, workers, date(2026, 12, 7), days=3)
        self.assertEqual([p['d'] for p in out], ['2026-12-05', '2026-12-06', '2026-12-07'])
        self.assertEqual([(p['with_data'], p['below']) for p in out], [(0, 0), (1, 1), (0, 0)])

    def test_svg_helpers_carry_no_readings(self):
        from sentra.webapp import hse as page
        summary = {'need_attention': 2, 'to_watch': 1, 'doing_well': 6, 'learning': 1}
        ring = page.ring(summary)
        self.assertIn('>10</text>', ring)
        self.assertEqual(ring.count('<circle class="seg-'), 5)  # track + four groups
        bars = page.trend([{'d': '2026-12-06', 'with_data': 4, 'below': 1}, {'d': '2026-12-07', 'with_data': 0, 'below': 0}])
        self.assertIn('1 of 4 below their normal', bars)
        self.assertIn('no wearable data', bars)
        self.assertEqual(page.spark([]), '')
        strip = page.spark([{'score': -2.0, 'below': True}, {'score': None, 'below': False}, {'score': 1.0, 'below': False}])
        self.assertIn('spark-bar below', strip)
        self.assertIn('spark-none', strip)


class DemoPagesTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from fastapi.testclient import TestClient
        from sentra.hse.serve import create_demo_app
        cls.client = TestClient(create_demo_app(tempfile.mktemp(suffix='.sqlite3'), today=TODAY))

    def csrf(self, html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    def test_insights_page_shows_insights_not_data(self):
        page = self.client.get('/hse/insights?site=riverside')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Wellbeing Insights', page.text)
        self.assertIn('Synthetic demo data', page.text)
        self.assertNotRegex(page.text, r'bpm|HRV|\bms\b|Resting HR|z-score')

    def page_with_cards(self, count):
        from unittest import mock
        original = engine.build

        def fewer(*args, **kwargs):
            result = original(*args, **kwargs)
            result['cards'] = result['cards'][:count]
            return result
        with mock.patch.object(engine, 'build', fewer):
            return self.client.get('/hse/insights?site=riverside').text

    def test_insights_list_recent_signals_newest_first_in_plain_words(self):
        text = self.page_with_cards(0)
        self.assertIn('Nobody needs attention right now', text)
        panel = text.split('class="hx-card hx-signals"', 1)[1].split('</section>', 1)[0]
        self.assertIn('Recent signals', panel)
        boxes = panel.split('<article class="hx-signal-box">')[1:]
        self.assertTrue(boxes)
        names = [re.search(r'">([^<]+)</a>', b).group(1) for b in boxes]
        self.assertEqual(len(names), len(set(names)))  # one box per person
        newest = []
        for box in boxes:
            days = re.findall(r'<time datetime="([0-9-]+)"', box)
            self.assertTrue(1 <= len(days) <= 3)
            self.assertEqual(days, sorted(days, reverse=True))
            self.assertGreaterEqual(min(days), (TODAY - timedelta(days=6)).isoformat())
            newest.append(days[0])
        self.assertEqual(newest, sorted(newest, reverse=True))  # the person with the newest signal first
        self.assertIn('Slept less than usual', panel)

    def test_signals_group_into_one_entry_per_person(self):
        flat = [{'worker_id': 2, 'name': 'p02', 'd': '2026-12-06', 'flags': ['rhr_up']},
                {'worker_id': 1, 'name': 'p106', 'd': '2026-12-06', 'flags': ['hrv_down']},
                {'worker_id': 2, 'name': 'p02', 'd': '2026-12-03', 'flags': ['short_sleep']}]
        flat[0]['code'] = flat[2]['code'] = 'p02'
        self.assertEqual(engine.signals_by_person(flat), [
            {'worker_id': 2, 'name': 'p02', 'code': 'p02', 'days': [{'d': '2026-12-06', 'flags': ['rhr_up']},
                                                                    {'d': '2026-12-03', 'flags': ['short_sleep']}]},
            {'worker_id': 1, 'name': 'p106', 'code': None, 'days': [{'d': '2026-12-06', 'flags': ['hrv_down']}]}])

    def test_every_signal_box_shows_its_follow_up_stage(self):
        panel = self.page_with_cards(0).split('class="hx-card hx-signals"', 1)[1].split('</section>', 1)[0]
        boxes = panel.split('<article class="hx-signal-box">')[1:]
        for box in boxes:
            self.assertIn('<footer class="hx-signal-foot">', box)
            self.assertRegex(box, r'No follow-up yet|Follow-up (open|in progress)')
        self.assertNotIn('/hse/insights/follow-up', panel)  # synthetic demo: nothing is written

    def test_signal_follow_up_note_names_the_code_and_signals_in_plain_words(self):
        from sentra.webapp.hse import signal_note
        days = [{'d': '2026-12-06', 'flags': ['short_sleep']}, {'d': '2026-12-05', 'flags': ['short_sleep', 'hrv_down']}]
        self.assertEqual(signal_note('p100', days, date(2026, 12, 7)),
                         'From Wellbeing Insights, 2026-12-07: p100 had recent signals in the last 7 days: '
                         'slept less than usual on 2 days; recovery lower on 1 day.')

    def test_recent_signals_give_way_to_two_rows_of_cards(self):
        self.assertIn('class="hx-card hx-signals"', self.page_with_cards(2))
        self.assertNotIn('class="hx-card hx-signals"', self.page_with_cards(4))  # the page stays one screen

    def test_recent_signals_only_cover_this_sites_workers_in_the_window(self):
        from sentra.hse.engine import recent_signals
        board = {'people': [{'id': 'p1', 'days': [{'d': '2026-12-06', 'f': ['short_sleep']},
                                                  {'d': '2026-11-20', 'f': ['rhr_up']},
                                                  {'d': '2026-12-05', 'f': []}]},
                            {'id': 'p2', 'days': [{'d': '2026-12-06', 'f': ['hrv_down']}]}]}
        workers = [{'id': 1, 'name': 'p1', 'wearable_code': 'p1'}, {'id': 3, 'name': 'Hadi', 'wearable_code': None}]
        self.assertEqual(recent_signals(board, workers, date(2026, 12, 7)),
                         [{'worker_id': 1, 'name': 'p1', 'code': 'p1', 'd': '2026-12-06', 'flags': ['short_sleep']}])

    def test_pages_carry_no_description_under_the_title(self):
        for path in ('/hse/insights?site=riverside', '/hse/logs', '/hse/logs?log=incidents', '/hse/health'):
            text = self.client.get(path).text
            self.assertNotRegex(text, r'</h1>\s*<p class="hx-sub">', path)
        self.assertNotIn('Who needs attention today', self.client.get('/hse/insights?site=riverside').text)

    def test_insights_page_is_one_screen_with_charts_and_no_coloured_borders(self):
        text = self.client.get('/hse/insights?site=riverside').text
        self.assertIn('class="hx-main fit"', text)
        for chart in ('<svg class="ring"', '<svg class="trend"', '<svg class="spark"'):
            self.assertIn(chart, text)
        self.assertLessEqual(text.count('class="hx-card hx-insight"'), 4)  # the rest are one-line rows
        self.assertIn('Also keep an eye on', text)
        self.assertNotRegex(text, r'hx-insight p-|hx-tile (good|watch|alert)')
        css = self.client.get('/static/hse.css').text
        self.assertNotRegex(css, r'border-(left|top):\s*\d+px solid var\(--(alert|watch|good)\)')

    def test_worker_page_has_the_overlay_and_no_raw_numbers(self):
        page = self.client.get('/hse/workers/1')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Wellbeing compared with their normal', page.text)
        self.assertIn('ev-task', page.text)
        self.assertNotRegex(page.text, r'bpm|HRV|Resting HR')

    def test_health_data_holds_the_raw_readings(self):
        page = self.client.get('/hse/health?worker=1')
        self.assertIn('Resting HR (bpm)', page.text)

    def test_cards_offer_a_follow_up_and_show_one_already_assigned(self):
        text = self.client.get('/hse/insights?site=riverside').text
        self.assertNotRegex(text, r'Useful|Not relevant|Action taken|>Timeline<|/feedback')
        self.assertIn('Follow-up in progress · Site safety officer', text)  # Rami, synthetic
        self.assertIn('No follow-up yet', text)
        self.assertNotIn('/hse/insights/follow-up', text)  # synthetic demo: nothing is written
        self.assertIn('Follow-ups in progress', text)
        self.assertEqual(self.client.post('/hse/insights/1/feedback', data={}).status_code, 404)  # route removed

    def test_logs_open_as_one_box_per_log(self):
        home = self.client.get('/hse/logs').text
        for slug in LOGS:
            self.assertIn(f'href="/hse/logs?log={slug}"', home)
        self.assertNotIn('<form class="hx-form"', home)  # no forms or tables until a log is opened
        detail = self.client.get('/hse/logs?log=shifts').text
        self.assertIn('← All logs', detail)
        self.assertIn('/hse/logs/shifts/add', detail)

    def test_import(self):
        token = self.csrf(self.client.get('/hse/logs?log=incidents').text)
        bad = b'badge_id,date,incident_type,severity,description\nNOPE,2026-12-01,near_miss,low,x\n'
        page = self.client.post('/hse/logs/incidents/import', data={'csrf': token}, files={'file': ('i.csv', bad, 'text/csv')})
        self.assertEqual(page.status_code, 400)
        self.assertIn('Nothing was imported', page.text)
        good = b'badge_id,date,incident_type,severity,description\nRV-1001,2026-12-01,near_miss,low,Tripped on cable\n'
        done = self.client.post('/hse/logs/incidents/import', data={'csrf': token}, files={'file': ('i.csv', good, 'text/csv')},
                                follow_redirects=False)
        self.assertEqual(done.headers['location'], '/hse/logs?log=incidents&imported=1')
        self.assertEqual(self.client.get('/hse/logs/shifts/template.csv').status_code, 200)


class TeamFollowUpTests(unittest.TestCase):
    """One click on an insight card (migration 021): the participant's organization, its officer, a clean note."""
    USERS = [{'org_id': 'org-a', 'email': 'reviewer@a.test', 'role': 'reviewer', 'active': True},
             {'org_id': 'org-a', 'email': 'officer@a.test', 'role': 'officer', 'active': True},
             {'org_id': 'org-a', 'email': 'former@a.test', 'role': 'officer', 'active': False}]
    CONSENTS = [{'participant_id': 'p91', 'org_id': 'org-a', 'sharing': 'individual', 'withdrawn': False, 'membership_open': True},
                {'participant_id': 'p92', 'org_id': 'org-a', 'sharing': 'group_only', 'withdrawn': False, 'membership_open': True},
                {'participant_id': 'p93', 'org_id': 'org-a', 'sharing': 'individual', 'withdrawn': True, 'membership_open': True}]

    def run_open(self, participant, team=True, writer='fake', note='  From Wellbeing Insights:  check in.  '):
        from contextlib import contextmanager
        from unittest import mock
        from sentra.webapp import followups
        self.writer = mock.Mock() if writer == 'fake' else writer

        @contextmanager
        def follow_up_writer():
            yield self.writer
        data = mock.Mock(org_rows=mock.Mock(return_value=(self.USERS, self.CONSENTS)), follow_up_writer=follow_up_writer)
        access = mock.Mock(is_team=team, email='team@example.test')
        return followups.team_open(data, access, participant, note)

    def test_goes_to_the_sharing_organization_and_its_officer(self):
        self.run_open('p91')
        self.writer.open_by_team.assert_called_once_with('team@example.test', 'org-a', 'p91', 'officer@a.test',
                                                         'From Wellbeing Insights: check in.')

    def test_refuses_without_individual_sharing_or_team_role(self):
        from sentra.errors import SentraError
        for participant in ('p92', 'p93', 'p99'):
            with self.assertRaisesRegex(SentraError, 'does not currently share individual details'):
                self.run_open(participant)
        with self.assertRaisesRegex(SentraError, 'Only Sentra team operators'):
            self.run_open('p91', team=False)
        with self.assertRaisesRegex(SentraError, 'not configured'):
            self.run_open('p91', writer=None)
        from unittest import mock
        from sentra.webapp import followups
        with self.assertRaisesRegex(SentraError, 'not configured'):
            followups.team_open(None, mock.Mock(is_team=True), 'p91', 'x')
        self.assertFalse(self.writer)  # nothing was written

    def test_falls_back_to_a_reviewer_and_refuses_an_organization_with_nobody(self):
        from sentra.errors import SentraError
        self.USERS = [self.USERS[0]]
        self.run_open('p91')
        self.assertEqual(self.writer.open_by_team.call_args.args[3], 'reviewer@a.test')
        self.USERS = []
        with self.assertRaisesRegex(SentraError, 'no active officer or reviewer'):
            self.run_open('p91')

    def test_migration_keeps_the_existing_checks_and_only_the_follow_up_role_runs_it(self):
        from pathlib import Path
        sql = (Path(__file__).resolve().parents[1] / 'sql/021_team_follow_ups.sql').read_text(encoding='utf-8')
        self.assertIn('perform org.check_follow_up(assignee, org, pid, assignee, note, assignee)', sql)
        self.assertIn('from public,anon,authenticated,sentra_viewer,sentra_collector', sql)
        self.assertIn('to sentra_followups', sql)
        self.assertNotRegex(sql, r'(?i)\b(drop|alter|delete|update)\b')  # additive only


class MainAppTests(unittest.TestCase):
    """In the signed-in app the HSE pages follow the same sign-in; Health Data and real HSE logs are team-only."""

    def setUp(self):
        from fastapi.testclient import TestClient
        from sentra.webapp.app import create_app
        from tests.test_webapp import FakeGoogle, settings, ORIGIN, USERS, CONSENTS
        from unittest.mock import Mock
        self.google = FakeGoogle()
        self.store = Store(tempfile.mktemp(suffix='.sqlite3'))
        demo.seed(self.store, TODAY)
        app = create_app(settings(), org_rows=Mock(return_value=(USERS, CONSENTS)), google=self.google,
                         hse_store=self.store, hse_demo=False)
        self.client = TestClient(app, base_url=ORIGIN, headers={'origin': ORIGIN})  # as a browser's form post

    def sign_in(self, address):
        import time
        self.google.next_claims = dict(email=address, email_verified=True, iss='https://accounts.google.com', exp=time.time() + 3600)
        self.client.get('/login', follow_redirects=False)
        self.client.get('/auth/callback', follow_redirects=False)

    def test_signed_out_and_officer_are_refused(self):
        self.assertEqual(self.client.get('/hse/insights', follow_redirects=False).status_code, 303)
        self.sign_in('officer@a.test')
        self.assertEqual(self.client.get('/hse/insights').status_code, 403)

    def test_team_sees_insights_and_one_menu_links_every_page(self):
        self.sign_in('team@example.test')
        page = self.client.get('/hse/insights?site=riverside')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Site A', page.text)
        self.assertNotIn('Synthetic demo data', page.text)
        for href in ('/p/wellness-board', '/p/follow-ups', '/p/reports', '/hse/logs', '/hse/health'):
            self.assertIn(f'href="{href}"', page.text)
        main = self.client.get('/p/sites').text
        for href in ('/hse/insights', '/hse/logs', '/hse/health'):
            self.assertIn(f'href="{href}"', main)

    def csrf(self, html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    def test_team_follow_up_button_opens_one_and_goes_to_follow_ups(self):
        from unittest import mock
        self.sign_in('team@example.test')
        token = self.csrf(self.client.get('/hse/insights?site=riverside').text)
        code = next(w['wearable_code'] for w in self.store.workers() if w['wearable_code'])
        with mock.patch('sentra.webapp.followups.team_open') as team_open:
            reply = self.client.post('/hse/insights/follow-up', data={'csrf': token, 'code': code, 'note': 'Check in.'},
                                     follow_redirects=False)
        self.assertEqual(reply.status_code, 303)
        self.assertEqual(reply.headers['location'], '/p/follow-ups?show=open&saved=recorded')
        _, access, sent_code, note = team_open.call_args.args
        self.assertEqual((access.email, sent_code, note), ('team@example.test', code, 'Check in.'))

    def test_team_sees_follow_up_in_each_signal_box(self):
        from unittest import mock
        original = engine.build

        def no_cards(*args, **kwargs):
            result = original(*args, **kwargs)
            result['cards'] = []
            return result
        def signals(board, workers, as_of, days=7):  # the main app has no board here: one synthetic signal each
            return [{'worker_id': w['id'], 'name': w['name'], 'code': w['wearable_code'], 'd': as_of.isoformat(),
                     'flags': ['short_sleep']} for w in workers if w['wearable_code']]
        self.sign_in('team@example.test')
        with mock.patch.object(engine, 'build', no_cards), mock.patch.object(engine, 'recent_signals', signals):
            text = self.client.get('/hse/insights?site=riverside').text
        panel = text.split('class="hx-card hx-signals"', 1)[1].split('</section>', 1)[0]
        boxes = panel.split('<article class="hx-signal-box">')[1:]
        self.assertTrue(boxes)
        for box in boxes:
            self.assertIn('action="/hse/insights/follow-up"', box)
            code = re.search(r'name="code" value="([^"]+)"', box).group(1)
            note = re.search(r'name="note" value="([^"]+)"', box).group(1)
            self.assertIn(f'{code} had recent signals in the last 7 days', note)

    def test_team_follow_up_refuses_bad_token_unknown_person_and_shows_reasons(self):
        from unittest import mock
        from sentra.errors import SentraError
        self.sign_in('team@example.test')
        token = self.csrf(self.client.get('/hse/insights?site=riverside').text)
        code = next(w['wearable_code'] for w in self.store.workers() if w['wearable_code'])
        with mock.patch('sentra.webapp.followups.team_open') as team_open:
            self.assertEqual(self.client.post('/hse/insights/follow-up', data={'csrf': 'x', 'code': code}).status_code, 403)
            self.assertEqual(self.client.post('/hse/insights/follow-up', data={'csrf': token, 'code': 'nobody'}).status_code, 400)
            team_open.assert_not_called()
            team_open.side_effect = SentraError('p91 does not currently share individual details with an organization')
            reply = self.client.post('/hse/insights/follow-up', data={'csrf': token, 'code': code, 'note': 'x'})
        self.assertEqual(reply.status_code, 400)
        self.assertIn('does not currently share individual details', reply.text)

    def test_sites_come_first_in_both_menus(self):
        self.sign_in('team@example.test')
        for path in ('/p/sites', '/hse/insights?site=riverside'):
            text = self.client.get(path).text
            menu = text[:text.index('</nav>')]
            links = re.findall(r'href="(/(?:p|hse)/[a-z-]+)"', menu)
            self.assertEqual(links[1 if links[0] == '/hse/insights' and path.startswith('/hse') else 0], '/p/sites', path)
            self.assertLess(menu.index('href="/p/sites"'), menu.index('>Wellbeing Insights<'), path)

    def test_reports_sit_under_detail_in_both_menus(self):
        self.sign_in('team@example.test')
        for path in ('/p/sites', '/hse/insights?site=riverside'):
            text = self.client.get(path).text
            detail = text.index('>Detail<')
            self.assertGreater(text.index('href="/p/reports"'), detail, path)
            self.assertLess(text.index('href="/p/follow-ups"'), detail, path)
        self.sign_in('officer@a.test')
        main = self.client.get('/p/sites').text
        self.assertGreater(main.index('href="/p/reports"'), main.index('>Detail<'))

    def test_officer_menu_has_no_hse_links_without_demo_data(self):
        self.sign_in('officer@a.test')
        main = self.client.get('/p/sites').text
        self.assertNotIn('href="/hse/', main)


if __name__ == '__main__':
    unittest.main()
