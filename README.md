# EPIC ROCKET AI

Statistical analysis and **virtual** betting simulation for rocket (crash) multiplier games such as Epic Gift Rocket (`@epic_gift_bot` on Telegram).

> **Analysis and simulations only.** EPIC ROCKET AI never places real bets, never automates gambling transactions, never connects to wallets, and never asks for Telegram passwords, OTPs or session credentials. It has **no direct connection** to the game: rounds come from data you enter or import, or from a results feed the operator explicitly authorises. Logging in with Telegram identifies you; it does not provide game data. Historical frequencies are not guaranteed future probabilities, and no result here predicts outcomes or promises profit.

## Features

| Area | What it does |
|---|---|
| Next-round estimation | Record each completed round (multiplier, optional round ID and time). The engine scores the estimate it showed before that round, then builds a new distribution estimate for the next round, with calibrated uncertainty ranges. It compares models against baselines in walk-forward backtesting and keeps a live accuracy record. |
| Screenshot analysis (Arabic, RTL) | `/ar`: upload one or more Rocket screenshots, OCR extracts completed rounds, you review and correct them, and confirmed rounds are saved as **unverified**. The page also shows the analysis report with charts, the next-round estimate and the history. |
| Historical data | Paste multipliers, import CSV/TXT (optionally with round ID and timestamp columns), or generate clearly labelled **synthetic** demo rounds. Stored in SQLite with their source (`manual`, `csv`, `synthetic`, `feed`, `image`) and a `verified` flag. |
| Telegram account | **Log In with Telegram** (OpenID Connect + PKCE; the ID token is verified server side). Identity only. |
| Game-data source | Optional operator-authorised results feed with HMAC-verified rounds, shown separately from the Telegram account. |
| Statistical engine | Mean, median, geometric mean, standard deviation, log volatility, percentiles, distribution buckets, target hit rates with Wilson 95% intervals, break-even rates, historical EV, streak statistics, a Wald-Wolfowitz runs test and lag-1 autocorrelation (checks whether past streaks carry any evidence of dependence). |
| Virtual simulator | Fixed-percentage and fixed-amount stakes, target multiplier, max virtual loss (stop-loss), max virtual profit (take-profit), rounds. Includes a backtest over stored history, Monte Carlo with percentile bands, drawdown/ruin statistics, the Kelly fraction, and strategy comparison on identical random sequences. |
| Monte Carlo sources | **Bootstrap**: resamples your stored history. **Theoretical model**: `P(multiplier >= x) = (1 - edge) / x`, where you supply the house edge. Every result lists its assumptions. |
| Dashboard | Responsive dark UI: KPI tiles (virtual balance, stake, target, median multiplier, last run), Chart.js charts with hover tooltips and table views, simulation controls, a comparison queue, saved performance reports, a Markdown report download, and a paged round browser. |

## Installation

Requires Python 3.10+.

```bash
cd epic-rocket-ai
```

```bash
python3 -m venv .venv
```

```bash
source .venv/bin/activate
```

On Windows, run `.venv\Scripts\activate` instead.

```bash
pip install -r requirements.txt
```

## Running

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Open http://127.0.0.1:8000 for the dashboard, http://127.0.0.1:8000/ar for the Arabic screenshot-analysis page, and http://127.0.0.1:8000/docs for the interactive API docs.

The database defaults to `data/epic_rocket.db`. To use a different file, set `EPIC_ROCKET_DB`:

```bash
EPIC_ROCKET_DB=/path/to/my.db uvicorn app.main:app
```

Chart.js 4.6.2 is vendored in `app/static/vendor/` (MIT licence), so the dashboard works offline.

## Testing

```bash
python -m pytest -q
```

The 196 tests cover:

* **Cloud access protection**: every route is locked, only `/healthz` is open, wrong or malformed credentials are refused, repeated failures are rate-limited, and the app refuses to start when misconfigured.

* **Screenshot import**:
  * **real OCR** on drawn Rocket-style screenshots in `tests/fixtures/`: a clear strip, a table with IDs and timestamps, two overlapping screenshots, and chips with times only. It is checked that private text is never returned and that nothing is saved before confirmation;
  * **recorded OCR output** that reproduces incorrect readings (look-alike letters, missing decimal point, low confidence) and unreadable multipliers (`?.4x`, `1 25x`, `0.95x`, confidence 0.2);
  * duplicates by ID, within a batch and by sequence overlap, and missing round IDs;
  * user corrections, additions and deletions before saving;
  * order confirmation, timestamp checks, bad uploads and limits, a missing OCR engine, and no image data stored anywhere.

* **Log In with Telegram** against a local mock OIDC provider with a real RSA key:
  * PKCE and the authorization request, Basic-auth token exchange;
  * single-use, browser-bound state, expired state, cancelled login;
  * rejected tokens: wrong audience or issuer, expired, not yet valid, too old, missing `sub` or `id`, forged signature, unknown `kid`, `HS256` confusion, `alg: none`, token errors returned with HTTP 200;
  * configuration checks and migration of v1.1 databases.
