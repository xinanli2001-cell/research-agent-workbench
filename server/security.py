from __future__ import annotations

import hashlib
import json
import os
import tempfile
import secrets
from pathlib import Path
from typing import Any


class Security:
    """Local session CSRF and write-only secret storage."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.secret_path = self.data_dir / "secrets.json"
        self.csrf_token = secrets.token_urlsafe(32)

    def public_token(self) -> str:
        return self.csrf_token

    def check_write(self, request: Any) -> None:
        token = request.headers.get("X-CSRF-Token")
        if not token or not secrets.compare_digest(token, self.csrf_token):
            raise PermissionError("missing or invalid CSRF token")
        origin = request.headers.get("origin")
        host = request.headers.get("host", "")
        if origin and origin not in {f"http://{host}", f"https://{host}", "http://localhost:5173", "http://127.0.0.1:5173", "http://[::1]:5173"}:
            raise PermissionError("request origin is not allowed")

    def check_host(self, request: Any) -> None:
        raw = request.headers.get("host", "")
        if raw.startswith("[") and "]" in raw:
            host = raw[1:].split("]", 1)[0].lower()
        else:
            host = raw.rsplit(":", 1)[0].lower() if raw.count(":") == 1 else raw.lower()
        if host not in {"localhost", "127.0.0.1", "::1", "testserver"}:
            raise PermissionError("host is not a local loopback host")

    def _read(self) -> dict[str, str]:
        try:
            return json.loads(self.secret_path.read_text())
        except (FileNotFoundError, json.JSONDecodeError):
            return {}

    def has_api_key(self) -> bool:
        return bool(self._read().get("api_key"))

    def has_reviewer_api_key(self) -> bool:
        return bool(self._read().get("reviewer_api_key"))

    def _write(self, secrets_map: dict[str, str]) -> None:
        if not secrets_map:
            try:
                self.secret_path.unlink()
            except FileNotFoundError:
                pass
            return
        payload = json.dumps(secrets_map, ensure_ascii=False).encode()
        fd, temporary = tempfile.mkstemp(prefix=".secrets.", dir=self.data_dir)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as handle:
                handle.write(payload)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temporary, self.secret_path)
            dir_fd = os.open(self.data_dir, os.O_RDONLY)
            try:
                os.fsync(dir_fd)
            finally:
                os.close(dir_fd)
        except Exception:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    def _set(self, name: str, value: str | None) -> None:
        current = self._read()
        if value:
            current[name] = value
        else:
            current.pop(name, None)
        self._write(current)

    def set_api_key(self, value: str) -> None:
        self._set("api_key", value)

    def clear_api_key(self) -> None:
        self._set("api_key", None)

    def set_reviewer_api_key(self, value: str) -> None:
        self._set("reviewer_api_key", value)

    def clear_reviewer_api_key(self) -> None:
        self._set("reviewer_api_key", None)

    def api_key(self) -> str | None:
        return self._read().get("api_key") or None

    def reviewer_api_key(self) -> str | None:
        return self._read().get("reviewer_api_key") or None

    @staticmethod
    def fingerprint(value: str) -> str:
        return hashlib.sha256(value.encode()).hexdigest()

    @staticmethod
    def redact(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: ("[REDACTED]" if "key" in k.lower() or "token" in k.lower() or "secret" in k.lower() else Security.redact(v)) for k, v in value.items()}
        if isinstance(value, list):
            return [Security.redact(v) for v in value]
        return value
