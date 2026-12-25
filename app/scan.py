from __future__ import annotations

import logging
import sys

from .config import Settings
from .db import init_db
from .scanner import run_scan


def main() -> int:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    settings = Settings()
    init_db(settings.database_path)
    report = run_scan(settings)
    print(report.summary())
    return 1 if report.scan_error else 0


if __name__ == "__main__":
    sys.exit(main())