* **Separation of account and game data**: login never connects or verifies game data.
* **The legacy widget**: off by default; when enabled, signature, expiry, replay, cookie flags, CSRF, logout, no leaked secrets, security headers.
* **Feed sync** against a local HTTP server: signed, unsigned, tampered, HTTP errors, out-of-order rounds, status states, polling without a login.
* **The rest of the project**:
  * the estimation engine: no-look-ahead checks, calibration, detection of dependence, baseline selection, live scoring, database migration;
  * the statistics, against known values;
  * staking math, stop rules and checkpoint handling;
  * model calibration against theory and Monte Carlo reproducibility;
  * CSV parsing;
  * every API endpoint, including validation errors.

## Next-round estimation engine

> **An estimation and research tool, not a prediction system.** If the game generates each round independently, as provably-fair crash games are designed to do, previous rounds cannot reliably predict the next result. The best possible estimate is then the long-run distribution, and the engine tells you when that is what it is showing.

### The cycle

1. When a round finishes, enter its final multiplier on the **Next-round estimate** tab, or `POST /api/live/round`. The round ID and finish time are optional; nothing is invented when they are missing.
2. The round is saved. Timestamps must not go backwards, and a duplicate round ID is rejected.
3. The pending estimate was stored *before* this result existed. It is now scored against the result: log loss, RPS, PIT, Brier score for 2x, and whether the result fell inside the 50/80/90% ranges.
4. The engine reruns the walk-forward backtest on all stored rounds, picks the primary model, calibrates its ranges, and stores a new pending estimate for the next round.
5. The dashboard shows the latest round, the estimated range and probabilities, the uncertainty, the live accuracy, the actual-vs-estimated chart and the model evaluation.

If the history changes between rounds (bulk add, import, deletion or a settings change), the pending estimate is **voided rather than scored**, because it no longer describes "the round after the last one".

### Models

| Model | Uses | Role |
|---|---|---|
| `historical_all` | Frequencies over all past rounds | **Baseline** and default primary |
| `theoretical` | `P(M >= x) = (1 - edge) / x`, with a house edge you set | **Baseline** (uses no data) |
| `recent_window` | Frequencies over the last N rounds | Tests "recent rounds matter" |
| `streak_conditional` | Rounds that followed the same streak state (above/below threshold, run length up to 5), shrunk toward the baseline | Tests "streaks matter" |
| `volatility_conditional` | Rounds that followed the same 20-round volatility regime (fixed cut-offs of 0.8 and 1.2 on the std of log multipliers), shrunk toward the baseline | Tests "volatility matters" |

Every model forecasts a full distribution over a 30-bin multiplier grid. Bin 0 is an atom at 1.00x (instant crash), and the top bin has a 1/x tail. The median, ranges and P(next >= x) all come from that distribution.

### Leakage controls

* **Walk-forward, expanding window.** The forecast for round *t* uses only rounds before *t*. Round *t* is added to the model only after it has been scored. The tests check this directly: changing future rounds leaves every earlier forecast unchanged, and each walk-forward forecast equals a fresh fit on the past.
* Conditional models record each round under the state that existed *before* it.
* Volatility cut-offs are fixed constants, not fitted to the data.
* Calibration at step *t* uses only PIT values from earlier steps.
* Live estimates are saved before their result is entered, which makes the live record the cleanest test.

### Model selection and uncertainty calibration

* The primary model is `historical_all` unless another model beats it on out-of-sample log loss with a paired z-score of -2.5 or lower over at least 200 evaluated rounds. The bar is strict because several models are compared.
* Ranges are recalibrated from out-of-sample PIT values. If past outcomes fell inside the nominal 80% range only 70% of the time, the range is widened until it would have covered 80%. With fewer than 50 evaluated rounds, nominal ranges are shown and labelled as such.
* The independence verdict combines the walk-forward comparison with the runs test. It reports `consistent_with_independence`, `possible_structure` (which may be chance and should be confirmed on live rounds) or `insufficient_data`.

On independent synthetic data, the baseline is kept, the verdict is "consistent with independence", and calibrated 50/80/90% ranges cover about 50/80/90% of outcomes. On data with deliberately built-in regimes, the engine detects the structure. Both cases are covered by tests.

## Deploying to the cloud

The repository includes a production `Dockerfile`, plus ready-made configurations for **Render** (`render.yaml`) and **Fly.io** (`fly.toml`). Any host that runs Docker containers works the same way.

**Access protection is mandatory in the container.**
* The image sets `EPIC_REQUIRE_ACCESS=1`, so it refuses to start until you set `EPIC_ACCESS_USER` and `EPIC_ACCESS_PASSWORD` (at least 12 characters) as secrets on your hosting platform.
* Every page, API call and the docs then ask for that user name and password.
* Only `/healthz` stays open. It returns `{"status":"ok"}` and nothing else, for the platform's health check.
* After 10 failed sign-ins in 5 minutes, a client is blocked with HTTP 429.
* Cloud platforms serve the app over HTTPS, so the password is never sent in the clear.

**Data needs a persistent disk.** The SQLite database lives at `/data/epic_rocket.db`. Without a mounted volume, all rounds are lost on every redeploy or restart. Run a single instance, because SQLite is a single-writer database.

