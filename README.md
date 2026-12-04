# CSL QR Generator with Dynamic QR Management

A complete cloud-based web application for generating, customising, saving,
managing and analysing QR codes — built as a Computer Science Engineering
**Cloud Computing academic project**.

Users register, create QR codes (URL, text, email, phone, Wi-Fi, contact
vCard) with custom colours, sizes and a centre logo, save them to the cloud,
and create **dynamic QR codes** whose destination can be changed at any time
without reprinting the QR. Dynamic scans are tracked with privacy-friendly
analytics.

> **Project status: all 9 development phases complete — and LIVE.**
> **Production: https://csl-qr-generator.vercel.app** (Vercel serverless
> Python, `BASE_URL` set to this URL, Firebase Firestore backend —
> project `csl-qr-generator`, region asia-south1). Email/password login,
> "Continue with Google", cloud saving, dynamic QR redirects and scan
> analytics were all verified end-to-end on the public URL.
> The source code and automated tests (34 passing) are included. To run
> your own copy you need *your own* free Firebase project — the
> step-by-step guides below walk you through it. This folder deploys to
> Vercel as-is (`vercel.json`); `render.yaml` remains as an alternative.
> Until Firebase credentials are configured, the app honestly runs in
> **Setup Mode** instead of pretending cloud features work.

---

## Table of Contents

