from __future__ import annotations

import json
import os
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


SERVER_URL = os.getenv("OPENGUARD_SERVER_URL", "http://127.0.0.1:8001").rstrip("/")
TIMEOUT_SECONDS = 4


class APIError(RuntimeError):
    """Raised when the local OpenGuard FastAPI service cannot be reached."""


def _read_json(url: str) -> dict:
    request = Request(url, headers={"Accept": "application/json"})
    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            raw = response.read().decode("utf-8")
            payload = json.loads(raw)
            if not isinstance(payload, dict):
                raise APIError("API trả về dữ liệu không đúng định dạng.")
            return payload
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise APIError(f"Máy chủ trả về HTTP {exc.code}: {detail[:250]}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise APIError(
            "Không kết nối được OpenGuard Kids Backend. "
            "Hãy kiểm tra máy chủ tại " + SERVER_URL
        ) from exc
    except json.JSONDecodeError as exc:
        raise APIError("Phản hồi từ máy chủ không phải JSON hợp lệ.") from exc


def fetch_state() -> dict:
    """Fetch the existing GET /api/state endpoint."""
    payload = _read_json(f"{SERVER_URL}/api/state")

    # Support both the project's direct STATE response and a wrapped response.
    if isinstance(payload.get("data"), dict) and "daily_quota_min" not in payload:
        return payload["data"]
    return payload


def send_time_extension(minutes: int, note: str = "") -> None:
    """Send the existing form-based POST /child/requests endpoint."""
    if minutes not in (15, 30, 45):
        raise ValueError("Số phút yêu cầu phải là 15, 30 hoặc 45.")

    form_data = urlencode({
        "kind": "time_extension",
        "minutes": str(minutes),
        "subject": "quota_daily",
        "note": note.strip(),
        "source_view": "child",
    }).encode("utf-8")

    request = Request(
        f"{SERVER_URL}/child/requests",
        data=form_data,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )

    try:
        with urlopen(request, timeout=TIMEOUT_SECONDS) as response:
            # The current backend responds with HTTP 303 after accepting the form.
            if response.status not in (200, 201, 202, 303):
                raise APIError(f"Không gửi được yêu cầu (HTTP {response.status}).")
    except HTTPError as exc:
        detail = exc.read().decode("utf-8", errors="replace")
        raise APIError(f"Không gửi được yêu cầu (HTTP {exc.code}): {detail[:250]}") from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise APIError("Mất kết nối khi gửi yêu cầu. Vui lòng thử lại.") from exc