### Render
1. Put the project in a GitHub or GitLab repository.
2. In Render, open **New → Blueprint** and choose the repository. Render reads `render.yaml`: a Docker web service with a 1 GB disk at `/data` and the `/healthz` health check.
3. Enter `EPIC_ACCESS_USER` and `EPIC_ACCESS_PASSWORD` when prompted.

Persistent disks require a paid instance type.

### Fly.io
```bash
fly launch --copy-config --no-deploy      # choose your own app name and region
fly volumes create epic_data --size 1
fly secrets set EPIC_ACCESS_USER=you EPIC_ACCESS_PASSWORD='a-long-random-password'
fly deploy
```

### Hugging Face Spaces (free)
`deploy/huggingface/` holds a Spaces-ready `Dockerfile` (uid 1000, port 7860) and a Space `README.md` with the required header.
1. On huggingface.co, open **New → Space**, choose **Docker → Blank** and **CPU basic (free)**.
2. In **Files → Add file → Upload files**, upload `README.md` and `Dockerfile` from `deploy/huggingface/`, plus `requirements.txt` and the `app/` and `database/` folders. The release also includes these as `EPIC-ROCKET-AI-HF-SPACE.zip`; extract it and upload the contents.
3. In **Settings → Variables and secrets**, add the secrets `EPIC_ACCESS_USER` and `EPIC_ACCESS_PASSWORD` (at least 12 characters), then restart the Space.
4. Open the site at its direct address, `https://<user>-<space>.hf.space/ar`. It does not display inside the Space page, because the app refuses to be framed.

Data on a free Space is temporary.

### Any Docker host (VPS, Railway, Google Cloud Run, Azure, ...)
```bash
docker build -t epic-rocket-ai .
docker run -d -p 8000:8000 -v epic-data:/data \
  -e EPIC_ACCESS_USER=you -e EPIC_ACCESS_PASSWORD='a-long-random-password' epic-rocket-ai
```
* Put an HTTPS reverse proxy (Caddy, nginx) in front of it on a VPS.
* On platforms without persistent volumes, such as plain Google Cloud Run, the database is temporary.

### Notes for a cloud deployment
* **Memory.** The image is about 600 MB, and memory peaked at about 430 MB while analysing 5 screenshots at once (measured). 512 MB works; 1 GB leaves headroom.
* **Telegram login.** If you use it, set `TELEGRAM_REDIRECT_URI` to `https://<your-domain>/api/telegram/oidc/callback` and register that URL in @BotFather.
* **Secrets.** Never commit a `.env` file, and keep every secret in the platform's secret store.

## Screenshot analysis (Arabic interface)

Open **http://127.0.0.1:8000/ar**, or use the "العربية · تحليل لقطات الشاشة" link on the main dashboard. This is a right-to-left Arabic page for turning Epic Gift Rocket screenshots into reviewed round data. It works in five steps:

1. **Upload.** Choose or drag in up to 10 screenshots (PNG, JPEG or WEBP; 10 MB each, 40 MB in total). Previews appear before anything is analysed. Arrange them **from oldest to newest** with the arrows.
2. **OCR draft.** "تحليل الصور" sends the images to this server's OCR engine. Nothing is saved at this step.
3. **Review.** Every detected round appears in an editable table next to the screenshot, with a box drawn around each number that was read. You can correct, add, delete, exclude or re-order rows. You must state whether each screenshot lists rounds **newest-first or oldest-first**, and you can set the time zone of the visible clock times.
4. **Confirm.** Only the rows you selected are saved, after the server has validated them again. They are stored with source `image` and are **always UNVERIFIED**.
5. **Report.** The page shows the analysis of all stored rounds (or one source):
   * average, median, standard deviation, log volatility and percentiles;
   * the distribution chart;
   * the historical share of rounds that reached each multiplier, with 95% Wilson intervals;
   * the most recent rounds;
   * streaks, the runs test and lag-1 autocorrelation;
   * the **next-round statistical estimate**: median, 50/80/90% ranges and P(≥ x), with the backtest verdict on whether earlier rounds carry any information;
   * the round history and a list of limitations.

### How values are read, and never invented

* **OCR engine.** RapidOCR (ONNX Runtime) runs on the server, and its models are included in the pip package. Images are decoded in memory with a decompression-bomb limit and are **never written to disk or stored**. Only each file's SHA-256 is kept, so that re-uploading the same screenshot is detected.
* **What counts as a multiplier.** Only text with an explicit `x` marker is read as a multiplier: `2.37x`, `x2.37`, `2.37×` or `2,37x`. Balances, bets, usernames and all other text are ignored and **never returned** to the browser.
* **Round IDs and times.** Round IDs (`#184201`, `Round 184201`, …), dates (`2026-12-04`, `04.12.2026`, unambiguous `dd/mm/yyyy`) and times are attached to a multiplier only when the layout makes the link unambiguous: the same table row, or text directly above or below a chip. Anything that cannot be attached is left empty. **No ID, date or time is ever made up.** A time without a date is not stored as a timestamp unless you add the date.
* **Flags.** Every guess is shown as a flag. A row with a flag cannot be saved until you correct it or tick "تم التحقق" (checked) after comparing it with the screenshot.

