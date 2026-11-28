# AGENTS.md

## Project boundaries

This is a Windows Python/PowerShell browser workflow. `README.md` is the
operator source of truth.

- Project-scoped Python development and validation commands are allowed.
  Do not replace normal shell inspection or file editing with ad hoc Python.
- Treat the ameli account, the social security number (NIR), names,
  beneficiaries, addresses, amounts, all health and care details in the
  statements, cookies, session tokens, CSRF values, browser profile, `.env`,
  PDFs, page captures, API replies, and logs as sensitive. Never print, commit,
  or expose them. Redact page captures before reading them, and never print
  PDF contents.
- The ameli account is read-only: only navigation and statement downloads.
  Never change settings, consent (including the cookie banner), notification,
  or paper-statement preferences. Never send messages, request attestations or
  cards, or submit any form other than the operator's own login.
- The dedicated automation profile is an intentional project exception to the
  normal-profile browser default. Do not substitute the user's everyday Chrome
  profile or the WSL Chromium.
- The CDP port comes from `.env` (`CDP_PORT`, `CDP_URL`; default 9224). Keep
  both checks before attaching to a browser already on that port: its
  `/json/version` User-Agent must contain "Windows" (WSL forwards the WSL
  Chromium port 9222 to Windows `localhost`), and the Windows process that
  listens on the port must have `--user-data-dir=<CHROME_USER_DATA_DIR>`.
  Chrome does not write `DevToolsActivePort` for a fixed debug port, so that
  file cannot identify the profile. Never attach to or kill a foreign Chrome.
- Run or verify the real download workflow in its documented Windows/PowerShell
  environment. Do not assume a Linux browser session proves Windows behavior.
- Inspect the live "Relevés mensuels" page and its requests
  (`/compte/aspmx/json/var.env.json`, `<API_URL_ASPM>/releves-mensuels/home`,
  `<API_URL_ASPM>/releves-mensuels/pdf/<identifiant>`, the page's
  `fetchWithErrorHandling` from `@cnam/asds_x`) before changing endpoints,
  parameters, selectors, or timing assumptions.
- Filenames are ameli's own `nomAffichage` (`ReleveMensuel<Mois><YYYY>.pdf`,
  month without accents). The operator's archive uses these names. Preserve
  duplicate skipping by exact filename in `OUT_DIR`. Never overwrite, delete,
  rename, or move existing PDFs in `OUT_DIR`.
- Stop only the dedicated automation Chrome instance started by this project;
  never kill unrelated user browsers.
- Tests use synthetic data only. Never put real names, social security
  numbers, addresses, amounts, care details, or statement identifiers in code,
  tests, or docs.
- The test entry point is `python -m unittest discover -s tests`.
- Do not commit, push, publish, or perform account/browser mutations outside the
  explicitly requested workflow.
