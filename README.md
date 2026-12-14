# DB Import

A small web app for loading CSV / TSV test data into SQL Server and working with
the tables afterwards. It runs in Docker and opens at http://localhost:5000.

## Features

- **Import** — in the **Import** tab, choose a `.csv` (comma) or
  `.tsv` (tab) file; the file name is used as the table name (`MDNNOP.csv`,
  `MDNNOP.tsv` or `MDNNOP (1).csv` → `MDNNOP`). A value in double quotes may
  contain the separator, and the quotes are removed (`""` inside stands for one
  `"`). The file may have a header row or not: the preview fetches the table's
  columns in the chosen schema and compares the first row with them.
  - every value is a column name (100%) → **header**: columns are matched
    **by name**, in any order
  - no value is a column name (0%) → **no header**: values are matched
    **by position**
  - anything in between, even one value → a **warning** listing the values
    that are not column names; choose **Header** (those columns are skipped)
    or **Data row**. The default is Header when more than half match.
  The preview also lists the lines that do not have the expected number of
  values, and the import asks for confirmation before replacing the table's
  rows. For text fields, choose **Right trim (half-width / full-width spaces)** (the default)
  or **Keep trailing spaces**. Both options preserve leading spaces. Blank
  values become NULL, or the type's default for NOT NULL columns.
  UTF-8 and Shift-JIS files both work.
  After a successful CSV / TSV import, **Download SQL** appears in Import Results.
  The UTF-8 `.sql` file starts with `DELETE FROM schema.table;`, followed by
  `INSERT INTO schema.table` and a `VALUES` block with one tuple per row.
  Numeric columns use unquoted numbers; text uses `N'...'` literals, preserving
  leading zeros, Japanese text, and escaped quotes. NULLs and required-column
  defaults match the import. Full-width mappings omit the column list; partial
  mappings include it so database defaults still apply to omitted columns.
  Large exports split inserts into groups of at most 1,000 rows. Run the script
  against an existing matching table to replace its rows. Database defaults and
  triggers run again. Imports with row errors do not offer a SQL download.
  Downloads expire one hour after completion, or when the app restarts.
- **CSV → TSV** — for CSV files from systems that do not quote values, where a
  file name such as `a,b,c.pdf` is split into several cells. The table comes
  from the file name and its columns are read from the database. Type the
  table's file-name columns into the required **File-name columns** box,
  separated by commas (`MSHHKP`: `SHKTRM, SHKFL1, SHKFL2, SHKFL3`; any other
  table, e.g. `COL1, COL2`); without them nothing is converted. A line with
  one cell per table column (empty cells at the end of the line are dropped)
  just has its commas changed to tabs. Otherwise, in the file-name columns, a
  cell that is neither blank nor ending in one of the known extensions
  (`FILE_EXTENSIONS` in `db_import/delimited.py`: pdf, docx, xlsx, jpg, xls,
  doc, png, txt, tif, jpeg, pptx, gif, ppt, any letter case) is joined with
  the next cell, so text like `JN75 0.35GR` is not taken for the end of a file
  name.
  Every other comma becomes a tab. A value that itself contains a tab (e.g. a
  memo pasted from Excel) is written in double quotes, `"a<TAB>b"`, so it stays
  one value; the TSV import removes the quotes and keeps the tab. A header row is kept, and
  the encoding (UTF-8 or Shift-JIS) and line endings stay the same. Rows that
  do not come out to exactly one value per column are left out of the TSV and
  listed with their CSV line number so they can be fixed by hand.
  **Download error CSV** saves just those lines, unchanged (plus the header
  row, if any), as `TABLE (errors).csv`; fix them and convert that file again.
- **Data Check** — check a CSV (comma) or TSV (tab) file against its table
  before importing it: every value is compared with its column's type, length
  and precision from the database, and rows with the wrong number of values
  are listed. A header row is found the same way as in the import, and a
  partial match is shown as a warning. Use the same trailing-space option as
  the planned import. The import log uses the option selected at import time.
- **SQL Generate** produces a downloadable SQL script from a CSV or TSV using
  the selected trailing-space option. It reads only the target table's column
  metadata.
- **Update notification** — when a new version is released, the app shows an
  "Update available" popup with the changes.

## Install

You need **Git** and **Docker Desktop**. The repo is private, so you need read
access on GitHub.

```bash
git clone https://github.com/aungmyomyat-gic/db-import.git
cd db-import
docker compose up -d --build
```

`bash setup.sh` is a shortcut for `docker compose up -d --build`.

