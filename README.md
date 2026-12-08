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
uv run search.py 2020-01-01               # a single day
uv run search.py 2020-01-01 2020-01-07    # an inclusive date range
```

It prints the granule for each day with its HTTPS, S3 and OPeNDAP links.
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

## Download

`download.py` fetches the granules listed in a manifest, which is the output of
`search.py --json`. It needs an Earthdata login (see [Credentials](#credentials-needed-for-download)).

```bash
uv run search.py 2020-01-01 2020-01-07 --fields T,PS --bbox -125 30 -100 50 --json > jan.json
uv run download.py jan.json --dry-run     # show what would be fetched
uv run download.py jan.json -o data/
uv run search.py 2020-01-01 --fields T --json | uv run download.py - -o data/
```

If the search used `--fields` / `--bbox`, the subsets are downloaded; otherwise
the full granule files are. Files are fetched one at a time.

| Option | Meaning |
| --- | --- |
| `-o DIR` | output directory, default `data/`; files are written flat into it |
| `--full` | download the full granule files even if the manifest describes a subset |
| `--overwrite` | re-download files that already exist |
| `--dry-run` | list the target files and estimated total size, then exit |
| `--retries N` | extra attempts per granule after a failure, default 3 |

### Output files

- Full granules keep their name: `MERRA2_400.inst3_3d_asm_Np.20200101.nc4`.
- Subsets get a suffix with a hash of the subset request:
  `MERRA2_400.inst3_3d_asm_Np.20200101.sub-93ebed5a.nc4`. The same fields and
  bbox always give the same hash, and different subsets never overwrite each
  other.
- A copy of the manifest is written next to the subsets as
  `manifest.sub-93ebed5a.json`, so the hash can be traced back to its fields
  and bbox. It is the manifest of the latest run that used that subset.

### Resuming and failures

- A file is written as `<name>.part` and renamed once complete, so a file
  without `.part` is always whole. Existing files are skipped, so re-running the
  same command fetches only what is missing.
- Each download is checked to be a NetCDF-4 (HDF5) file and, where the server
  reports a length, to be complete.
- Server errors and dropped connections are retried with a growing delay; a
  rejected request (e.g. a bad constraint) is not. A granule that still fails
  is reported and the run moves on, ending with a non-zero exit status.
- A rejected login stops the run at once.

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
