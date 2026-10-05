"""Isolate scratch files when tests run from different Windows accounts."""
from uuid import uuid4

import pytest


@pytest.hookimpl(tryfirst=True)
def pytest_configure(config):
    # Respect an explicit --basetemp. A new directory per run avoids scanning
    # pytest-of-<username> directories created by another execution account.
    if config.option.basetemp is None:
        scratch_root = config.rootpath / ".pytest-tmp"
        scratch_root.mkdir(exist_ok=True)
        config.option.basetemp = str(scratch_root / f"run-{uuid4().hex}")
