"""The installed web app must carry every template and static file (#217: web.js was left out of the wheel)."""
from pathlib import Path, PurePosixPath
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]


class PackageDataTests(unittest.TestCase):
    def test_every_web_app_template_and_static_file_is_package_data(self):
        patterns = tomllib.loads((ROOT / 'pyproject.toml').read_text(encoding='utf-8'))['tool']['setuptools']['package-data']['sentra']
        package = ROOT / 'src' / 'sentra'
        files = [f for folder in ('webapp/templates', 'webapp/static') for f in (package / folder).iterdir() if f.is_file()]
        self.assertTrue(files)
        for path in files:
            relative = PurePosixPath(path.relative_to(package).as_posix())
            with self.subTest(file=str(relative)):
                self.assertTrue(any(relative.match(pattern) for pattern in patterns), relative)


if __name__ == '__main__':
    unittest.main()
