"""Web app connection to the viewer database and Storage (#214). Synthetic settings and rows only."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import psycopg

from sentra.access import resolve
from sentra.errors import SentraError
from test_webapp import CONSENTS, FakeGoogle, ORIGIN, TEAM, USERS, claims, settings

GROUP = CONSENTS + [{'participant_id': 'p92', 'org_id': 'org-a', 'sharing': 'group_only',
                     'withdrawn': False, 'membership_open': True}]
BOARD = {'people': [{'id': 'p91', 'days': []}, {'id': 'p92', 'days': []}, {'id': 'p93', 'days': []}, 'junk'],
         'data_through': '2026-11-30', 'notice': None}


def viewer_toml(team=TEAM):
    from sentra import viewer_setup
    from sentra.shared import Limits
    credentials = {'db': {'user': 'sentra_viewer.test', 'password': 'example', 'host': 'synthetic.pooler.supabase.com',
                          'port': 5432, 'dbname': 'postgres', 'sslmode': 'verify-full', 'sslrootcert': 'discard'},
                   'url': 'https://synthetic.supabase.co', 'publishable_key': 'example',
                   'storage_email': 'service@example.test', 'storage_password': 'example'}
    client = {'web': {'client_id': 'synthetic.apps.googleusercontent.com', 'client_secret': 'example',
                      'redirect_uris': ['http://localhost:8501/oauth2callback']}}
    return viewer_setup.build_secrets(credentials, Limits(), 'CERTIFICATE', client, list(team), 'http://localhost:8501')


class FakeReader:
    """Records how the web app builds readers; mirrors ViewerReader's constructor and the methods used."""
    made = []

    def __init__(self, credentials, limits, principal, *, can_view=None, can_count=None):
        self.credentials, self.limits, self.principal = credentials, limits, principal
        self.can_view, self.can_count = can_view, can_count
        self.closed, self.downloads = False, 0
        self.rows, self.fail = (USERS, GROUP), None
        FakeReader.made.append(self)

    def organization_rows(self):
        self.principal()
        if self.fail:
            raise self.fail
        return self.rows

    def _published_board(self):
        self.principal()
        if self.fail:
            raise self.fail
        FakeReader.downloads += 1
        return {**BOARD, 'people': list(BOARD['people'])}

    def close(self):
        self.closed = True


def data(clock=None, spawn=None):
    from sentra.webapp.data import WebData
    FakeReader.made, FakeReader.downloads = [], 0
    kwargs = {'reader': FakeReader, 'spawn': spawn or (lambda work: work())}
    if clock:
        kwargs['clock'] = clock
    return WebData({'db': {'user': 'sentra_viewer.test'}}, object(), **kwargs)


def access(email):
    return resolve(email, team_emails=TEAM, org_users=USERS, consents=GROUP)


