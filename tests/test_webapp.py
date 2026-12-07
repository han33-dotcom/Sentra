"""New viewer web app foundation (#213): sign-in, per-request access and page shell. Synthetic identities only."""
import re
import time
import unittest
from unittest.mock import Mock

from sentra.errors import SentraError

ORIGIN = 'https://viewer.example.test'
TEAM = ('team@example.test',)
USERS = [{'org_id': 'org-a', 'email': 'officer@a.test', 'role': 'officer', 'active': True},
         {'org_id': 'org-a', 'email': 'reviewer@a.test', 'role': 'reviewer', 'active': True}]
CONSENTS = [{'participant_id': 'p91', 'org_id': 'org-a', 'sharing': 'individual',
             'withdrawn': False, 'membership_open': True}]
PAGES = ('Sites', 'Dashboard', 'Daily activity', 'Sleep', 'Workouts', 'Data availability', 'Wellness board', 'Reviewer',
         'Organization overview', 'Profiles', 'Trends', 'Follow-ups', 'Reports')
MAIN_NAV = ('Sites', 'Dashboard', 'Wellness board', 'Follow-ups', 'Reports')  # the navy app (#234); no Raw data link
RAW_NAV = ('← Main dashboard', 'Daily activity', 'Sleep', 'Workouts', 'Data availability', 'Reviewer',
           'Organization overview', 'Profiles', 'Trends')


def claims(address, **changes):
    value = dict(email=address, email_verified=True, iss='https://accounts.google.com', exp=time.time() + 3600)
    value.update(changes)
    return value


class FakeGoogle:
    """Stands in for Authlib's Google client; the callback code under test is the real one."""
    def __init__(self):
        self.next_claims = None

    async def authorize_redirect(self, request, redirect_uri):
        from starlette.responses import RedirectResponse
        self.redirect_uri = redirect_uri
        return RedirectResponse('https://accounts.google.com/o/oauth2/v2/auth?state=synthetic', status_code=302)

    async def authorize_access_token(self, request):
        if self.next_claims is None:
            raise ValueError('state mismatch')
        return {'userinfo': self.next_claims}


def settings(**changes):
    from sentra.webapp.settings import WebSettings
    values = dict(origin=ORIGIN, session_secret='s' * 48, google_client_id='client.apps.googleusercontent.com',
                  google_client_secret='example-client-secret', team_emails=TEAM, commit='abc1234')
    values.update(changes)
    return WebSettings(**values)