| Flag | Meaning | Value kept? |
|---|---|---|
| `unreadable` | Characters could not be read, or OCR confidence < 0.40 | No (shown only as a suggestion) |
| `ambiguous_separator` | `1 25x`: could be 1.25 or 125 | No; both offered as suggestions |
| `below_one` / `above_max` | Impossible value | No |
| `low_confidence` | OCR confidence < 0.65 | Yes, must be checked |
| `ocr_chars_corrected` | Look-alike letters converted (`O`→0, `l`→1, …) | Yes, must be checked |
| `no_decimal_point` | `125x` (1.25 offered as a suggestion) | Yes, must be checked |
| `unusual_precision` | More than two decimals | Yes, must be checked |
| `merged_text` | Round ID and time were read as one string | Yes, must be checked |
| `ambiguous_date` | `03/04/2026`: day/month or month/day | No; both offered |
| `possibly_live_round` | Much taller than the other multipliers, so probably the round in flight | Yes, but **excluded by default** |

### Duplicates

* **Round ID already stored**: blocked.
* **Round ID repeated within the batch**: blocked.
* **Overlapping screenshots without IDs**: three or more values at the start of a screenshot that repeat the end of the previous screenshot are flagged as possible duplicates.
* **Repeat of stored rounds without IDs**: a batch whose first three or more values repeat the most recently stored rounds is flagged the same way.
* **The same screenshot uploaded again**: detected by its hash.

You resolve a possible duplicate by excluding it, or by ticking "checked" if the rounds really are new.

### Why image rounds are never "verified"

A screenshot cannot show where a number came from, or that it was not altered. Rounds from screenshots therefore always carry `verified = 0`, exactly like manual and CSV rounds. Only an operator-authorised, HMAC-signed feed produces verified rounds. When exactly one round is confirmed, it goes through the live cycle and the pending estimate is scored against it. Larger batches are added as history, and a fresh estimate is built.

Screenshot endpoints (`/api/images`):

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/images/status` | Whether an OCR engine is available, and the upload limits |
| POST | `/api/images/analyze` | `{"images":[{"name","data": base64 or data URL}]}` → per-image draft (items, flags, boxes). Saves nothing |
| POST | `/api/images/review` | Validates the reviewed rows (chronological order): flags, duplicates, timestamps, order confirmation |
| POST | `/api/images/confirm` | Same validation, then saves the selected rows as `image`, unverified. Returns HTTP 422 with the report if anything is unresolved |
| GET | `/api/images/imports` | Import history (counts only; no images or hashes are returned) |

If `rapidocr-onnxruntime` is not installed, `/api/images/analyze` answers HTTP 503 with an explanation. The rest of the page, including manual rows, keeps working.

## Integration status at a glance

EPIC ROCKET AI keeps two things strictly apart:

* **Telegram account** (identity): *who you are*. The dashboard shows it as "Telegram account: logged in / not logged in".
* **Game-data source** (Rocket results): *where round results come from*. The dashboard shows it as "Game data: none / no data yet / verified feed / …".

Logging in with Telegram never connects game data, never synchronises anything and never marks a result as verified.

### What currently works

| Capability | Status |
|---|---|
| Statistical analysis, virtual simulator, strategy comparison, reports | Works with any stored rounds |
| Next-round estimation engine (walk-forward backtest, baselines, calibrated ranges, live scoring) | Works with any stored rounds |
| Manual round entry, CSV/TXT import, `POST /api/live/round` | Works. Rounds are stored as **unverified** |
| **Log In with Telegram** (OpenID Connect + PKCE, ID token verified against Telegram's published keys) | Implemented and tested end to end against a local mock of Telegram's OIDC provider. It works against Telegram once you register your own bot (see configuration) |
| Server-side sessions, CSRF protection, logout, "delete my profile" | Works |
| Mini App links (`https://t.me/epic_gift_bot/app`) and the access findings | Works. Information only; nothing is read from the Mini App |
| Sync from an authorised results feed, with HMAC verification, manual or polled | Implemented and tested against a local signed feed. It needs an operator-provided feed (next table) |

### What requires operator authorization

| Item | Why | Who provides it |
|---|---|---|
| A results feed (`EPIC_FEED_URL`, `EPIC_FEED_TOKEN`) | Epic Gift publishes no API or feed for Rocket results. Automatic results are only possible from an export/API the operator **permits** you to use | The game operator (Epic Gift) |
| The feed signing secret (`EPIC_FEED_HMAC_SECRET`) | Without a signature, the source and integrity of a feed response cannot be established, so rounds stay **unverified** | The operator, shared with you over a secure channel |
| Your own Telegram bot's OIDC client (`TELEGRAM_CLIENT_ID`, `TELEGRAM_CLIENT_SECRET`) | Telegram login requires a bot you control, registered with BotFather. @epic_gift_bot cannot be used: its credentials belong to Epic Gift | You (the person running this server) |

### What remains unavailable

