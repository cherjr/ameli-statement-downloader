# ameli Statement Downloader

Downloads the monthly statement PDFs ("Relevés mensuels") of your ameli
account (Assurance Maladie, "Mon compte ameli"). Statements you already have
are skipped.

The site keeps only the statements of the last months (27 at the time of
writing; the site reports the number itself). Older statements are no longer
on the site. PDFs you saved earlier stay untouched.

## Requirements

- Windows
- Python 3.9 or later
- Google Chrome
- An ameli account

## Setup (once)

1. Install the dependencies (Playwright, python-dotenv):

   ```powershell
   python -m pip install --user -r requirements.txt
   ```

   You do not need `python -m playwright install`: the script uses your
   installed Chrome.

2. Create your configuration file:

   ```powershell
   Copy-Item .env.example .env
   ```

3. Optional: in `.env`, set `OUT_DIR` to the folder for your PDFs (default
   `pdfs` in the project folder). For example:

   ```dotenv
   OUT_DIR=C:\Users\me\Documents\ameli
   ```

The script uses its own Chrome profile in `.chrome-profile` (an automation
profile), not your everyday Chrome profile. You log in to ameli in that
profile, and your normal Chrome stays untouched.

## Running

1. Run the script:

   ```powershell
   python .\download_ameli.py
   ```

2. A Chrome automation window opens on the ameli site.
3. Log in if ameli asks you to: with your social security number and
   password, or with FranceConnect. If ameli sends you a security code by
   email, enter it in the Chrome window. If a cookie banner appears, answer it
   yourself: the script never clicks it.
4. The script continues by itself once the "Relevés mensuels" page is open
   and prints `Logged in.`
5. Wait for the summary. If the script started Chrome, it closes it.

If you are not logged in within `LOGIN_TIMEOUT_SECONDS` (default 300), the
script stops.

Example summary:

```text
Found 9 statements on the account.
...
Done. Saved: 2. Skipped: 7. Failed: 0.
PDF folder: C:\Users\me\Documents\ameli
```

`Saved` = new downloads, `Skipped` = statements you already had, `Failed` =
downloads that did not work.

The script only reads the statement list and downloads PDFs. It does not
click anything on the site and does not change anything in your account.

## Output

```text
OUT_DIR\
  ReleveMensuelFevrier2025.pdf
  ReleveMensuelNovembre2025.pdf
```

Filename: the name ameli gives the statement when you click "Télécharger le
PDF" on the site: `ReleveMensuel<month><year>.pdf`, with the French month
name without accents. A month without payments has no statement.

Duplicates: before each download, the script checks if the statement's
filename already exists in `OUT_DIR` (subfolders are not searched). If it
does, the statement is skipped without downloading. Existing files are never
overwritten, renamed, or moved.

## Configuration

All settings are in `.env`. The defaults come from `.env.example`.

| Key | Default | Meaning |
| --- | --- | --- |
| `AMELI_URL` | ameli "Relevés mensuels" page | Page that Chrome opens. |
| `CDP_HOST` | `localhost` | Host for the default `CDP_URL`. |
| `CDP_PORT` | `9224` | Debug port that the automation Chrome listens on. |
| `CDP_URL` | `http://localhost:9224` | Address the script connects to. Keep it on the same port as `CDP_PORT`. |
| `OUT_DIR` | `pdfs` | Output folder. A relative path is relative to the project folder. |
| `AUTO_START_CHROME` | `true` | Start the automation Chrome if nothing listens on `CDP_URL`. With `false`, you must start Chrome with the debug port and this profile yourself. |
| `CHROME_PATH` | `C:\Program Files\Google\Chrome\Application\chrome.exe` | Path to Chrome. |
| `CHROME_USER_DATA_DIR` | `.chrome-profile` | Automation Chrome profile folder. |
| `CHROME_START_TIMEOUT_SECONDS` | `30` | Time to wait for the started Chrome to accept connections. |
| `REQUEST_DELAY_MS` | `1000` | Pause after each download. |
| `PAGE_TIMEOUT_MS` | `90000` | Time to wait for a page to load. |
| `LOGIN_TIMEOUT_SECONDS` | `300` | Time to wait for you to log in before the script stops. |

## How it works

- Connects to the automation Chrome over the Chrome DevTools Protocol (CDP).
  If a browser already listens on the debug port, the script uses it only if
  it is a Windows Chrome with this project's profile (Windows tells which
  program listens on the port). If the script started Chrome, it closes the
  extra tabs that Chrome restored from the last session.
- Waits until the "Relevés mensuels" page is open on `assure.ameli.fr`.
- Reads the statement list the way the page does: the last months first,
  then "Afficher plus de relevés" until the number of months the site keeps.
- Downloads each new statement with the page's own request (the one behind
  "Télécharger le PDF"), and saves it under ameli's filename only if the
  content starts with `%PDF`.
- Writes each file in a mode that never overwrites an existing file.

## Troubleshooting

**`Port 9224 is held by another Chrome` or `Port 9224 is already used by a non-Windows browser`.**
Another browser already listens on the debug port: the Chrome of another
downloader, or a WSL Chromium (WSL forwards its ports to Windows
`localhost`). The script does not use or close that browser. Close it, or set
a free port in `.env`, for example:

```dotenv
CDP_PORT=9228
CDP_URL=http://localhost:9228
```

Do not use 9222, 9223, 9225 or 9226: the WSL Chromium and the Monoprix, EDF
and Philharmonie downloaders use them.

**The Chrome window does not open.**
Check `CHROME_PATH`. If the automation Chrome of this project is already
open, the script prints
`Chrome DevTools already available at http://localhost:9224` and uses that
window.

**`Not logged in after 300 seconds.`**
Run again and log in in the Chrome window, or increase
`LOGIN_TIMEOUT_SECONDS`. On a slow connection, also increase
`PAGE_TIMEOUT_MS` (for example `150000`).

**`Could not read the whole statement list (status ...)`.**
The ameli session has expired although the page is still open. In the Chrome
window, reload the page (F5), log in if asked, then run again.

**`ameli names this statement ...`.**
ameli spells the month in the filename differently than the script expects.
The statement is saved under ameli's name anyway. Later runs download it
again before they skip it. Report the message so that the script can be
updated.

**Some downloads fail (`Failed` is not 0).**
Run again: existing files are skipped. If it continues, increase
`REQUEST_DELAY_MS` (for example `3000`).

**`ModuleNotFoundError`.**
Install the dependencies again (see [Setup](#setup-once)).

## Privacy

Never commit or share `.env`, `.chrome-profile`, PDFs, or logs. They contain
your ameli login session and health data. `.gitignore` excludes them.

## Development

```powershell
python -m unittest discover -s tests
```

The tests use synthetic data only. Playwright is stubbed, so they do not need
Chrome or an ameli login.