class WebAppTestCase(unittest.TestCase):
    def setUp(self):
        from fastapi.testclient import TestClient
        from sentra.webapp.app import create_app
        self.google = FakeGoogle()
        self.rows = Mock(return_value=(USERS, CONSENTS))
        self.client = TestClient(create_app(settings(), org_rows=self.rows, google=self.google), base_url=ORIGIN)

    def sign_in(self, address, **changes):
        self.google.next_claims = claims(address, **changes)
        self.client.get('/login', follow_redirects=False)
        return self.client.get('/auth/callback', follow_redirects=False)

    def csrf(self, html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    def nav(self, html):
        return tuple(re.findall(r'<a class="nav-item[^"]*" href="/p/[a-z-]+"[^>]*>([^<]+)</a>', html))


class SignedOutTests(WebAppTestCase):
    def test_signed_out_visitor_sees_only_the_sign_in_page(self):
        page = self.client.get('/')
        self.assertEqual(page.status_code, 200)
        self.assertIn('Continue with Google', page.text)
        self.assertEqual(self.nav(page.text), ())
        self.rows.assert_not_called()

    def test_private_pages_need_sign_in_and_reveal_nothing(self):
        for slug in ('daily-activity', 'reviewer', 'reports'):
            with self.subTest(slug=slug):
                page = self.client.get(f'/p/{slug}', follow_redirects=False)
                self.assertEqual(page.status_code, 303)
                self.assertEqual(page.headers['location'], '/')
        self.rows.assert_not_called()

    def test_login_redirects_to_google_with_the_configured_callback(self):
        page = self.client.get('/login', follow_redirects=False)
        self.assertEqual(page.status_code, 302)
        self.assertTrue(page.headers['location'].startswith('https://accounts.google.com/'))
        self.assertEqual(self.google.redirect_uri, ORIGIN + '/auth/callback')

    def test_failed_google_callback_signs_nobody_in(self):
        page = self.client.get('/auth/callback', follow_redirects=False)
        self.assertEqual(page.status_code, 403)
        self.assertNotIn('nav-item', page.text)
        self.assertEqual(self.client.get('/p/sleep', follow_redirects=False).status_code, 303)

    def test_unknown_page_is_not_found_even_when_signed_out(self):
        self.assertEqual(self.client.get('/p/admin', follow_redirects=False).status_code, 404)


class RoleTests(WebAppTestCase):
    def test_team_operator_gets_every_page_without_an_organization_read(self):
        self.assertEqual(self.sign_in('Team@Example.test').status_code, 303)
        page = self.client.get('/')
        self.assertEqual(self.nav(page.text), MAIN_NAV)
        self.assertEqual(self.nav(self.client.get('/p/sleep').text), RAW_NAV)
        self.assertIn('Team view', page.text)
        self.rows.assert_not_called()

    def test_officer_and_reviewer_get_the_same_page_list_as_the_old_viewer(self):
        for email, label in (('officer@a.test', 'org-a · officer'), ('reviewer@a.test', 'org-a · reviewer')):
            with self.subTest(email=email):
                self.sign_in(email)
                page = self.client.get('/p/reports')
                self.assertEqual(page.status_code, 503)  # signed in; no data connection in these tests
                self.assertEqual(self.nav(page.text), MAIN_NAV)
                self.assertEqual(self.nav(self.client.get('/p/workouts').text), RAW_NAV)
                self.assertIn(label, page.text)
                self.rows.assert_called_with(email)

    def test_every_page_renders_its_heading_for_a_signed_in_user(self):
        from sentra.webapp.pages import PAGES as REGISTRY
        self.sign_in('team@example.test')
        for page in REGISTRY:
            with self.subTest(page=page.title):
                response = self.client.get(f'/p/{page.slug}')
                # The explorer (#216), board/reviewer (#217) and organization (#218) pages need the data connection.
                self.assertEqual(response.status_code, 503 if page.task in (216, 217, 218, 219, 220, 232, 264) else 200)
                self.assertIn(f'<h1>{page.title}</h1>', response.text)
                self.assertEqual('<body class="navy">' in response.text, page.slug in
                                 ('sites', 'dashboard', 'wellness-board', 'follow-ups', 'reports'))
                self.assertIn('aria-current="page"', response.text)

    def test_unknown_account_is_refused_and_signed_out(self):
        self.rows.return_value = ([], [])
        page = self.sign_in('stranger@example.test')
        self.assertEqual(page.status_code, 403)
        self.assertIn('Access restricted', page.text)
        self.assertNotIn('nav-item', page.text)
        self.assertEqual(self.client.get('/p/sleep', follow_redirects=False).status_code, 303)

    def test_malformed_or_ambiguous_membership_is_refused(self):
        cases = ([{'org_id': 'Bad Org!', 'email': 'officer@a.test', 'role': 'officer', 'active': True}],
                 USERS + [{'org_id': 'org-b', 'email': 'officer@a.test', 'role': 'officer', 'active': True}])
        for users in cases:
            with self.subTest(users=users):
                self.rows.return_value = (users, CONSENTS)
                self.assertEqual(self.sign_in('officer@a.test').status_code, 403)

    def test_unverified_or_foreign_identity_is_refused_before_any_database_read(self):
        for changes in ({'email_verified': False}, {'iss': 'https://evil.example'}, {'exp': time.time() - 5},
                        {'email': ''}):
            with self.subTest(changes=changes):
                self.assertEqual(self.sign_in('team@example.test', **changes).status_code, 403)
        self.rows.assert_not_called()

    def test_access_is_rechecked_on_every_request(self):
        self.sign_in('officer@a.test')
        self.assertEqual(self.client.get('/p/reports').status_code, 503)  # signed in: the page, not sign-in
        calls = self.rows.call_count
        self.rows.return_value = ([dict(USERS[0], active=False)], CONSENTS)  # role removed
        page = self.client.get('/p/trends', follow_redirects=False)
        self.assertEqual(page.status_code, 403)
        self.assertEqual(self.rows.call_count, calls + 1)
        self.rows.return_value = (USERS, CONSENTS)  # a removed role also ended the session
        self.assertEqual(self.client.get('/p/trends', follow_redirects=False).status_code, 303)

    def test_database_failure_shows_a_safe_message_and_no_page(self):
        self.rows.side_effect = SentraError('Viewer database request unavailable.')
        page = self.sign_in('officer@a.test')
        self.assertEqual(page.status_code, 503)
        self.assertIn('Viewer database request unavailable.', page.text)
        self.assertNotIn('nav-item', page.text)

    def test_unexpected_failure_hides_details(self):
        self.sign_in('officer@a.test')
        self.rows.side_effect = RuntimeError('password=hunter2 host=db.internal')
        page = self.client.get('/p/sleep')
        self.assertEqual(page.status_code, 503)
        self.assertNotIn('hunter2', page.text)
        self.assertNotIn('db.internal', page.text)


class SignOutAndCsrfTests(WebAppTestCase):
    def test_sign_out_needs_the_session_token_and_same_origin(self):
        self.sign_in('team@example.test')
        token = self.csrf(self.client.get('/').text)
        bad = (({'csrf': 'wrong'}, {'origin': ORIGIN}), ({'csrf': token}, {'origin': 'https://evil.example'}),
               ({'csrf': token}, {}))
        for data, headers in bad:
            with self.subTest(headers=headers, data=data):
                self.assertEqual(self.client.post('/logout', data=data, headers=headers,
                                                  follow_redirects=False).status_code, 403)
                self.assertEqual(self.client.get('/p/reports').status_code, 503)  # still signed in
        done = self.client.post('/logout', data={'csrf': token}, headers={'origin': ORIGIN}, follow_redirects=False)
        self.assertEqual(done.status_code, 303)
        self.assertEqual(self.client.get('/p/sleep', follow_redirects=False).status_code, 303)

    def test_oversized_form_posts_are_refused(self):
        self.sign_in('team@example.test')
        page = self.client.post('/logout', content=b'csrf=' + b'a' * 20_000, follow_redirects=False,
                                headers={'origin': ORIGIN, 'content-type': 'application/x-www-form-urlencoded'})
        self.assertEqual(page.status_code, 413)


class HeaderTests(WebAppTestCase):
    def test_every_response_carries_private_security_headers(self):
        self.sign_in('team@example.test')
        for path in ('/', '/p/sleep', '/p/unknown', '/health', '/static/web.css'):
            with self.subTest(path=path):
                headers = self.client.get(path).headers
                self.assertIn("default-src 'none'", headers['content-security-policy'])
                self.assertIn("frame-ancestors 'none'", headers['content-security-policy'])
                self.assertEqual(headers['x-frame-options'], 'DENY')
                self.assertEqual(headers['x-content-type-options'], 'nosniff')
                self.assertEqual(headers['referrer-policy'], 'same-origin')  # keeps form posts' Origin
                self.assertIn('max-age=', headers['strict-transport-security'])
        self.assertEqual(self.client.get('/p/sleep').headers['cache-control'], 'no-store')

    def test_session_cookie_is_http_only_secure_and_same_site(self):
        cookie = self.sign_in('team@example.test').headers['set-cookie'].lower()
        for part in ('httponly', 'secure', 'samesite=lax'):
            self.assertIn(part, cookie)

    def test_requests_for_another_host_are_refused(self):
        page = self.client.get('/', headers={'host': 'other.example.test'})
        self.assertEqual(page.status_code, 400)

    def test_health_reports_the_deployed_commit_and_nothing_private(self):
        body = self.client.get('/health').json()
        self.assertEqual(body, {'status': 'ok', 'commit': 'abc1234'})

    def test_health_answers_container_checks_on_any_host_and_the_rest_does_not(self):
        from fastapi.testclient import TestClient
        from sentra.webapp.app import create_app
        local = TestClient(create_app(settings(), org_rows=self.rows, google=self.google), base_url='http://localhost:8020')
        self.assertEqual(local.get('/health').json()['status'], 'ok')
        self.assertEqual(local.get('/').status_code, 400)
        self.assertEqual(local.get('/static/web.css').status_code, 400)


class SettingsTests(unittest.TestCase):
    def environment(self, **changes):
        values = {'SENTRA_WEB_ORIGIN': ORIGIN, 'SENTRA_WEB_SESSION_SECRET': 'x' * 48,
                  'SENTRA_WEB_GOOGLE_CLIENT_ID': 'client.apps.googleusercontent.com',
                  'SENTRA_WEB_GOOGLE_CLIENT_SECRET': 'example-client-secret',
                  'SENTRA_WEB_TEAM_EMAILS': 'Team@Example.test, second@example.test'}
        values.update(changes)
        return {k: v for k, v in values.items() if v is not None}

    def test_settings_load_from_the_environment(self):
        from sentra.webapp.settings import load_settings
        value = load_settings(self.environment())
        self.assertEqual(value.team_emails, ('second@example.test', 'team@example.test'))
        self.assertTrue(value.secure)
        self.assertEqual(value.host, 'viewer.example.test')
        self.assertEqual(value.commit, 'unknown')

    def test_local_http_origin_is_allowed_only_for_localhost(self):
        from sentra.webapp.settings import load_settings
        self.assertFalse(load_settings(self.environment(SENTRA_WEB_ORIGIN='http://localhost:8020')).secure)
        with self.assertRaises(SentraError):
            load_settings(self.environment(SENTRA_WEB_ORIGIN='http://viewer.example.test'))

    def test_invalid_settings_are_refused_without_echoing_secrets(self):
        from sentra.webapp.settings import load_settings
        bad = ({'SENTRA_WEB_SESSION_SECRET': 'short-secret'}, {'SENTRA_WEB_GOOGLE_CLIENT_SECRET': None},
               {'SENTRA_WEB_TEAM_EMAILS': 'not-an-email'}, {'SENTRA_WEB_ORIGIN': 'https://viewer.example.test/path'},
               {'SENTRA_WEB_ORIGIN': 'https://user:pw@viewer.example.test'})
        for changes in bad:
            with self.subTest(changes=changes):
                with self.assertRaises(SentraError) as raised:
                    load_settings(self.environment(**changes))
                self.assertNotIn('short-secret', str(raised.exception))
                self.assertNotIn('example-client-secret', str(raised.exception))

    def test_secrets_never_appear_in_the_settings_text(self):
        text = repr(settings())
        self.assertNotIn('example-client-secret', text)
        self.assertNotIn('s' * 48, text)


class PackagingTests(unittest.TestCase):
    def test_real_google_client_is_built_without_network_calls(self):
        from sentra.webapp.app import create_app
        app = create_app(settings())
        self.assertIn('/auth/callback', {route.path for route in app.routes})

    def test_templates_and_styles_ship_with_the_package(self):
        from pathlib import Path
        root = Path(__file__).resolve().parents[1]
        text = (root / 'pyproject.toml').read_text(encoding='utf-8')
        self.assertIn('"webapp/templates/*.html"', text)
        self.assertIn('"webapp/static/*.css"', text)
        for name in ('base.html', 'signin.html', 'page.html', 'message.html'):
            self.assertTrue((root / 'src' / 'sentra' / 'webapp' / 'templates' / name).is_file(), name)

    def test_streamlit_is_not_needed(self):
        import subprocess, sys
        code = ('import sys; sys.modules["streamlit"] = None; '
                'from sentra.webapp.app import create_app; print("ok")')
        result = subprocess.run([sys.executable, '-c', code], capture_output=True, text=True)
        self.assertEqual(result.stdout.strip(), 'ok', result.stderr)


class BrandTests(WebAppTestCase):
    """#268: the agreed logo and sign-in page, inside the unchanged strict CSP."""
    def test_sign_in_page_follows_the_agreed_design(self):
        page = self.client.get('/')
        for text in ('Know who is fit for shift before the first lift.', 'Sentra is not a medical device.',
                     'Use the work email your site admin invited.', 'Continue with Google', 'class="logo-mark"',
                     'class="si-wordmark">sentra<', '/static/favicon.svg'):
            self.assertIn(text, page.text)
        self.assertIn('href="/login"', page.text)

    def test_design_keeps_the_strict_content_security_policy(self):
        page = self.client.get('/')
        self.assertIn("style-src 'self'", page.headers['Content-Security-Policy'])
        self.assertIn("font-src 'self'", page.headers['Content-Security-Policy'])
        self.assertNotIn(' style="', page.text)
        self.assertNotIn('<script>', page.text)
        self.assertNotIn('fonts.googleapis', page.text)

    def test_mockup_controls_without_a_back_end_are_not_links(self):
        text = self.client.get('/').text
        self.assertNotIn('href="#"', text)
        self.assertNotIn('Request a pilot', text)
        self.assertNotIn('Keep me signed in', text)

    def test_favicon_is_served(self):
        icon = self.client.get('/static/favicon.svg')
        self.assertEqual(icon.status_code, 200)
        self.assertIn('image/svg+xml', icon.headers['content-type'])
        self.assertIn('#6D6DFF', icon.text)

    def test_refused_visitor_sees_the_brand_and_a_way_back(self):
        page = self.sign_in('stranger@example.test')
        self.assertIn('class="logo-mark"', page.text)
        self.assertIn('Back to sign-in', page.text)

    def test_mark_follows_the_logo_rules(self):
        from sentra.webapp.app import HERE
        from jinja2 import Environment, FileSystemLoader
        env = Environment(loader=FileSystemLoader(HERE / 'templates'))
        draw = lambda size, tone='dark': env.from_string(
            '{% from "_logo.html" import mark %}{{ mark(size, tone) }}').render(size=size, tone=tone)
        large, small, light = draw(44), draw(24), draw(34, 'light')
        self.assertIn('M19.5 44', large)        # the inner (violet) wave at 32 px and larger
        self.assertNotIn('M19.5 44', small)     # dropped under 32 px, with thicker lines
        self.assertIn('stroke-width="7"', small)
        self.assertIn('#9D8CFF', large)
        self.assertNotIn('#9D8CFF', light)      # one colour on light backgrounds
        self.assertIn('stroke="#050A1C"', light)
        for drawn in (large, small, light):
            self.assertNotIn('Gradient', drawn)

    def test_placeholder_s_mark_is_gone_from_every_layout(self):
        from sentra.webapp.app import HERE
        for name in ('navy.html', 'page.html', 'signin.html', 'message.html'):
            text = (HERE / 'templates' / name).read_text(encoding='utf-8')
            with self.subTest(template=name):
                self.assertNotIn('mark">s</span>', text)
                self.assertIn('{{ mark(', text)


if __name__ == '__main__':
    unittest.main()
