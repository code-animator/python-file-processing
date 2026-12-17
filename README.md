# Merchant Inventory Ingestor

A framework-free **Python 3** and **PostgreSQL (`psycopg` v3)** reference service for concurrent, lakh-scale (100,000+ row) merchant inventory file ingestion—paired with a vanilla HTML5/CSS/JS demo interface.

Built as a practical reference for engineers dealing with CPU spikes, database connection timeouts, and memory exhaustion in bulk file-processing microservices.

## Key Engineering Patterns

* **Flat Memory Ingestion (`server.py`):** Streams incoming HTTP upload payloads straight to a temporary disk file in fixed chunks (`STREAM_CHUNK_BYTES`, default 1 MB) and deletes the temp file in a `finally` block.
* **GIL-Free Batch Validation (`processor.py`, `validator.py`):** Slices streamed CSVs into row batches (`CSV_BATCH_ROWS`, default 10,000) and validates them across a shared `ProcessPoolExecutor`. Duplicate SKUs within the same file are pre-aggregated locally before touching PostgreSQL.
* **Partial Failure Isolation:** Malformed rows (missing columns, blank SKUs/quantities, invalid characters, non-integer or non-positive quantities) are captured as structured error records without aborting valid rows in the same upload.
* **Bounded Connections, 1 Read, 1 Write (`db.py`):**
  1. Uses a bounded `psycopg_pool.ConnectionPool` to prevent connection exhaustion under bursty parallel uploads.
  2. Acquires a per-merchant `pg_advisory_xact_lock` so concurrent uploads for the *same* merchant serialize cleanly without blocking *other* merchants.
  3. Performs **one bulk `SELECT`** (`WHERE merchant_id = %s AND sku = ANY(%s)`) to load existing balances.
  4. Merges `existing_balance + uploaded_delta` in memory.
  5. Performs **one atomic write** by streaming merged rows via PostgreSQL `COPY` into an `ON COMMIT DROP` staging table, followed by a single `INSERT ... ON CONFLICT (merchant_id, sku) DO UPDATE`.
* **Step-by-Step Observability (`logger_setup.py`):** Writes rotating logs to `logs/app.log` (plus stdout at `INFO`+) across `DEBUG`, `INFO`, `WARNING`, and `ERROR` levels for every logical stage.

## Project Structure

```text
merchant-inventory-ingestor/
├── logs/
│   └── .gitkeep              # Runtime rotating app.log lands here
├── scripts/
│   └── generate_csv.py       # Generates sample CSVs with intentional malformed rows
├── sql/
│   └── schema.sql            # PostgreSQL inventory table and index definition
├── static/
│   ├── index.html            # Vanilla HTML5 demo UI
│   ├── styles.css            # Framework-free styling
│   └── app.js                # Parallel AJAX (fetch) uploads and inventory lookup
├── config.py                 # Env-driven server, DB, worker pool, and log settings
├── db.py                     # psycopg v3 pool & 1-read / 1-write transactional upsert
├── logger_setup.py           # RotatingFileHandler + console logging setup
├── processor.py              # Chunked CSV reader, ProcessPoolExecutor fan-out, aggregation
├── requirements.txt          # Single dependency: psycopg[binary,pool]>=3.1.18
├── server.py                 # Native ThreadingHTTPServer (API + static files)
└── validator.py              # Pure-Python row-level validation rules
```

## Prerequisites

* **Python 3.10+**
* **PostgreSQL 13+** running locally or accessible over the network

## Local Setup

### 1. Create the Database and Apply the Schema

```bash
createdb -U postgres inventory_db
psql -U postgres -d inventory_db -f sql/schema.sql
```

### 2. Create a Virtual Environment and Install `psycopg`

