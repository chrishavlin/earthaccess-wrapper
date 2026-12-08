from __future__ import annotations

from pathlib import Path

import pytest
from earthaccess.auth import netrc_path

import create_netrc


def write_netrc(path: Path, text: str) -> None:
    path.write_text(text)
    path.chmod(0o600)


def test_netrc_path_is_isolated(isolated_credentials: Path) -> None:
    assert netrc_path() == isolated_credentials
    assert Path.home() == isolated_credentials.parent
    assert not isolated_credentials.exists()


def test_has_earthdata_entry_missing_file() -> None:
    assert create_netrc.has_earthdata_entry() is False


def test_has_earthdata_entry_other_host_only(isolated_credentials: Path) -> None:
    write_netrc(isolated_credentials, "machine example.com login u password p\n")
    assert create_netrc.has_earthdata_entry() is False


def test_has_earthdata_entry_present(isolated_credentials: Path) -> None:
    write_netrc(isolated_credentials, f"machine {create_netrc.EDL_HOST} login u password p\n")
    assert create_netrc.has_earthdata_entry() is True


def test_has_earthdata_entry_unparseable(isolated_credentials: Path) -> None:
    write_netrc(isolated_credentials, "machine example.com bogus\n")
    with pytest.raises(SystemExit, match="could not be parsed"):
        create_netrc.has_earthdata_entry()


def test_main_without_entry_needs_a_terminal(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.stdin.isatty", lambda: False)
    with pytest.raises(SystemExit, match="run this in a terminal"):
        create_netrc.main()
