import asyncio
import base64
import json
import ntpath
import os
import re
import subprocess
import time
import urllib.request
from datetime import date
from pathlib import Path
from urllib.parse import quote, unquote, urlparse

from dotenv import load_dotenv
from playwright.async_api import async_playwright, Error as PlaywrightError


load_dotenv()

BASE_DIR = Path(__file__).resolve().parent


def resolve_local_path(value: str) -> str:
    path = Path(value)

    if path.is_absolute():
        return str(path)

    return str((BASE_DIR / path).resolve())


# The "Relevés mensuels" page of the ameli account.
AMELI_URL = os.getenv(
    "AMELI_URL",
    "https://assure.ameli.fr/compte/aspm/releves-mensuels",
)

CDP_HOST = os.getenv("CDP_HOST", "localhost")
CDP_PORT = int(os.getenv("CDP_PORT", "9224"))
CDP_URL = os.getenv("CDP_URL", f"http://{CDP_HOST}:{CDP_PORT}")

OUT_DIR = Path(resolve_local_path(os.getenv("OUT_DIR", "pdfs")))

AUTO_START_CHROME = os.getenv("AUTO_START_CHROME", "true").lower() in {
    "1",
    "true",
    "yes",
    "on",
}

CHROME_PATH = os.getenv(
    "CHROME_PATH",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
)

CHROME_USER_DATA_DIR = resolve_local_path(
    os.getenv("CHROME_USER_DATA_DIR", ".chrome-profile")
)

REQUEST_DELAY_MS = int(os.getenv("REQUEST_DELAY_MS", "1000"))
PAGE_TIMEOUT_MS = int(os.getenv("PAGE_TIMEOUT_MS", "90000"))
LOGIN_TIMEOUT_SECONDS = int(os.getenv("LOGIN_TIMEOUT_SECONDS", "300"))
CHROME_START_TIMEOUT_SECONDS = int(os.getenv("CHROME_START_TIMEOUT_SECONDS", "30"))


SITE_HOST = "assure.ameli.fr"

# Path of the "Relevés mensuels" page. Before you log in, ameli redirects it
# to the ameliconnect.ameli.fr login page.
STATEMENTS_PATH = "/compte/aspm/releves-mensuels"

# Settings of the "Relevés mensuels" app, as the page reads them:
#   API_URL_ASPM                base of the API, "/compte/aspmm/rest"
#   MOIS_AFFICHEE_INITIALEMENT  months in the first list request
#   NOMBRE_MOIS_AFFICHER_PLUS   months per "Afficher plus de relevés"
CONFIG_URL = "/compte/aspmx/json/var.env.json"

# Statement list of the months debutPeriode..finPeriode (YYYYMM), newest
# first:
#   { rubriquesMensuelles: [ { moisAnnee: "YYYYMM",
#                              releves: [ { objectType, identifiant } ] } ],
#     infosStatiques: [ { identifiant, contenu } ] }
LIST_PATH = "/releves-mensuels/home?debutPeriode={debut}&finPeriode={fin}"

# One statement, as JSON: { nomAffichage, typeMime, contenu (base64), ... }.
# nomAffichage is the filename the page saves it under, for example
# "ReleveMensuelFevrier2025.pdf".
PDF_PATH = "/releves-mensuels/pdf/{identifiant}"

# The page offers "Afficher plus de relevés" until it lists as many months as
# the larger of these two retention periods (in months). The list reply has
# one rubrique per month, also for months without a statement.
RETENTION_IDS = (
    "portailAs.relevesMensuels.rsij.retention",
    "portailAs.relevesMensuels.rentesPensionsInvas.retention",
)

# At most this many "Afficher plus de relevés" requests.
MAX_LIST_PAGES = 20

# Month names in ameli's statement filenames, without accents
# ("ReleveMensuelFevrier2025.pdf").
FRENCH_MONTHS = [
    "Janvier",
    "Fevrier",
    "Mars",
    "Avril",
    "Mai",
    "Juin",
    "Juillet",
    "Aout",
    "Septembre",
    "Octobre",
    "Novembre",
    "Decembre",
]


def is_cdp_available() -> bool:
    try:
        with urllib.request.urlopen(f"{CDP_URL}/json/version", timeout=2) as response:
            return response.status == 200
    except Exception:
        return False


