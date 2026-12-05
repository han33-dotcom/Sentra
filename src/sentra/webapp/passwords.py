"""Email and password sign-in for registered emails (#250), next to Google sign-in.

A password never decides access on its own. It only proves who is signing in; the app then resolves access
for that email exactly as after Google sign-in (team list or an active organization account). An email that
is not registered there cannot get in, even with a correct password.

Passwords are kept only as salted scrypt hashes in a JSON file outside the repository and the image
(on the instance: /etc/sentra-web/passwords/passwords.json, mounted read-only into the container).
The team sets them on the instance with this same file, which needs only the Python standard library:

    sudo python3 /opt/sentra/src/sentra/webapp/passwords.py set someone@example.org    # prints a new password once
    sudo python3 /opt/sentra/src/sentra/webapp/passwords.py remove someone@example.org
    sudo python3 /opt/sentra/src/sentra/webapp/passwords.py list

The app reads the file on every attempt, so changes apply without a restart. Repeated failures lock the
email and the client address for a while (`Throttle`).
"""
import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sys
import threading
import time

DEFAULT_FILE = '/etc/sentra-web/passwords/passwords.json'
OWNER = 10001  # the app container's user, which reads the file through a read-only mount
MIN_LENGTH = 12
MAX_LENGTH = 128
N, R, P, SIZE = 2 ** 14, 8, 1, 32
EMAIL = re.compile(r'[^\s@]+@[^\s@]+\.[^\s@]+')
FAILURES = 5  # failed attempts allowed per email and per client address in WINDOW
WINDOW = 15 * 60  # seconds; also how long a lock lasts


def normal(email):
    email = (email or '').strip().lower()
    return email if len(email) <= 254 and EMAIL.fullmatch(email) else None


def hashed(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode('utf-8'), salt=salt, n=N, r=R, p=P, dklen=SIZE)
    encode = lambda raw: base64.b64encode(raw).decode('ascii')  # noqa: E731
    return f'scrypt${N}${R}${P}${encode(salt)}${encode(digest)}'


def matches(password, stored):
    try:
        name, n, r, p, salt, digest = stored.split('$')
        if name != 'scrypt' or (int(n), int(r), int(p)) != (N, R, P):
            return False
        expected = base64.b64decode(digest)
        actual = hashlib.scrypt(password.encode('utf-8'), salt=base64.b64decode(salt), n=N, r=R, p=P,
                                dklen=len(expected))
        return hmac.compare_digest(actual, expected)
    except (ValueError, TypeError, AttributeError):
        return False


DUMMY = hashed(secrets.token_urlsafe(16))  # checked for unknown emails, so timing does not reveal who has one


def load(path):
    """{email: hash} from the file, or {} when it is missing or unreadable (password sign-in is then off)."""
    try:
        with open(path, encoding='utf-8') as handle:
            value = json.load(handle)
    except (OSError, ValueError):
        return {}
    if not isinstance(value, dict):
        return {}
    return {e: h for e, h in value.items() if normal(e) == e and isinstance(h, str)}


def check(path, email, password):
    """The normalized email when the password is right, else None. Always does one scrypt."""
    email = normal(email)
    if not isinstance(password, str) or not 0 < len(password) <= MAX_LENGTH:
        matches('x', DUMMY)
        return None
    stored = load(path).get(email) if email else None
    ok = matches(password, stored or DUMMY)
    return email if ok and stored else None


class Throttle:
    """Counts failed sign-ins per key (email, client address) and locks a key after FAILURES in WINDOW.

    In memory: the app runs as one process. A restart clears it, which only gives back a few attempts."""

    def __init__(self, failures=FAILURES, window=WINDOW, clock=time.monotonic):
        self.failures, self.window, self.clock = failures, window, clock
        self._seen = {}
        self._lock = threading.Lock()

    def _recent(self, key, now):
        times = [t for t in self._seen.get(key, ()) if now - t < self.window]
        if times:
            self._seen[key] = times
        else:
            self._seen.pop(key, None)
        return times

    def locked(self, *keys):
        with self._lock:
            now = self.clock()
            return any(len(self._recent(k, now)) >= self.failures for k in keys if k)

    def failed(self, *keys):
        with self._lock:
            now = self.clock()
            for key in keys:
                if key:
                    self._seen[key] = self._recent(key, now) + [now]

    def clear(self, *keys):
        with self._lock:
            for key in keys:
                self._seen.pop(key, None)


def save(path, table):
    """Write atomically, readable only by the app container's user."""
    folder = os.path.dirname(path)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    temporary = f'{path}.{os.getpid()}.tmp'
    with open(os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w', encoding='utf-8') as handle:
        json.dump(dict(sorted(table.items())), handle, indent=1)
    if hasattr(os, 'chown') and os.geteuid() == 0:
        os.chown(temporary, OWNER, OWNER)
        os.chown(folder, OWNER, OWNER)
        os.chmod(folder, 0o700)
    os.replace(temporary, path)


def main(argv=None, environ=None):
    argv = sys.argv[1:] if argv is None else argv
    path = (environ or os.environ).get('SENTRA_WEB_PASSWORDS_FILE', DEFAULT_FILE)
    usage = 'usage: passwords.py set EMAIL [--type] | remove EMAIL | list'
    if not argv or argv[0] not in ('set', 'remove', 'list') or (argv[0] != 'list' and len(argv) < 2):
        print(usage, file=sys.stderr)
        return 2
    table = load(path)
    if argv[0] == 'list':
        print('\n'.join(sorted(table)) or 'No passwords set.')
        return 0
    email = normal(argv[1])
    if email is None:
        print('Not a valid email address.', file=sys.stderr)
        return 2
    if argv[0] == 'remove':
        table.pop(email, None)
        save(path, table)
        print(f'Password sign-in removed for {email}.')
        return 0
    if '--type' in argv[2:]:
        import getpass
        password = getpass.getpass('New password (12+ characters): ')
        if not MIN_LENGTH <= len(password) <= MAX_LENGTH or password != getpass.getpass('Again: '):
            print(f'Passwords differ or are not {MIN_LENGTH}-{MAX_LENGTH} characters.', file=sys.stderr)
            return 2
        shown = None
    else:
        password = shown = secrets.token_urlsafe(12)  # 16 characters, about 96 bits
    table[email] = hashed(password)
    save(path, table)
    print(f'Password set for {email}. It works only while this email is on the team list or an active '
          'organization account.')
    if shown:
        print(f'New password (shown once; send it privately): {shown}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
