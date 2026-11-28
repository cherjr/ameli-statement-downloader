import asyncio
import re
import sys
import tempfile
import types
import unittest
from datetime import date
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
from download_ameli import (
    extract_statements,
    first_window,
    is_ameli_url,
    login_state,
    later_windows,
    list_statements,
    oldest_kept_month,
    retention_months,
    safe_filename,
    save_pdf,
    served_filename,
    shift_month,
    statement_filename,
)


# Synthetic data only.
API_URL = "/compte/aspmm/rest"

# Shortened copy of a "releves-mensuels/home" reply.
LIST_REPLY = {
    "rubriquesMensuelles": [
        {"moisAnnee": "202502", "releves": [{"objectType": "ReleveSoinsIJ", "identifiant": "RELEV_EX#1#ABC/def:000000000001"}]},
        {"moisAnnee": "202501", "releves": []},
        {"moisAnnee": "202412", "releves": [{"objectType": "ReleveSoinsIJ", "identifiant": "RELEV_EX#1#ABC/def:000000000002"}]},
    ],
    "infosStatiques": [
        {"identifiant": "portailAs.relevesMensuels.rsij.retention", "versionMajeure": 1, "versionMineure": 0, "contenu": "27"},
        {"identifiant": "portailAs.relevesMensuels.rentesPensionsInvas.retention", "versionMajeure": 1, "versionMineure": 0, "contenu": "12"},
    ],
}


class MonthTest(unittest.TestCase):
    def test_shift_month_across_years(self):
        self.assertEqual(shift_month("202601", -1), "202512")
        self.assertEqual(shift_month("202512", 1), "202601")
        self.assertEqual(shift_month("202610", -27), "202407")
        self.assertEqual(shift_month("202603", 0), "202603")

    def test_first_window_ends_last_month(self):
        self.assertEqual(first_window(date(2026, 11, 28), 6), ("202605", "202610"))
        self.assertEqual(first_window(date(2026, 1, 5), 7), ("202506", "202512"))

    def test_oldest_kept_month(self):
        self.assertEqual(oldest_kept_month("202610", 27), "202408")
        self.assertEqual(oldest_kept_month("202610", 1), "202610")

    def test_later_windows_follow_the_calendar_to_the_boundary(self):
        self.assertEqual(
            later_windows("202605", 7, "202408"),
            [("202510", "202604"), ("202503", "202509"), ("202408", "202502")],
        )

    def test_last_window_is_cut_at_the_boundary(self):
        self.assertEqual(
            later_windows("202605", 7, "202411"),
            [("202510", "202604"), ("202503", "202509"), ("202411", "202502")],
        )

    def test_windows_are_contiguous_and_never_overlap(self):
        windows = [("202605", "202610")] + later_windows("202605", 7, "202301")

        for newer, older in zip(windows, windows[1:]):
            self.assertEqual(shift_month(older[1], 1), newer[0])
            self.assertLessEqual(older[0], older[1])

        self.assertEqual(windows[-1][0], "202301")

    def test_no_later_window_without_retention(self):
        self.assertEqual(later_windows("202605", 7, oldest_kept_month("202610", 0)), [])
        self.assertEqual(later_windows("202605", 7, "202605"), [])

    def test_windows_are_capped(self):
        self.assertEqual(len(later_windows("202605", 1, "190001")), download_ameli.MAX_LIST_PAGES)

    def test_retention_is_the_larger_period(self):
        self.assertEqual(retention_months(LIST_REPLY["infosStatiques"]), 27)
        self.assertEqual(retention_months([{"identifiant": "portailAs.relevesMensuels.rsij.retention", "contenu": "x"}]), 0)
        self.assertEqual(retention_months([{"identifiant": "other.retention", "contenu": "99"}]), 0)
        self.assertEqual(retention_months(None), 0)


class FixedDate(date):
    @classmethod
    def today(cls):
        return cls(2026, 11, 28)


