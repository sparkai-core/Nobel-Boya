# Nobel BOQ

A construction platform with three modules:

| Module | State | Where the data lives |
|---|---|---|
| **Estimate** (drawing takeoff, bill of quantities, rates, client BOQ comparison, checks, export) | **Working end to end** | FastAPI server + SQLite + sheet images on disk |
| **Projects / PM** (portfolio, programme, progress, site, records, control) | Demo | Browser only (`localStorage`), seeded sample data |
| **Procurement + Vendor portal** (requests, RFQs, quotes, approvals, POs, receipts, stock, invoices, payments) | Demo | Browser only (`localStorage`), seeded sample data |

Every quantity in the Estimate module opens the drawing sheet it was read from, with the printed value boxed.

---

## 1. Architecture

```
Browser: web app on Vercel (React + Vite, HashRouter), built with VITE_API_URL
  │  /api/...                         JSON API (Bearer token)
  │  /sheets/<project>/<id>.webp?t=   sheet images (short-lived signed link)
  ▼
FastAPI on Render (server/app.py) ── one Docker container, one instance
  ├─ auth.py            session tokens, sheet link tokens, login throttling, password rules
  ├─ db.py              Postgres (Supabase, DATABASE_URL) or SQLite, numbered migrations: users,
  │                     projects, documents, jobs, adjustments (+ log), mark-ups, versions, usage
  ├─ jobs.py            background reading of uploaded drawing sets, with page progress
  ├─ takeoff_engine.py  PDF → sheets, quantities with evidence boxes, checks
  ├─ estimate.py        the bill calculation (mirrored in app/src/lib/estimate.ts)
  ├─ tabular.py         shared CSV/XLSX/XLS reader (headers, number formats)
  ├─ rates_parser.py    rate schedule import + merge into the project rate library
  ├─ boq_comparator.py  client bill vs. the bill's effective quantities
  └─ admin.py           accounts and usage from the command line
DATA_DIR (persistent disk in production)
  ├─ tutulan.db         SQLite (WAL), only when DATABASE_URL is not set
  ├─ .secret_key        signing key if SECRET_KEY is not set
  ├─ uploads/<project>/ the uploaded PDFs, kept so a project can be read again
  └─ sheets/<uuid>/     WebP renders per project (full + .t thumbnail)
```

Each account sees only its own projects; another account's project answers 404 on every endpoint.

### Repository

| Path | Contents |
|---|---|
| `server/` | API and estimation engine (Python 3.11) |
| `server/tests/` | pytest suite: parsers, engine on synthetic drawings, API security, reference recall |
| `app/src/` | React app. Estimate pages in `pages/*.tsx`; PM, Procurement and Vendor in `pages/pm`, `pages/procurement`, `pages/projects`, `pages/vendor` |
| `app/src/lib/api.ts` | The only place the frontend talks to the server |
| `app/src/lib/store.ts` | Estimate state: session, open project, its saved adjustments and mark-ups |
| `app/src/lib/estimate.ts` | The bill calculation in the browser, identical to `server/estimate.py` |
| `app/src/ops/` | PM/Procurement/Vendor demo: `types.ts` (entities), `store.ts` + `store-phase2.ts` (actions), `seed/` (sample data), `select.ts` (derived views, scoring, CPM) |
| `app/src/data/qobu.json` | Reference project (Qobu warehouse, 205 sheets, hand-verified). Also the default rate library |
| `app/public/sheets/` | Renders of the reference project's sheets |
| `drawings/` | The reference project's source PDFs |
| `tools/` | Pipeline that built `qobu.json` by hand-checked location of every value |
| `Dockerfile`, `render.yaml` | Production deployment (Render) |
| `vercel.json`, `netlify.toml` | Static demo deployment (no server; see 4.3) |

---

## 2. Run locally

Backend (Python 3.11+):

```bash
py -3 -m pip install -r server/requirements-dev.txt
py -3 -m uvicorn app:app --app-dir server --port 8090 --reload
```

Frontend (Node 20+), in another terminal:

