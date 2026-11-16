"""Settings, all from environment variables (see .env.example)."""
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_env_file():
    # Minimal .env support so local runs need no extra package
    env = BASE_DIR / ".env"
    if not env.exists():
        return
    for line in env.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


_load_env_file()

DATA_DIR = Path(os.environ.get("DATA_DIR", BASE_DIR / "data"))
DB_PATH = DATA_DIR / "challan_check.db"
PDF_DIR = DATA_DIR / "pdfs"

# EMS read access
EMS_BASE = os.environ.get("EMS_BASE", "https://ems.apollosupplychain.com")
EMS_TOKEN = os.environ.get("EMS_TOKEN", "")            # Bearer token of a read-only EMS account
EMS_SESSION_ID = os.environ.get("EMS_SESSION_ID", "")  # X-Session-Id cookie, if EMS needs it
EMS_MAPPINGS = os.environ.get("EMS_MAPPINGS", "84,88,117,119,124,160,161,162,175,383,409,421,425")
EMS_EXPENSE_IDS = os.environ.get("EMS_EXPENSE_IDS", "5")  # 5 = Manpower
SYNC_FROM = os.environ.get("SYNC_FROM", "01-04-2026")    # dd-mm-yyyy, start of the invoice-month range
SYNC_EVERY_HOURS = float(os.environ.get("SYNC_EVERY_HOURS", "0"))  # 0 = only on demand

# Access
ACCESS_KEY = os.environ.get("ACCESS_KEY", "")  # if set, users must enter it once
ADMIN_KEY = os.environ.get("ADMIN_KEY", "")    # needed to trigger an EMS sync from the web

# Government portals
CAPTCHA_TTL_SECONDS = 240  # captchas expire on the portals after a few minutes
