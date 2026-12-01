"""libcurl presents itself as macOS 15.5's and stays quiet on errors."""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PATCH = (ROOT / 'patches/curl.patch').read_text()


class CurlIdentityTests(unittest.TestCase):
    def test_reports_the_macos_os_string(self):
        # curl -V on macOS 15.5: "curl 8.7.1 (x86_64-apple-darwin24.0) ..."
        self.assertIn('+add_definitions(-DOS="x86_64-apple-darwin24.0")', PATCH)
        self.assertIn('-add_definitions(-DOS="Darling")', PATCH)

    def test_libcurl_does_not_print_errors_itself(self):
        # macOS libcurl only reports errors through the error buffer and
        # verbose callbacks; it never writes to a program's stderr.
        self.assertNotIn('LOLCURL', PATCH)
        self.assertNotIn('lib/sendf.c', PATCH)


if __name__ == '__main__':
    unittest.main()
