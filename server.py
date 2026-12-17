from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
from pathlib import Path
import tempfile
import time
from urllib.parse import parse_qs, urlparse

import config
import db
from logger_setup import get_logger
import processor

logger = get_logger("server")


class InventoryRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args) -> None:
        # Route BaseHTTPRequestHandler access logs through our structured logger
        logger.debug("HTTP %s - %s", self.address_string(), format % args)

    def _send_json(self, status: HTTPStatus, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_static(self, rel_path: str) -> None:
        target = "index.html" if rel_path in ("", "/") else rel_path.lstrip("/")
        file_path = (config.STATIC_DIR / target).resolve()

        # Prevent directory traversal outside STATIC_DIR
        if not str(file_path).startswith(str(config.STATIC_DIR.resolve())) or not file_path.is_file():
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Not found"})
            return

        mime_type, _ = mimetypes.guess_type(str(file_path))
        data = file_path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", f"{mime_type or 'application/octet-stream'}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        query = parse_qs(parsed.query)

        if parsed.path == "/api/health":
            self._send_json(HTTPStatus.OK, {"status": "ok"})
            return

        if parsed.path == "/api/inventory":
            merchant_id = (query.get("merchant_id") or [""])[0].strip()
            if not merchant_id:
                self._send_json(HTTPStatus.BAD_REQUEST, {"error": "merchant_id is required"})
                return
            limit_raw = (query.get("limit") or ["50"])[0]
            limit = max(1, min(int(limit_raw) if limit_raw.isdigit() else 50, 500))
            try:
                items = db.get_merchant_inventory(merchant_id, limit=limit)
                self._send_json(
                    HTTPStatus.OK,
                    {"merchant_id": merchant_id, "count": len(items), "items": items},
                )
            except Exception as exc:
                logger.error("Failed to fetch inventory for merchant=%s: %s", merchant_id, exc)
                self._send_json(HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "Database error"})
            return

        self._serve_static(parsed.path)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/upload":
            self._send_json(HTTPStatus.NOT_FOUND, {"error": "Endpoint not found"})
            return

        query = parse_qs(parsed.query)
        merchant_id = (query.get("merchant_id") or [""])[0].strip()
        if not merchant_id:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "merchant_id query param is required"})
            return

        content_length_raw = self.headers.get("Content-Length")
        if not content_length_raw or not content_length_raw.isdigit():
            self._send_json(HTTPStatus.LENGTH_REQUIRED, {"error": "Valid Content-Length header required"})
            return

        content_length = int(content_length_raw)
        if content_length <= 0:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": "Empty request body"})
            return

        req_start = time.perf_counter()
        logger.info(
            "Received upload request: merchant=%s size_bytes=%d",
            merchant_id,
            content_length,
        )

        tmp_path: Path | None = None
        try:
            # Stream payload directly to a temp file in fixed chunks to keep RAM flat
            stream_start = time.perf_counter()
            with tempfile.NamedTemporaryFile(
                mode="wb", prefix=f"inv_{merchant_id}_", suffix=".csv", delete=False
            ) as tmp_file:
                tmp_path = Path(tmp_file.name)
                remaining = content_length
                while remaining > 0:
                    chunk = self.rfile.read(min(config.STREAM_CHUNK_BYTES, remaining))
                    if not chunk:
                        break
                    tmp_file.write(chunk)
                    remaining -= len(chunk)

            stream_ms = round((time.perf_counter() - stream_start) * 1000, 2)
            logger.debug(
                "Streamed upload to temp file=%s for merchant=%s in %.2f ms",
                tmp_path.name,
                merchant_id,
                stream_ms,
            )

            proc_result = processor.process_csv_file(tmp_path, merchant_id)
            db_result = db.apply_inventory_updates(merchant_id, proc_result["sku_deltas"])
            total_ms = round((time.perf_counter() - req_start) * 1000, 2)

            response_payload = {
                "merchant_id": merchant_id,
                "total_rows": proc_result["total_rows"],
                "valid_rows": proc_result["valid_rows"],
                "failed_rows": proc_result["failed_rows"],
                "unique_skus_updated": proc_result["unique_skus"],
                "existing_skus": db_result["existing_skus"],
                "new_skus": db_result["new_skus"],
                "errors_sample": proc_result["errors_sample"],
                "timings_ms": {
                    "stream_to_disk": stream_ms,
                    "parse_and_validate": proc_result["parse_validate_ms"],
                    "db_read": db_result["db_read_ms"],
                    "db_write": db_result["db_write_ms"],
                    "total": total_ms,
                },
            }
            logger.info(
                "Upload finished for merchant=%s total_rows=%d valid=%d failed=%d total_ms=%.2f",
                merchant_id,
                proc_result["total_rows"],
                proc_result["valid_rows"],
                proc_result["failed_rows"],
                total_ms,
            )
            self._send_json(HTTPStatus.OK, response_payload)

        except Exception as exc:
            logger.error(
                "Upload processing failed for merchant=%s: %s",
                merchant_id,
                exc,
                exc_info=True,
            )
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                {"error": "Failed to process inventory upload", "detail": str(exc)},
            )
        finally:
            if tmp_path is not None and tmp_path.exists():
                tmp_path.unlink(missing_ok=True)
                logger.debug("Cleaned up temp file=%s", tmp_path.name)


def run_server() -> None:
    db.get_db_pool()
    processor.get_worker_pool()
    server = ThreadingHTTPServer((config.HOST, config.PORT), InventoryRequestHandler)
    logger.info("Server listening on http://%s:%d", config.HOST, config.PORT)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        logger.info("Shutdown signal received")
    finally:
        server.server_close()
        processor.shutdown_worker_pool()
        db.close_db_pool()
        logger.info("Server stopped cleanly")


if __name__ == "__main__":
    run_server()
