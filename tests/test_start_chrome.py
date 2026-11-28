import importlib
import os
import sys
import types
import unittest
from pathlib import Path
from unittest import mock


dotenv = types.ModuleType("dotenv")
dotenv.load_dotenv = lambda: None
sys.modules["dotenv"] = dotenv

playwright = types.ModuleType("playwright")
playwright_async_api = types.ModuleType("playwright.async_api")
playwright_async_api.async_playwright = None
playwright_async_api.TimeoutError = TimeoutError
playwright_async_api.Error = Exception
sys.modules["playwright"] = playwright
sys.modules["playwright.async_api"] = playwright_async_api

import download_ameli


ENV_EXAMPLE = Path(__file__).resolve().parent.parent / ".env.example"

# Synthetic data only.
WINDOWS_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/120.0 Safari/537.36"
LINUX_UA = "Mozilla/5.0 (X11; Linux x86_64) Chrome/120.0 Safari/537.36"
PROFILE = r"C:\Users\example\ameli-statement-downloader\.chrome-profile"
CHROME = r'"C:\Program Files\Google\Chrome\Application\chrome.exe"'


def owner(*args: str) -> str:
    return " ".join([CHROME, "--remote-debugging-port=9224", *args, "https://assure.ameli.fr/compte/aspm/releves-mensuels"])


def version(user_agent: str = WINDOWS_UA) -> dict:
    return {"Browser": "Chrome/120.0.0.0", "User-Agent": user_agent}


def read_env_example() -> dict:
    values = {}

    for line in ENV_EXAMPLE.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            key, value = line.split("=", 1)
            values[key.strip()] = value.strip()

    return values


def reload_with_env(**values):
    """
    Re-reads the settings with no CDP_* variable set except `values`.
    """
    env = {k: v for k, v in os.environ.items() if not k.startswith("CDP_")}
    env.update(values)

    with mock.patch.dict(os.environ, env, clear=True):
        importlib.reload(download_ameli)


def setUpModule():
    reload_with_env()


class CdpPortTest(unittest.TestCase):
    def tearDown(self):
        reload_with_env()

    def test_default_port_is_9224(self):
        reload_with_env()

        self.assertEqual(download_ameli.CDP_PORT, 9224)
        self.assertEqual(download_ameli.CDP_URL, "http://localhost:9224")

    def test_env_example_sets_port_9224(self):
        values = read_env_example()

        self.assertEqual(values["CDP_HOST"], "localhost")
        self.assertEqual(values["CDP_PORT"], "9224")
        self.assertEqual(values["CDP_URL"], "http://localhost:9224")

    def test_port_comes_from_the_environment(self):
        reload_with_env(CDP_PORT="9300")

        self.assertEqual(download_ameli.CDP_PORT, 9300)
        self.assertEqual(download_ameli.CDP_URL, "http://localhost:9300")


class CheckBrowserTest(unittest.TestCase):
    def test_windows_browser_is_accepted(self):
        download_ameli.check_windows_browser(version())

    def test_non_windows_browser_is_refused(self):
        with self.assertRaises(RuntimeError) as context:
            download_ameli.check_windows_browser(version(LINUX_UA))

        self.assertIn("non-Windows browser", str(context.exception))
        self.assertIn(LINUX_UA, str(context.exception))

    def test_own_profile_is_accepted(self):
        download_ameli.check_profile_owner(owner(f"--user-data-dir={PROFILE}", "--no-first-run"), PROFILE)

    def test_other_profile_is_refused(self):
        other = r"C:\Users\example\edf-invoice-downloader\.chrome-profile"

        with self.assertRaises(RuntimeError) as context:
            download_ameli.check_profile_owner(owner(f"--user-data-dir={other}"), PROFILE)

        self.assertIn("Port 9224 is held by another Chrome", str(context.exception))

    def test_unknown_owner_is_refused(self):
        with self.assertRaises(RuntimeError) as context:
            download_ameli.check_profile_owner("", PROFILE)

        self.assertIn("port 9224", str(context.exception))

    def test_owner_without_profile_is_refused(self):
        with self.assertRaises(RuntimeError):
            download_ameli.check_profile_owner(r"C:\Windows\System32\wslrelay.exe --mode 2", PROFILE)


