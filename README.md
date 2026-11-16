# Challan Check

Checks the PF and ESIC challans attached to manpower invoices in EMS against the government websites:

- **PF:** the TRRN on the invoice is looked up on EPFO's TRRN search, and every account amount (A/c 1, 2, 10, 21, 22, total) on the EMS document must equal EPFO's, with status *Payment Confirmed*.
- **ESIC:** the employer code on the invoice is looked up on ESIC's e-Challan page, which must say no challan is pending.

Users pick a customer, warehouse, invoice month and vendor. The page lists the eligible invoices and shows one card per TRRN or employer code. On each card the user clicks **Load captcha**, types the captcha shown (the real image from the government site), and the server runs the search and saves the result for everyone.

## Browser helper (needed for EPFO)

EPFO refuses TRRN searches that come from a server, so EPFO searches run in each user's own Chrome through a small extension in `extension/`. The tool asks the helper to open EPFO (or ESIC) in a background tab, shows the captcha image in the tool, and the helper types the user's answer into the real page and reads the result back. The helper never solves captchas.

Install (each user, once):

1. Open Challan Check and click **Download the helper** (or get `extension/` from this repo) and unzip it.
2. In Chrome go to `chrome://extensions`, turn on **Developer mode**, click **Load unpacked**, and pick the `challan-check-helper` folder.
3. Reload Challan Check. The page header shows "Browser helper connected".

For a company rollout, IT can publish the extension privately in the Chrome Web Store or force-install it through Chrome policy instead of Developer mode. The helper runs on `http://localhost/*` and `https://*.apollosupplychain.com/*`; if Challan Check is hosted on another address, add it to `content_scripts.matches` in `extension/manifest.json`.

Without the helper, ESIC checks fall back to the server relay, and EPFO cards point to the EPFO website.

## How it works

```
Browser ──► Challan Check server (FastAPI) ──► EMS API (invoice list + PDFs)
                     │
                     ├──► EPFO TRRN search   (captcha shown to the user, answer relayed)
                     └──► ESIC e-Challan     (captcha shown to the user, answer relayed)
```

- `app/ems.py` reads invoices from EMS (`/ems-service/invoice/getInvoiceInfo`), downloads each invoice PDF, and extracts PF receipts/challans (TRRN, wage month, account amounts) and ESIC challan status pages (employer code, period, amount).
- `app/portals.py` opens EPFO/ESIC in a server-side session, returns the captcha image unchanged, and submits the user's answer in the same session. It never reads or solves captchas.
- `app/db.py` keeps invoices, check results and sync history in SQLite (`data/challan_check.db`).
- `app/static/index.html` is the whole UI.

## Run locally

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy .env.example .env        # then fill in EMS_TOKEN etc.
.venv\Scripts\python -m app.sync
.venv\Scripts\python -m uvicorn app.main:app --port 8000
```

Open http://localhost:8000.

## Deploy for the team

1. **Get a service token for EMS.** The app needs an EMS account with read access to invoices for the mappings in `EMS_MAPPINGS`. Don't use a personal login token: it expires (the one used during development expires around 22 Nov 2026) and ties the app to one person. Ask the EMS team for a read-only service account or a long-lived API token.
2. **Pick a host inside Apollo's network**, for example a small Linux VM or the server that runs EMS. It needs outbound HTTPS to `ems.apollosupplychain.com`, `unifiedportal-emp.epfindia.gov.in` and `portal.esic.gov.in`.
3. **Run the container:**
   ```bash
   docker build -t challan-check .
   docker run -d --name challan-check --restart unless-stopped \
     -p 8000:8000 --env-file .env -v challan-check-data:/srv/data challan-check
   docker exec challan-check python -m app.sync     # first load of invoices
   ```
4. **Put it behind HTTPS** on an internal name such as `challan-check.apollosupplychain.com` (the company reverse proxy, or nginx with the company certificate). Restrict it to the office network or VPN, or set `ACCESS_KEY` so users must enter a shared key once.
5. **Keep invoices fresh:** set `SYNC_EVERY_HOURS=6` to re-read EMS automatically, and/or let an admin click **Refresh from EMS** (needs `ADMIN_KEY`).

## Deploy on AWS EC2

1. **Launch an instance** in **ap-south-1 (Mumbai)**. Indian government sites may refuse traffic from other countries. Ubuntu 24.04 or Amazon Linux 2023, `t3.small`, 20 GB disk.
2. **Security group:** allow SSH (22) from your IP only, and HTTP (80) / HTTPS (443) from the office or VPN range. Open to everyone only if you also set `ACCESS_KEY`.
3. **Copy the project** to the server, without `.venv`, `data` or `.env`:
   ```bash
   scp -r app extension deploy Dockerfile docker-compose.yml requirements.txt .env.example .dockerignore ubuntu@<server>:~/challan-check/
   ```
   (or push the folder to a private Git repo and `git clone` it on the server).
4. **Install Docker** on the server: `cd ~/challan-check && bash deploy/ec2-setup.sh`, then log out and back in.
5. **Settings:** `cp .env.example .env && nano .env`. Fill in `EMS_TOKEN`, set a strong `ADMIN_KEY`, and set `SYNC_EVERY_HOURS=6`. If you have a domain pointing at the server, add `SITE_ADDRESS=challan-check.example.com` for automatic HTTPS. Otherwise leave it out and the app serves plain HTTP on the server's IP.
6. **Start it:**
   ```bash
   docker compose up -d --build
   docker compose exec app python -m app.sync    # first load of invoices
   ```
7. Open `http://<server IP>` (or `https://<your domain>`). Each user clicks **Get browser helper** there; the helper they download is already set up for that address.

Update after code changes: copy the changed files again, then `docker compose up -d --build`. Logs: `docker compose logs -f app`.

## Settings (.env)

| Name | Meaning |
|---|---|
| `EMS_TOKEN` | Bearer token for EMS (read-only service account) |
| `EMS_SESSION_ID` | `X-Session-Id` cookie, only if EMS requires it |
| `EMS_MAPPINGS` | Customer–warehouse mapping ids to read |
| `EMS_EXPENSE_IDS` | Expense types to read (`5` = Manpower) |
| `SYNC_FROM` | First invoice month to read, `dd-mm-yyyy` |
| `SYNC_EVERY_HOURS` | Automatic EMS re-read interval; `0` turns it off |
| `ACCESS_KEY` | Optional shared key for all users |
| `ADMIN_KEY` | Key for the **Refresh from EMS** button |
| `DATA_DIR` | Where the database and PDFs are stored |

## Limits to know

- **Scanned invoices** (image-only PDFs, e.g. SSS Services) can't be read; they show as "Scanned, challan not readable".
- **Bare PF challans** (no payment receipt) only carry the grand total, so only the total is compared with EPFO.
- **Government site changes:** if EPFO or ESIC change their pages, the relay reports "page has changed" and `app/portals.py` needs updating.
- An ESIC check shows what is pending for the employer code *now*, so one result covers every month that code appears in.
