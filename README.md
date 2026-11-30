# heyeddie.ai referral account creator (Telegram bot)

Automates the whole Eddie AI referral loop from Telegram: disposable inbox → email-code signup through a referral link → first import. Designed HTML cards, live updating progress panels, inline buttons, and parallel workers.

## Research findings (verified live)

### Product and referral rules

Eddie AI (`app.heyeddie.ai`, Press Play Labs, Inc.) is an AI video editor with a credit-based plan.

| Item | Value |
|---|---|
| Welcome credits for a new account | 500 |
| Referrer reward | 250 credits |
| Friend reward | 250 credits |
| Maximum rewarded referrals per account | 10 |
| Reward trigger | Friend's **first import completes** — signup alone earns nothing |
| Deadline | Friend must finish first import within 30 days of signup |
| Eligible accounts | Brand-new email addresses only; `name+1@` variants count as the same person |
| Link requirement | Invite link must be opened in a **browser** before signup; desktop-app signup without that does not count |
| Self-referral | Not allowed, including a second account of your own |
| Creator invite overlap | If the friend also used a creator invite link, they get the creator bonus instead of the 250 extra; the referrer still gets 250 |
| Credit behaviour | Referral credits are normal credits, marked `Referral bonus` / `Referral welcome` in history; they stay after cancelling a paid plan |

Source pages: `heyeddie.ai/help/refer-a-friend`, `heyeddie.ai/help/how-credits-work`, `heyeddie.ai/help/affiliate-program`.

Import cost is 250 credits/hour of source footage, billed in 15-minute blocks with a 63-credit minimum. The sample clip is ~59 seconds, so the first import is well inside the 500 free credits. Credit grants and bonus eligibility are decided by Eddie's backend.

### Invite link forms

- Personal referral link comes from `https://app.heyeddie.ai/refer` (`GET /api/user-referrals/me` returns `link`, `creditsPerReferral`, `friendCredits`, `maxAwards`).
- The app shows the invite with `?ref=1` and calls `GET /api/user-referrals/inviter` to display "X invited you".
- Creator/promo invites use `https://app.heyeddie.ai/invite/<slug>`, which turns into a sign-in callback of `/new?invite=<slug>&utm_source=...`.

The bot accepts any of these forms and normalizes them into the right post-signin callback URL.

### Authentication flow (WorkOS AuthKit, discovered from Eddie's own JS)

1. `GET /api/auth/csrf` → `csrfToken`, with cookies retained.
2. `POST /api/auth/native/start` with `{"email": "..."}` → `{"ok": true}`; WorkOS emails a six-digit code.
3. Read the code from the disposable inbox (sender `access@workos-mail.com`, subject `Sign up for Eddie AI`, body `Your one-time code is: ######`, 10-minute expiry).
4. `POST /api/auth/callback/workos-magic` as form data with `csrfToken`, `email`, `code`, `callbackUrl`, `json=true`, `redirect=false` → session cookie.
5. `GET /api/auth/session` confirms the signed-in user.
6. Load the callback URL (`/new?invite=…` or `/new?ref=1`) so attribution is registered.

### First-import flow (HTTP endpoints used by the web app)

1. `POST /api/imports` — register the pending import row.
2. `POST /api/ingest/projects/start` — create the import project.
3. `POST /api/ingest/uploads/initiate-multipart-upload` — get a presigned S3 URL.
4. `PUT` the WAV to that URL; keep the `ETag`.
5. `POST /api/ingest/uploads/finish-multipart-upload` — get the `s3_uri`.
6. `POST /api/ingest/projects/file-ingest` — hand the file to Eddie.
7. `PATCH /api/imports` with `stage: web:uploads_done`.
8. Poll `/api/imports` and `/api/projects` until the project is created.

Eddie rejects audio with no speech (`Eddie found no speech in your audio`), so the bot ships a 59-second Windows-SAPI-generated spoken WAV at `assets/sample_speech.wav`.

### Critical: per-domain welcome-credit cap

Eddie limits free welcome credits **per email domain**. Once a domain's cap is reached, a new account can sign in and import but keeps a 0 balance:

```json
"grantNotice": {
  "reason": "domain_cap",
  "message": "Free welcome credits are limited for your organisation, so yours are on hold..."
}
```