```bash
python3 -m venv .venv
source .venv/bin/activate   # On Windows: .venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Configure Environment Variables (Optional)

All defaults live in `config.py`. Override any setting via environment variables:

| Variable | Default | Description |
| :--- | :--- | :--- |
| `APP_HOST` | `127.0.0.1` | Bind address for `ThreadingHTTPServer` |
| `APP_PORT` | `8080` | HTTP server port |
| `DB_HOST` | `localhost` | PostgreSQL host |
| `DB_PORT` | `5432` | PostgreSQL port |
| `DB_NAME` | `inventory_db` | Target database name |
| `DB_USER` | `postgres` | PostgreSQL user |
| `DB_PASSWORD` | `postgres` | PostgreSQL password |
| `DB_POOL_MIN` | `2` | Minimum pooled DB connections |
| `DB_POOL_MAX` | `10` | Maximum pooled DB connections |
| `STREAM_CHUNK_BYTES` | `1048576` | Upload stream buffer size (1 MB) |
| `CSV_BATCH_ROWS` | `10000` | Rows per `ProcessPoolExecutor` batch |
| `MAX_WORKERS` | CPU count (fallback `4`) | Worker processes for validation |
| `LOG_LEVEL` | `DEBUG` | File log verbosity (`DEBUG`/`INFO`/`WARNING`/`ERROR`) |
| `LOG_MAX_BYTES` | `10485760` | Max size per log file before rotation (10 MB) |
| `LOG_BACKUP_COUNT` | `5` | Number of rotated log files retained |

### 4. Generate Sample CSV Files

Generate two or more files with intentional bad rows (blank SKUs, special characters, missing quantities, non-integer values) to simulate concurrent merchant uploads:

```bash
python3 scripts/generate_csv.py --out merchant_a.csv --rows 200000 --error-rate 0.02 --unique-skus 25000
python3 scripts/generate_csv.py --out merchant_b.csv --rows 150000 --error-rate 0.03 --unique-skus 20000
```

Expected CSV format (header row optional):

```csv
sku,additional_qty
SKU-000001,25
SKU-000002,10
```

### 5. Run the Server

```bash
python3 server.py
```

Open `http://127.0.0.1:8080` in your browser, attach the generated CSVs to different merchant IDs, and click **Upload All in Parallel**. You can verify `existing_balance + additional_qty` by re-uploading a file for the same merchant and clicking **Fetch Inventory**.

Inspect step-by-step execution timings and partial-failure warnings in:

```bash
tail -f logs/app.log
```

## API Endpoints

### `POST /api/upload?merchant_id=<id>`

Accepts a raw CSV request body (`Content-Type: text/csv`) with a valid `Content-Length` header. Returns ingestion metrics, timing breakdown, and up to 50 sample failed rows:

```json
{
  "merchant_id": "MERCHANT_A",
  "total_rows": 200000,
  "valid_rows": 196000,
  "failed_rows": 4000,
  "unique_skus_updated": 25000,
  "existing_skus": 0,
  "new_skus": 25000,
  "errors_sample": [
    {
      "row": 42,
      "raw": ["", "10"],
      "reason": "Blank SKU value"
    }
  ],
  "timings_ms": {
    "stream_to_disk": 18.4,
    "parse_and_validate": 310.2,
    "db_read": 14.7,
    "db_write": 95.3,
    "total": 438.6
  }
}
```

*(Sample payload structure; actual timings depend on your hardware and PostgreSQL configuration.)*

### `GET /api/inventory?merchant_id=<id>&limit=50`

Returns the most recently updated SKU balances for the specified merchant (`limit` capped at 500).

### `GET /api/health`

Returns `{"status": "ok"}`.

## What's Next: Turning This Into an AI Agent Tool / Skill

This repository solves concurrent, lakh-scale ingestion for human-built microservices.

Now consider what happens when an **AI agent** is handed a 300,000-row merchant inventory CSV and asked to validate, aggregate, and update balances. Feeding raw CSV rows into an LLM context window burns massive token budgets, risks silent arithmetic hallucinations on `existing + delta`, and hits context limits fast.

In Part 2, we'll wrap this exact repository—without rewriting the core engine—into a **deterministic AI Agent Tool / Skill**. The agent won't inspect a single raw CSV row; it will delegate the crunching to Python + PostgreSQL and receive only a compact structured JSON summary back.
