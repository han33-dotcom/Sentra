"""AWS Lightsail hosting files for the viewer web app (#215): exposure, secrets and rollback. No AWS calls."""
from pathlib import Path
import re
import shutil
import subprocess
import unittest

ROOT = Path(__file__).resolve().parents[1]
DEPLOY = ROOT / 'deploy' / 'lightsail'


def service(name):
    """The text of one service block in the Lightsail compose file."""
    text = (DEPLOY / 'docker-compose.yml').read_text(encoding='utf-8')
    match = re.search(rf'^  {name}:\n((?:    .*\n|\n)+)', text, re.M)
    return match.group(1)


class ExposureTests(unittest.TestCase):
    def test_only_the_proxy_is_reachable_and_only_on_http_and_https(self):
        self.assertNotIn('ports:', service('web'))
        self.assertEqual(re.findall(r'- "(\d+:\d+)"', service('caddy')), ['80:80', '443:443'])

    def test_proxy_sends_everything_to_the_app(self):
        text = (DEPLOY / 'Caddyfile').read_text(encoding='utf-8')
        self.assertIn('{$SENTRA_WEB_DOMAIN}', text)
        self.assertIn('reverse_proxy web:8020', text)

    def test_app_trusts_forwarded_https_only_behind_the_proxy(self):
        self.assertIn('--proxy-headers', (ROOT / 'Dockerfile.web').read_text(encoding='utf-8'))
        web = service('web')
        self.assertIn("FORWARDED_ALLOW_IPS: '*'", web)
        self.assertIn('read_only: true', web)


class SecretTests(unittest.TestCase):
    def test_private_settings_come_only_from_the_instance(self):
        web = service('web')
        self.assertIn('env_file: /etc/sentra-web/web.env', web)
        self.assertIn('/etc/sentra-web/viewer.toml:/run/secrets/viewer.toml:ro', web)
        setup = (DEPLOY / 'setup.sh').read_text(encoding='utf-8')
        self.assertIn('install -d -m 700 "$CONFIG_DIR"', setup)
        self.assertIn('chmod 600 "$CONFIG_DIR/$file"', setup)
        # the container user (Dockerfile.web) must be able to read the mounted viewer settings
        self.assertIn('--uid 10001', (ROOT / 'Dockerfile.web').read_text(encoding='utf-8'))
        self.assertIn('chown 10001:10001 "$CONFIG_DIR/viewer.toml"', setup)

    def test_example_settings_hold_placeholders_only(self):
        for line in (DEPLOY / 'web.env.example').read_text(encoding='utf-8').splitlines():
            if line and not line.startswith('#'):
                with self.subTest(line=line.split('=')[0]):
                    self.assertIn('REPLACE_WITH', line)


class DeployTests(unittest.TestCase):
    def test_deploy_follows_main_and_rolls_back_a_failed_release(self):
        text = (DEPLOY / 'deploy.sh').read_text(encoding='utf-8')
        self.assertIn('BRANCH=${BRANCH:-main}', text)
        self.assertIn('if start "$target" && healthy "$target"; then', text)
        self.assertIn('if start "$current" && healthy "$current"; then', text)
        self.assertIn("b.get('commit')=='$expected'", text)  # the new commit must be the one answering

    def test_only_one_deploy_runs_at_a_time(self):
        text = (DEPLOY / 'deploy.sh').read_text(encoding='utf-8')
        self.assertIn('flock -n 9', text)
        self.assertLess(text.index('flock -n 9'), text.index('git -C "$REPO_DIR" fetch'))

    def test_timer_checks_every_five_minutes(self):
        self.assertIn('OnUnitActiveSec=5min', (DEPLOY / 'sentra-web-deploy.timer').read_text(encoding='utf-8'))

    def test_scripts_use_unix_line_endings_and_parse(self):
        for name in ('deploy.sh', 'setup.sh'):
            with self.subTest(name=name):
                self.assertNotIn(b'\r\n', (DEPLOY / name).read_bytes())
                bash = shutil.which('bash')
                if bash:
                    result = subprocess.run([bash, '-n', str(DEPLOY / name)], capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)


if __name__ == '__main__':
    unittest.main()
