import unittest
from types import SimpleNamespace
from unittest.mock import patch

import browser_env


class BrowserEnvironmentTest(unittest.TestCase):
    def setUp(self):
        self.tools = {"PATH": "bin", "STRAIT_PLAYWRIGHT": "module", "STRAIT_CHROMIUM": "browser"}
        self.windows = {
            "SYSTEMROOT": "system", "STRAIT_BROWSER_TEMP": "trial",
            "TMP": "trial", "TEMP": "trial",
        }
        self.source = {
            **self.tools, **self.windows, "USERPROFILE": "personal",
            "PGPASSWORD": "dummy", "DEBUG_FILE": "dummy", "SELENIUM_REMOTE_URL": "dummy",
        }

    def environment(self, system):
        with patch.object(browser_env, "os", SimpleNamespace(name=system, environ=self.source)):
            return browser_env.browser_env()

    def test_windows_preserves_isolation_not_credentials(self):
        self.assertEqual(self.environment("nt"), {**self.tools, **self.windows})

    def test_missing_or_conflicting_directories_reach_the_common_check(self):
        del self.source["TEMP"]
        self.source["TMPDIR"] = "other"
        env = self.environment("nt")
        self.assertNotIn("TEMP", env)
        self.assertEqual(env["TMPDIR"], "other")

    def test_linux_keeps_the_original_optional_environment(self):
        self.assertEqual(self.environment("posix"), self.tools)
        del self.source["STRAIT_PLAYWRIGHT"]
        self.assertEqual(self.environment("posix"), {"PATH": "bin", "STRAIT_CHROMIUM": "browser"})
