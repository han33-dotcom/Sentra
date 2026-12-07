"""Sites overview (#264), the home page, and the dashboard filtered to one site. Synthetic rows only."""
import re
from unittest.mock import patch

from sentra.webapp import sites
from test_privacy_matrix import today
from test_webapp_dashboard import dashboard, rich_board
from test_webapp_embedded import EmbeddedTestCase, EveryoneReader


def mixed_board():
    """The dashboard's synthetic board with p96-p98 on WHOOP; p91 (Fitbit) has the latest-day signal."""
    value = rich_board()
    for person in value['people']:
        if person['id'] in ('p96', 'p97', 'p98'):
            person['device'] = 'WHOOP'
    return value


WHOOP = {'p96', 'p98'}  # p97 is not on the synthetic team board


class SitesTests(EmbeddedTestCase):
    def setUp(self):
        super().setUp()
        patched = patch.object(dashboard, 'beirut_today', return_value=today())
        patched.start()
        self.addCleanup(patched.stop)
        for module in (sites,):
            later = patch.object(module, 'beirut_today', return_value=today())
            later.start()
            self.addCleanup(later.stop)
        published = patch.object(EveryoneReader, '_published_board', side_effect=lambda: mixed_board())
        published.start()
        self.addCleanup(published.stop)

    def boxes(self, text):
        """{site id: (href, box text)} from the site boxes."""
        found = re.findall(r'<a class="st-site" href="([^"]+)">(.*?)</a>', text, re.S)
        return {re.search(r'site=(\w+)', href).group(1): (href, re.sub(r'<[^>]+>|\s+', ' ', body)) for href, body in found}

    def test_signing_in_opens_the_sites_overview_with_both_sites(self):
        self.sign_in('team@example.test')
        text = self.client.get('/').text
        self.assertIn('<h1>Sites overview</h1>', text)
        self.assertIn('<a class="nav-item active" href="/p/sites" aria-current="page">Sites</a>', text)
        self.assertNotIn('sample values', text)
        self.assertNotIn('st-map', text)  # HSE merge: plain boxes, no map or script
        self.assertNotIn('<script', text.split('<main')[1])
        boxes = self.boxes(text)
        for site in sites.SITES:  # no HSE store here, so the boxes keep opening the site dashboards
            self.assertEqual(boxes[site['id']][0], f'/p/dashboard?site={site["id"]}')
            self.assertIn(site['name'], boxes[site['id']][1])

    def test_sites_follow_the_device_and_count_recent_signals(self):
        self.sign_in('team@example.test')
        boxes = self.boxes(self.client.get('/p/sites').text)
        self.assertIn('1 recent signal', boxes['riverside'][1])  # p91, Fitbit
        self.assertIn('No recent signals', boxes['harbor'][1])
        self.assertIn(f'{len(WHOOP)} people · WHOOP', boxes['harbor'][1])

    def test_organization_users_see_only_their_individuals_and_counts_below_k(self):
        self.sign_in('officer@a.test')  # may see p91 individually; the others are group-only
        text = self.client.get('/p/sites').text
        harbor = re.search(r'(\S+) people · WHOOP', self.boxes(text)['harbor'][1]).group(1)
        self.assertTrue(harbor.startswith('&lt;') or harbor == '0')
        for code in ('p92', 'p93', 'p96'):
            self.assertNotIn(f'"{code}"', text)

    def test_site_dashboard_shows_only_that_device(self):
        self.sign_in('team@example.test')
        text = self.client.get('/p/dashboard', params={'site': 'harbor'}).text
        self.assertIn('<h1>Wellness dashboard · Site B</h1>', text)
        self.assertIn('href="/p/sites">← All sites</a>', text)
        rows = set(re.findall(r'<span class="nv-code">(p9\d)</span> <span class="nv-dev', text))
        self.assertEqual(rows, WHOOP)
        self.assertNotIn('Slept less than 6 hours', text)  # p91's signal belongs to the other site
        self.assertIn('href="/p/dashboard?site=harbor&amp;expand=sleep&amp;days=14"', text)

    def test_unknown_site_shows_the_whole_dashboard(self):
        self.sign_in('team@example.test')
        text = self.client.get('/p/dashboard', params={'site': 'nowhere'}).text
        self.assertIn('<h1>Wellness dashboard</h1>', text)
        self.assertNotIn('All sites', text)

    def test_expanded_chart_keeps_the_site(self):
        self.sign_in('team@example.test')
        text = self.client.get('/p/dashboard', params={'site': 'riverside', 'expand': 'sleep', 'days': '30'}).text
        self.assertIn('href="/p/dashboard?site=riverside#trends">← Back to the dashboard</a>', text)
        self.assertIn('href="/p/dashboard?site=riverside&amp;expand=sleep&amp;days=14"', text)