```bash
cd app && npm ci && npm run dev     # http://localhost:5190, proxies /api and /sheets to :8090
```

Locally, start the server with `SEED_DEMO=1 ALLOW_SIGNUP=1` for the demo accounts (`demo@nobel.az`, `elmir@stormtakeoff.com`, `rashad@stormtakeoff.com`, password `demo`) and self-registration; both are off by default. Without `DATA_DIR` the database is `server/tutulan.db` and new sheet images go to `app/public/sheets/<uuid>/`.

Tests:

```bash
cd server && py -3 -m pytest tests -q     # API, isolation, engine, recall, repository guard, calculation fixtures
cd app && npm test                        # the browser calculation against the same fixtures
```

Tests always use a throwaway SQLite database and ignore `DATABASE_URL`. To run them against Postgres, point `TEST_DATABASE_URL` at a scratch database (its `public` schema is wiped), for example `docker run -d -e POSTGRES_PASSWORD=pw -p 55432:5432 postgres:16` and `TEST_DATABASE_URL=postgresql://postgres:pw@127.0.0.1:55432/postgres`.

After changing `server/estimate.py`, regenerate the shared fixtures with `py -3 server/tests/make_estimate_fixtures.py`, review the diff, and update `app/src/lib/estimate.ts` until `npm test` passes.

`test_reference_project_recall` reads the Qobu PDFs in `drawings/` and requires ≥95% of the hand-verified quantities to be found (currently 269/276). Run it after any engine change.

---

## 3. Estimate module: how it works

### 3.1 Takeoff engine (`server/takeoff_engine.py`)

Rule: **a quantity enters the bill only if it is printed on a sheet.** Nothing is estimated. Each item cites the sheet and the box around the printed value and its row label, in displayed (rotation-corrected) page points.

Per page:

1. Words with `page.rotation_matrix` applied. Margin stamps are dropped, including legacy-font ones such as "Яслин" or "Имза". Superscripts are merged (`m` + raised `2` gives `m²`), as is `Ø 8` → `Ø8`.
2. **Title block.** Its region is located from title-block keywords in the bottom-right. Its words are removed, so a schedule line sharing a text row with it keeps its own words. Its text is kept for naming.
3. **Calculation reports** (heat loss, energy, explanatory notes) are skipped.
4. Readers, in this order:
   - **Steel consumption tables** ("Polad sərfi cədvəli"): diameter columns, class subtotals (`Cəmi` or `Yekun`, either convention), grand total, optional concrete column. Arithmetic is cross-checked and mismatches become checks. Tables headed "for one element" get a review check.
   - **Metal specification** (`KÜTLƏSİ … YEKUN`): element totals.
   - **Unit-column specification tables** (equipment, cable, pipe). The quantity sits next to the unit, and the side is decided per column by majority. Ditto marks are supported. At least 3 aligned rows are required.
   - **Material statements** ("Material: Beton B25 - 15.36 m³"). They are dropped if they are a parameter (`V = 100 m³`), a note or prose, a design load, or a drawing-list entry. Concrete volumes are named after the nearest element heading or mark (`Btv-1`, `Mk-1`), else the title block.
   - **Header-unit schedules** ("Sahə, m²", "Həcm", "Qty"). These run only on pages where nothing else was found, and need a material word in the label.
5. Areas and lengths of an element become **evidence on its concrete line**, matched by position or by element mark across sheets, not separate bill lines.
6. Unread schedule pages and image-only pages become checks, so they get measured by hand. OCR exists (Tesseract, `OCR_DISABLED=0`) but is **off by default**: on 37 scanned CAD sheets it took 7 minutes and found no usable quantities (see 4.1). OCR'd results would be marked `method: "image"`, and an OCR'd page with nothing read is still flagged as image-only.

Vocabulary is Azerbaijani, English and Russian, including legacy Cyrillic-encoded Azerbaijani CAD fonts (`kw()` / `_LEGACY_AZ`). It is matched at word starts. Item → rate mapping is grade-aware: a B20 slab does not take the library's B25 slab rate; it gets its own unpriced key.

