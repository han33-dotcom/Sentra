"""Navy demo dashboard (#232), the viewer's main page. Synthetic rows only.

The reader hands every synthetic participant to every call, as if database scoping had failed, so the page
itself must keep each user to the people they may see individually and to group figures with k contributors.
"""
import re
from datetime import date, timedelta
from unittest.mock import patch

from sentra.processing.pipeline import ASSESSMENT_VERSION
from sentra.webapp import dashboard
from test_privacy_matrix import CAN_SEE, EVERYONE, board, consents, today
from test_webapp_embedded import EmbeddedTestCase, EveryoneReader, ids


def rich_board():
    """The privacy-matrix board with night readings, a gap and one signal for p91."""
    value = board()
    for person in value['people']:
        for day in person['days']:
            day.update(sleep_hr=58, sleep_hr_b=56.0, spo2=96.5)
    p91 = value['people'][0]
    latest = p91['days'][-1]
    latest.update(sleep=290, sleep_b=410, lvl='amber', f=['short_sleep'])
    older = (today() - timedelta(days=9)).isoformat()
    p91['days'].insert(0, {'d': older, 'lvl': 'green', 'sleep': 420, 'rhr': 55})
    value['assessment_version'] = ASSESSMENT_VERSION
    return value


class DashboardTests(EmbeddedTestCase):
    def setUp(self):
        super().setUp()
        patched = patch.object(dashboard, 'beirut_today', return_value=today())
        patched.start()
        self.addCleanup(patched.stop)
        published = patch.object(EveryoneReader, '_published_board', side_effect=lambda: rich_board())
        published.start()
        self.addCleanup(published.stop)

    def home(self):
        response = self.client.get('/p/dashboard')
        self.assertEqual(response.status_code, 200)
        return response.text

    def test_sign_in_opens_the_navy_dashboard_with_the_other_pages_linked(self):
        self.sign_in('team@example.test')
        text = self.home()
        self.assertIn('<body class="navy">', text)
        self.assertIn('<h1>Wellness dashboard</h1>', text)
        self.assertIn('<a class="nav-item raw" href="/p/daily-activity">Raw data</a>', text)
        for slug in ('wellness-board', 'follow-ups', 'reports'):
            self.assertIn(f'href="/p/{slug}"', text)
        self.assertIn('action="/logout"', text)
        self.assertIn('href="/p/dashboard">← Main dashboard</a>', self.client.get('/p/trends').text)

    def test_wellness_board_opens_in_the_navy_layout(self):
        self.sign_in('team@example.test')
        text = self.client.get('/p/wellness-board').text
        self.assertIn('<body class="navy">', text)
        self.assertIn('<iframe class="embedded" src="/p/wellness-board/view"', text)

    def test_rows_are_only_people_this_user_may_see_individually(self):
        for email, allowed in {**CAN_SEE, 'team@example.test': set(EVERYONE) - {'p97'}}.items():
            with self.subTest(user=email):
                self.sign_in(email)
                self.assertEqual(ids(self.home()), allowed)

    def test_group_only_sharing_shows_no_rows_and_says_so(self):
        EveryoneReader.consents = consents({'p91': ('org-a', 'group_only', False)})
        self.sign_in('officer@a.test')
        text = self.home()
        self.assertEqual(ids(text), set())
        self.assertIn(dashboard.NOBODY, text)

    def test_missing_days_stay_empty(self):
        self.sign_in('officer@a.test')
        text = self.home()
        cells = re.findall(r'class="nv-cell([^"]*)" title="p91 · ([0-9-]+): ([^"]+)"', text)
        # Five people contribute only on the last two days, so the window starts as late as it may (#241).
        self.assertEqual(len(cells), dashboard.MIN_DAYS)
        filled = {d for kind, d, _ in cells if ' on' in kind}
        expected = {(today() - timedelta(days=n)).isoformat() for n in (9, 2, 1)}
        self.assertEqual(filled, expected)
        self.assertIn(f'3/{dashboard.MIN_DAYS}', text)
        self.assertIn('from the first day with 5 or more people (earlier days are in Raw data)', text)

    def test_group_trends_keep_devices_apart_and_need_k_contributors(self):
        self.sign_in('officer@a.test')  # contributors p91-p95: exactly five Fitbit people
        text = self.home()
        self.assertEqual(text.count('<svg class="chart"'), len(dashboard.MEASURES))
        self.assertIn('data-series="Fitbit"', text)
        self.assertNotIn('data-series="WHOOP"', text)
        self.assertIn("Group&#39;s usual level", text)
        EveryoneReader.consents = consents({'p95': ('org-a', 'group_only', True)})  # one withdrawal: four left
        text = self.home()
        # only heart rate during sleep (minimum 4) is still drawn; the other charts need 5
        self.assertEqual(text.count('<svg class="chart"'), 1)
        self.assertIn('aria-label="Group heart rate during sleep by day, per device"', text)
        self.assertEqual(text.count('Not shown yet. A group figure needs 5 or more people'), len(dashboard.MEASURES) - 1)

    def test_sleep_is_drawn_in_hours(self):
        self.sign_in('team@example.test')
        text = self.home()
        values = re.findall(r'data-series="Fitbit" data-value="([0-9.]+)"><title>[^<]*Sleep \(h\)', text)
        self.assertTrue(values)
        self.assertTrue(all(5 < float(v) < 8 for v in values))

    def test_worth_a_look_shows_the_board_signal_with_its_usual_value_and_response_path(self):
        self.sign_in('officer@a.test')
        text = self.home()
        self.assertIn('Slept less than 6 hours', text)
        self.assertIn('4 h 50 min <span>usual 6 h 50 min</span>', text)
        self.assertIn('Provisional', text)
        self.assertIn(dashboard.RESPONSE, text)
        self.assertNotIn('lifestyle', text)

    def test_recent_signals_come_first_and_older_ones_sit_in_the_archive(self):
        value = rich_board()
        p91 = value['people'][0]
        latest = p91['days'][-1]['d']
        older = (date.fromisoformat(latest) - timedelta(days=4)).isoformat()
        p91['days'] = [d for d in p91['days'] if d['d'] != older]
        p91['days'].insert(-1, {'d': older, 'lvl': 'amber', 'rhr': 70, 'rhr_b': 58, 'f': ['rhr_up']})
        p91['days'].sort(key=lambda d: d['d'])
        with patch.object(EveryoneReader, '_published_board', side_effect=lambda: value):
            self.sign_in('officer@a.test')
            text = self.home()
        recent_at, collected_at = text.index('>Recent signals</h2>'), text.index('>Data collected</h2>')
        archive_at = text.index('Earlier signals (1)')
        self.assertLess(recent_at, collected_at)
        self.assertLess(text.index('>Group trends</h2>'), archive_at)
        self.assertLess(recent_at, text.index('Slept less than 6 hours'), collected_at)
        self.assertGreater(text.index('Resting heart rate above'), archive_at)
        self.assertNotIn('Worth a look', text)

    def test_no_archive_without_older_signals(self):
        self.sign_in('officer@a.test')
        self.assertNotIn('Earlier signals', self.home())

    def test_each_trend_card_links_to_its_expanded_chart(self):
        self.sign_in('team@example.test')
        text = self.home()
        for key, *_ in dashboard.MEASURES:
            self.assertIn(f'href="/p/dashboard?expand={key}&amp;days=14"', text)

    def test_expanded_chart_offers_14_and_30_days_only(self):
        self.sign_in('team@example.test')
        text = self.client.get('/p/dashboard', params={'expand': 'sleep', 'days': '30'}).text
        self.assertIn('<h2 id="expanded">Sleep <span>(h)</span></h2>', text)
        self.assertIn('href="/p/dashboard?expand=sleep&amp;days=30" class="active"', text)
        self.assertIn('href="/p/dashboard?expand=sleep&amp;days=14"', text)
        self.assertNotIn('days=90', text)
        self.assertIn('<svg', text)
        self.assertNotIn('>Data collected</h2>', text)
        fallback = self.client.get('/p/dashboard', params={'expand': 'sleep', 'days': '90'}).text
        self.assertIn('href="/p/dashboard?expand=sleep&amp;days=14" class="active"', fallback)

    def test_expanded_chart_explains_what_it_measures_in_plain_words(self):
        self.assertEqual(set(dashboard.EXPLAIN), {m[0] for m in dashboard.MEASURES})
        self.sign_in('team@example.test')
        for key, *_ in dashboard.MEASURES:
            text = self.client.get('/p/dashboard', params={'expand': key}).text
            self.assertIn('<h3>What this measures</h3>', text)
            self.assertIn('<h3>How to read this chart</h3>', text)  # HSE merge: plain reading notes when expanded
            for line in dashboard.EXPLAIN[key]:
                self.assertIn(line.replace("'", '&#39;'), text)
        self.assertNotIn('What this measures', self.home())
        for lines in dashboard.EXPLAIN.values():
            for word in ('diagnos', 'disease', 'normal range'):
                self.assertNotIn(word, ' '.join(lines).lower())

    def test_unknown_expand_key_shows_the_normal_dashboard(self):
        self.sign_in('team@example.test')
        text = self.client.get('/p/dashboard', params={'expand': 'nope'}).text
        self.assertIn('>Data collected</h2>', text)
        self.assertNotIn('id="expanded"', text)

    def test_signals_from_older_rules_are_not_shown(self):
        old = rich_board()
        old['assessment_version'] = 'older'
        with patch.object(EveryoneReader, '_published_board', side_effect=lambda: old):
            self.sign_in('officer@a.test')
            text = self.home()
        self.assertNotIn('Slept less than 6 hours', text)
        self.assertIn('older rules', text)

    def test_status_strip_counts_and_no_staleness_banner(self):
        self.sign_in('team@example.test')
        text = self.home()
        self.assertIn('Data through', text)
        self.assertIn('Fitbit connected', text)
        self.assertNotIn('No new processed data', text)
        stale = rich_board()
        for person in stale['people']:
            person['days'] = [{**d, 'd': (today() - timedelta(days=12)).isoformat()} for d in person['days'][:1]]
        with patch.object(EveryoneReader, '_published_board', side_effect=lambda: stale):
            text = self.client.get('/p/dashboard', params={'refresh': '1'}).text
        self.assertNotIn('No new processed data', text)  # removed at the team's request
        self.assertIn('Data through', text)

    def test_organization_users_see_small_connection_counts_as_below_k(self):
        EveryoneReader.consents = consents({'p95': ('org-a', 'group_only', True)})
        self.sign_in('officer@a.test')
        self.assertRegex(self.home(), r'Fitbit connected</span><strong>&lt;5</strong>')

    def test_wellness_wording_only(self):
        self.sign_in('team@example.test')
        text = self.home().lower()
        for word in ('diagnosed', 'disease', 'apnea', 'risk score', 'predict'):
            self.assertNotIn(word, text)
        self.assertIn('not a medical assessment or diagnosis', text)

    def test_read_failure_shows_the_message_and_no_data(self):
        from sentra.shared import CapacityStop
        with patch.object(EveryoneReader, '_published_board', side_effect=CapacityStop('Viewer egress allowance is unavailable.')):
            self.sign_in('team@example.test')
            response = self.client.get('/')
        self.assertEqual(response.status_code, 400)
        self.assertIn('egress allowance', response.text)
        self.assertEqual(ids(response.text), set())

    def test_window_starts_when_the_group_was_collecting(self):
        from sentra.webapp.embedded import collecting_since
        people = [{'id': f'p{n}', 'days': [{'d': '2026-11-20', 'sleep': 400}] if n < 2 else []} for n in range(6)]
        for n in range(6):
            people[n]['days'].append({'d': '2026-11-22', 'rhr': 60})
        self.assertEqual(collecting_since(people), '2026-11-22')  # two people on the 20th are below k
        self.assertIsNone(collecting_since(people[:4]))
        self.assertIsNone(collecting_since([{'id': 'p1', 'days': [{'d': '2026-11-22', 'sleep_b': 400}]}] * 5))

    def test_trend_lines_join_consecutive_days_only(self):
        from sentra.webapp import charts
        rows = [{'d': d, 'value': v, 'series': 'Fitbit'} for d, v in
                (('2026-11-01', 60), ('2026-11-02', 61), ('2026-11-03', None), ('2026-11-04', 62))]
        svg = str(charts.trend(rows, 'Resting heart rate', 'bpm', lines=True))
        self.assertEqual(svg.count('class="trend"'), 1)  # 1-2 joined; nothing drawn across the missing 3rd
        self.assertNotIn('class="trend"', str(charts.trend(rows, 'Resting heart rate', 'bpm')))
        self.sign_in('team@example.test')
        self.assertIn('class="trend"', self.home())

    def test_board_starts_its_day_view_at_the_same_rule(self):
        self.sign_in('team@example.test')
        view = self.client.get('/p/wellness-board/view').text
        self.assertRegex(view, r'<html lang="en" data-from="\d{4}-\d{2}-\d{2}">')
        self.assertIn('the first day with 5 or more people', self.client.get('/p/wellness-board').text)

    def test_trend_dates_leave_room_for_the_larger_dashboard_text(self):
        from sentra.webapp import charts
        rows = [{'d': f'2026-11-{n:02d}', 'value': 60, 'series': 'Fitbit'} for n in range(20, 30)]
        labels = lambda svg: len(re.findall(r'text-anchor="middle">11-\d\d</text>', str(svg)))
        self.assertEqual(labels(charts.trend(rows, 'Resting heart rate', 'bpm')), 10)
        self.assertLess(labels(charts.trend(rows, 'Resting heart rate', 'bpm', label_gap=80)), 10)


