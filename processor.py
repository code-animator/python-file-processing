from concurrent.futures import ProcessPoolExecutor, as_completed
import csv
from pathlib import Path
import time
from typing import Dict, List, Tuple

import config
from logger_setup import get_logger
from validator import validate_row

logger = get_logger("processor")

_POOL: ProcessPoolExecutor | None = None


def get_worker_pool() -> ProcessPoolExecutor:
    """Return a lazily initialized process pool shared across concurrent requests."""
    global _POOL
    if _POOL is None:
        logger.info("Initializing ProcessPoolExecutor with max_workers=%d", config.MAX_WORKERS)
        _POOL = ProcessPoolExecutor(max_workers=config.MAX_WORKERS)
    return _POOL


def shutdown_worker_pool() -> None:
    global _POOL
    if _POOL is not None:
        logger.info("Shutting down ProcessPoolExecutor")
        _POOL.shutdown(wait=True)
        _POOL = None


def _process_batch(
    batch: List[Tuple[int, List[str]]]
) -> Tuple[Dict[str, int], List[dict], int]:
    """
    Worker function executed in a separate process to bypass the GIL.
    Validates a batch of rows and aggregates valid SKU quantities locally.
    """
    local_deltas: Dict[str, int] = {}
    local_errors: List[dict] = []
    valid_count = 0

    for row_number, raw_row in batch:
        is_valid, parsed, err = validate_row(row_number, raw_row)
        if is_valid and parsed is not None:
            sku, qty = parsed
            local_deltas[sku] = local_deltas.get(sku, 0) + qty
            valid_count += 1
        elif err is not None:
            local_errors.append(err)

    return local_deltas, local_errors, valid_count


def _is_header_row(row: List[str]) -> bool:
    if len(row) < 2:
        return False
    col0 = row[0].strip().lower()
    col1 = row[1].strip().lower()
    return col0 in {"sku", "product_sku", "item_sku"} and not col1.lstrip("-").isdigit()


def process_csv_file(
    file_path: Path, merchant_id: str, error_sample_limit: int = 50
) -> dict:
    """
    Stream a CSV file from disk in fixed row batches, fan out CPU-bound
    validation across worker processes, and merge per-SKU deltas in memory.
    """
    start_ts = time.perf_counter()
    logger.info("Starting CSV processing for merchant=%s file=%s", merchant_id, file_path.name)

    pool = get_worker_pool()
    futures = []
    current_batch: List[Tuple[int, List[str]]] = []
    total_rows = 0
    batch_index = 0

    with file_path.open("r", encoding="utf-8-sig", newline="") as handle:
        reader = csv.reader(handle)
        for line_idx, row in enumerate(reader, start=1):
            if line_idx == 1 and _is_header_row(row):
                logger.debug("Skipping CSV header row for merchant=%s: %s", merchant_id, row)
                continue

            total_rows += 1
            current_batch.append((line_idx, row))

            if len(current_batch) >= config.CSV_BATCH_ROWS:
                batch_index += 1
                logger.debug(
                    "Dispatching batch #%d (%d rows) for merchant=%s",
                    batch_index,
                    len(current_batch),
                    merchant_id,
                )
                futures.append(pool.submit(_process_batch, current_batch))
                current_batch = []

        if current_batch:
            batch_index += 1
            logger.debug(
                "Dispatching final batch #%d (%d rows) for merchant=%s",
                batch_index,
                len(current_batch),
                merchant_id,
            )
            futures.append(pool.submit(_process_batch, current_batch))

    aggregated_deltas: Dict[str, int] = {}
    errors: List[dict] = []
    valid_rows = 0
    failed_rows = 0

    for future in as_completed(futures):
        local_deltas, local_errors, batch_valid = future.result()
        valid_rows += batch_valid
        failed_rows += len(local_errors)

        for sku, qty in local_deltas.items():
            aggregated_deltas[sku] = aggregated_deltas.get(sku, 0) + qty

        if len(errors) < error_sample_limit and local_errors:
            remaining = error_sample_limit - len(errors)
            errors.extend(local_errors[:remaining])

    elapsed_ms = round((time.perf_counter() - start_ts) * 1000, 2)

    if failed_rows > 0:
        logger.warning(
            "Validation completed with partial failures for merchant=%s: total=%d valid=%d failed=%d duration_ms=%.2f",
            merchant_id,
            total_rows,
            valid_rows,
            failed_rows,
            elapsed_ms,
        )
    else:
        logger.info(
            "Validation completed cleanly for merchant=%s: total=%d valid=%d unique_skus=%d duration_ms=%.2f",
            merchant_id,
            total_rows,
            valid_rows,
            len(aggregated_deltas),
            elapsed_ms,
        )

    return {
        "total_rows": total_rows,
        "valid_rows": valid_rows,
        "failed_rows": failed_rows,
        "unique_skus": len(aggregated_deltas),
        "sku_deltas": aggregated_deltas,
        "errors_sample": errors,
        "parse_validate_ms": elapsed_ms,
    }
