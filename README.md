# earthaccess-wrapper

Some basic wrapping of NASA's
[earthaccess](https://earthaccess.readthedocs.io/en/stable/user/) for repetive tasks I find myself doing.

Currently covers one collection:

| Collection | Short name | Version | Contents |
| --- | --- | --- | --- |
| `inst3_3d_asm_Np` | `M2I3NPASM` | 5.12.4 | 3-hourly instantaneous assimilated meteorological fields on 42 pressure levels, 0.5° x 0.625° |

One granule per day: 8 time steps, about 1.1 GB.

## Setup

This is a [uv project](https://docs.astral.sh/uv/guides/projects/): the scripts
share the dependencies in `pyproject.toml` (pinned in `uv.lock`) and one
environment in `.venv/`.

```bash
uv sync                 # create / update .venv
uv add xarray           # add a dependency for all scripts
uv run search.py ...    # run a script in the environment
```

`uv run` syncs the environment itself, so `uv sync` is only needed if you want
to activate `.venv` directly or point an editor at it.

## Search

```bash
uv run search.py 2020-01-01
```

It prints the granule for that day with its HTTPS, S3 and OPeNDAP links.
Searching CMR needs no Earthdata login.

### Options

| Option | Meaning |
| --- | --- |
| `--list-collections [FILTER]` | list all MERRA-2 collections (short name, version, title) and exit; `FILTER` keeps those whose short name or title contains it |
| `--list-fields` | list the collection's variables (name, units, dimensions) and exit |
| `--fields T,U,V` | variables to subset; validated against the collection's CMR variable records |
| `--bbox W S E N` | region subset in degrees, longitudes in [-180, 180] |
| `--json` | machine-readable output |

```bash
uv run search.py --list-collections inst3_3d
uv run search.py --list-fields
uv run search.py 2020-01-01 --fields T,PS --bbox -125 30 -100 50
uv run search.py 2020-01-01 --fields T --json
```

`--list-collections` is how to find the catalogue short name (e.g. `M2I3NPASM`)
for a MERRA-2 file-spec name (e.g. `inst3_3d_asm_Np`); the collection this
script searches is marked with `*`. The date is not needed with either
`--list-` option.

### How subsetting works

The granule files themselves are global and hold every variable, so a subset
cannot be expressed in the CMR search. Instead `--fields` / `--bbox` are turned
into an OPeNDAP (DAP4) constraint expression and appended to the granule's
OPeNDAP link, giving a `subset` URL that returns a NetCDF-4 file with only the
requested variables and grid cells.

- The bbox is snapped inward to the MERRA-2 grid (`lon = -180 + 0.625 i`,
  `lat = -90 + 0.5 j`); the report shows the snapped bounds and point counts.
- Coordinate variables (`time`, `lev`, `lat`, `lon`) are always included.
- All 8 time steps and all 42 levels are kept.
- A bbox crossing the antimeridian (west > east) is rejected.
- The reported size is uncompressed float32, so an upper bound.

## Status

- [x] search for a single day
- [x] build field / region subset URLs
- [ ] download (full granule via `earthaccess.download`, subset via the OPeNDAP URL)

The subset URLs have not been fetched yet: OPeNDAP requires a login, and no
credentials are set up on this machine. Confirming they return what is expected
is the first job of the download step.

## Credentials (needed for download)

1. Create an [Earthdata Login](https://urs.earthdata.nasa.gov/) account.
2. Approve the "NASA GESDISC DATA ARCHIVE" application for the account
   ([instructions](https://disc.gsfc.nasa.gov/earthdata-login)).
3. Store the credentials in `~/.netrc` with `create_netrc.py`:

   ```bash
   uv run create_netrc.py
   ```

   A `.netrc` holds one login per host, so yours may already contain entries
   for other services. The script only looks at the
   `urs.earthdata.nasa.gov` entry:

   - If there is no such entry (or no `~/.netrc` at all), it prompts for your
     Earthdata username and password, checks them, and adds the entry. Entries
     for other hosts are kept.
   - If the entry exists, it logs in with it, prints the username, and changes
     nothing. To switch accounts, edit that entry by hand.
   - If the stored entry is rejected, or the file cannot be parsed, it stops
     with a message and leaves the file alone.

   To write the entry by hand instead, the format is:

   ```
   machine urs.earthdata.nasa.gov login <username> password <password>
   ```

   `EARTHDATA_USERNAME` / `EARTHDATA_PASSWORD` environment variables also work
   in place of a `.netrc`.
