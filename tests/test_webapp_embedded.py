"""Wellness board and Reviewer in the web app (#217), ported from the Streamlit pages. Synthetic rows only.

The reader hands every synthetic participant to every call, as if database scoping had failed (as in
`test_privacy_matrix`), so the page itself must keep each user to the people they may see.
"""
import json
import re
import unittest
from unittest.mock import patch

from fastapi.testclient import TestClient

from sentra.access import resolve
from sentra.reviewer.live import payload
from sentra.shared import CapacityStop
from sentra.webapp import embedded, explorer
from test_privacy_matrix import CAN_SEE, EVERYONE, USERS, board, consents, today
from test_webapp import FakeGoogle, ORIGIN, claims, settings


class EveryoneReader:
    """Every participant from every call; counts the published-board downloads."""
    downloads = 0
    consents = consents()

    def __init__(self, credentials, limits, principal, *, can_view=None, can_count=None):
        self.principal = principal

    def _published_board(self):
        EveryoneReader.downloads += 1
        return board()

    def catalog(self):
        return [{'participant_id': pid, 'provider': 'google_health', 'dataset': 'daily_steps',
                 'authorization_status': 'authorized', 'latest_civil_day': today().isoformat()} for pid in EVERYONE]
    group_catalog = catalog

    def organization_rows(self):
        return USERS, EveryoneReader.consents

    def close(self):
        pass


class EmbeddedTestCase(unittest.TestCase):
    def setUp(self):
        from sentra.webapp.app import create_app
        from sentra.webapp.data import WebData
        EveryoneReader.downloads, EveryoneReader.consents = 0, consents()
        self.data = WebData({'db': {'user': 'sentra_viewer.test'}}, object(), reader=EveryoneReader)
        self.google = FakeGoogle()
        self.client = TestClient(create_app(settings(team_emails=('team@example.test',)), data=self.data,
                                            google=self.google), base_url=ORIGIN)
        fixed = patch.object(explorer, 'beirut_today', return_value=today())
        fixed.start()
        self.addCleanup(fixed.stop)
        patched = patch.object(embedded, 'beirut_today', return_value=today())
        patched.start()
        self.addCleanup(patched.stop)

    def sign_in(self, address):
        self.google.next_claims = claims(address)
        self.client.get('/login', follow_redirects=False)
        self.client.get('/auth/callback', follow_redirects=False)

    def view(self, slug):
        return self.client.get(f'/p/{slug}/view')

    @staticmethod
    def reviewer_data(text):
        return json.loads(re.search(r'<script id="reviewer-data" type="application/json">(.*?)</script>', text).group(1))


def ids(text):
    return set(re.findall(r'\bp9\d\b', text))


