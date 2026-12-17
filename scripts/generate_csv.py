import argparse
import csv
from pathlib import Path
import random


def generate_csv(output_path: Path, rows: int, error_rate: float, unique_skus: int) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    bad_count = 0

    with output_path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["sku", "additional_qty"])

        for i in range(1, rows + 1):
            if random.random() < error_rate:
                bad_count += 1
                kind = bad_count % 4
                if kind == 0:
                    writer.writerow(["", "10"])  # Blank SKU
                elif kind == 1:
                    writer.writerow([f"SKU@{i}$!", "5"])  # Invalid characters
                elif kind == 2:
                    writer.writerow([f"SKU-{i % unique_skus:06d}", ""])  # Blank quantity
                else:
                    writer.writerow([f"SKU-{i % unique_skus:06d}", "abc"])  # Non-integer
            else:
                sku = f"SKU-{random.randint(1, unique_skus):06d}"
                qty = random.randint(1, 50)
                writer.writerow([sku, qty])

    print(f"Generated {rows} rows ({bad_count} intentional errors) -> {output_path}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Generate test merchant inventory CSV files")
    parser.add_argument("--out", type=Path, default=Path("sample_200k.csv"), help="Output CSV path")
    parser.add_argument("--rows", type=int, default=200000, help="Total data rows to generate")
    parser.add_argument("--error-rate", type=float, default=0.02, help="Fraction of malformed rows")
    parser.add_argument("--unique-skus", type=int, default=25000, help="Distinct SKU pool size")
    args = parser.parse_args()

    generate_csv(args.out, args.rows, args.error_rate, args.unique_skus)