class ChartMinimumTests(DashboardTests.__mro__[1]):
    """Heart rate during sleep needs 4 contributors per device and day; every other chart keeps k."""

    @staticmethod
    def people(count):
        day = today().isoformat()
        return [{'id': f'p9{i}', 'device': 'Fitbit',
                 'days': [{'d': day, 'lvl': 'green', 'sleep': 420, 'sleep_b': 410, 'sleep_hr': 58 + i, 'sleep_hr_b': 57}]}
                for i in range(count)]

    def chart(self, count, key):
        measure = next(m for m in dashboard.MEASURES if m[0] == key)
        return dashboard.card(self.people(count), measure, [today().isoformat()])

    def test_four_people_draw_heart_rate_during_sleep_but_not_sleep(self):
        self.assertEqual(dashboard.MINIMUM, {'sleep_hr': 4})
        self.assertIsNotNone(self.chart(4, 'sleep_hr')['chart'])
        self.assertEqual(self.chart(4, 'sleep_hr')['k'], 4)
        self.assertIsNone(self.chart(4, 'sleep')['chart'])
        self.assertIsNotNone(self.chart(5, 'sleep')['chart'])

    def test_three_people_draw_nothing(self):
        self.assertIsNone(self.chart(3, 'sleep_hr')['chart'])
