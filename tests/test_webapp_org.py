"""Organization overview, Profiles and Trends in the web app (#218), ported from `test_organization_pages`.

Same synthetic board, catalog and consent rows as the Streamlit tests, so each value can be compared with
what those tests expect from the Streamlit pages.
"""
from datetime import date, datetime, timezone
import html
import re
import unittest
from unittest.mock import patch
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from sentra.processing.pipeline import ASSESSMENT_VERSION
from sentra.webapp import embedded, explorer, orgpages
from test_organization_pages import BOARD, CATALOG, CONSENTS, TEAM, USERS
from test_webapp import FakeGoogle, ORIGIN, claims, settings


class OrgReader:
    board = BOARD
    consents = CONSENTS
    catalog_calls = 0

    def __init__(self, credentials, limits, principal, *, can_view=None, can_count=None):
        pass

    def _published_board(self):
        board = OrgReader.board
        return {**board, 'people': [dict(p) for p in board['people']]}

    def catalog(self):
        OrgReader.catalog_calls += 1
        return list(CATALOG)
    group_catalog = catalog

    def organization_rows(self):
        return USERS, OrgReader.consents

    def close(self):
        pass


def today_in_beirut():
    return datetime.now(timezone.utc).astimezone(ZoneInfo('Asia/Beirut')).date()


class OrgTestCase(unittest.TestCase):
    def setUp(self):
        from sentra.webapp.app import create_app
        from sentra.webapp.data import WebData
        OrgReader.board, OrgReader.consents, OrgReader.catalog_calls = BOARD, CONSENTS, 0
        self.data = WebData({'db': {'user': 'sentra_viewer.test'}}, object(), reader=OrgReader)
        self.google = FakeGoogle()
        self.client = TestClient(create_app(settings(team_emails=tuple(TEAM)), data=self.data, google=self.google),
                                 base_url=ORIGIN)
        self.today = today_in_beirut()
        for module in (explorer, embedded, orgpages):
            clock = patch.object(module, 'beirut_today', side_effect=lambda: self.today)
            clock.start()
            self.addCleanup(clock.stop)

    def open(self, email, slug, **params):
        self.google.next_claims = claims(email)
        self.client.get('/login', follow_redirects=False)
        self.client.get('/auth/callback', follow_redirects=False)
        return self.get(slug, **params)

    def get(self, slug, **params):
        response = self.client.get(f'/p/{slug}', params=params)
        self.assertEqual(response.status_code, 200, response.text[-600:])
        return response.text

    @staticmethod
    def tiles(text):
        return dict(zip((html.unescape(t) for t in re.findall(r'<p class="metric-label">(.*?)</p>', text)),
                        (html.unescape(v) for v in re.findall(r'<p class="metric-value">(.*?)</p>', text))))

    @staticmethod
    def tables(text):
        out = []
        for grid in re.findall(r'<table>(.*?)</table>', text, re.S):
            head = [html.unescape(h) for h in re.findall(r'<th scope="col">(.*?)</th>', grid)]
            rows = [[html.unescape(v) for v in re.findall(r'<td>(.*?)</td>', row)]
                    for row in re.findall(r'<tr>((?:<td>.*?</td>)+)</tr>', grid)]
            out.append([dict(zip(head, row)) for row in rows])
        return out

    def by_measure(self, text):
        return {row['Measure']: row for row in self.tables(text)[0]}

    @staticmethod
    def options(text, name):
        block = re.search(rf'<select name="{name}"[^>]*>(.*?)</select>', text, re.S)
        return re.findall(r'<option[^>]*>(.*?)</option>', block.group(1)) if block else []

    @staticmethod
    def captions(text):
        return [html.unescape(c) for c in re.findall(r'<p class="caption">(.*?)</p>', text, re.S)]


