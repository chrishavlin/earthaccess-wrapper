"""Make sure ~/.netrc holds an Earthdata Login entry, adding one if needed.

Other hosts' entries in an existing .netrc are left untouched.
"""

from __future__ import annotations

import netrc
import sys

import earthaccess
from earthaccess.auth import netrc_path
from earthaccess.exceptions import LoginAttemptFailure

EDL_HOST = "urs.earthdata.nasa.gov"


def has_earthdata_entry() -> bool:
    path = netrc_path()
    if not path.is_file():
        return False
    try:
        return EDL_HOST in netrc.netrc(str(path)).hosts
    except netrc.NetrcParseError as err:
        sys.exit(f"{path} could not be parsed, fix it before adding an entry: {err}")


def main() -> None:
    path = netrc_path()
    if has_earthdata_entry():
        try:
            auth = earthaccess.login(strategy="netrc")
        except LoginAttemptFailure:
            auth = None
        if auth is None or not auth.authenticated:
            sys.exit(f"{path} has an entry for {EDL_HOST}, but logging in with it failed. Correct that entry by hand.")
        print(f"{path} already has an entry for {EDL_HOST}; logged in as {auth.username}. Nothing changed.")
        print(f"To switch accounts, edit the '{EDL_HOST}' entry in that file.")
        return

    if not sys.stdin.isatty():
        sys.exit(f"No entry for {EDL_HOST} in {path}; run this in a terminal to be prompted for credentials.")
    try:
        auth = earthaccess.login(strategy="interactive", persist=True)
    except LoginAttemptFailure:
        auth = None
    if auth is None or not auth.authenticated:
        sys.exit(f"Login failed; {path} was not changed.")
    print(f"Added an entry for {EDL_HOST} to {path}; logged in as {auth.username}.")


if __name__ == "__main__":
    main()