def get_cdp_version() -> dict:
    with urllib.request.urlopen(f"{CDP_URL}/json/version", timeout=2) as response:
        return json.load(response)


def check_windows_browser(version: dict) -> None:
    user_agent = version.get("User-Agent", "")

    if "Windows" not in user_agent:
        raise RuntimeError(
            f"Port {CDP_PORT} is already used by a non-Windows browser ({user_agent}), "
            "likely WSL Chromium forwarded to localhost. "
            "Set CDP_PORT/CDP_URL in .env to a free port."
        )


# Prints the command line of the Windows process that listens on the port.
PORT_OWNER_PS = (
    "$c = Get-NetTCPConnection -LocalPort {port} -State Listen -ErrorAction SilentlyContinue"
    " | Select-Object -First 1; "
    "if ($c) {{ (Get-CimInstance Win32_Process -Filter ('ProcessId=' + $c.OwningProcess)).CommandLine }}"
)


def port_owner_command_line(port: int) -> str:
    """
    Returns the command line of the process that listens on the port, or ""
    if it cannot be read.
    """
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", PORT_OWNER_PS.format(port=port)],
            capture_output=True,
            text=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return ""

    return result.stdout.strip()


def uses_profile(command_line: str, user_data_dir: str) -> bool:
    """
    True if the command line has --user-data-dir=<user_data_dir>, with or
    without quotes. Windows paths: the letter case does not matter.
    """
    match = re.search(r'("?)--user-data-dir=("?)(.*?)\2\1(?=\s|$)', command_line or "")

    if not match:
        return False

    def normalize(path: str) -> str:
        return ntpath.normcase(ntpath.normpath(path))

    return normalize(match.group(3)) == normalize(user_data_dir)


def check_profile_owner(command_line: str, user_data_dir: str) -> None:
    """
    Refuses the browser on the CDP port unless the process that listens on
    it runs with this project's profile. A Chrome with another profile is
    never used, and never closed.
    """
    if not command_line:
        raise RuntimeError(
            f"Could not read which program listens on port {CDP_PORT}, so it is not used. "
            "Close it or set CDP_PORT/CDP_URL in .env to a free port."
        )

    if not uses_profile(command_line, user_data_dir):
        raise RuntimeError(
            f"Port {CDP_PORT} is held by another Chrome, not the one with this project's profile "
            f"({user_data_dir}). Close that Chrome or set CDP_PORT/CDP_URL in .env to a free port."
        )


