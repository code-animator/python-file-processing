import hashlib
import struct
import time
from typing import Dict, List

from psycopg_pool import ConnectionPool

import config
from logger_setup import get_logger

logger = get_logger("db")

_POOL: ConnectionPool | None = None


def get_db_pool() -> ConnectionPool:
    global _POOL
    if _POOL is None:
        logger.info(
            "Creating PostgreSQL ConnectionPool (min=%d, max=%d, db=%s@%s:%d)",
            config.DB_POOL_MIN,
            config.DB_POOL_MAX,
            config.DB_NAME,
            config.DB_HOST,
            config.DB_PORT,
        )
        _POOL = ConnectionPool(
            conninfo=config.get_dsn(),
            min_size=config.DB_POOL_MIN,
            max_size=config.DB_POOL_MAX,
            open=True,
        )
    return _POOL


def close_db_pool() -> None:
    global _POOL
    if _POOL is not None:
        logger.info("Closing PostgreSQL ConnectionPool")
        _POOL.close()
        _POOL = None


def _merchant_lock_key(merchant_id: str) -> int:
    """Derive a deterministic signed 64-bit integer key for pg_advisory_xact_lock."""
    digest = hashlib.blake2b(merchant_id.encode("utf-8"), digest_size=8).digest()
    return struct.unpack(">q", digest)[0]


def apply_inventory_updates(merchant_id: str, sku_deltas: Dict[str, int]) -> dict:
    """
    Execute the core 1-read + 1-write transactional pattern for a merchant upload:
      1. Acquire a per-merchant advisory lock so same-merchant uploads serialize
         without blocking other merchants.
      2. Perform ONE bulk SELECT to fetch existing balances for all uploaded SKUs.
      3. Merge (existing_balance + uploaded_delta) in memory.
      4. Perform ONE bulk COPY + UPSERT write transaction.
    """
    if not sku_deltas:
        logger.info("No valid SKUs to persist for merchant=%s; skipping DB write", merchant_id)
        return {"db_read_ms": 0.0, "db_write_ms": 0.0, "existing_skus": 0, "new_skus": 0}

    pool = get_db_pool()
    lock_key = _merchant_lock_key(merchant_id)
    skus = list(sku_deltas.keys())

    try:
        with pool.connection() as conn:
            with conn.transaction():
                with conn.cursor() as cur:
                    logger.debug(
                        "Acquiring advisory lock key=%d for merchant=%s",
                        lock_key,
                        merchant_id,
                    )
                    cur.execute("SELECT pg_advisory_xact_lock(%s)", (lock_key,))

                    # --- 1 DB READ ---
                    read_start = time.perf_counter()
                    cur.execute(
                        """
                        SELECT sku, balance_qty
                        FROM inventory
                        WHERE merchant_id = %s AND sku = ANY(%s)
                        """,
                        (merchant_id, skus),
                    )
                    existing_balances = {row[0]: row[1] for row in cur.fetchall()}
                    db_read_ms = round((time.perf_counter() - read_start) * 1000, 2)
                    logger.debug(
                        "DB read complete for merchant=%s: requested=%d existing=%d duration_ms=%.2f",
                        merchant_id,
                        len(skus),
                        len(existing_balances),
                        db_read_ms,
                    )

                    # --- IN-MEMORY MERGE ---
                    merged_rows = []
                    existing_count = 0
                    new_count = 0
                    for sku, delta in sku_deltas.items():
                        if sku in existing_balances:
                            existing_count += 1
                            new_balance = existing_balances[sku] + delta
                        else:
                            new_count += 1
                            new_balance = delta
                        merged_rows.append((merchant_id, sku, new_balance))

                    # --- 1 DB WRITE (COPY to temp stage + atomic UPSERT) ---
                    write_start = time.perf_counter()
                    cur.execute(
                        """
                        CREATE TEMP TABLE tmp_inventory_stage (
                            merchant_id VARCHAR(64) NOT NULL,
                            sku         VARCHAR(64) NOT NULL,
                            balance_qty BIGINT      NOT NULL
                        ) ON COMMIT DROP
                        """
                    )
                    with cur.copy(
                        "COPY tmp_inventory_stage (merchant_id, sku, balance_qty) FROM STDIN"
                    ) as copy:
                        for row in merged_rows:
                            copy.write_row(row)

                    cur.execute(
                        """
                        INSERT INTO inventory (merchant_id, sku, balance_qty, updated_at)
                        SELECT merchant_id, sku, balance_qty, NOW()
                        FROM tmp_inventory_stage
                        ON CONFLICT (merchant_id, sku)
                        DO UPDATE SET
                            balance_qty = EXCLUDED.balance_qty,
                            updated_at  = NOW()
                        """
                    )
                    db_write_ms = round((time.perf_counter() - write_start) * 1000, 2)

        logger.info(
            "DB transaction committed for merchant=%s: existing=%d new=%d read_ms=%.2f write_ms=%.2f",
            merchant_id,
            existing_count,
            new_count,
            db_read_ms,
            db_write_ms,
        )
        return {
            "db_read_ms": db_read_ms,
            "db_write_ms": db_write_ms,
            "existing_skus": existing_count,
            "new_skus": new_count,
        }

    except Exception as exc:
        logger.error(
            "DB transaction failed and rolled back for merchant=%s: %s",
            merchant_id,
            exc,
            exc_info=True,
        )
        raise


def get_merchant_inventory(merchant_id: str, limit: int = 100) -> List[dict]:
    """Fetch recent inventory rows for a merchant for UI verification."""
    pool = get_db_pool()
    with pool.connection() as conn:
        with conn.cursor() as cur:
            cur.execute(
                """
                SELECT sku, balance_qty, updated_at
                FROM inventory
                WHERE merchant_id = %s
                ORDER BY updated_at DESC, sku ASC
                LIMIT %s
                """,
                (merchant_id, limit),
            )
            rows = cur.fetchall()

    return [
        {"sku": r[0], "balance_qty": r[1], "updated_at": r[2].isoformat()}
        for r in rows
    ]