class FakePage:
    """
    Answers the page requests like the ameli API: one rubrique per month of
    the window, also without statement. `statement_months` have a statement.
    With omit_empty, months without statement are left out of the reply.
    """

    def __init__(self, statement_months, retention="27", omit_empty=False):
        self.statement_months = set(statement_months)
        self.retention = retention
        self.omit_empty = omit_empty
        self.windows = []

    async def evaluate(self, js, url):
        if url == download_ameli.CONFIG_URL:
            config = {"API_URL_ASPM": API_URL, "MOIS_AFFICHEE_INITIALEMENT": "6", "NOMBRE_MOIS_AFFICHER_PLUS": "7"}
            return {"status": 200, "data": config}

        debut, fin = re.search(r"debutPeriode=(\d{6})&finPeriode=(\d{6})", url).groups()
        self.windows.append((debut, fin))
        months = []
        month = fin

        while month >= debut:
            releves = [{"objectType": "ReleveSoinsIJ", "identifiant": f"RELEV_EX#{month}"}] if month in self.statement_months else []
            if releves or not self.omit_empty:
                months.append({"moisAnnee": month, "releves": releves})

            month = download_ameli.shift_month(month, -1)

        infos = [{"identifiant": "portailAs.relevesMensuels.rsij.retention", "contenu": self.retention}]
        return {"status": 200, "data": {"rubriquesMensuelles": months, "infosStatiques": infos}}


def run_list(page):
    with mock.patch.object(download_ameli, "date", FixedDate):
        return asyncio.run(list_statements(page))


class ListStatementsTest(unittest.TestCase):
    def test_a_long_gap_does_not_end_the_list(self):
        # No statement from 202505 to 202607 (more than one 7-month window).
        page = FakePage(["202608", "202504", "202408"])

        statements, status = run_list(page)

        self.assertIsNone(status)
        self.assertEqual([s["month"] for s in statements], ["202608", "202504", "202408"])

    def test_a_long_gap_without_empty_months_does_not_end_the_list(self):
        page = FakePage(["202608", "202504", "202408"], omit_empty=True)

        statements, status = run_list(page)

        self.assertIsNone(status)
        self.assertEqual([s["month"] for s in statements], ["202608", "202504", "202408"])
        self.assertEqual(page.windows[-1], ("202408", "202502"))

    def test_list_stops_at_the_oldest_kept_month(self):
        page = FakePage(["202608", "202408", "202402", "202312"])

        statements, _ = run_list(page)

        self.assertEqual([s["month"] for s in statements], ["202608", "202408"])
        self.assertEqual(
            page.windows,
            [("202605", "202610"), ("202510", "202604"), ("202503", "202509"), ("202408", "202502")],
        )

    def test_no_window_goes_past_the_boundary_or_overlaps(self):
        page = FakePage(["202608"], retention="20")

        run_list(page)

        self.assertEqual(min(debut for debut, _ in page.windows), "202503")

        for newer, older in zip(page.windows, page.windows[1:]):
            self.assertEqual(download_ameli.shift_month(older[1], 1), newer[0])

    def test_failed_request_returns_its_status(self):
        page = FakePage(["202608", "202408"])
        answer = page.evaluate

        async def evaluate(js, url):
            if "debutPeriode=202503" in url:
                return {"status": 500, "data": None}
            return await answer(js, url)

        page.evaluate = evaluate
        statements, status = run_list(page)

        self.assertEqual(status, 500)
        self.assertEqual([s["month"] for s in statements], ["202608"])


class StatementFilenameTest(unittest.TestCase):
    def test_month_names_without_accents(self):
        self.assertEqual(statement_filename("202502"), "ReleveMensuelFevrier2025.pdf")
        self.assertEqual(statement_filename("202303"), "ReleveMensuelMars2023.pdf")
        self.assertEqual(statement_filename("202408"), "ReleveMensuelAout2024.pdf")
        self.assertEqual(statement_filename("202512"), "ReleveMensuelDecembre2025.pdf")
        self.assertEqual(statement_filename("202601"), "ReleveMensuelJanvier2026.pdf")

    def test_every_month_has_a_name(self):
        names = {statement_filename(f"2026{m:02d}") for m in range(1, 13)}

        self.assertEqual(len(names), 12)


class ExtractStatementsTest(unittest.TestCase):
    def test_one_statement_per_releve_newest_first(self):
        statements = extract_statements(LIST_REPLY["rubriquesMensuelles"], API_URL)

        self.assertEqual([s["filename"] for s in statements], ["ReleveMensuelFevrier2025.pdf", "ReleveMensuelDecembre2024.pdf"])
        self.assertEqual([s["month"] for s in statements], ["202502", "202412"])
        self.assertEqual(statements[0]["type"], "ReleveSoinsIJ")

    def test_pdf_url_encodes_the_identifier_like_the_page(self):
        statements = extract_statements(LIST_REPLY["rubriquesMensuelles"], API_URL)

        self.assertEqual(
            statements[0]["pdf_url"],
            "/compte/aspmm/rest/releves-mensuels/pdf/RELEV_EX%231%23ABC%2Fdef%3A000000000001",
        )

    def test_no_months(self):
        self.assertEqual(extract_statements([], API_URL), [])
        self.assertEqual(extract_statements(None, API_URL), [])


