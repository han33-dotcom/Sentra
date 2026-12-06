"""Sites overview (#264), the navy home page, and the dashboard filtered to one site. Synthetic rows only."""
import json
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

    def map_data(self, text):
        return json.loads(re.search(r'<script type="application/json" id="st-data">(.*?)</script>', text, re.S).group(1))

    def test_signing_in_opens_the_sites_overview_with_both_sites(self):
        self.sign_in('team@example.test')
        text = self.client.get('/').text
        self.assertIn('<h1>Sites overview</h1>', text)
        self.assertIn('<a class="nav-item active" href="/p/sites" aria-current="page">Sites</a>', text)
        self.assertIn(sites.SAMPLE, text)
        self.assertIn('/static/sites.js', text)
        for site in sites.SITES:
            self.assertIn(f'href="/p/dashboard?site={site["id"]}"', text)
            self.assertIn(site['name'], text)

    def test_sites_follow_the_device_and_count_recent_signals(self):
        self.sign_in('team@example.test')
        data = {s['id']: s for s in self.map_data(self.client.get('/p/sites').text)}
        fitbit, whoop = data['riverside'], data['harbor']
        self.assertEqual({d['id'] for d in whoop['dots']}, WHOOP)
        self.assertNotIn('p96', {d['id'] for d in fitbit['dots']})
        self.assertEqual(fitbit['signals'], 1)
        self.assertEqual([d['id'] for d in fitbit['dots'] if d['signals']], ['p91'])
        self.assertEqual(whoop['signals'], 0)

    def test_organization_users_see_only_their_individuals_and_counts_below_k(self):
        self.sign_in('officer@a.test')  # may see p91 individually; the others are group-only
        text = self.client.get('/p/sites').text
        data = self.map_data(text)
        self.assertEqual([d['id'] for s in data for d in s['dots']], ['p91'])
        harbor = next(s for s in data if s['id'] == 'harbor')
        self.assertTrue(harbor['people'].startswith('<') or harbor['people'] == '0')
        for code in ('p92', 'p93', 'p96'):
            self.assertNotIn(f'"{code}"', text)

    def test_site_dashboard_shows_only_that_device(self):
        self.sign_in('team@example.test')
        text = self.client.get('/p/dashboard', params={'site': 'harbor'}).text
        self.assertIn('<h1>Wellness dashboard · Harbor Depot</h1>', text)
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

