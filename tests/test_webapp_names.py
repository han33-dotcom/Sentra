"""Display names (user request, 2026-12-07): pages show p1..p10 for stored codes; stored values stay. Synthetic only."""
import re
import unittest

from fastapi.testclient import TestClient

from test_webapp import ORIGIN, settings
import test_webapp_reports as reports  # not imported by name, so its tests are not collected twice

NAMES = (('p91', 'n1'), ('p92', 'n2'), ('p96', 'n6'))


class ParseTests(unittest.TestCase):
    def test_list_reads_and_refuses_ambiguous_names(self):
        from sentra.webapp.names import parse
        self.assertEqual(parse(' p01=p1, p100=p3 ,'), {'p01': 'p1', 'p100': 'p3'})
        self.assertEqual(parse(''), {})
        for bad in ('p01', 'p01=p1,p02=p1', 'p01=p02,p02=p3', 'p01=p1,p01=p2', 'p 1=x'):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                parse(bad)

    def test_only_visible_text_is_renamed(self):
        from sentra.webapp.names import renamer
        rename = renamer({'p100': 'p3', 'p01': 'p1'})
        html = ('<option value="p100">p100</option><a href="/p/follow-ups?about=p100" title="p100: below">p100, p01.</a>'
                '<script>const id="p100"; x.title="p100";</script><p>p1000 p100-night p01x</p>'
                "<rect data-id='p01' aria-label='p01 on 1 Dec'/>")
        self.assertEqual(rename(html), '<option value="p100">p3</option><a href="/p/follow-ups?about=p100" title="p3: below">p3, p1.</a>'
                                       '<script>const id="p100"; x.title="p100";</script><p>p1000 p100-night p01x</p>'
                                       "<rect data-id='p01' aria-label='p1 on 1 Dec'/>")
        self.assertIsNone(renamer({}))

    def test_settings_read_the_list(self):
        from sentra.webapp.settings import load_settings
        env = {'SENTRA_WEB_SESSION_SECRET': 's' * 48, 'SENTRA_WEB_GOOGLE_CLIENT_ID': 'c',
               'SENTRA_WEB_GOOGLE_CLIENT_SECRET': 'x', 'SENTRA_WEB_TEAM_EMAILS': 'team@example.test',
               'SENTRA_WEB_ORIGIN': ORIGIN, 'SENTRA_WEB_DISPLAY_NAMES': 'p01=p1,p100=p3'}
        self.assertEqual(load_settings(env).display_names, (('p01', 'p1'), ('p100', 'p3')))
        del env['SENTRA_WEB_DISPLAY_NAMES']
        self.assertEqual(load_settings(env).display_names, ())


class RenamedPagesTests(reports.ReportTests):
    """The same pages with display names configured."""

    def setUp(self):
        super().setUp()
        from sentra.webapp.app import create_app
        self.client = TestClient(create_app(settings(team_emails=('team@example.test',), display_names=NAMES),
                                            data=self.data, google=self.google), base_url=ORIGIN)

    def test_pages_show_display_names_and_keep_stored_codes_in_values(self):
        self.sign_in('team@example.test')
        text = self.page()
        self.assertIn('<span>n1</span>', text)
        self.assertNotIn('<span>p91</span>', text)
        self.assertIn('name="person" value="p91"', text)  # the form still sends the stored code

    def test_board_draws_display_names(self):
        self.sign_in('team@example.test')
        view = self.client.get('/p/wellness-board/view').text
        self.assertRegex(view, r'"name":\s*"n1"')
        self.assertRegex(view, r'"id":\s*"p91"')

    def test_report_downloads_use_display_names(self):
        self.sign_in('team@example.test')
        body = self.download('md', days='7', person='p91').text
        self.assertIn('n1', body)
        self.assertNotRegex(body, r'\bp91\b')

    # The inherited report tests read stored codes from the page text; they run in ReportTests.
    for name in [n for n in dir(reports.ReportTests) if n.startswith('test_')]:
        locals()[name] = None
    del name


if __name__ == '__main__':
    unittest.main()
