"""Email and password sign-in (#250). Synthetic identities and throwaway passwords only."""
import io
import json
import re
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import Mock

from sentra.webapp import passwords
from test_webapp import CONSENTS, ORIGIN, USERS, FakeGoogle, settings

GOOD = 'correct-horse-battery'


class PasswordFileTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = str(Path(self.folder.name) / 'passwords' / 'passwords.json')

    def run_cli(self, *argv):
        out = io.StringIO()
        with redirect_stdout(out):
            code = passwords.main(list(argv), {'SENTRA_WEB_PASSWORDS_FILE': self.path})
        return code, out.getvalue()

    def test_set_prints_a_new_password_once_and_stores_only_its_hash(self):
        code, out = self.run_cli('set', ' Team@Example.TEST ')
        self.assertEqual(code, 0)
        shown = re.search(r'shown once; send it privately\): (\S+)', out).group(1)
        self.assertGreaterEqual(len(shown), passwords.MIN_LENGTH)
        stored = json.loads(Path(self.path).read_text(encoding='utf-8'))
        self.assertEqual(list(stored), ['team@example.test'])
        self.assertNotIn(shown, json.dumps(stored))
        self.assertTrue(stored['team@example.test'].startswith('scrypt$'))
        self.assertEqual(passwords.check(self.path, 'team@example.test', shown), 'team@example.test')
        self.assertIsNone(passwords.check(self.path, 'team@example.test', shown + 'x'))

    def test_remove_and_list(self):
        self.run_cli('set', 'a@example.test')
        self.run_cli('set', 'b@example.test')
        self.assertEqual(self.run_cli('list')[1].split(), ['a@example.test', 'b@example.test'])
        self.run_cli('remove', 'a@example.test')
        self.assertEqual(self.run_cli('list')[1].split(), ['b@example.test'])

    def test_bad_input_is_refused(self):
        self.assertEqual(self.run_cli('set', 'not-an-email')[0], 2)
        self.assertEqual(self.run_cli('delete', 'a@example.test')[0], 2)

    def test_missing_or_broken_file_turns_password_sign_in_off(self):
        self.assertIsNone(passwords.check(self.path, 'a@example.test', GOOD))
        Path(self.path).parent.mkdir(parents=True)
        Path(self.path).write_text('{broken', encoding='utf-8')
        self.assertEqual(passwords.load(self.path), {})

    def test_throttle_locks_after_five_failures_and_forgets_after_the_window(self):
        now = [0.0]
        throttle = passwords.Throttle(clock=lambda: now[0])
        for _ in range(4):
            throttle.failed('email:a', 'address:1')
        self.assertFalse(throttle.locked('email:a'))
        throttle.failed('email:a', 'address:1')
        self.assertTrue(throttle.locked('email:a'))
        self.assertTrue(throttle.locked('email:other', 'address:1'))
        now[0] = passwords.WINDOW + 1
        self.assertFalse(throttle.locked('email:a', 'address:1'))


class PasswordSignInTests(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from sentra.webapp.app import create_app
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = str(Path(folder.name) / 'passwords.json')
        table = {email: passwords.hashed(GOOD) for email in
                 ('team@example.test', 'officer@a.test', 'stranger@example.test')}
        Path(self.path).write_text(json.dumps(table), encoding='utf-8')
        self.rows = Mock(return_value=(USERS, CONSENTS))
        app = create_app(settings(passwords_file=self.path), org_rows=self.rows, google=FakeGoogle())
        self.client = TestClient(app, base_url=ORIGIN)

    def attempt(self, email, password, csrf=None, origin=ORIGIN):
        page = self.client.get('/').text
        token = re.search(r'name="csrf" value="([^"]+)"', page).group(1) if csrf is None else csrf
        return self.client.post('/login/password', data={'csrf': token, 'email': email, 'password': password},
                                headers={'origin': origin}, follow_redirects=False)

    def signed_in(self):
        return 'action="/logout"' in self.client.get('/').text

    def test_sign_in_page_offers_email_and_google(self):
        text = self.client.get('/').text
        self.assertIn('action="/login/password"', text)
        self.assertIn('type="password"', text)
        self.assertIn('href="/login"', text)
        self.assertIn('Continue with Google', text)
        self.assertIn('data-toggle-password="si-password"', text)  # Show/Hide, shown by web.js
        self.assertIn('name="csrf"', text)

    def test_form_is_hidden_when_password_sign_in_is_off(self):
        from fastapi.testclient import TestClient
        from sentra.webapp.app import create_app
        client = TestClient(create_app(settings(), org_rows=self.rows, google=FakeGoogle()), base_url=ORIGIN)
        self.assertNotIn('/login/password', client.get('/').text)
        self.assertEqual(client.post('/login/password', data={}, headers={'origin': ORIGIN}).status_code, 404)

    def test_team_member_signs_in_with_the_right_password(self):
        response = self.attempt(' TEAM@example.test', GOOD)
        self.assertEqual(response.status_code, 303)
        self.assertTrue(self.signed_in())

    def test_organization_officer_signs_in_and_access_is_resolved_as_usual(self):
        self.assertEqual(self.attempt('officer@a.test', GOOD).status_code, 303)
        self.assertTrue(self.signed_in())
        self.rows.assert_called_with('officer@a.test')

    def test_wrong_password_is_refused_with_a_generic_message(self):
        response = self.attempt('team@example.test', GOOD + '!')
        self.assertEqual(response.status_code, 401)
        self.assertIn('did not match an authorized account', response.text)
        self.assertFalse(self.signed_in())

    def test_correct_password_for_an_unregistered_email_is_refused_the_same_way(self):
        self.rows.return_value = ([], [])
        response = self.attempt('stranger@example.test', GOOD)
        self.assertEqual(response.status_code, 401)
        self.assertIn('did not match an authorized account', response.text)
        self.assertFalse(self.signed_in())

    def test_five_failures_lock_the_email_even_for_the_right_password(self):
        for _ in range(passwords.FAILURES):
            self.assertEqual(self.attempt('team@example.test', 'wrong-password').status_code, 401)
        response = self.attempt('team@example.test', GOOD)
        self.assertEqual(response.status_code, 429)
        self.assertIn('Too many attempts', response.text)
        self.assertFalse(self.signed_in())

    def test_form_needs_its_token_and_the_sentra_origin(self):
        self.assertEqual(self.attempt('team@example.test', GOOD, csrf='forged').status_code, 403)
        self.assertEqual(self.attempt('team@example.test', GOOD, origin='https://evil.example').status_code, 403)
        self.assertFalse(self.signed_in())


if __name__ == '__main__':
    unittest.main()