**Measured quality.** Qobu reference: 269/276 hand-verified quantities, plus 4 genuinely printed extras, nothing invented. Blind test on another office's 30 PDFs (Hadrut Depo, 346 pages): every reviewed line was printed on the drawings; 204 image-only pages flagged.

**Known limits:**
- Counts printed only on another sheet: per-element schedules carry one element and raise a review check.
- Bar-bending schedules supplied as Excel are not imported.
- Client BOQs as PDF are not supported (Excel/CSV only).
- Scanned (image-only) drawings are not read; they are flagged for manual takeoff. Reading them needs a better approach than plain OCR (for example a vision model for table regions), run as a background job, not inside the upload request.

### 3.2 Rates (`tabular.py`, `rates_parser.py`)

- `.csv` / `.xlsx` / `.xls`. The header row is found anywhere in the first 40 rows; roles are matched by whole words ("Unit Rate" is a rate, "Item Description" is a description, "Vahid qiymət" is a rate).
- Numbers in `1,250.50`, `1.250,50` and `1 250,50` formats; currency symbols are ignored.
- Matching order: code (case, space, dot, dash and underscore insensitive) → exact description → token similarity ≥ 0.75 with a compatible unit. A matched rate keeps its description and group; only the price changes. A per-tonne price is converted for per-kg rates. An incompatible unit is reported as a conflict and not applied.
- Every updated, added, unchanged, skipped and conflicting row is returned to the UI.

### 3.3 Client BOQ comparison (`boq_comparator.py`)

Unit-compatible (kg and t convert), one-to-one matching. Different element types (column / slab / wall …) or concrete grades never match. A client line can match a group of items that share a rate (e.g. all A500C reinforcement). Results include quantity variance, rate variance, and items the client missed.

### 3.4 Security

- **Sessions:** HMAC-SHA256 signed tokens with expiry (`TOKEN_TTL_HOURS`). Signing key from `SECRET_KEY`, else generated once into `DATA_DIR/.secret_key`.
- **Passwords:** PBKDF2-SHA256 with salt. Legacy hashes are upgraded on login. Minimum 8 characters for new accounts.
- **Login throttling:** 5 failures per email or 20 per IP in 15 minutes. Behind a proxy this needs `FORWARDED_ALLOW_IPS` (set in the Dockerfile).
- **Accounts:** created by an administrator on the Admin page or with `server/admin.py`, up to `MAX_USERS` active accounts besides the admins; self-registration is off unless `ALLOW_SIGNUP=1`. Disabled accounts are refused at sign-in and on every request.
- **Data isolation:** every project query is scoped to the owner; tests call every endpoint as another account and expect 404.
- **Uploads:** PDF only, size, page and file-count limits; password-protected and damaged PDFs are refused before anything is queued; a repeated submit with the same `X-Upload-Id` returns the first job.
- **Sheet images:** an uploaded project's images need a link token (`?t=`) signed for that user and project folder, valid for an hour. The bundled sample sheets are public.
- **Usage tracking:** sign-ins (and failed ones), uploads, edits, versions, exports and daily active requests per account, shown to admins only. Drawing contents are not recorded.
- **Response headers:** nosniff, frame-deny.
- **Not implemented:** email verification and 2-step authentication (by decision), roles, password reset by email.

### 3.5 The bill (`server/estimate.py`, `app/src/lib/estimate.ts`)

- Exact decimals from the shortest text form of each number; every rounding is half away from zero.
- Effective quantity of a drawing item: manual override, else an accepted correction from a check, else count × printed, else printed. Overrides and counts need a reason; each change records the user and time (`adjustment_log`).
- Line amount = quantity × rate, rounded to 0.01. Sections, buildings and measured works add the rounded amounts. Manual lines (with a required reason) are a separate subtotal.
- Mark-ups are set per project: name, rate, order, and base (the running total, or the works subtotal only). Each is its base × rate rounded to 0.01, added to the running total. The default chain is overheads 8%, profit 6%, contingency 5%, VAT 18%, each on the running total.
- Lines without a rate count as zero and are reported as unpriced.
- The project list, the Excel export (`ROUND()` per line, so Excel agrees to the cent), the PDF bill and the client bill comparison all use the saved inputs. Issued versions freeze the result.
- Reference: Qobu with no edits totals **1,194,203.34 AZN** (line `wh-carb`: 554.55 × 27.50 = 15,250.125, rounded to 15,250.13).
- Multi-file projects: each PDF has a building label. A line printed identically on another sheet of the same building is counted once and cites both sheets; "Count each sheet separately" sets the count. Lines of different buildings are never merged. Item and check ids carry the document code, so they stay the same when files are added.