class SettingsFileTests(unittest.TestCase):
    def write(self, text):
        handle = tempfile.NamedTemporaryFile('w', suffix='.toml', delete=False, encoding='utf-8')
        handle.write(text)
        handle.close()
        self.addCleanup(os.unlink, handle.name)
        return handle.name

    def test_the_hosted_viewer_secrets_file_loads_unchanged(self):
        from sentra.webapp.data import WebData
        loaded = WebData.from_file(self.write(viewer_toml()), TEAM, reader=FakeReader)
        self.assertEqual(loaded.credentials['db']['user'], 'sentra_viewer.test')
        certificate = Path(loaded.credentials['db']['sslrootcert'])
        self.assertEqual(certificate.read_text(encoding='utf-8'), 'CERTIFICATE')
        if os.name == 'posix':
            self.assertEqual(certificate.parent.stat().st_mode & 0o777, 0o700)
        self.assertEqual(loaded.limits.monthly_egress_bytes, 50_000_000_000)

    def test_team_list_must_match_the_viewer_settings(self):
        from sentra.webapp.data import MISMATCH, WebData
        with self.assertRaises(SentraError) as raised:
            WebData.from_file(self.write(viewer_toml(('other@example.test',))), TEAM, reader=FakeReader)
        self.assertEqual(str(raised.exception), MISMATCH)

    def test_missing_or_invalid_files_fail_without_echoing_values(self):
        from sentra.webapp.data import WebData
        bad = (self.write('not = [valid'), self.write('[auth]\nclient_secret = "example-hidden-value"\n'),
               self.write(viewer_toml().replace('sentra_viewer.test', 'postgres.test')),
               str(Path(tempfile.gettempdir()) / 'sentra-missing-viewer.toml'))
        for path in bad:
            with self.subTest(path=path):
                with self.assertRaises(SentraError) as raised:
                    WebData.from_file(path, TEAM, reader=FakeReader)
                self.assertNotIn('example-hidden-value', str(raised.exception))
                self.assertIn('Viewer configuration missing or invalid', str(raised.exception))

    def test_settings_read_the_viewer_config_path(self):
        from sentra.webapp.settings import load_settings
        env = {'SENTRA_WEB_ORIGIN': ORIGIN, 'SENTRA_WEB_SESSION_SECRET': 'x' * 48,
               'SENTRA_WEB_GOOGLE_CLIENT_ID': 'client.apps.googleusercontent.com',
               'SENTRA_WEB_GOOGLE_CLIENT_SECRET': 'example-client-secret', 'SENTRA_WEB_TEAM_EMAILS': TEAM[0]}
        self.assertIsNone(load_settings(env).viewer_config)
        self.assertEqual(load_settings({**env, 'SENTRA_WEB_VIEWER_CONFIG': '/run/secrets/viewer.toml'}).viewer_config,
                         '/run/secrets/viewer.toml')


class ReaderTests(unittest.TestCase):
    def test_organization_rows_use_a_reader_bound_to_the_verified_email_and_close_it(self):
        source = data()
        self.assertEqual(source.org_rows('officer@a.test'), (USERS, GROUP))
        reader = FakeReader.made[-1]
        self.assertEqual(reader.principal(), 'officer@a.test')
        self.assertTrue(reader.closed)

    def test_reader_is_closed_even_when_the_read_fails(self):
        source = data()
        original = FakeReader.organization_rows
        FakeReader.organization_rows = lambda self: (_ for _ in ()).throw(SentraError('Viewer database request unavailable.'))
        try:
            with self.assertRaises(SentraError):
                source.org_rows('officer@a.test')
        finally:
            FakeReader.organization_rows = original
        self.assertTrue(FakeReader.made[-1].closed)

    def test_request_reader_carries_the_users_access_decision(self):
        source = data()
        officer = access('officer@a.test')
        with source.reader(officer) as reader:
            self.assertEqual(reader.principal(), 'officer@a.test')
            self.assertTrue(reader.can_view('p91'))
            self.assertFalse(reader.can_view('p92'))  # group only
            self.assertTrue(reader.can_count('p92'))
            self.assertFalse(reader.can_count('p93'))  # no consent with this organization
        self.assertTrue(reader.closed)
        with source.reader(access('team@example.test')) as reader:
            self.assertTrue(reader.can_view('p93'))