class ServedFilenameTest(unittest.TestCase):
    def test_name_from_the_pdf_reply(self):
        self.assertEqual(served_filename({"nomAffichage": "ReleveMensuelFevrier2025.pdf"}), "ReleveMensuelFevrier2025.pdf")
        self.assertEqual(served_filename({"nomAffichage": "ReleveMensuelAoût2026.pdf"}), "ReleveMensuelAoût2026.pdf")

    def test_name_is_made_safe(self):
        self.assertEqual(served_filename({"nomAffichage": "a/b:c.pdf"}), "a_b_c.pdf")

    def test_reply_without_pdf_name(self):
        self.assertEqual(served_filename({"nomAffichage": ""}), "")
        self.assertEqual(served_filename({"nomAffichage": "releve.html"}), "")
        self.assertEqual(served_filename({}), "")
        self.assertEqual(served_filename(None), "")


class LoginStateTest(unittest.TestCase):
    def test_loaded_statements_page_is_ready(self):
        self.assertEqual(login_state("https://assure.ameli.fr/compte/aspm/releves-mensuels", True), "ready")
        self.assertEqual(login_state("https://assure.ameli.fr/compte/aspm/releves-mensuels/?x=1", True), "ready")

    def test_statements_page_still_loading_waits(self):
        self.assertEqual(login_state("https://assure.ameli.fr/compte/aspm/releves-mensuels", False), "wait")

    def test_other_site_page_opens_the_statements(self):
        self.assertEqual(login_state("https://assure.ameli.fr/compte/accueil", True), "open_statements")

    def test_login_pages_wait(self):
        self.assertEqual(
            login_state("https://ameliconnect.ameli.fr/oauth2/authorize?redirect_uri=https://assure.ameli.fr/compte/aspm/releves-mensuels", True),
            "wait",
        )
        self.assertEqual(login_state("https://app.franceconnect.gouv.fr/api/v1/authorize", False), "wait")
        self.assertEqual(login_state("about:blank", False), "wait")
        self.assertEqual(login_state("", False), "wait")


class SafeFilenameTest(unittest.TestCase):
    def test_forbidden_characters_become_underscores(self):
        self.assertEqual(safe_filename('2026-10_ameli:"relevé"?.pdf'), "2026-10_ameli__relevé__.pdf")
        self.assertEqual(safe_filename("a/b\\c.pdf"), "a_b_c.pdf")

    def test_empty_name_has_a_default(self):
        self.assertEqual(safe_filename(""), "ameli-releve.pdf")
        self.assertEqual(safe_filename(" . "), "ameli-releve.pdf")

    def test_long_name_is_cut(self):
        self.assertLessEqual(len(safe_filename("x" * 300 + ".pdf")), 180)


class AmeliUrlTest(unittest.TestCase):
    def test_ameli_hosts(self):
        self.assertTrue(is_ameli_url("https://assure.ameli.fr/compte/aspm/releves-mensuels"))
        self.assertTrue(is_ameli_url("https://ameli.fr/"))

    def test_other_hosts(self):
        self.assertFalse(is_ameli_url("https://example.com/?next=https://assure.ameli.fr/"))
        self.assertFalse(is_ameli_url("https://notameli.fr/"))
        self.assertFalse(is_ameli_url("about:blank"))
        self.assertFalse(is_ameli_url(""))


class SavePdfTest(unittest.TestCase):
    def test_saves_a_new_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "2026-10_ameli.pdf"

            self.assertTrue(save_pdf(b"%PDF-1.4 synthetic", target))
            self.assertEqual(target.read_bytes(), b"%PDF-1.4 synthetic")

    def test_never_overwrites_an_existing_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "2026-10_ameli.pdf"
            target.write_bytes(b"%PDF-1.4 old")

            with self.assertRaises(FileExistsError):
                save_pdf(b"%PDF-1.4 new", target)

            self.assertEqual(target.read_bytes(), b"%PDF-1.4 old")

    def test_does_not_save_a_non_pdf(self):
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "2026-10_ameli.pdf"

            self.assertFalse(save_pdf(b"<html>login</html>", target))
            self.assertFalse(target.exists())


if __name__ == "__main__":
    unittest.main()
