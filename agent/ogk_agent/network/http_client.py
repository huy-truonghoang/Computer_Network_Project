import json
from urllib.request import HTTPRedirectHandler, HTTPSHandler, Request, build_opener

from .tls import transport_context


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = build_opener(NoRedirect())

def request_json(
    url: str, # địa chỉ API cần gọi
    method: str = "GET",
    payload: dict | None = None, # dữ liệu gửi đi
    access_token: str | None = None, # thông tin xác thực
    *,
    expected_status: int | None = None,
    idempotency_key: str | None = None,
    timeout: float = 5,
) -> dict:
    headers = {"Accept": "application/json"}
    data = None
    # Khi có dữ liệu gửi đi, chuyển dictionary thành JSON UTF-8.
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    # Token sẽ được cung cấp sau khi ghép phần đăng ký thiết bị của T05.
    if access_token is not None:
        headers["Authorization"] = f"Bearer {access_token}"
    if idempotency_key is not None:
        headers["Idempotency-Key"] = idempotency_key

    request = Request(
        url=url,
        data=data,
        headers=headers,
        method=method,
    )
    # Gửi HTTP; with tự đóng phản hồi sau khi đọc xong.
    context = transport_context(url)
    opener = build_opener(NoRedirect(), HTTPSHandler(context=context)) if context else _opener
    with opener.open(request, timeout=timeout) as response:
        if expected_status is not None and response.status != expected_status:
            raise ValueError("Unexpected Server status")
        from urllib.parse import urlsplit
        # 20 policy diffs with before/after content. Keep below the report pipe cap.
        limit = 3 * 1024 * 1024 if urlsplit(url).path == "/devices/audits" else 65536
        body = response.read(limit + 1)
        if len(body) > limit:
            raise ValueError("Server response too large")
        result = json.loads(body.decode("utf-8"))

    if not isinstance(result, dict):
        raise ValueError("Server response must be a JSON object")

    return result