class BoardCacheTests(unittest.TestCase):
    def test_board_is_downloaded_once_per_period_and_filtered_per_user(self):
        now = [1000.0]
        source = data(clock=lambda: now[0])
        officer, team = access('officer@a.test'), access('team@example.test')
        with source.reader(officer) as reader:
            self.assertEqual([p['id'] for p in source.board(reader, officer)['people']], ['p91'])
            self.assertEqual([p['id'] for p in source.group_board(reader, officer)['people']], ['p91', 'p92'])
        with source.reader(team) as reader:
            self.assertEqual([p['id'] for p in source.board(reader, team)['people']], ['p91', 'p92', 'p93'])
        self.assertEqual(FakeReader.downloads, 1)
        now[0] += 299
        with source.reader(team) as reader:
            source.board(reader, team)
        self.assertEqual(FakeReader.downloads, 1)
        now[0] += 1  # five minutes after the download: a new publication is fetched
        with source.reader(officer) as reader:
            self.assertEqual(source.board(reader, officer)['data_through'], '2026-11-30')
        self.assertEqual(FakeReader.downloads, 2)

    def test_an_expired_board_is_shown_at_once_and_refreshed_in_the_background(self):
        now, waiting = [1000.0], []
        source = data(clock=lambda: now[0], spawn=waiting.append)
        team = access('team@example.test')
        with source.reader(team) as reader:
            source.board(reader, team)
        now[0] += 300
        with source.reader(team) as reader:
            self.assertEqual(len(source.board(reader, team)['people']), 3)  # the kept board, no wait
            source.board(reader, team)  # one background download at a time
        self.assertEqual((FakeReader.downloads, len(waiting)), (1, 1))
        waiting.pop()()  # the background work: its own reader for the same user, closed afterwards
        self.assertEqual(FakeReader.downloads, 2)
        self.assertEqual(FakeReader.made[-1].principal(), 'team@example.test')
        self.assertTrue(FakeReader.made[-1].closed)
        with source.reader(team) as reader:
            source.board(reader, team)
        self.assertEqual((FakeReader.downloads, waiting), (2, []))  # fresh again

    def test_a_failed_background_download_keeps_the_board_and_a_very_old_one_is_reloaded(self):
        now, waiting = [1000.0], []
        source = data(clock=lambda: now[0], spawn=waiting.append)
        team = access('team@example.test')
        with source.reader(team) as reader:
            source.board(reader, team)
        now[0] += 400
        with source.reader(team) as reader:
            source.board(reader, team)
        failing = FakeReader.__init__

        def broken(self, *args, **kwargs):
            failing(self, *args, **kwargs)
            self.fail = psycopg.OperationalError('password=hidden')
        with patch.object(FakeReader, '__init__', broken):
            waiting.pop()()
        now[0] += 1800  # half an hour old: the page waits for a new board rather than show it
        with source.reader(team) as reader:
            self.assertEqual(len(source.board(reader, team)['people']), 3)
        self.assertEqual((FakeReader.downloads, waiting), (2, []))

    def test_callers_cannot_change_the_shared_copy(self):
        source = data(clock=lambda: 0.0)
        team = access('team@example.test')
        with source.reader(team) as reader:
            first = source.board(reader, team)
            first['people'].clear()
            first['data_through'] = 'changed'
            again = source.board(reader, team)
        self.assertEqual(len(again['people']), 3)
        self.assertEqual(again['data_through'], '2026-11-30')

    def test_database_errors_become_the_viewer_message(self):
        source = data()
        team = access('team@example.test')
        with source.reader(team) as reader:
            reader.fail = psycopg.OperationalError('password=hidden')
            with self.assertRaises(SentraError) as raised:
                source.board(reader, team)
        self.assertNotIn('hidden', str(raised.exception))
        self.assertEqual(FakeReader.downloads, 0)


class AppConnectionTests(unittest.TestCase):
    def test_organization_users_sign_in_through_the_viewer_connection(self):
        from fastapi.testclient import TestClient
        from sentra.webapp.app import create_app
        google, source = FakeGoogle(), data()
        app = create_app(settings(), data=source, google=google)
        self.assertIs(app.state.data, source)
        client = TestClient(app, base_url=ORIGIN)
        google.next_claims = claims('officer@a.test')
        client.get('/login', follow_redirects=False)
        self.assertEqual(client.get('/auth/callback', follow_redirects=False).status_code, 303)
        page = client.get('/p/wellness-board')
        self.assertEqual(page.status_code, 200)
        self.assertIn('org-a · officer', page.text)
        self.assertTrue(all(reader.closed for reader in FakeReader.made))

    def test_without_a_viewer_config_organization_users_are_told_it_is_not_connected(self):
        from fastapi.testclient import TestClient
        from sentra.webapp.app import NOT_CONNECTED, create_app
        google = FakeGoogle()
        app = create_app(settings(), google=google)
        self.assertIsNone(app.state.data)
        client = TestClient(app, base_url=ORIGIN)
        google.next_claims = claims('officer@a.test')
        client.get('/login', follow_redirects=False)
        page = client.get('/auth/callback', follow_redirects=False)
        self.assertEqual(page.status_code, 503)
        self.assertIn(NOT_CONNECTED, page.text)


if __name__ == '__main__':
    unittest.main()
