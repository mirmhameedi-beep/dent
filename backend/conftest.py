"""Keep application databases out of reach of the whole backend test session.

The staging API connects to and migrates whatever these variables name when it
boots. Tests that need a database use ``DENT_TEST_DSN`` through
``persistence.tests.db_guard``. This runs before any test module is imported.
"""
from __future__ import annotations

import os

for _name in ("DENT_STAGING_DSN", "DENT_STAGE21_DSN"):
    os.environ.pop(_name, None)