1. [Features](#1-features)
2. [Tech Stack](#2-tech-stack)
3. [Project Architecture](#3-project-architecture)
4. [How Cloud Computing Concepts Are Implemented](#4-how-cloud-computing-concepts-are-implemented)
5. [Project Structure](#5-project-structure)
6. [Run Locally](#6-run-locally)
7. [Configure Firebase (Step by Step)](#7-configure-firebase-step-by-step)
8. [Run the Tests](#8-run-the-tests)
9. [Upload to GitHub](#9-upload-to-github)
10. [Deploy on Render](#10-deploy-on-render)
11. [Firestore Data Model](#11-firestore-data-model)
12. [Security Summary](#12-security-summary)
13. [Troubleshooting](#13-troubleshooting)
14. [Suggested Viva / Demo Flow](#14-suggested-viva--demo-flow)
15. [Future Enhancements](#15-future-enhancements)
16. [Known Limitations](#16-known-limitations)

---

## 1. Features

### User Authentication
- Register, login and logout with server-side Flask sessions.
- Passwords stored only as Werkzeug hashes in Firestore — never in plain
  text, never in the browser, never in the session cookie (only a signed
  user ID is stored in the cookie).
- **Firebase Authentication** mirrors every account, so Firebase Console
  → Authentication shows who signed in, with which provider and when:
  email/password users, plus **"Continue with Google"** (server-side
  OAuth 2.0 — no Google JavaScript SDK, so the strict CSP stays intact).
- An **activity log** (`activity_log` collection) records sign-ins,
  QR/dynamic-QR creates, destination changes, toggles and deletes —
  visible in the Firestore console and as "Recent Activity" on the
  dashboard. Passwords and QR payloads are never logged.
- Every user sees only their own QR codes; another user's QR/dynamic/
  analytics URLs return 404.

### QR Code Generation (6 types)
| Type | Payload created |
|---|---|
| Website URL | `https://…` (scheme auto-added; non-web schemes rejected) |
| Plain text | the text itself |
| Email | `mailto:…?subject=…&body=…` |
| Phone | `tel:+…` |
| Wi-Fi | `WIFI:T:WPA;S:…;P:…;;` with proper escaping |
| Contact | vCard 3.0 (`BEGIN:VCARD`…`END:VCARD`) |

### QR Customisation
- Foreground/background hex colours (identical colours rejected so codes
  stay scannable).
- Sizes: 256, 512 or 1024 px (exact output size).
- Optional centre logo (PNG/JPG/WebP, max 2 MB) using the strongest QR
  error-correction level and a white backing pad.
- Live preview before saving, plus direct PNG download of the preview.

### Cloud Storage
- QR PNGs are stored as image data inside **Firestore** documents
  (collection `qr_image_data`), addressed by the logical path
  `qr_codes/{user_id}/{qr_id}.png`. A generated QR PNG is only a few KB,
  far below Firestore's 1 MB document limit, so the whole app runs on
  the **free Spark plan** — a separate Firebase Storage bucket would
  require the paid Blaze plan since 2025 and is not needed here.
- QR details (owner, title, type, payload, colours, size, creation date,
  image path) are also stored in **Firestore**.
- Images are served back through ownership-checked Flask routes — they
  are never exposed through public URLs.
- Nothing permanent is stored in the browser or on the local disk.

### Dynamic QR Management (special feature)
- A dynamic QR encodes a permanent address: `{BASE_URL}/r/<short-code>`.
- The destination URL lives in Firestore and can be updated at any time —
  the printed QR image never changes.
- Enable/disable a dynamic QR instantly (disabled scans see a friendly
  HTTP 410 page; unknown codes return 404).
- Destinations are restricted to http/https when saved **and re-validated
  when scanned**, preventing open-redirect abuse.

### QR History
- Preview, download (PNG), and delete saved QR codes (delete removes both
  the Firestore record and the Storage image).
- Search by title/content/type; filter by QR type and by date
  (24 hours / 7 days / 30 days).

### QR Analytics (dynamic QRs only)
- Total scans, scans today, last 7/30 days, average per day, busiest day.
- Bar chart of scans per day for the last 30 days (pure HTML/CSS, no CDN).
- Scan history table with date and time of the 50 most recent scans.
- Privacy by design: a scan stores **only its timestamp** — no IP address,
  geolocation or device identity is collected.

Static QRs have no analytics because they encode their content directly and
never pass through this server.

---

## 2. Tech Stack

| Layer | Technology |
|---|---|
| Frontend | HTML5, CSS3, JavaScript (Jinja2 templates) |
| Backend | Python Flask 3 |
| QR generation | `qrcode` + Pillow |
| Cloud database | Firebase Firestore |
| Cloud image storage | Firestore documents (`qr_image_data`) — free Spark plan |
| Cloud hosting | Render (Python web service, Gunicorn) |
| Version control | Git + GitHub |
| Testing | pytest (34 automated tests) |

---

## 3. Project Architecture

### Static QR flow

```text
User → Landing/Generate page → Flask backend → qrcode + Pillow
     → Firestore (PNG image data + metadata) → My QR Codes
```

### Dynamic QR scan flow

```text
Phone scans printed QR
   → GET {BASE_URL}/r/<code>
   → Flask redirect endpoint
   → Firestore dynamic_links/<code>  (latest destination_url)
   → record scan (timestamp only) + increment scan_count
   → HTTP 302 redirect to the current destination
```

```mermaid
flowchart LR
    User[User Browser] --> Flask[Flask on Render]
    Flask --> QRGen[qrcode + Pillow]
    QRGen --> Storage[(Firestore - PNG image data)]
    QRGen --> Firestore[(Firestore - data)]
    Scanner[Phone Camera] -->|"GET /r/code"| Flask
    Flask --> Firestore
    Flask -->|"302 redirect"| Destination[Destination Website]
```

---

## 4. How Cloud Computing Concepts Are Implemented

| Concept | Implementation in this project |
|---|---|
| **PaaS hosting** | Flask app runs on Render; no server/VM is managed by hand. Gunicorn serves the app (`render.yaml`). |
| **Database as a Service (DBaaS)** | Firebase Firestore stores users, QR metadata, dynamic links and scan events. No local database is used for permanent data. |
| **Cloud data storage** | Firestore holds both the QR metadata and the generated PNG image data under per-user paths — no paid storage bucket needed. |
| **Stateless application tier** | The Flask app keeps no permanent data on disk; sessions are signed cookies, all state lives in Firebase, so the app can restart/scale without losing data. |
| **Configuration via environment** | All secrets and per-environment values (`SECRET_KEY`, `BASE_URL`, Firebase credentials) come from environment variables — the same code runs locally and on Render. |
| **Cloud redirect service pattern** | Dynamic QRs separate the printed code from its destination; a cloud endpoint resolves the latest destination at scan time. |
| **Health monitoring** | `/health` (configuration status) and `/health?deep=1` (real Firestore connectivity check) double as Render's health check. |
| **Continuous deployment** | Pushing to GitHub triggers an automatic Render redeploy (`autoDeploy: true`). |
| **Security in the cloud** | Firebase Admin SDK runs only on the server; clients never receive credentials. Firestore can deny all direct client access because only the server connects (Admin SDK bypasses client rules). |

---

## 5. Project Structure

```text
cloud_qr_generator/
├── app.py                  # Flask app: routes, auth, QR, dynamic, analytics
├── config.py               # Environment-based configuration + validation
├── firebase_service.py     # All Firestore access (metadata + images)
├── qr_service.py           # Payload builders + PNG rendering (pure logic)
├── validators.py           # Email/password/URL/colour validation
├── requirements.txt        # Python dependencies
├── render.yaml             # Render Blueprint deployment config
├── .env.example            # Environment variable template (copy to .env)
├── .gitignore              # Keeps .env and credentials out of Git
├── README.md
├── templates/
│   ├── base.html           # SaaS sidebar / public layout
│   ├── index.html          # Landing page
│   ├── login.html
│   ├── register.html
│   ├── dashboard.html
│   ├── generate.html
│   ├── history.html        # My QR Codes
│   ├── dynamic_qr.html
│   ├── analytics.html
│   ├── settings.html       # Profile / Settings
│   └── error.html          # Friendly 404/413/500 pages
├── static/
│   ├── css/style.css       # White + light blue/purple SaaS theme
│   ├── js/script.js        # Type switching, live preview, mobile sidebar
│   └── images/
└── tests/                  # pytest suite (34 tests, fake Firebase)
    ├── conftest.py
    ├── test_validators.py
    ├── test_qr_service.py
    ├── test_auth.py
    ├── test_qr_history.py
    ├── test_dynamic_analytics.py
    └── test_security.py
```

---

## 6. Run Locally

**Requirements:** Python 3.11+ and (from step 7) a Firebase project.

```bash
cd cloud_qr_generator
python -m venv .venv

# Activate the virtual environment
# Windows PowerShell:
.venv\Scripts\activate
# macOS / Linux:
# source .venv/bin/activate

pip install -r requirements.txt

# Create your local environment file
# Windows:
copy .env.example .env
# macOS / Linux:
# cp .env.example .env

python app.py
```

Open <http://127.0.0.1:5000>. Without Firebase credentials you will see
**Setup Mode**: the landing and QR preview work, but login/saving are
honestly disabled. Check <http://127.0.0.1:5000/health> at any time.

Generate a session secret for `.env` with:

```bash
python -c "import secrets; print(secrets.token_hex(32))"
```

---

## 7. Configure Firebase (Step by Step)

You need a free Firebase project. This takes about 5 minutes.

1. Go to <https://console.firebase.google.com> and sign in with a Google
   account.
2. Click **Add project**, give it a name (e.g. `cloud-qr-generator`),
   accept the terms and create it. Google Analytics is optional.
3. In the project overview, click **Build → Firestore Database → Create
   database**. Choose **Start in production mode** and your nearest region.
   (Production mode is fine: only our server connects, via the Admin SDK.)
   No Storage bucket is needed: QR images are stored as data inside
   Firestore, so the free Spark plan is enough (a separate bucket would
   require the paid Blaze plan).
4. *(Recommended)* In Firestore **Rules**, deny direct client access,
   because browsers never talk to Firebase directly here:

   ```text
   // Firestore rules
   rules_version = '2';
   service cloud.firestore {
     match /databases/{database}/documents {
       match /{document=**} { allow read, write: if false; }
     }
   }
   ```

   The Flask server uses the Admin SDK, which is authorised independently
   of these rules, so the app keeps working.
5. Click the gear icon → **Project settings → Service accounts → Generate
   new private key**. A JSON file downloads. **Treat it like a password:**
   never commit it, never share it, never put it in frontend code.
6. Open your local `.env` and set:
   - `FIREBASE_CREDENTIALS_JSON` = the **entire contents of the downloaded
     JSON file pasted as one line**.
   - `FIREBASE_STORAGE_BUCKET` can stay empty (images live in Firestore).
7. *(For sign-in visibility + Google login)* In Firebase Console →
   **Authentication → Sign-in method**, enable **Email/Password** and
   **Google**. Copy the **Web API Key** (Project settings → General)
   into `FIREBASE_API_KEY`, and the Google provider's **Web client ID /
   secret** (Google Cloud Console → Google Auth Platform → Clients)
   into `GOOGLE_OAUTH_CLIENT_ID` / `GOOGLE_OAUTH_CLIENT_SECRET`, adding
   `{BASE_URL}/auth/google/callback` to that client's authorised
   redirect URIs. Without these three variables the app still works —
   the Google button is simply hidden and sign-ins are not mirrored.

   PowerShell helper to convert the downloaded file to one line:

   ```powershell
   Get-Content "$HOME\Downloads\your-service-account.json" -Raw |
     ConvertFrom-Json | ConvertTo-Json -Compress
   ```

   *(Alternative for local-only use: set `FIREBASE_CREDENTIALS_FILE` to the
   path of the downloaded file and leave `FIREBASE_CREDENTIALS_JSON`
   empty. Do not use this on Render.)*
7. Restart `python app.py` and open <http://127.0.0.1:5000/health?deep=1>.
   Cloud mode is genuinely working only when you see
   `"configured": true` and `"connection_ok": true`. The Setup Mode banner
   will also disappear, and registration/login/saving will be enabled.

---

## 8. Run the Tests

The automated suite uses an in-memory fake of Firebase, so it runs without
any credentials:

```bash
python -m pytest tests -q
# Expected: 34 passed
```

It covers validation, all QR payload formats, PNG/logo rendering, auth,
saved-QR history and search, cross-user isolation (404s), the full dynamic
QR lifecycle, analytics aggregation, CSRF enforcement, security headers and
Setup Mode honesty.

### Manual phone-scan checklist

Automated tests cannot use a real camera — verify once by hand:

- [ ] Create each QR type (URL, text, email, phone, Wi-Fi, contact) at
      `/generate` and scan each with your phone camera.
- [ ] Repeat a URL QR with a centre logo and custom colours and confirm it
      still scans (keep good contrast).
- [ ] Save a QR, log in on your phone browser (same network), and preview/
      download it from My QR Codes.
- [ ] Create a dynamic QR, scan it, change the destination, and scan the
      **same** QR again — you must reach the new destination.
- [ ] Disable the dynamic QR, scan (disabled page), re-enable, and confirm
      `/analytics` shows the scans with date/time.
- [ ] After deploying (next sections), repeat the dynamic scan test over
      mobile data using the public Render URL.

---

## 9. Upload to GitHub

Run these commands **inside the `cloud_qr_generator` folder**, so the
project folder becomes the repository root (this also makes `render.yaml`
work as a Render Blueprint):

```bash
cd cloud_qr_generator

# Safety check first: .env and credentials must be ignored
git init
git status            # .env must NOT appear as an untracked file to add

git add .
git status            # review exactly what will be committed
git commit -m "Cloud-Based QR Code Generator with Dynamic QR Management"

# Create an EMPTY repository on github.com first (no README, no .gitignore),
# then connect and push (replace YOUR-USERNAME and REPO-NAME):
git branch -M main
git remote add origin https://github.com/YOUR-USERNAME/REPO-NAME.git
git push -u origin main
```

> ⚠️ If `git status` ever lists `.env` or a service-account JSON file,
> stop — they are covered by `.gitignore`, so this should not happen
> unless the files were renamed. Never commit secrets; if a secret is
> ever pushed, delete that Firebase private key in the console and
> generate a new one.

---

## 10. Deploy on Render

**Option A — Blueprint (recommended, uses `render.yaml`)**

1. Push the project to GitHub as in section 9.
2. Go to <https://dashboard.render.com> → **New + → Blueprint** → connect
   your GitHub repository.
3. Render reads `render.yaml`. Fill in the three variables marked
   `sync: false`:
   - `BASE_URL` — temporarily your expected URL
     (e.g. `https://cloud-qr-generator.onrender.com`); correct it after
     step 5 if Render assigns a different name.
   - `FIREBASE_CREDENTIALS_JSON` — the whole service-account JSON, one line.
     (`FIREBASE_STORAGE_BUCKET` is not needed; images live in Firestore.)
   (`SECRET_KEY` is generated by Render; `SESSION_COOKIE_SECURE=1` is
   preset because Render always serves HTTPS.)
4. Click **Apply** and wait for the first deploy to finish.
5. Open `https://YOUR-APP.onrender.com/health?deep=1` and confirm
   `"connection_ok": true`. If `BASE_URL` differs from the real URL, fix
   it under **Environment** and let Render redeploy.
6. **Only now create/print dynamic QR codes for real use** — they permanently
   encode `BASE_URL`.

**Option B — Manual Web Service**

1. **New + → Web Service** → connect the GitHub repo.
2. Runtime: Python; **Build Command:** `pip install -r requirements.txt`;
   **Start Command:** `gunicorn app:app --bind 0.0.0.0:$PORT`;
   **Health Check Path:** `/health`.
3. Add the same environment variables as above (plus `SECRET_KEY` — use
   Render's *Generate* button — and `SESSION_COOKIE_SECURE=1`,
   `PYTHON_VERSION=3.12.7`).
4. Deploy, then repeat steps 5–6 from Option A.

**Verify the live app:** register an account → save a static QR → create a
dynamic QR → scan it with your phone over mobile data → change the
destination → rescan the same printed QR → check Analytics.

> Free Render services sleep after inactivity, so the first request (or
> first scan) after a quiet period can take ~30–60 seconds. This is a
> free-tier behaviour, not an app bug; a paid Render plan removes it.

---

## 11. Firestore Data Model

| Collection | Document ID | Important fields |
|---|---|---|
| `users` | auto ID | `name`, `email` (lowercased), `password_hash`, `auth_uid` (Firebase Auth), `auth_provider` (`password`/`google`), `last_login_at`, `created_at`, `updated_at` |
| `activity_log` | auto ID | `user_id`, `action` (e.g. `auth.login`, `qr.create`), `detail`, `created_at` |
| `qr_codes` | UUID | `user_id`, `title`, `qr_type`, `payload`, `content_summary`, `foreground`, `background`, `size`, `storage_path`, `is_dynamic`, `dynamic_code`, `created_at`, `updated_at` |
| `dynamic_links` | short code | `user_id`, `qr_id`, `title`, `destination_url`, `redirect_url`, `is_active`, `scan_count`, `last_scan_at`, `created_at`, `updated_at` |
| `dynamic_links/{code}/scans` | auto ID | `scanned_at` only (no PII) |

Image layout: PNG bytes live in `qr_image_data` documents (ID = SHA-256
of the logical path `qr_codes/{user_id}/{qr_id}.png`, also stored in each
`qr_codes` document as `storage_path`).

---

## 12. Security Summary

- Passwords: Werkzeug hashes only; generic login error messages prevent
  email enumeration; password-change requires the current password.
- Sessions: signed cookie with user ID only; `HttpOnly`, `SameSite=Lax`,
  `Secure` in production; session cleared and recreated at login.
- CSRF: per-session token validated on every state-changing POST
  (stateless preview endpoint exempted and documented).
- Authorisation: ownership check on every QR/dynamic/analytics access;
  foreign IDs return 404 rather than revealing existence.
- Open-redirect protection: destinations allow-listed to http/https when
  saved and again at scan time; login `next` targets forced to local paths.
- Browser headers: CSP (`default-src 'self'`, `frame-ancestors 'none'`),
  `X-Frame-Options: DENY`, `nosniff`, `Referrer-Policy`,
  `Permissions-Policy`, HSTS on HTTPS.
- Uploads: 3 MB request cap; logos verified as real images, max 2 MB.
- Secrets: environment variables only; `.env`/credential files git-ignored;
  `/health` exposes status, never credential material.
- Errors: friendly HTML error pages (JSON for API routes); no stack traces
  are shown to users in production (Gunicorn + `debug=False`).

---

## 13. Troubleshooting

| Symptom | Likely cause / fix |
|---|---|
| App says **Setup Mode** | `.env` missing, or `FIREBASE_CREDENTIALS_JSON` empty. Check `/health` — it lists exactly what is missing. |
| `/health` says `invalid_configuration` | The credentials JSON is malformed. Re-paste it as **one line** (see the PowerShell helper in section 7). |
| `/health?deep=1` says `connection_failed` | Wrong project credentials, Firestore not enabled in that project, or no internet. Confirm the Firestore database exists in the Firebase console for the same project as the credentials. |
| Registration returns 503 | Firebase is not configured yet (honest Setup Mode). Finish section 7. |
| Form submits return 400 | CSRF token missing — normally only if JavaScript/templates were edited. Reload the page and submit from the rendered form. |
| Phone cannot open a dynamic QR locally | `BASE_URL` is `http://127.0.0.1:5000`, reachable only from your computer. Use the deployed Render URL (and recreate the dynamic QR) for phone testing. |
| First Render request/scan is slow | Free-tier sleep. Wait ~1 minute; consider a paid plan for the final demo. |
| Logo QR will not scan | Logo too large or colours too low-contrast. Use a smaller logo and a dark foreground on a light background. |

---

## 14. Suggested Viva / Demo Flow

1. Show `/health?deep=1` — prove the deployed app really talks to
   Firestore (Cloud DBaaS) — and the Setup Mode behaviour with
   credentials removed.
2. Register a fresh user; explain the hashed password document in the
   Firestore console.
3. Generate a Wi-Fi QR, scan it with a phone, and show the PNG data in
   the `qr_image_data` collection plus its `qr_codes` document.
4. Create a **dynamic QR**, scan the printed/on-screen code, then change
   the destination live and rescan the same code reaching the new site.
5. Scan a few times, open Analytics, and point out the scan chart —
   and that only timestamps are stored (privacy by design).
6. Log in as a second user and show they cannot see the first user's
   QRs (try changing an ID in the image URL → 404).
7. Explain the Render deployment (`render.yaml`, environment variables,
   GitHub auto-deploy) and the cloud concepts table in section 4.

---

## 15. Future Enhancements

- Password reset and email verification (Firebase Authentication or SMTP).
- QR code folders/tags and bulk generation (CSV upload).
- Custom short-code aliases and QR expiry dates/campaign schedules.
- Download formats: SVG/EPS and print-ready PDF sheets.
- Richer analytics: scans by day-of-week/hour, CSV export (still PII-free).
- Team/workspace accounts with shared QR libraries.
- Custom domain for dynamic redirects (e.g. `go.college.edu/r/<code>`).
- Keep-alive/monitoring and a paid Render plan to remove free-tier sleep.
- QR code templates/branding kits per organisation.
- REST API tokens so other apps can generate QRs programmatically.

---

## 16. Known Limitations

- Real Firebase/Render deployment requires **your own** free accounts and
  credentials; this repository intentionally ships without any.
- Wi-Fi QR payloads necessarily contain the Wi-Fi password (that is how
  the Wi-Fi QR standard works); it is stored in your Firestore document
  and never displayed in history, but avoid sharing such QRs publicly.
- Analytics load at most the 1,000 most recent scan events per dynamic QR
  for statistics (totals use the atomic `scan_count` and stay exact).
- Free Render hosting sleeps when idle; the first scan afterwards is slow.
- There is no password-reset flow yet (listed under Future Enhancements) —
  for the academic demo, register a new account if a password is forgotten.

---

*Built phase by phase: scaffold → Firebase layer → authentication → QR
generation → cloud history → dynamic QRs → analytics → SaaS UI → security
& tests → deployment docs. Run `python -m pytest tests -q` (34 tests) to
verify the complete application at any time.*