---

## 4. Deployment

### 4.1 API on Render

The service is defined in `render.yaml`: one Docker web service (`nobel-boq-api`) in Frankfurt, Standard plan, one instance, a 10 GB disk at `/data` for uploads and sheet images. The database is Postgres on Supabase (Central EU, Frankfurt), reached through Supabase's session pooler (`DATABASE_URL`); writes are serialised with an advisory lock, so behaviour matches the SQLite build. `autoDeploy` rebuilds on every push to `main`; data on the disk is kept. The web app users open is the Vercel build (4.2); the API also serves its own copy of the app, which never falls back to the demo (`VITE_REQUIRE_SERVER=1` in the Dockerfile).

**Accounts:** the Admin page creates accounts (the generated password is shown once), sets new passwords and disables or re-enables accounts. The same from the command line (`server/admin.py`, run in the Render Shell; it switches to the disk's owner so files stay writable by the server):

```bash
python server/admin.py create-user --email boya@nobel.az --name "Boya" [--admin] [--ask]
python server/admin.py reset-password --email boya@nobel.az [--ask]
python server/admin.py disable-user --email someone@example.com     # enable-user to undo
python server/admin.py list-users
python server/admin.py usage --days 30
```

Without `--ask` a strong password is generated and printed once. Admins are accounts created with `--admin` or listed in `ADMIN_EMAILS`; they see the **Admin** page (usage of every account).

**Backups and restore:**
- Database: Supabase takes daily backups (Project → **Database** → **Backups**); restoring one replaces the whole database. For a copy of your own: `pg_dump "$DATABASE_URL" -Fc -f nobel.dump`, restored with `pg_restore -d "$DATABASE_URL" --clean nobel.dump`.
- Files: turn on Render disk snapshots (service → **Disks**). Uploads and sheet images live in `/data/uploads` and `/data/sheets`.
- Restore the database and the disk to the same day: a database restored without its files leaves projects whose images are missing, and files without their rows are simply unused.
- Without `DATABASE_URL` (SQLite on the disk): copy with `python -c "import sqlite3; s=sqlite3.connect('/data/tutulan.db'); d=sqlite3.connect('/data/backup.db'); s.backup(d)"`; to restore, suspend the service, replace `/data/tutulan.db`, delete `tutulan.db-wal` and `tutulan.db-shm`, and resume.

**Troubleshooting**

| Symptom | Cause / fix |
|---|---|
| Deploy fails at "disk" or "plan" | The free plan has no disk. Choose Standard (or at least a paid plan) |
| Service restarts during a large upload | Out of memory. Stay on Standard (2 GB); keep `MAX_CONCURRENT_TAKEOFFS=1` |
| Everyone was signed out | `SECRET_KEY` changed, or a new service was created. Sign in again |
| "Too many failed attempts" for every user | `FORWARDED_ALLOW_IPS` missing (the Dockerfile sets it); redeploy from `main` |
| Projects vanished after a deploy | `DATA_DIR` not pointing at the disk. Must be `/data` with the disk mounted at `/data` |
| Upload says "image-only sheets" | Scanned PDF without a text layer. Those sheets need manual takeoff (OCR is off, see 3.1) |
| Vercel site shows only the demo | `VITE_API_URL` is not set in the Vercel build (4.2) |
| "The server cannot be reached" on Vercel | The Render service is down or still deploying, or `CORS_ORIGINS` does not list the Vercel address exactly |
| Sheet images do not load | The link token expired after a long idle tab: reload the page |
| An upload stays "failed" after a deploy | Deploys restart the server; press **Retry** on the project (the original files are kept) |

| Variable | Default | Meaning |
|---|---|---|
| `DATA_DIR` | `/data` | Signing key, uploads, sheet images (and the SQLite database without `DATABASE_URL`). Must be the persistent disk |
| `DATABASE_URL` | empty | Postgres connection string (Supabase session pooler). Empty: SQLite in `DATA_DIR` |
| `DB_POOL_SIZE` | `8` | Postgres connections kept by the server |
| `DB_SCHEMA` | `nobel` | Postgres schema of the app's tables. Not `public`, which Supabase's Data API publishes; row level security is on and the `anon`/`authenticated` roles have no access |
| `SECRET_KEY` | generated | Signs sessions and sheet links. Changing it signs everyone out |
| `CORS_ORIGINS` | localhost dev ports | The web app's address(es), comma-separated |
| `ALLOW_SIGNUP` | `0` | `1` lets anyone register from the sign-in page |
| `SEED_DEMO` | `0` | `1` creates the demo accounts and the sample project (local and tests only) |
| `ADMIN_EMAILS` | empty | Comma-separated emails that see the Admin page |
| `MAX_USERS` | `4` | Active accounts allowed besides the admins; disabling one frees a place; `0` for no limit |
| `MAX_CONCURRENT_TAKEOFFS` | `1` | Drawing sets read at once (worker threads) |
| `MAX_PDF_MB` / `MAX_PDF_PAGES` | `200` / `500` | Limits per PDF |
| `MAX_FILES_PER_UPLOAD` / `MAX_UPLOAD_TOTAL_MB` | `40` / `1000` | Limits per upload |
| `TOKEN_TTL_HOURS` | `12` | Session length |
| `SHEET_TOKEN_TTL_MINUTES` | `60` | Life of a sheet image link |
| `OCR_DISABLED` | `1` | `0` turns on OCR of image-only sheets: slow, and not useful on CAD scans so far |

**Sizing, measured:**

| Upload | Time | Peak memory |
|---|---|---|
| 61 text sheets (Qobu structure), production container | 17 s | 276 MB |
| 161 text sheets in 2 PDFs (structure and services), the Docker image on a laptop | 41 s | |
| 37 scanned sheets with OCR on | 411 s | 609 MB (0 quantities, so OCR stays off) |

- Rasterising sheets is the memory-heavy step: each page is rendered at up to 6000 px on its long side, one page at a time.
- Uploads are read in the background (`server/jobs.py`); the page shows progress and the queue. With `MAX_CONCURRENT_TAKEOFFS=1` one set is read at a time. Keep `numInstances: 1` while the database is SQLite.

### 4.2 Web app on Vercel

`vercel.json` builds `app/`. With `VITE_API_URL=https://<render-service>.onrender.com` set in Vercel's environment variables, the build talks to the API: sign-in, uploads and edits go to Render, and nothing falls back to the demo. The server must list the Vercel address in `CORS_ORIGINS`.

### 4.3 Static demo only (no server)

A build without `VITE_API_URL` on a static host has no server. When no API answers, `api.ts` detects it (404/405, the host's `index.html`, or no connection) and the demo accounts open a read-only demo of the bundled sample project; edits stay in that browser, and uploads explain that they need the server.

---

## 5. Making Projects, Procurement and the Vendor portal real

They are currently front-end demos. One zustand store (`app/src/ops/store.ts` + `store-phase2.ts`, persisted to `localStorage` as `nobel.ops.v1`) holds everything. Data is seeded from `app/src/ops/seed/`, and the business logic is in store actions and `select.ts`. The entity model in `app/src/ops/types.ts` (`OpsData`) is the starting point for the database schema.

### 5.1 Target architecture

Keep the single FastAPI service and add one router per module:

```
server/
  ops/
    models.py        tables mirroring app/src/ops/types.ts
    pm.py            /api/pm/...        programmes, activities, links, milestones, progress, delays, RFIs, changes, inspections, IPCs, site (workers, attendance, incidents, permits)
    procurement.py   /api/proc/...      vendors, materials, MRs, RFQs, quotes, approvals, POs, GRNs, stock, movements, invoices, pay runs, payments, exceptions
    vendor.py        /api/vendor/...    vendor-facing subset: their RFQs, quotes, orders, deliveries, invoices, documents
    files.py         uploads/downloads with access checks
    jobs.py          reminders, overdue alerts, expiring documents
```

**Database: move to PostgreSQL before these modules go live.**
- Procurement and the vendor portal have many concurrent writers; SQLite allows one writer at a time and one instance.
- Use Render's managed Postgres, SQLAlchemy 2 + Alembic migrations, and `DATABASE_URL`.
- Migrate the Estimate tables at the same time. Projects' `data_json` can stay as JSONB at first.

**Identity and permissions:**
- Add `organisations` and `memberships(user, org, role)`.
- Internal roles: `admin`, `estimator`, `planner`, `site`, `buyer`, `approver`, `finance`.
- Vendors are separate organisations with role `vendor`.
- Every query is scoped by organisation **and** checked against role.
- Vendor users must only ever see records linked to their vendor id. Put this in one dependency used by every vendor route, and test it.
- Approvals need limits per role (e.g. PO value thresholds) and an audit trail: who, when, what changed. The `HistoryEvent`/`FeedEvent` types already model this.
- Vendor onboarding: invite links (signed, expiring tokens like the session tokens) that let a vendor set a password. Sending the link by email is optional; it can be copied and shared.

**Files:**
- Quotes, invoices, delivery notes, permits, photos.
- Start on the Render disk under `DATA_DIR/files/<org>/<uuid>`, served through an access-checked endpoint (not static).
- Move to S3-compatible storage once volume grows.

**Background work:** reminders, RFQ deadlines, expiring vendor documents and stock re-order alerts. Run them as a Render Cron Job calling an internal endpoint, or as a small worker.

**Links to Estimate:**
- BOQ lines → material requests (quantities and rates from the bill).
- PO and invoice prices → feed back into the rate library.
- Programme activities → BOQ sections for earned value.

### 5.2 Frontend migration

1. Keep the components. Replace the ops store's data source module by module:
   - store actions call new functions in `app/src/lib/api.ts`;
   - lists load from the server;
   - a server-backed store replaces `persist`. TanStack Query is a good fit.
2. Remove `seed/` data from production builds once a module is server-backed. Keep it for the static demo (4.3).
3. Vendor portal (`pages/vendor`, `VpShell.tsx`): separate login landing and a vendor-only route guard.

### 5.3 Suggested order

1. Postgres + migrations + organisations/roles (no UI change).
2. Procurement core: vendors, materials, MR → RFQ → quote → approval → PO → GRN, with audit trail.
3. Vendor portal on top of 2: invites, RFQ inbox, quote submission, orders, invoices.
4. Finance: invoices matched to PO and GRN, pay runs, payments.
5. PM: programme (activities, links; CPM already in `select.ts`), progress and snapshots, delays, RFIs, changes, inspections, IPCs.
6. Site: workers, attendance, incidents, permits, PPE checks.

For each step:
- write pytest coverage for permissions, especially vendor isolation, before UI wiring;
- keep the demo mode working for the static deployment.

---

## 6. Conventions for contributors

- **Engine changes:**
  - run `pytest tests` (includes the Qobu recall test, ≥95%);
  - also run a blind check on drawings from another office;
  - never add a rule that produces a number not printed on the sheet.
- **New tabular formats:** add header vocabulary in `tabular.classify_header`, and cover it with a test in `tests/test_parsers.py`.
- **Frontend:** call the server only through `lib/api.ts`. The 401 handler and the static-demo fallback live there.
- **Secrets and data** (`*.db`, `.secret_key`, `app/public/sheets/<uuid>/`) are git- and docker-ignored. Keep them that way.
- **Nothing runs by itself:** no VS Code tasks, no npm lifecycle scripts, no code in build config that fetches or evaluates remote code. `server/tests/test_repo_integrity.py` fails if any of it appears; a copy of this repository on GitHub was once injected with exactly that.