class BoardTests(EmbeddedTestCase):
    def test_each_user_sees_only_permitted_people_on_the_board(self):
        for email, allowed in {**CAN_SEE, 'team@example.test': set(EVERYONE)}.items():
            with self.subTest(user=email):
                self.sign_in(email)
                shell = self.client.get('/p/wellness-board')
                self.assertEqual(shell.status_code, 200)
                self.assertIn('<iframe class="embedded" src="/p/wellness-board/view"', shell.text)
                self.assertEqual(ids(shell.text), set())  # the shell carries captions only
                self.assertEqual(ids(self.view('wellness-board').text), allowed)

    def test_captions_match_the_streamlit_page(self):
        self.sign_in('team@example.test')
        text = self.client.get('/p/wellness-board').text
        self.assertIn('not a medical assessment. Thresholds: v0 — pending medical expert sign-off.', text)
        self.assertIn('Latest measurement day: ' + board()['data_through'], text)
        self.assertIn('Board published: 2026-11-07T01:30:00+02:00 · Asia/Beirut', text)

    def test_missing_board_dates_are_explicit(self):
        self.sign_in('team@example.test')
        with patch.object(EveryoneReader, '_published_board', return_value={'people': [], 'data_through': None}):
            text = self.client.get('/p/wellness-board').text
        self.assertIn('Measurement dates are unavailable', text)
        self.assertIn('Board published: Not supplied', text)

    def test_read_failure_shows_the_message_and_no_frame(self):
        self.sign_in('team@example.test')
        with patch.object(EveryoneReader, '_published_board',
                          side_effect=CapacityStop('Viewer egress allowance is unavailable, stale or exhausted.')):
            shell = self.client.get('/p/wellness-board')
            view = self.view('wellness-board')
        self.assertEqual(shell.status_code, 400)
        self.assertIn('egress allowance', shell.text)
        self.assertNotIn('<iframe', shell.text)
        self.assertEqual(ids(view.text), set())

    def test_board_is_downloaded_once_and_again_on_reload(self):
        self.sign_in('officer@a.test')
        self.client.get('/p/wellness-board')
        self.view('wellness-board')
        self.assertEqual(EveryoneReader.downloads, 1)
        self.client.get('/p/wellness-board', params={'refresh': '1'})
        self.assertEqual(EveryoneReader.downloads, 2)

    def test_board_values_cannot_add_markup_or_script(self):
        self.sign_in('team@example.test')
        hostile = board()
        hostile['people'][0]['device'] = '</script><script>alert(1)</script>'
        with patch.object(EveryoneReader, '_published_board', return_value=hostile):
            text = self.view('wellness-board').text
        self.assertNotIn('<script>alert', text)
        self.assertEqual(text.count('<script nonce='), 1)


class ReviewerTests(EmbeddedTestCase):
    def test_rows_are_only_individually_visible_people(self):
        for email, allowed in {**CAN_SEE, 'team@example.test': set(EVERYONE) - {'p97'}}.items():
            with self.subTest(user=email):
                self.sign_in(email)
                shell = self.client.get('/p/reviewer')
                self.assertEqual(shell.status_code, 200)
                self.assertEqual(ids(shell.text), set())
                data = self.reviewer_data(self.view('reviewer').text)
                self.assertEqual({p['id'] for p in data['people']}, allowed)
                self.assertEqual(ids(json.dumps(data)) - allowed, set())  # nobody else, anywhere in the payload

    def test_payload_equals_the_streamlit_computation(self):
        self.sign_in('officer@a.test')
        data = self.reviewer_data(self.view('reviewer').text)
        access = resolve('officer@a.test', team_emails=['team@example.test'], org_users=USERS, consents=consents())
        group = board()
        group_people = [p for p in group['people'] if p['id'] in access.contributors]
        people = [p for p in group_people if access.can_view_individual(p['id'])]
        catalog = [r for r in EveryoneReader.catalog(None) if r['participant_id'] in {p['id'] for p in people}]
        expected = payload(board={**group, 'people': group_people}, people=people, group_people=group_people,
                           contributors=access.group_contributors(set(access.contributors)), catalog=catalog,
                           today=today(), viewer='org-a · officer')
        self.assertEqual(data, json.loads(json.dumps(expected, default=str)))

    def test_team_view_leaves_out_withdrawn_people_and_keeps_pilot_data(self):
        self.sign_in('team@example.test')
        shown = {p['id'] for p in self.reviewer_data(self.view('reviewer').text)['people']}
        self.assertNotIn('p97', shown)  # withdrawn
        self.assertIn('p98', shown)  # pilot participant with no consent record

    def test_withdrawal_applies_without_a_reload(self):
        self.sign_in('officer@a.test')
        self.view('reviewer')
        EveryoneReader.consents = consents({'p91': ('org-a', 'individual', True)})
        data = self.reviewer_data(self.view('reviewer').text)
        self.assertEqual(data['people'], [])

    def test_nobody_shared_shows_the_streamlit_message(self):
        self.sign_in('officer@a.test')
        EveryoneReader.consents = consents({'p91': ('org-a', 'group_only', False)})
        self.assertIn(embedded.NOBODY, self.client.get('/p/reviewer').text)

    def test_minute_detail_caption_points_officers_to_the_team(self):
        self.sign_in('officer@a.test')
        self.assertIn(embedded.DETAIL_ORG, self.client.get('/p/reviewer').text)
        self.sign_in('team@example.test')
        self.assertIn(embedded.DETAIL_TEAM, self.client.get('/p/reviewer').text)