* **Automatic access to Epic Gift Rocket results.** No public API, export or feed exists (searched December 2026: the official bot, channel @epic_gift_official, support @epic_gift_support, Mini App directories). Until the operator authorises a feed, the game-data status reads **"No game-data source"**.
* **Data inside the Epic Gift Mini App.** The Mini App receives Telegram's signed launch data (`initData`) only on Epic Gift's own page. Its backend calls are an undocumented, private interface. Calling them from outside would bypass the Mini App's security model, so this project does not do it.
* **Game history through Telegram login.** An ID token contains your public profile (ID, name, username, photo) and nothing else. It gives no access to chats, to @epic_gift_bot or to Mini App data.
* **A separate Telegram user client (MTProto).** It is not implemented. It would need your own `api_id`/`api_hash` and a phone-number login with a code that you type into that client on your own machine. Its session file grants full account access, so it would have to stay **local on your device and encrypted at rest**, would never be uploaded to this server, and would need your explicit consent and Epic Gift's permission. Even then it would not reach Rocket results, because they live inside the Mini App web page, not in bot messages.
* **Checking results against the game.** EPIC ROCKET AI cannot check manual or CSV results against the game. If the game publishes provably-fair seeds, checking them is outside this tool's scope.

## How Telegram authentication works

### Primary method: Log In with Telegram (OpenID Connect)

Telegram documents its current login at <https://core.telegram.org/bots/telegram-login> as **"Log In with Telegram"**, a standard OpenID Connect authorization-code flow. EPIC ROCKET AI implements it server side in `app/telegram_integration/oidc.py`:

1. **Log in with Telegram** links to `GET /api/telegram/login`. The server creates a random `state` and a PKCE `code_verifier` and stores them (state as a hash) for 10 minutes. A short-lived `HttpOnly` cookie binds the attempt to this browser. The browser is redirected to `https://oauth.telegram.org/auth` with `response_type=code`, `client_id`, `redirect_uri`, `scope=openid profile`, `state`, `code_challenge` (S256) and `code_challenge_method=S256`.
2. You confirm the login **inside Telegram**. This site never sees a password or a login code (OTP), and never asks for one.
3. Telegram redirects to `GET /api/telegram/oidc/callback?code=…&state=…`. The state must be known, unexpired, unused and bound to the same browser. It is deleted on first use.
4. The server exchanges the code at `https://oauth.telegram.org/token` (HTTP Basic `client_id:client_secret`; body `code`, `code_verifier`, `grant_type=authorization_code`, `redirect_uri`). Telegram may report errors with HTTP 200 and an `error` field; these are treated as failures.
5. The returned **ID token (JWT)** is verified with Telegram's public keys from `https://oauth.telegram.org/.well-known/jwks.json` (cached for one hour). The checks are:
   * the signature, using only the algorithm configured in `TELEGRAM_ID_TOKEN_ALG` (default `RS256`), so `none` or `HS256` tokens are rejected;
   * `iss == https://oauth.telegram.org` and `aud == TELEGRAM_CLIENT_ID`;
   * `exp`, `iat` and `nbf`, with 60 s leeway, and `iat` no older than 10 minutes;
   * `sub` and the numeric Telegram `id` are present.
6. Only the verified claims (`sub`, `id`, `name`, `preferred_username`, `picture`; HTTPS pictures only) are stored, and a server-side session starts.

The client secret, the authorization code and the tokens never reach the browser. Login errors redirect with a fixed code (`bad_state`, `bad_id_token`, `token_exchange_failed`, `access_denied`, …), so nothing you submit is echoed back.

### Sessions, logout and privacy

* The browser receives a random 256-bit token in an `HttpOnly; SameSite=Lax; Secure` cookie that page scripts cannot read. The database stores only SHA-256 of that token.
* State-changing account requests need a per-session `X-CSRF-Token` header.
* **Log out** revokes the session and clears the cookie. Ticking "delete my stored profile" also removes the stored profile and every session of that account.
* **Never stored:** Telegram passwords, login codes (OTP), phone numbers, Telegram client sessions, ID or access tokens. The `telegram_users` table holds only the Telegram ID, name, username, photo URL, OIDC `sub` and timestamps.
* The page is served with a Content-Security-Policy that loads no third-party script and allows no frames (the OIDC login is a top-level redirect). It also sends `X-Frame-Options: DENY`, `nosniff` and `Referrer-Policy: no-referrer`.

### Legacy Telegram Login Widget (off by default)

The previous implementation used the JavaScript Login Widget (`telegram-widget.js`, verified with `HMAC-SHA256(SHA256(bot_token), data_check_string)`). The current support status was reviewed:

* Telegram's login page now documents the OpenID Connect flow above.
* BotFather offers to switch a bot's login from the old widget to it.
* Third-party sources describe the widget as legacy.

Telegram's own site could not be reached from the build environment, so the exact deprecation status could not be confirmed. The widget was therefore **not finalised as the login method**. It remains only as an opt-in fallback that is used when `TELEGRAM_LEGACY_WIDGET=1` is set **and** OpenID Connect is not configured. While it is not active, its callback answers `legacy_disabled` and the CSP does not allow Telegram's script.

## How game results are collected and verified

