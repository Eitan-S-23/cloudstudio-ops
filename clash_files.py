"""Bounded, memory-only Feishu rule attachments; no URLs or paths from users."""

import json
import re
import urllib.error
import urllib.request
import uuid

if __package__:
    from .clash_manager import ClashError
    from .clash_transfer import FILE_NAME, MAX_FILE_BYTES
else:
    from clash_manager import ClashError
    from clash_transfer import FILE_NAME, MAX_FILE_BYTES


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class RuleFiles:
    def __init__(self, access_token, opener=None):
        self.access_token = access_token
        self.opener = opener or urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())

    def _request(self, path, data=None, content_type=None, limit=MAX_FILE_BYTES):
        try:
            headers = {"Authorization": "Bearer " + self.access_token()}
            if content_type:
                headers["Content-Type"] = content_type
            request = urllib.request.Request(
                "https://open.feishu.cn/open-apis/im/v1" + path,
                data=data,
                headers=headers,
                method="POST" if data is not None else "GET",
            )
            with self.opener.open(request, timeout=15) as response:
                declared = response.headers.get("Content-Length")
                if declared is not None and int(declared) > limit:
                    raise ClashError("文件或接口响应超过大小限制。")
                raw = response.read(limit + 1)
                if len(raw) > limit:
                    raise ClashError("文件或接口响应超过大小限制。")
                return raw
        except urllib.error.HTTPError as error:
            raise ClashError(f"飞书文件接口返回 HTTP {error.code}；请检查文件权限后重试。") from None
        except ClashError:
            raise
        except Exception:
            raise ClashError("飞书文件传输未完成；请检查文件权限和网络，或使用粘贴导入。") from None

    def download(self, message_id, file_key):
        if not isinstance(message_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", message_id):
            raise ClashError("无效文件消息。")
        if not isinstance(file_key, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", file_key):
            raise ClashError("无效文件标识。")
        return self._request(f"/messages/{message_id}/resources/{file_key}?type=file")

    def upload(self, name, content):
        if name != FILE_NAME or not isinstance(content, bytes) or len(content) > MAX_FILE_BYTES:
            raise ClashError("无效的规则导出附件。")
        boundary = "clash-rules-" + uuid.uuid4().hex
        body = (
            (
                f'--{boundary}\r\nContent-Disposition: form-data; name="file_type"\r\n\r\nstream\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="file_name"\r\n\r\n{FILE_NAME}\r\n'
                f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{FILE_NAME}"\r\n'
                "Content-Type: application/octet-stream\r\n\r\n"
            ).encode()
            + content
            + f"\r\n--{boundary}--\r\n".encode()
        )
        raw = self._request("/files", body, "multipart/form-data; boundary=" + boundary, limit=65536)
        try:
            result = json.loads(raw)
            key = result.get("data", {}).get("file_key")
            if (
                result.get("code") != 0
                or not isinstance(key, str)
                or not re.fullmatch(r"[A-Za-z0-9_-]{1,256}", key)
            ):
                raise ValueError("file response")
            return key
        except (ValueError, TypeError, AttributeError):
            raise ClashError("飞书未确认文件上传成功，请检查文件权限后重新导出。") from None