class ViewDocumentTests(EmbeddedTestCase):
    def test_view_has_its_own_nonce_policy_and_same_origin_framing(self):
        self.sign_in('team@example.test')
        for slug in embedded.SLUGS:
            with self.subTest(slug=slug):
                first, second = self.view(slug), self.view(slug)
                policy = first.headers['content-security-policy']
                nonce = re.search(r"'nonce-([^']+)'", policy).group(1)
                self.assertIn(f'<script nonce="{nonce}">', first.text)
                self.assertNotIn(nonce, second.headers['content-security-policy'])  # new for every response
                self.assertIn("frame-ancestors 'self'", policy)
                self.assertNotIn('unsafe-eval', policy)
                self.assertNotIn("script-src 'unsafe-inline'", policy)
                self.assertEqual(first.headers['x-frame-options'], 'SAMEORIGIN')
                self.assertEqual(first.headers['cache-control'], 'no-store')
                self.assertEqual(embedded.CHART_JS in policy, slug == 'wellness-board')

    def test_embedded_page_is_only_as_tall_as_its_content(self):
        # The reviewer's body{min-height:100%} grew the self-sizing frame without end (#217 follow-up).
        self.sign_in('team@example.test')
        for slug in embedded.SLUGS:
            with self.subTest(slug=slug):
                text = self.view(slug).text
                self.assertEqual(text.count(embedded.FRAME_STYLE), 1)
                self.assertLess(text.index(embedded.FRAME_STYLE), text.index('<script'))

    def test_only_the_wellness_board_takes_the_app_colors(self):
        # #237: the board follows the app's look (light since the HSE merge); the override comes after its own stylesheet.
        self.sign_in('team@example.test')
        board = self.view('wellness-board').text
        self.assertEqual(board.count(embedded.LIGHT_BOARD), 1)
        self.assertLess(board.index('</style>'), board.index(embedded.LIGHT_BOARD))
        self.assertLess(board.index(embedded.LIGHT_BOARD), board.index('<script'))
        self.assertNotIn(embedded.LIGHT_BOARD, self.view('reviewer').text)  # Raw data keeps the board's own design

    def test_shell_keeps_the_strict_policy_and_allows_only_same_origin_frames(self):
        self.sign_in('team@example.test')
        shell = self.client.get('/p/reviewer')
        self.assertIn("frame-src 'self'", shell.headers['content-security-policy'])
        self.assertIn("script-src 'self';", shell.headers['content-security-policy'])
        self.assertEqual(shell.headers['x-frame-options'], 'DENY')

    def test_view_needs_sign_in_and_reveals_nothing(self):
        for slug in embedded.SLUGS:
            response = self.client.get(f'/p/{slug}/view', follow_redirects=False)
            self.assertEqual(response.status_code, 303)
            self.assertEqual(ids(response.text), set())
        self.assertEqual(self.client.get('/p/sleep/view').status_code, 404)

    def test_view_without_a_connection_is_refused(self):
        from sentra.webapp.app import create_app
        client = TestClient(create_app(settings(), org_rows=lambda e: (USERS, consents()), google=self.google),
                            base_url=ORIGIN)
        self.google.next_claims = claims('team@example.test')
        client.get('/login', follow_redirects=False)
        client.get('/auth/callback', follow_redirects=False)
        self.assertEqual(client.get('/p/wellness-board/view').status_code, 503)
        self.assertEqual(client.get('/p/reviewer').status_code, 503)


if __name__ == '__main__':
    unittest.main()