def start_chrome_if_needed():
    if is_cdp_available():
        check_windows_browser(get_cdp_version())
        check_profile_owner(port_owner_command_line(CDP_PORT), CHROME_USER_DATA_DIR)
        print(f"Chrome DevTools already available at {CDP_URL}")
        return None

    if not AUTO_START_CHROME:
        raise RuntimeError(
            f"Chrome DevTools is not available at {CDP_URL}. "
            "Start Chrome manually or set AUTO_START_CHROME=true in .env."
        )

    chrome_exe = Path(CHROME_PATH)

    if not chrome_exe.exists():
        raise RuntimeError(
            f"Chrome was not found at: {CHROME_PATH}\n"
            "Edit CHROME_PATH in .env."
        )

    Path(CHROME_USER_DATA_DIR).mkdir(parents=True, exist_ok=True)

    print("Starting automation Chrome...")
    print(f"Chrome path: {CHROME_PATH}")
    print(f"Chrome profile: {CHROME_USER_DATA_DIR}")
    print(f"Debug port: {CDP_PORT}")

    chrome_process = subprocess.Popen(
        [
            CHROME_PATH,
            f"--remote-debugging-port={CDP_PORT}",
            "--remote-debugging-address=127.0.0.1",
            f"--user-data-dir={CHROME_USER_DATA_DIR}",
            "--no-first-run",
            "--new-window",
            AMELI_URL,
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    deadline = time.time() + CHROME_START_TIMEOUT_SECONDS

    while time.time() < deadline:
        if is_cdp_available():
            print(f"Chrome DevTools is available at {CDP_URL}")
            return chrome_process

        time.sleep(0.5)

    raise RuntimeError(
        f"Chrome started, but DevTools did not become available at {CDP_URL}.\n"
        f"Expected URL: {CDP_URL}/json/version\n"
        f"Chrome profile used: {CHROME_USER_DATA_DIR}"
    )


def terminate_started_chrome(chrome_process) -> None:
    if chrome_process is None or chrome_process.poll() is not None:
        return

    print("Closing automation Chrome...")
    chrome_process.terminate()
    chrome_process.wait(timeout=10)


async def close_browser(browser, chrome_process) -> None:
    if browser is None:
        terminate_started_chrome(chrome_process)
        return

    if chrome_process is None:
        await browser.close()
        return

    print("Closing automation Chrome...")
    cdp_session = await browser.new_browser_cdp_session()
    await cdp_session.send("Browser.close")
    chrome_process.wait(timeout=10)


def safe_filename(name: str) -> str:
    name = unquote(name or "")
    name = re.sub(r'[<>:"/\\|?*\x00-\x1F]', "_", name)
    name = name.strip().strip(".")
    return name[:180] or "ameli-releve.pdf"


def is_ameli_url(url: str) -> bool:
    host = urlparse(url or "").hostname or ""
    return host == "ameli.fr" or host.endswith(".ameli.fr")


def shift_month(month: str, delta: int) -> str:
    """
    "202601", -1 -> "202512". Months are "YYYYMM", as in the ameli API.
    """
    index = int(month[:4]) * 12 + int(month[4:6]) - 1 + delta
    return f"{index // 12:04d}{index % 12 + 1:02d}"


def first_window(today: date, months: int) -> tuple:
    """
    (debutPeriode, finPeriode) of the page's first list request: the
    `months` months up to last month. On 2026-11-28 with 6 months:
    ("202605", "202610").
    """
    fin = shift_month(f"{today.year:04d}{today.month:02d}", -1)
    return shift_month(fin, -(months - 1)), fin


def oldest_kept_month(newest_month: str, retention: int) -> str:
    """
    The oldest month the site keeps: the page lists `retention` months,
    newest_month included. "202610", 27 -> "202408".
    """
    return shift_month(newest_month, -(retention - 1))


def later_windows(first_debut: str, months: int, oldest: str) -> list:
    """
    (debutPeriode, finPeriode) of each "Afficher plus de relevés" after a
    first window that starts at first_debut: the `months` months before the
    previous window, the last one cut at `oldest`. The windows follow the
    calendar, not the replies: a window without statements is not the end.
    At most MAX_LIST_PAGES windows.
    """
    windows = []
    debut = first_debut

    while debut > oldest and len(windows) < MAX_LIST_PAGES:
        fin = shift_month(debut, -1)
        debut = max(shift_month(debut, -months), oldest)
        windows.append((debut, fin))

    return windows


def retention_months(infos_statiques) -> int:
    """
    The larger of the two retention periods (in months) in infosStatiques,
    or 0 if neither is there.
    """
    values = [0]

    for info in infos_statiques or []:
        if isinstance(info, dict) and info.get("identifiant") in RETENTION_IDS:
            try:
                values.append(int(info.get("contenu")))
            except (TypeError, ValueError):
                pass

    return max(values)


def statement_filename(month: str) -> str:
    """
    "202502" -> "ReleveMensuelFevrier2025.pdf", the name ameli gives the
    statement of that month.
    """
    return f"ReleveMensuel{FRENCH_MONTHS[int(month[4:6]) - 1]}{month[:4]}.pdf"


def extract_statements(rubriques, api_url: str) -> list:
    """
    Returns one dict per statement in the rubriquesMensuelles of the list
    replies, newest first, with the filename ameli gives it, for example
    "ReleveMensuelFevrier2025.pdf", and the URL of its PDF.
    """
    statements = []

    for rubrique in rubriques or []:
        month = str(rubrique.get("moisAnnee") or "")

        for releve in rubrique.get("releves") or []:
            # Same encoding as the page (encodeURIComponent).
            identifiant = quote(str(releve.get("identifiant") or ""), safe="-_.!~*'()")

            statements.append(
                {
                    "month": month,
                    "type": releve.get("objectType") or "",
                    "filename": statement_filename(month),
                    "pdf_url": api_url + PDF_PATH.format(identifiant=identifiant),
                }
            )

    return statements


def served_filename(pdf_reply) -> str:
    """
    The filename ameli gives the statement (nomAffichage of the PDF reply),
    made safe for Windows, or "" if the reply has no PDF filename.
    """
    name = str((pdf_reply or {}).get("nomAffichage") or "")

    if not name.lower().endswith(".pdf"):
        return ""

    return safe_filename(name)


def login_state(url: str, has_import_map: bool) -> str:
    """
    Next step while waiting for the login, from the page URL and whether the
    page has its import map (the page's own modules, used to read the
    statements):
      "ready"            the "Relevés mensuels" page, loaded
      "open_statements"  another assure.ameli.fr page, e.g. after the login
      "wait"             the login pages (ameliconnect.ameli.fr,
                         FranceConnect), or the page still loading

    Only the host and path are checked: login URLs can contain the
    statements URL as a redirect parameter.
    """
    parsed = urlparse(url or "")

    if parsed.hostname != SITE_HOST:
        return "wait"

    if parsed.path.rstrip("/") == STATEMENTS_PATH:
        return "ready" if has_import_map else "wait"

    return "open_statements"


def save_pdf(body: bytes, target_path: Path) -> bool:
    if not body.startswith(b"%PDF"):
        print("Response does not start with %PDF, not saving.")
        return False

    # "xb" never overwrites an existing file.
    with open(target_path, "xb") as pdf_file:
        pdf_file.write(body)

    print(f"Saved PDF: {target_path}")
    return True


async def close_extra_pages(context, keep_page):
    for p in context.pages:
        if p != keep_page:
            try:
                await p.close()
            except Exception:
                pass


async def open_start_page(page) -> None:
    await page.goto(AMELI_URL, wait_until="domcontentloaded", timeout=PAGE_TIMEOUT_MS)
    await page.wait_for_timeout(3000)


FETCH_JSON_JS = """
async (url) => {
    const response = await fetch(url, { headers: { Accept: "application/json" } });
    const contentType = response.headers.get("content-type") || "";

    if (!response.ok || !contentType.includes("json")) {
        return { status: response.status, data: null };
    }

    return { status: response.status, data: await response.json() };
}
"""

# The page's own request helper, from its import map ("@cnam/asds_x"). It
# adds the headers that the ameli API expects; a plain fetch gets status 400.
FETCH_API_JS = """
async (url) => {
    const { fetchWithErrorHandling } = await import("@cnam/asds_x");

    try {
        const reply = await fetchWithErrorHandling(url, "GET");
        return { status: reply.status, data: reply.data };
    } catch (error) {
        return { status: error.status ?? null, data: null };
    }
}
"""

HAS_IMPORT_MAP_JS = """
() => !!document.querySelector('script[type="importmap"]')
"""


async def wait_for_login(page) -> bool:
    """
    Waits up to LOGIN_TIMEOUT_SECONDS for the loaded "Relevés mensuels" page.
    Opens it from other assure.ameli.fr pages (at most every 10 seconds).
    Returns False on timeout.
    """
    deadline = time.time() + LOGIN_TIMEOUT_SECONDS
    last_open = 0.0

    while time.time() < deadline:
        try:
            has_import_map = await page.evaluate(HAS_IMPORT_MAP_JS)
        except PlaywrightError:
            # For example "Execution context was destroyed" during navigation.
            has_import_map = False

        state = login_state(page.url, has_import_map)

        if state == "ready":
            return True

        if state == "open_statements" and time.time() - last_open >= 10:
            last_open = time.time()

            try:
                await open_start_page(page)
            except PlaywrightError:
                pass

        await page.wait_for_timeout(2000)

    return False


async def fetch_list(page, api_url: str, debut: str, fin: str) -> tuple:
    """
    Returns (list reply, None), or (None, HTTP status) if the request failed.
    """
    reply = await page.evaluate(FETCH_API_JS, api_url + LIST_PATH.format(debut=debut, fin=fin))
    data = reply.get("data") if reply else None

    if not isinstance(data, dict):
        return None, reply.get("status") if reply else None

    return data, None


async def list_statements(page) -> tuple:
    """
    Reads the statement list the way the page does: the first months, then
    "Afficher plus de relevés" back to the oldest month the site keeps. Returns
    (statements, status) where status is the HTTP status of the first
    request that failed, or None.
    """
    reply = await page.evaluate(FETCH_JSON_JS, CONFIG_URL)
    config = reply.get("data") if reply else None

    if not isinstance(config, dict) or not config.get("API_URL_ASPM"):
        return [], reply.get("status") if reply else None

    api_url = config["API_URL_ASPM"]
    first_months = int(config.get("MOIS_AFFICHEE_INITIALEMENT") or "7")
    more_months = int(config.get("NOMBRE_MOIS_AFFICHER_PLUS") or "6")

    debut, fin = first_window(date.today(), first_months)
    data, status = await fetch_list(page, api_url, debut, fin)

    if data is None:
        return [], status

    rubriques = list(data.get("rubriquesMensuelles") or [])
    oldest = oldest_kept_month(fin, retention_months(data.get("infosStatiques")))

    for debut, fin in later_windows(debut, more_months, oldest):
        data, status = await fetch_list(page, api_url, debut, fin)

        if data is None:
            return extract_statements(rubriques, api_url), status

        rubriques += data.get("rubriquesMensuelles") or []

    return extract_statements(rubriques, api_url), None


async def download_statement_pdf(page, statement: dict):
    """
    Returns (PDF content, filename ameli gives it), or None if the reply is
    not a PDF.
    """
    reply = await page.evaluate(FETCH_API_JS, statement["pdf_url"])
    data = reply.get("data") if reply else None

    if not isinstance(data, dict) or "pdf" not in str(data.get("typeMime") or "").lower():
        status = reply.get("status") if reply else None
        print(f"Not a PDF reply (status {status}).")
        return None

    name = served_filename(data)

    if not name:
        print("The reply has no PDF filename, not saving.")
        return None

    return base64.b64decode(data.get("contenu") or ""), name


async def main():
    OUT_DIR.mkdir(parents=True, exist_ok=True)

    chrome_process = start_chrome_if_needed()

    async with async_playwright() as p:
        browser = None

        try:
            print(f"Connecting to Chrome at {CDP_URL}...")
            browser = await p.chromium.connect_over_cdp(CDP_URL)

            if not browser.contexts:
                raise RuntimeError("Connected to Chrome, but no browser context was found.")

            context = browser.contexts[0]

            page = None
            for candidate in context.pages:
                if is_ameli_url(candidate.url):
                    page = candidate
                    break

            if page is None:
                page = context.pages[0] if context.pages else await context.new_page()
                await open_start_page(page)

            # Our Chrome restores the previous session's tabs; keep only this one.
            # Never close tabs of a browser this script did not start.
            if chrome_process is not None:
                await close_extra_pages(context, page)

            print()
            print("Log in to ameli in the opened Chrome window if needed.")
            print("The script continues automatically once you are logged in.")

            if not await wait_for_login(page):
                print(f"Not logged in after {LOGIN_TIMEOUT_SECONDS} seconds. Run the script again and log in in the Chrome window.")
                return

            print("Logged in.")

            statements, status = await list_statements(page)

            print()
            print(f"Found {len(statements)} statements on the account.")

            if status is not None:
                print(f"Could not read the whole statement list (status {status}). Make sure you are logged in.")

            if not statements:
                return

            saved = 0
            skipped = 0
            failed = 0

            for i, statement in enumerate(statements):
                print(f"\nProcessing {i + 1}/{len(statements)}: {statement['filename']}")

                target_path = OUT_DIR / statement["filename"]

                if target_path.exists():
                    print(f"Already exists, skipping without downloading: {target_path}")
                    skipped += 1
                    continue

                try:
                    result = await download_statement_pdf(page, statement)
                except Exception as error:
                    print(f"Download error: {error}")
                    result = None

                if result is None:
                    failed += 1
                    print(f"Could not download PDF for statement {i + 1}.")
                else:
                    # ameli's own name decides, also if its spelling differs
                    # from statement_filename.
                    body, name = result
                    target_path = OUT_DIR / name

                    if name != statement["filename"]:
                        print(f"ameli names this statement {name}.")

                    if target_path.exists():
                        print(f"Already exists, not saving: {target_path}")
                        skipped += 1
                    elif save_pdf(body, target_path):
                        saved += 1
                    else:
                        failed += 1
                        print(f"Could not download PDF for statement {i + 1}.")

                await page.wait_for_timeout(REQUEST_DELAY_MS)

            print()
            print(f"Done. Saved: {saved}. Skipped: {skipped}. Failed: {failed}.")
            print(f"PDF folder: {OUT_DIR.resolve()}")
        finally:
            await close_browser(browser, chrome_process)


if __name__ == "__main__":
    asyncio.run(main())