class UsesProfileTest(unittest.TestCase):
    def test_unquoted_and_quoted_paths(self):
        self.assertTrue(download_ameli.uses_profile(owner(f"--user-data-dir={PROFILE}"), PROFILE))
        self.assertTrue(download_ameli.uses_profile(owner(f'"--user-data-dir={PROFILE}"'), PROFILE))
        self.assertTrue(download_ameli.uses_profile(owner(f'--user-data-dir="{PROFILE}"'), PROFILE))

    def test_path_with_spaces(self):
        profile = r"C:\Users\example\My Files\ameli\.chrome-profile"

        self.assertTrue(download_ameli.uses_profile(owner(f'"--user-data-dir={profile}"'), profile))
        self.assertFalse(download_ameli.uses_profile(owner(f'"--user-data-dir={profile}"'), r"C:\Users\example\My"))

    def test_letter_case_and_trailing_separator_do_not_matter(self):
        self.assertTrue(download_ameli.uses_profile(owner(f"--user-data-dir={PROFILE.upper()}\\"), PROFILE))

    def test_longer_or_shorter_path_does_not_match(self):
        self.assertFalse(download_ameli.uses_profile(owner(f"--user-data-dir={PROFILE}-old"), PROFILE))
        self.assertFalse(download_ameli.uses_profile(owner(r"--user-data-dir=C:\Users\example"), PROFILE))

    def test_no_profile_flag(self):
        self.assertFalse(download_ameli.uses_profile(owner(), PROFILE))
        self.assertFalse(download_ameli.uses_profile("", PROFILE))


class StartChromeIfNeededTest(unittest.TestCase):
    def test_foreign_browser_on_cdp_port_raises_without_launching(self):
        other = r"C:\Users\example\other\.chrome-profile"

        with mock.patch.object(download_ameli, "is_cdp_available", return_value=True), \
                mock.patch.object(download_ameli, "get_cdp_version", return_value=version()), \
                mock.patch.object(download_ameli, "port_owner_command_line", return_value=owner(f"--user-data-dir={other}")), \
                mock.patch.object(download_ameli, "CHROME_USER_DATA_DIR", PROFILE), \
                mock.patch.object(download_ameli.subprocess, "Popen") as popen:
            with self.assertRaises(RuntimeError):
                download_ameli.start_chrome_if_needed()

        popen.assert_not_called()

    def test_non_windows_browser_on_cdp_port_raises_without_launching(self):
        with mock.patch.object(download_ameli, "is_cdp_available", return_value=True), \
                mock.patch.object(download_ameli, "get_cdp_version", return_value=version(LINUX_UA)), \
                mock.patch.object(download_ameli, "port_owner_command_line") as port_owner, \
                mock.patch.object(download_ameli.subprocess, "Popen") as popen:
            with self.assertRaises(RuntimeError) as context:
                download_ameli.start_chrome_if_needed()

        self.assertIn("non-Windows browser", str(context.exception))
        port_owner.assert_not_called()
        popen.assert_not_called()

    def test_own_browser_on_cdp_port_is_reused(self):
        with mock.patch.object(download_ameli, "is_cdp_available", return_value=True), \
                mock.patch.object(download_ameli, "get_cdp_version", return_value=version()), \
                mock.patch.object(download_ameli, "port_owner_command_line", return_value=owner(f"--user-data-dir={PROFILE}")), \
                mock.patch.object(download_ameli, "CHROME_USER_DATA_DIR", PROFILE), \
                mock.patch.object(download_ameli.subprocess, "Popen") as popen:
            self.assertIsNone(download_ameli.start_chrome_if_needed())

        popen.assert_not_called()

    def test_free_port_starts_chrome_with_the_dedicated_profile(self):
        process = mock.Mock()

        with mock.patch.object(download_ameli, "is_cdp_available", side_effect=[False, True]), \
                mock.patch.object(download_ameli, "AUTO_START_CHROME", True), \
                mock.patch.object(download_ameli, "Path") as path, \
                mock.patch.object(download_ameli.subprocess, "Popen", return_value=process) as popen:
            path.return_value.exists.return_value = True

            self.assertIs(download_ameli.start_chrome_if_needed(), process)

        args = popen.call_args.args[0]
        self.assertIn("--remote-debugging-port=9224", args)
        self.assertIn("--remote-debugging-address=127.0.0.1", args)
        self.assertIn(f"--user-data-dir={download_ameli.CHROME_USER_DATA_DIR}", args)
        self.assertEqual(args[-1], download_ameli.AMELI_URL)

    def test_free_port_without_auto_start_raises(self):
        with mock.patch.object(download_ameli, "is_cdp_available", return_value=False), \
                mock.patch.object(download_ameli, "AUTO_START_CHROME", False), \
                mock.patch.object(download_ameli.subprocess, "Popen") as popen:
            with self.assertRaises(RuntimeError):
                download_ameli.start_chrome_if_needed()

        popen.assert_not_called()


if __name__ == "__main__":
    unittest.main()
