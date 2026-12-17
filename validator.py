import re
from typing import Optional, Tuple

# Allow alphanumeric SKUs with hyphens or underscores (1 to 64 chars)
SKU_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def validate_row(
    row_number: int, raw_row: list[str]
) -> Tuple[bool, Optional[Tuple[str, int]], Optional[dict]]:
    """
    Validate a single CSV row [sku, additional_qty].

    Returns:
        (is_valid, (sku, qty) or None, error_dict or None)
    """
    if not raw_row or len(raw_row) < 2:
        return (
            False,
            None,
            {
                "row": row_number,
                "raw": raw_row,
                "reason": "Missing required columns (expected: sku, additional_qty)",
            },
        )

    sku = raw_row[0].strip()
    qty_raw = raw_row[1].strip()

    if not sku:
        return (
            False,
            None,
            {"row": row_number, "raw": raw_row, "reason": "Blank SKU value"},
        )

    if not SKU_PATTERN.match(sku):
        return (
            False,
            None,
            {
                "row": row_number,
                "raw": raw_row,
                "reason": f"Invalid characters or length in SKU '{sku}'",
            },
        )

    if not qty_raw:
        return (
            False,
            None,
            {
                "row": row_number,
                "raw": raw_row,
                "reason": f"Blank quantity for SKU '{sku}'",
            },
        )

    try:
        qty = int(qty_raw)
    except ValueError:
        return (
            False,
            None,
            {
                "row": row_number,
                "raw": raw_row,
                "reason": f"Non-integer quantity '{qty_raw}' for SKU '{sku}'",
            },
        )

    if qty <= 0:
        return (
            False,
            None,
            {
                "row": row_number,
                "raw": raw_row,
                "reason": f"Quantity must be positive (got {qty}) for SKU '{sku}'",
            },
        )

    return True, (sku, qty), None