class OverviewTests(OrgTestCase):
    def test_officer_overview_counts_own_organization_and_suppresses_small_statistics(self):
        text = self.open('officer@a.test', 'organization-overview')
        tiles = self.tiles(text)
        self.assertEqual((tiles['Enrolled'], tiles['Connected']), ('5', '5'))
        rows = self.by_measure(text)
        self.assertEqual((rows['Sleep']['Contributors'], rows['Sleep']['Group median']), ('5', '403 min'))
        self.assertEqual(rows['Sleep']['Device'], 'Fitbit')
        # Four contributors: suppressed, and the exact count is not disclosed.
        self.assertEqual((rows['Resting heart rate']['Contributors'], rows['Resting heart rate']['Group median']),
                         ('<5', 'Not shown'))
        self.assertIn('Fewer than 5', rows['Resting heart rate']['Note'])
        self.assertEqual(rows['Heart rate variability']['Contributors'], '0')
        self.assertNotIn('pilot participant', text)

    def test_latest_group_day_excludes_other_organizations(self):
        people = [{**p, 'days': [dict(p['days'][0])]} for p in BOARD['people']]
        people[-1]['days'][0]['d'] = '2026-11-03'  # org-b updated after org-a
        OrgReader.board = {**BOARD, 'people': people, 'data_through': '2026-11-03'}
        text = self.open('officer@a.test', 'organization-overview')
        self.assertEqual(self.by_measure(text)['Sleep']['Group median'], '403 min')
        self.assertTrue(any('Published days through 2026-10-07.' in c for c in self.captions(text)))

    def test_assessable_counts_consume_the_versioned_board_state(self):
        self.today = date(2026, 10, 8)
        people = [{**p, 'days': [{**p['days'][0], 'lvl': 'green'}]} for p in BOARD['people']]
        OrgReader.board = {**BOARD, 'people': people, 'assessment_version': ASSESSMENT_VERSION}
        self.assertEqual(self.tiles(self.open('officer@a.test', 'organization-overview'))['Assessable'], '5')
        people[4]['days'][0].update(lvl='amber', a='partial')
        text = self.get('organization-overview', refresh='1')
        self.assertEqual(self.tiles(text)['Assessable'], '<5')

    def test_team_operator_sees_all_participants(self):
        text = self.open('team@example.test', 'organization-overview')
        self.assertEqual(self.tiles(text)['Enrolled'], '6')
        self.assertEqual(self.by_measure(text)['Resting heart rate']['Contributors'], '5')
        self.assertEqual(self.options(self.get('profiles'), 'participant'), [f'p9{i}' for i in range(1, 7)])

    def test_team_view_excludes_withdrawn_participants(self):
        OrgReader.consents = [{**c, 'withdrawn': True} if c['participant_id'] == 'p96' else c for c in CONSENTS]
        text = self.open('team@example.test', 'organization-overview')
        self.assertEqual(self.tiles(text)['Enrolled'], '5')
        rows = self.by_measure(text)
        self.assertEqual((rows['Sleep']['Contributors'], rows['Resting heart rate']['Contributors']), ('5', '<5'))

    def test_team_overview_reuses_the_explore_catalog(self):
        self.open('team@example.test', 'organization-overview')
        self.get('trends', view='group')
        self.assertEqual(OrgReader.catalog_calls, 1)  # one catalog read for both pages

    def test_team_withdrawal_is_applied_on_the_next_render(self):
        self.assertEqual(self.tiles(self.open('team@example.test', 'organization-overview'))['Enrolled'], '6')
        OrgReader.consents = [{**c, 'withdrawn': True} if c['participant_id'] == 'p96' else c for c in CONSENTS]
        text = self.get('organization-overview')
        self.assertEqual(self.tiles(text)['Enrolled'], '5')
        self.assertEqual(self.by_measure(text)['Sleep']['Contributors'], '5')

    def test_period_switch_and_empty_board_are_explicit(self):
        self.open('officer@a.test', 'organization-overview')
        self.assertEqual(self.by_measure(self.get('organization-overview', period='week'))['Sleep']['Contributors'], '5')
        OrgReader.board = {**BOARD, 'people': []}
        self.assertIn(orgpages.NO_DAYS, self.get('organization-overview', refresh='1'))


class ProfileTests(OrgTestCase):
    def test_group_only_and_other_organization_never_appear_on_profiles(self):
        text = self.open('officer@a.test', 'profiles')
        self.assertEqual(self.options(text, 'participant'), ['p91'])
        self.assertEqual(set(re.findall(r'\bp9\d\b', text)), {'p91'})
        rows = self.by_measure(text)
        self.assertEqual((rows['Sleep']['Latest'], rows['Sleep']['Usual (own baseline)'], rows['Sleep']['Difference']),
                         ('401 min', '410 min', '-9 min'))
        self.assertIn('Not enough history', rows['Resting heart rate']['Note'])

    def test_another_persons_id_in_the_address_shows_nobody_else(self):
        text = self.open('officer@a.test', 'profiles', participant='p92')
        self.assertEqual(set(re.findall(r'\bp9\d\b', text)), {'p91'})

    def test_profile_explains_observations_for_permitted_people_only(self):
        day = self.today.isoformat()
        people = [{**p, 'days': [{'d': day, 'lvl': 'amber', 'f': ['rhr_up'], 'rhr': 64, 'rhr_b': 55.0, 'rhr_z': 2.4,
                                  'a': 'partial', 'm': ['hrv:baseline_building']}]} for p in BOARD['people']]
        OrgReader.board = {**BOARD, 'people': people, 'data_through': day, 'assessment_version': ASSESSMENT_VERSION}
        text = html.unescape(self.open('officer@a.test', 'profiles'))
        self.assertIn('Resting heart rate above your normal', text)
        self.assertIn('Partial assessment', text)
        self.assertIn('Heart-rate variability: personal normal still building', text)
        self.assertIn('not a medical conclusion', text)
        self.assertEqual(self.options(text, 'participant'), ['p91'])

    def test_profile_observations_wait_for_the_current_rules(self):
        day = self.today.isoformat()
        OrgReader.board = {**BOARD, 'people': [{**p, 'days': [{**p['days'][0], 'd': day, 'lvl': 'green'}]}
                                               for p in BOARD['people']]}  # no assessment_version
        self.assertIn('Published under older rules', self.open('officer@a.test', 'profiles'))

    def test_profile_with_stale_data_draws_no_wellness_conclusion(self):
        text = self.open('officer@a.test', 'profiles')  # BOARD's latest day is weeks old
        self.assertIn('No recent data', text)
        self.assertNotIn('No change from usual pattern', text)

    def test_nobody_shared(self):
        OrgReader.consents = [{**c, 'sharing': 'group_only'} for c in CONSENTS]
        self.assertIn(orgpages.NOBODY, self.open('officer@a.test', 'profiles'))