`docker-compose.yml` joins the `icl-lv-core-system_sazaby-network` Docker
network, so start the ICL core system first. The project folder is mounted
into the container, so a `git pull` updates the app straight away.

Open http://localhost:5000, go to **Connection**, and enter your SQL Server
details. They are saved in `./data` and kept across updates.

> If SQL Server runs on your own computer (not in Docker), use
> `host.docker.internal` as the host.

## Update

When the app shows **Update available**, go to **About** → **Updates**, click
**Update to vX.Y.Z**, then **Update now** in the popup. This works only on the
`main` branch. It runs `git pull --ff-only` for `main` inside the container,
using the project folder mounted at `/app`. Flask debug mode reloads the code;
reload the page afterwards.
If the app says `Dockerfile` or `requirements.txt` changed, run this in the
project folder:

```bash
docker compose up -d --build
```

To update manually, run these commands in the project folder, then reload the
page:

```bash
git pull --ff-only origin main
docker compose up -d --build
```

## Stop / start

```bash
docker compose down     # stop
docker compose up -d    # start again
```

## Troubleshooting

| Problem | Fix |
| --- | --- |
| `No SQL Server ODBC driver found inside container` | Rebuild: `docker compose up -d --build` |
| Can't connect to a database on your own PC | Use `host.docker.internal` as the host and check SQL Server listens on port 1433 |
| Port 5000 is already in use | Change `"5000:5000"` to e.g. `"5050:5000"` in `docker-compose.yml`, then open http://localhost:5050 |
| `git pull` fails during an in-app or manual update | You have local changes in the folder. Run `git status`, then `git stash` or discard them, and run the update again |

---

## Development (maintainer)

Run the CSV import/SQL download tests with the project's dependencies installed:

```bash
python -m unittest discover -s tests -v
```

Flask and pyodbc are installed in the Docker image, so you can also run:

```bash
docker compose run --rm web python -m unittest discover -s tests -v
```

Tests patch `db_import.config.CONFIG_PATH` and pyodbc via `tests/db_patch.py`,
using temporary config files and a simulated database, never a real database.

```bash
docker compose up --build
```

`docker-compose.yml` mounts the source into the container with Flask debug on,
so code and template changes apply without a rebuild. Rebuild only when
`Dockerfile` or `requirements.txt` changes.

| File | What it is |
| --- | --- |
| `app.py` | Thin entrypoint: `create_app()` and `app.run` |
| `db_import/__init__.py` | Flask app factory (`create_app`) |
| `db_import/routes/` | Flask blueprints, one per area (see below) |
| `db_import/config.py` | Load and save connection settings |
| `db_import/db.py` | ODBC connection strings and connection checks |
| `db_import/delimited.py` | CSV / TSV parsing, header checks and CSV → TSV |
| `db_import/datacheck.py` | Validate data against database column metadata |
| `db_import/importer.py` | Column mapping and batched database inserts |
| `db_import/import_runner.py` | Background import and SQL generation runners |
| `db_import/import_jobs.py` | Job state, progress and SQL download storage |
| `db_import/sql_export.py` | SQL identifiers, literals and script output |
| `db_import/values.py` | Value conversion and defaults for required columns |
| `db_import/text.py` | Text normalization and invisible-character cleanup |
| `db_import/updater.py` | Version checks and in-app self-update via git pull |
| `templates/index.html` | The whole UI (HTML, CSS and JS in one file) |
| `tests/` | Unit tests and database test helpers |
| `version.json` | Current version, release notes and the update-check URL |
| `release.sh` | Release script (see below) |
| `setup.sh` | Start Docker with `docker compose up -d --build` |

In `db_import/routes/`, `main.py` serves the UI, version checks and updates;
`settings.py` handles connection settings and schemas; `files.py` handles
uploads and previews; `csv_tools.py` handles conversion, data checks and header
checks; `imports.py` handles imports, status, SQL downloads and SQL generation.
`common.py` provides shared route helpers.

### Releasing

Work on `dev`. When it's steady, commit everything and run:

```bash
./release.sh minor --dry-run   # preview
./release.sh minor             # 1.1.0 → 1.2.0  new features
./release.sh patch             # 1.1.0 → 1.1.1  bug fixes
```

The script builds release notes from commit messages since the last `v*` tag,
bumps `version.json`, merges `dev` → `main`, tags and pushes. Finally, paste the
printed `version.json` into the Gist that `update_url` points to — running apps
check it (at most every 5 minutes) and show the update popup.