No referral credit is awarded for such an account. `euploading.com` (mail.tm's only domain) is capped. Boomlify issues addresses across a large rotating domain pool; a fresh domain returns 500 welcome credits, and after the first import the balance becomes **687** (500 − 63 import + 250 referral welcome) — confirming the referral was counted.

Because a capped domain can only ever pay out once, every provider is expected to hand out **fresh domains**. The pool tracks capped domains and asks each provider to avoid them.

The bot checks `/api/credits/workspaces` right after signup. A 0 balance or `domain_cap` marks that domain as capped and the worker retries with a new inbox/domain, up to `DOMAIN_RETRIES` (default 8). Only credited accounts are imported.

### Disposable mail and parallelism

`providers.py` exposes four keyless providers, all verified live against a real Eddie sign-up:

| Provider | Domains | Notes |
|---|---|---|
| **boomlify** | large rotating pool (.store, .site, .edu.rs, …) | instant creation, fresh domain per inbox — the workhorse |
| **grabmail** | grabmail.io, mixozia.com, linqmail.com | fast, code arrives in the message preview; the service is flaky, so every domain is tried and outages are parked automatically |
| **tsukaisute** | postmarkbox.uk | serves `verification_code` directly |
| **guerrillamail** | guerrillamailblock.com | implemented but not rotated in — Eddie already caps that domain, so accounts made with it get 0 credits |

mail.tm is still importable but no longer part of the rotation: it now serves only the capped `euploading.com` domain and rate-limits account creation to one inbox per minute per IP.

The pool round-robins over the healthy providers so every one of them gets used, skips domains already known to be capped, and parks a provider that keeps failing. Boomlify occupies two slots in the rotation because it is the only provider that hands out a fresh domain for every inbox — and Eddie pays the welcome credits per domain.

`pool.py` keeps ready inboxes and tracks capped domains. A batch launches all account workers together — signup, OTP handling, credit check, and import run concurrently for 2–3 accounts.

## Setup

```bat
pip install -r requirements.txt
copy .env.example .env
```

Edit `.env`:

- `BOT_TOKEN` — token from @BotFather.
- `REFERRAL_LINK` — your link from `app.heyeddie.ai/refer`, or set it later with `/setlink`.
- `ALLOWED_USER_IDS` — your Telegram numeric ID(s), comma separated. Leave empty to allow anyone.
- `PARALLEL_WORKERS` — 2–3 concurrent accounts (default 3).
- `STAGGER_SECONDS` — delay between worker starts (default 5s) to avoid provider rate limits.
- `AUTO_IMPORT` — `true` to complete the first import, `false` to stop after signup.

Then:

```bat
python make_sample.py
python bot.py
```

`run.bat` does all of the above in a local virtual environment.

## Commands and UI

Every command returns a bordered HTML card with monospaced `<code>` values, shaded progress bars, and status counters. `/start` and the command cards include an inline button menu; every live account card includes a **stop batch** button.

| Command | Card |
|---|---|
| `/start` | welcome panel with link, worker count, counters and capacity bar |
| `/setlink <url>` | saved-link card (pasting a bare `http…heyeddie.ai` link also works) |
| `/link` | active-link card |
| `/run n` | launch card plus one live card per account |
| `/status` | counter panel with bars |
| `/accounts` | last 10 accounts in a table-style card |
| `/stop` | stop confirmation |
| `/help` | command reference card |

**Live progress**: each worker owns one message that is edited in place — no spam. The card shows an eight-step checklist, a percentage bar, current stage, and final result. A separate card tracks inbox-pool preparation when lanes are not ready yet.

## Layout

| File | Role |
|---|---|
| `bot.py` | Telegram handlers, keyboards, live card edits, parallel batch loop |
| `ui.py` | HTML card layouts, progress bars, stage mapping |
| `providers.py` | Boomlify, Grabmail, Tsukaisute and GuerrillaMail inbox providers |
| `pool.py` | ready-inbox pool, capped-domain tracking, provider round-robin |
| `eddie.py` | Signup, invite normalization, first-import pipeline, polling, retries |
| `tempmail.py` | mail.tm client and code polling (manual use) |
| `errors.py` | cooperative cancellation exception |
| `store.py` | SQLite records (`data/accounts.db`) |
| `config.py` | `.env` loading and defaults |
| `make_sample.py` | Regenerates the spoken sample WAV |
| `assets/sample_speech.wav` | Clip Eddie transcribes for the first import |
| `smoke_test.py`, `parallel_smoke_test.py` | End-to-end checks |

## Technical notes

- Every account uses a **fresh `httpx.AsyncClient`** with its own cookie jar; sessions and invite attribution never leak between workers.
- `PARALLEL_WORKERS` is a semaphore limit. Workers start `STAGGER_SECONDS` apart and each poll their own inbox independently.
- Code requests retry on HTTP 429 and on a missing code, up to three attempts.
- The first run waits while the inbox pool fills. Mail.tm used to throttle this to one inbox per minute; the keyless providers in `providers.py` create inboxes immediately, so the pool fills in seconds. The warmer keeps the pool topped up between batches, so later runs start immediately.
- `IMPORT_TIMEOUT` defaults to 420 seconds; Eddie's import usually finishes in about 45–60 seconds.
- `/run` is capped at 10 per batch; `/status` shows the local `imported` count against the 10-reward ceiling.
- Failed imports are logged with Eddie's error text and recorded as `failed`; Eddie refunds credits for backend failures.
