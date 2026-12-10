"""The checkout-only research entry point remains reproducible and provider-free."""

from __future__ import annotations

import socket
import subprocess
import sys
from importlib import import_module
from pathlib import Path

import pytest


def test_minimality_main_verifies_without_network_or_process_dispatch(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.syspath_prepend(Path(__file__).parents[2])
    study = import_module("research.minimality.study")

    def forbidden(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("research attempted network or process dispatch")

    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(sys, "argv", ["minimality-study", "--verify"])
    study.main()
    assert capsys.readouterr().out == "Minimality design checks verified.\n"