| Source | How it arrives | Stored as | Verified? |
|---|---|---|---|
| Manual entry | Dashboard, one round at a time | `manual` | No |
| Screenshots (OCR + your review) | `/ar` page, `POST /api/images/confirm` | `image` | No (a screenshot cannot prove source or integrity) |
| CSV/TXT import | Dashboard file import | `csv` | No |
| Integration you are authorised to use | `POST /api/live/round` | `manual` | No |
| Synthetic demo rounds | Generated, labelled everywhere | `synthetic` | No (never real data) |
| Operator-authorised feed | `EPIC_FEED_URL`, "Sync now" or polling | `feed` | **Only if the response's HMAC signature is valid** |

**Verification rule.** A round is marked `verified` only when it came from the configured feed **and** the response carried `X-Feed-Signature: sha256=<hex HMAC-SHA256(EPIC_FEED_HMAC_SECRET, raw body)>`, compared in constant time. That signature establishes:

* **source**: the response was produced by a holder of the operator's secret;
* **integrity**: the response was not altered in transit.

If a secret is configured and a response has no signature or a wrong one, the **whole response is rejected** and nothing is stored. An unsigned feed (no secret configured) stores rounds as **unverified**. Being logged in with Telegram has no effect on verification. The strength of this guarantee depends on the operator keeping the secret private.

**Feed format** (EPIC ROCKET AI v1): the client sends `GET EPIC_FEED_URL` with `Authorization: Bearer EPIC_FEED_TOKEN` and expects

```json
{"rounds": [{"round_id": "123456", "multiplier": 2.37, "played_at": "2026-12-04T18:30:00Z"}]}
```

**Checks.** HTTPS is required, responses are limited to 5 MB, and every row is validated (round ID, multiplier from 1 to 1,000,000, timestamp). Duplicate round IDs and rounds older than the newest stored round are skipped.

**Into the estimation engine.** Each new round follows the same path as manual entry: it is stored, the pending estimate is scored against it, and a new estimate is built. If one sync brings more than 20 new rounds, all but the newest are imported as history first.

**Game-data statuses** (`GET /api/game-data/status`). The dashboard says data is being received only in the two `receiving_*` states:

| State | Meaning |
|---|---|
| `not_available` | No feed configured, so no game-data source |
| `awaiting_data` | A feed is configured but has not delivered any rounds yet |
| `error` | The last sync failed (rejected signature, HTTP error, invalid data). Nothing is being received |
| `stale` | The feed delivered rounds before, but not within the last max(3 × poll interval, 15 min) |
| `receiving_unverified` | Rounds are arriving from an unsigned feed |
| `receiving_verified` | Rounds are arriving with valid signatures |

**When sync runs.** Sync is manual ("Sync now") or automatic every `EPIC_FEED_POLL_SECONDS`. It does not depend on a Telegram login. `POST /api/game-data/sync` requires the header `X-Epic-Action: sync`, which other websites cannot send without a CORS preflight that this server never approves. Every run is logged in the sync history.

```bash
curl -X POST http://127.0.0.1:8000/api/live/round -H "Content-Type: application/json" -d '{"multiplier": 2.37, "round_id": "123456", "played_at": "2026-12-04T18:30:00Z"}'
```

## How to configure and run the complete project

