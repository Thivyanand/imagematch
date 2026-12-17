"""Bound request bodies before multipart parsing can spool unbounded uploads."""


class RequestBodyLimitMiddleware:
    def __init__(self, app, *, max_upload_bytes: int, overhead_bytes: int = 1024 * 1024):
        self.app = app
        self.max_upload_bytes = max_upload_bytes
        self.overhead_bytes = overhead_bytes

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        cap = 2 * self.max_upload_bytes + self.overhead_bytes if path == "/api/v1/compare" else self.max_upload_bytes + self.overhead_bytes
        headers = {key.lower(): value for key, value in scope.get("headers", [])}
        content_length = headers.get(b"content-length")
        if content_length:
            try:
                if int(content_length) > cap:
                    await self._reject(send)
                    return
            except ValueError:
                await self._reject(send)
                return

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > cap:
                    raise _RequestBodyTooLarge
            return message

        try:
            await self.app(scope, limited_receive, send)
        except _RequestBodyTooLarge:
            await self._reject(send)

    @staticmethod
    async def _reject(send):
        body = b'{"detail":"Request body exceeds the allowed size."}'
        await send({"type": "http.response.start", "status": 413, "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})


class _RequestBodyTooLarge(Exception):
    pass
