"""Command line: refresh the invoice list from EMS.

    python -m app.sync                      # invoice months from SYNC_FROM to this month
    python -m app.sync 01-10-2026 31-10-2026
"""
import sys

from . import ems

if __name__ == "__main__":
    n = ems.sync(*sys.argv[1:3])
    print("Synced %d invoice lines from EMS." % n)
