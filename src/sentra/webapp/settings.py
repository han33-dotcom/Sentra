"""Web app settings from the environment; secrets never come from the repository or appear in text."""
from dataclasses import dataclass, field
import os
import re
from urllib.parse import urlsplit

from ..errors import SentraError
from ..viewer_config import emails
from .names import parse as parse_names

INVALID = 'Web app configuration missing or invalid. Ask the operator to check the SENTRA_WEB_* settings.'
LOCAL_HOSTS = ('localhost', '127.0.0.1')


@dataclass(frozen=True)
class WebSettings:
    origin: str  # scheme://host[:port], the only address the app answers on
    session_secret: str = field(repr=False)
    google_client_id: str
    google_client_secret: str = field(repr=False)
    team_emails: tuple  # team operators: full operator access, no organization read
    commit: str = 'unknown'
    viewer_config: str | None = None  # path to the hosted viewer's secrets TOML; its [viewer] table is used
    passwords_file: str | None = None  # #250: email + password sign-in; hashes only, kept outside the image
    display_names: tuple = ()  # (code, shown) pairs: pages show p1..p10 for stored codes (names.py)
    hidden_orgs: tuple = ()  # organizations whose follow-ups pages leave out (finished test organizations)

    @property
    def secure(self):
        return self.origin.startswith('https://')

    @property
    def host(self):
        return urlsplit(self.origin).netloc


def origin(value):
    parsed = urlsplit(value.strip())
    if (parsed.username or parsed.password or parsed.query or parsed.fragment or parsed.path not in ('', '/')
            or not parsed.hostname):
        raise ValueError
    if parsed.scheme == 'http' and parsed.hostname in LOCAL_HOSTS:
        return f'http://{parsed.netloc}'
    if parsed.scheme != 'https':
        raise ValueError
    return f'https://{parsed.netloc}'


def organizations(value):
    """'org-a, org-b' -> ('org-a', 'org-b'); organization ids only."""
    found = tuple(dict.fromkeys(v.strip() for v in value.split(',') if v.strip()))
    if any(not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', v) for v in found):
        raise ValueError
    return found


def load_settings(environ=None):
    """Validated settings from SENTRA_WEB_* variables (or an env file loaded by Docker Compose)."""
    env = os.environ if environ is None else environ
    try:
        secret = env['SENTRA_WEB_SESSION_SECRET']
        client_id = env['SENTRA_WEB_GOOGLE_CLIENT_ID'].strip()
        client_secret = env['SENTRA_WEB_GOOGLE_CLIENT_SECRET']
        if len(secret) < 32 or not client_id or not client_secret:
            raise ValueError
        team = emails([e.strip() for e in env['SENTRA_WEB_TEAM_EMAILS'].split(',') if e.strip()])
        return WebSettings(origin(env['SENTRA_WEB_ORIGIN']), secret, client_id, client_secret, tuple(team),
                           env.get('SENTRA_WEB_COMMIT', '').strip()[:40] or 'unknown',
                           env.get('SENTRA_WEB_VIEWER_CONFIG', '').strip() or None,
                           env.get('SENTRA_WEB_PASSWORDS_FILE', '').strip() or None,
                           tuple(parse_names(env.get('SENTRA_WEB_DISPLAY_NAMES', '')).items()),
                           organizations(env.get('SENTRA_WEB_HIDDEN_ORGS', '')))
    except Exception:
        raise SentraError(INVALID) from None