1. **Install** (Python 3.10+). See [Installation](#installation): create a virtualenv and run `pip install -r requirements.txt`.
2. **Configure.** Copy the template, then edit `.env`. Every setting is optional; without any, the analysis, simulator and estimation engine work with manual/CSV data, and Telegram and the game-data source show "not configured".

```bash
cp .env.example .env
```

3. **Optional: Log In with Telegram.**
   1. Create your own bot with @BotFather (`/newbot`). Do not use @epic_gift_bot.
   2. In BotFather open **Bot Settings → Login Widget**. Add your callback URL to the allowed URLs, for example `https://rocket.example.com/api/telegram/oidc/callback`, and copy the **Client ID** (the bot's numeric ID) and the **Client Secret**. The Client Secret is different from the bot token.
   3. In `.env`, set `TELEGRAM_CLIENT_ID`, `TELEGRAM_CLIENT_SECRET` and `TELEGRAM_REDIRECT_URI` (exactly the URL registered in BotFather). If you selected a signing algorithm other than RS256 in BotFather, also set `TELEGRAM_ID_TOKEN_ALG`. Telegram may refuse non-HTTPS or `localhost` redirect URLs, so for local testing use an HTTPS tunnel to your machine.
4. **Optional: an authorised results feed.** Only if the operator gives you one: set `EPIC_FEED_URL`, `EPIC_FEED_TOKEN`, `EPIC_FEED_HMAC_SECRET` and optionally `EPIC_FEED_POLL_SECONDS`.
5. **Load the environment and start the server:**

```bash
set -a; source .env; set +a
```

```bash
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

6. **Open the dashboard** at http://127.0.0.1:8000. In production, put it behind an HTTPS reverse proxy and keep `EPIC_COOKIE_SECURE=1`. The dashboard has no user accounts of its own, so do not expose it to the public internet without access control at the proxy.
7. **Verify** the installation with `python -m pytest -q` (see [Testing](#testing)).

Environment variables:

| Variable | Default | Purpose |
|---|---|---|
| `TELEGRAM_CLIENT_ID` | – | Your bot's numeric ID (OIDC client ID) |
| `TELEGRAM_CLIENT_SECRET` | – | OIDC client secret from BotFather (**secret**) |
| `TELEGRAM_REDIRECT_URI` | – | `https://<host>/api/telegram/oidc/callback`, registered in BotFather |
| `TELEGRAM_ID_TOKEN_ALG` | `RS256` | ID-token algorithm selected in BotFather (`RS256`, `ES256`, `ES256K`, `EdDSA`) |
| `TELEGRAM_LEGACY_WIDGET` | `0` | `1` enables the legacy widget fallback (used only if OIDC is not configured) |
| `TELEGRAM_BOT_TOKEN`, `TELEGRAM_BOT_USERNAME` | – | Legacy widget only (**the token is a secret**) |
| `TELEGRAM_AUTH_MAX_AGE` | `86400` | Legacy widget only: maximum age of a widget login |
| `EPIC_SESSION_TTL` | `604800` | Session lifetime in seconds |
| `EPIC_COOKIE_SECURE` | `1` | Set `0` only for plain-HTTP development on a host other than localhost |
| `EPIC_FEED_URL`, `EPIC_FEED_TOKEN` | – | Operator-authorised feed and its bearer token (**the token is a secret**) |
| `EPIC_FEED_HMAC_SECRET` | – | Feed signing secret (**secret**). Required for `verified` |
| `EPIC_FEED_POLL_SECONDS` | `0` | `0` = manual sync only, otherwise ≥ 15 |
| `EPIC_FEED_TIMEOUT` | `10` | Feed request timeout in seconds |
| `EPIC_ROCKET_DB` | `data/epic_rocket.db` | SQLite database path |

Secrets are read only from the environment. They are never written to the database, never sent to the browser and never included in API responses. `.env` is git-ignored and is not part of the release archive.

Account endpoints (`/api/telegram`):

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/telegram/login` | Start Log In with Telegram (redirects to oauth.telegram.org) |
| GET | `/api/telegram/oidc/callback` | OIDC redirect target (checks state, exchanges code, verifies the ID token, starts the session) |
| GET | `/api/telegram/callback` | Legacy widget redirect target (only when enabled) |
| GET | `/api/telegram/status` | Login configuration, account, Mini App findings (`account_grants_game_data` is always `false`) |
| POST | `/api/telegram/disconnect` | Log out (`{"forget_profile": true}` also deletes stored data); needs `X-CSRF-Token` |

Game-data endpoints (`/api/game-data`):

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/game-data/status` | Game-data state (see the table above), counts, last runs |
| POST | `/api/game-data/sync` | Sync now from the authorised feed; needs `X-Epic-Action: sync` |
| GET | `/api/game-data/runs` | Sync history |

## Getting historical data

EPIC ROCKET AI does not scrape or connect to `@epic_gift_bot`. Record the round results you observe and either:

* paste them into **Historical data** (oldest first, separated by spaces, commas or new lines; `2.45x` is accepted), or
* import a CSV/TXT file: one value per line, or a header row with a column named `multiplier`, `crash`, `result`, `coefficient`, `x` or `value`. Optional columns are `round_id` (or `round`, `id`, `game_id`) and `played_at` (or `timestamp`, `time`, `date`), which accepts ISO-8601 or Unix seconds/milliseconds; naive times are read as UTC. If every row has a timestamp, rows are sorted by it. Semicolon-separated files with decimal commas (`2,35`) work too. If any row is invalid, or a round ID is already stored, nothing is imported and the error names the problem.

Synthetic rounds are for trying the tool out. They are marked everywhere, a warning banner appears while they are stored, the analysis can filter by source, and **Remove synthetic** deletes them.

## Configuration

| Setting | Range | Meaning |
|---|---|---|
| Starting virtual balance | > 0 | Paper bankroll |
| Stake mode | percent / fixed | Percentage of the current balance, or a fixed amount |
| Stake percentage | 1 to 50% | Used in percent mode |
| Target multiplier | 1.01 to 1000 | Virtual cash-out point; a round wins if its multiplier is at least the target |
| Max virtual loss | optional, up to the starting balance | Stop when the balance falls to `start - max_loss` |
| Max virtual profit | optional | Stop when the balance reaches `start + max_profit` |
| Rounds | 1 to 100,000 | Rounds per path |
| Simulations | 1 to 5,000 | Monte Carlo paths (simulations x rounds is capped at 2,000,000 per request) |
| Seed | optional | Makes a Monte Carlo run reproducible |

**Save settings** stores the configuration in SQLite. The comparison queue is kept in the browser.

## Simulation rules and assumptions

* A stake `s` at target `t` wins `s * (t - 1)` when the round's multiplier is at least `t`, and otherwise loses `s`.
* A percentage stake is recalculated from the current balance every round. A path is marked *bankrupt* when the stake would fall below 0.01. In fixed mode the path stops (*insufficient balance*) when the balance cannot cover the stake.
* Stop-loss and take-profit are checked after each round, so the final balance can overshoot the limit by up to one stake.
* Every Monte Carlo round is treated as independent.
* Under the theoretical model, every bet has an expected value of `-edge` per unit staked, whatever target you choose. No staking rule turns a negative-EV bet into a positive one; the strategy only changes the spread of outcomes and the risk of ruin.
* Bootstrap assumes the future looks like your sample. Small samples, and rare high multipliers in particular, make that uncertain.
* The backtest replays your stored history in order: one path, which says nothing certain about the next sequence.

## API overview

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/health` | Status and round counts |
| GET/POST | `/api/rounds` | List (paged) / add multipliers |
| POST | `/api/rounds/import-csv` | Import CSV text `{ "text": "..." }` |
| POST | `/api/rounds/synthetic` | Generate labelled synthetic rounds |
| DELETE | `/api/rounds/{id}` / `/api/rounds?confirm=true[&source=...]` | Delete rounds |
| GET | `/api/analysis?threshold=&window=&source=` | Full statistical analysis |
| POST | `/api/live/round` | Record a completed round, score the pending estimate, return the next estimate |
| GET | `/api/estimate/current` | Current pending estimate (`available: false` when there is not enough data) |
| POST | `/api/estimate/refresh` | Rebuild the estimate (voids the pending one) |
| GET | `/api/estimate/history` | Scored estimates: actual vs estimated |
| GET | `/api/estimate/evaluation` | Live accuracy summary per model |
| GET | `/api/estimate/backtest` | Walk-forward evaluation, baselines, calibration, verdict |
| GET/PUT | `/api/estimate/config` | Engine settings (house edge, windows, threshold, synthetic in/out) |
| DELETE | `/api/estimate/records?confirm=true` | Delete the estimate record (keeps rounds) |
| GET | `/api/data-source` | Data-source notice and whether authorised game data is being received |
| | `/api/telegram/*`, `/api/game-data/*` | See [How to configure and run](#how-to-configure-and-run-the-complete-project) |
| | `/api/images/*` | See [Screenshot analysis](#screenshot-analysis-arabic-interface) |
| GET | `/api/report.md` | Markdown statistical report |
| GET/PUT | `/api/settings` | Saved configuration |
| POST | `/api/simulate/backtest` | Replay over stored history |
| POST | `/api/simulate/monte-carlo` | Monte Carlo simulation |
| POST | `/api/simulate/compare` | Compare 2 to 6 strategies on identical sequences |
| GET/DELETE | `/api/runs`, `/api/runs/{id}` | Saved performance reports |

Invalid input returns HTTP 422 (schema) or 400 (business rule), with a readable `detail` message.

## Project layout

```
app/
  main.py         FastAPI app and routes
  analysis.py     statistical engine
  estimator.py    next-round estimation engine (models, walk-forward, calibration, scoring)
  telegram_integration/
    config.py     settings from environment variables
    oidc.py       Log In with Telegram (OpenID Connect + PKCE, JWKS ID-token verification)
    auth.py       legacy Login Widget signature verification (opt-in fallback)
    sessions.py   server-side sessions, CSRF, replay protection
    miniapp.py    Mini App links and data-access findings
    feed.py       authorised results-feed client (HMAC verification)
    sync.py       synchronisation service + optional poller
    routes.py     /api/telegram/* (account) and /api/game-data/* (results source) endpoints
  image_import/
    ocr.py        safe in-memory image decoding + pluggable OCR engine (RapidOCR)
    extract.py    OCR text -> round candidates with explicit uncertainty flags (nothing invented)
    review.py     server-side validation: flags, duplicates, timestamps, order
    routes.py     /api/images/* endpoints
  access.py       optional HTTP Basic access protection for public deployments (env-configured)
  simulator.py    virtual simulation engine
  models.py       request validation (Pydantic)
  csv_import.py   CSV/TXT parser
  db.py           SQLite persistence
  static/         dashboard (index.html, English) and ar.html/ar.js/ar.css (Arabic RTL screenshot analysis), vendored Chart.js
database/
  schema.sql      reference copy of the SQLite schema (the app creates and migrates the database itself)
data/             created at first start; holds the SQLite database (not shipped, git-ignored)
tests/            pytest suite (test_oidc.py: local mock Telegram OIDC provider; test_images.py: OCR import)
  fixtures/       drawn Rocket-style test screenshots + make_fixtures.py (not real Epic Gift screenshots)
.env.example      configuration template (no secrets)
Dockerfile        production container (non-root, /data volume, access protection required)
.dockerignore     keeps .env, databases, caches and tests out of the image
render.yaml       Render Blueprint (Docker web service + persistent disk)
fly.toml          Fly.io configuration (volume + /healthz check)
deploy/huggingface/  Hugging Face Spaces Dockerfile + Space README (upload-ready)
```

## Dependency note

FastAPI 0.160+ imports `opentelemetry-api`, and `opentelemetry-api` 1.46 changed `get_logger()` in a way that breaks every request on those FastAPI releases. `requirements.txt` therefore pins `opentelemetry-api<1.46`.

`rapidocr-onnxruntime` (with `onnxruntime`, `numpy` and its bundled OCR models, about 15 MB) and `Pillow` power the screenshot import. Wheels exist for Windows, macOS and Linux on current Python versions.

`PyJWT[crypto]` (with `cryptography`) verifies the signature of Telegram's ID tokens (RS256, ES256, ES256K and EdDSA).