class TrendTests(OrgTestCase):
    def test_personal_trends_list_only_individually_permitted_people(self):
        text = self.open('officer@a.test', 'trends')
        self.assertEqual(self.options(text, 'participant'), ['p91'])
        tiles = self.tiles(text)
        self.assertEqual((tiles['Days with data'], tiles['Usual (own baseline)']), ('1 of 7', '410 min'))
        self.assertEqual(text.count('<svg class="chart"'), 1)
        self.assertEqual(re.findall(r'data-value="([^"]+)"', text), ['401'])
        self.assertEqual(re.findall(r'data-usual="([^"]+)"', text), ['410'])

    def test_group_trends_show_only_days_with_enough_contributors(self):
        self.open('officer@a.test', 'trends')
        text = self.get('trends', view='group')
        rows = {r['Device']: r for r in self.tables(text)[0]}
        self.assertEqual((rows['Fitbit']['Days shown'], rows['Fitbit']['Most contributors on a day']), ('1', '5'))
        self.assertNotIn('Days hidden (fewer than 5)', rows['Fitbit'])  # organization users get no hidden counts
        self.assertEqual(re.findall(r'data-value="([^"]+)"', text), ['403'])
        text = self.get('trends', view='group', metric='rhr')
        self.assertEqual(self.tables(text), [])  # a device below 5 on every day is not listed at all
        self.assertIn('nothing is shown', text)

    def test_suppressed_readings_never_move_the_window_or_the_empty_state(self):
        def group_view(extra, metric):
            OrgReader.consents = CONSENTS + [{'participant_id': 'p97', 'org_id': 'org-a', 'sharing': 'group_only',
                                              'withdrawn': False, 'membership_open': True}]
            OrgReader.board = {**BOARD, 'people': list(BOARD['people']) + extra}
            self.data._board = None  # a new publication
            text = self.open('officer@a.test', 'trends', view='group', metric=metric)
            infos = re.findall(r'<p class="info"[^>]*>(.*?)</p>', text)
            return infos, self.captions(text)[-1:], len(self.tables(text))
        lone = [{'id': 'p97', 'name': 'p97', 'device': 'WHOOP', 'days': [{'d': '2026-10-08', 'sleep': 300, 'rec': 40}]}]
        for metric in ('sleep', 'rec'):
            with self.subTest(metric=metric):
                # One group-only WHOOP reading a day later changes nothing an officer can see.
                self.assertEqual(group_view(lone, metric), group_view([], metric))
        self.assertIn('Days through 2026-10-07', group_view(lone, 'sleep')[1][0])

    def test_team_group_trends_keep_device_detail(self):
        self.open('team@example.test', 'trends')
        self.assertIn('No eligible contributor', self.get('trends', view='group', metric='hrv'))
        rows = self.tables(self.get('trends', view='group'))[0]
        self.assertIn('Days hidden (fewer than 5)', rows[0])

    def test_switching_between_permitted_people_keeps_working(self):
        OrgReader.consents = [{**c, 'sharing': 'individual'} if c['participant_id'] == 'p92' else c for c in CONSENTS]
        text = self.open('officer@a.test', 'trends', participant='p92')
        self.assertIn('<option selected>p92</option>', text)
        self.assertEqual(self.tiles(text)['Days with data'], '1 of 7')
        self.assertIn('older rules', ' '.join(self.captions(text)))  # BOARD has no assessment_version

    def test_unknown_choices_fall_back_to_the_defaults(self):
        text = self.open('officer@a.test', 'trends', view='x', metric='nope', days='999')
        self.assertIn('<option value="sleep" selected>', text)
        self.assertIn('<option value="7" selected>', text)


class AccessTests(OrgTestCase):
    def test_reviewer_role_gets_the_same_pages(self):
        for slug in orgpages.SLUGS:
            with self.subTest(slug=slug):
                text = self.open('officer@a.test', slug)
                self.assertEqual(set(re.findall(r'\bp9\d\b', text)) - {'p91'}, set())

    def test_without_a_connection_the_pages_say_so(self):
        from sentra.webapp.app import create_app
        client = TestClient(create_app(settings(), org_rows=lambda e: (USERS, CONSENTS), google=self.google),
                            base_url=ORIGIN)
        self.google.next_claims = claims('team@example.test')
        client.get('/login', follow_redirects=False)
        client.get('/auth/callback', follow_redirects=False)
        for slug in orgpages.SLUGS:
            self.assertEqual(client.get(f'/p/{slug}').status_code, 503)


if __name__ == '__main__':
    unittest.main()
