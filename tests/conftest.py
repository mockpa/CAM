# SPDX-License-Identifier: GPL-3.0-or-later
"""The tests run against the planned machine (ATC, A axis, machine/printnc_provisional.json):
it has every feature they exercise. tests/test_machine_import.py covers the real machine."""
import pytest

from camcore.check import PROVISIONAL_MACHINE


@pytest.fixture(autouse=True)
def provisional_machine(monkeypatch):
    monkeypatch.setenv("CAMCORE_MACHINE", str(PROVISIONAL_MACHINE))
