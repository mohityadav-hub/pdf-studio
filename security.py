import os
import time
from collections import defaultdict

from fastapi import FastAPI
from fastapi.responses import JSONResponse

MAX_UPLOAD_MB = int(os.getenv("MAX_UPLOAD_MB", "50"))
RATE_LIMIT_PER_MIN = int(os.getenv("RATE_LIMIT_PER_MIN", "30"))
MAX_BYTES = MAX_UPLOAD_MB * 1024 * 1024


class ProductionGuardMiddleware:
    def __init__(self, app):
        self.app = app
        self.hits = defaultdict(list)

    def _client_ip(self, scope, headers) -> str:
        xff = headers.get(b"x-forwarded-for")
        if xff:
            return xff.decode("latin1").split(",")[0].strip()
        client = scope.get("client")
        return client[0] if client else "unknown"

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path", "")
        headers = {k.lower(): v for k, v in scope.get("headers", [])}

        if path.startswith("/api/"):
            # 1. File size limit check
            cl = headers.get(b"content-length")
            if cl:
                try:
                    if int(cl.decode("latin1")) > MAX_BYTES:
                        resp = JSONResponse(
                            {"detail": f"File bahut badi hai! Max limit {MAX_UPLOAD_MB} MB hai."},
                            status_code=413,
                        )
                        await resp(scope, receive, send)
                        return
                except ValueError:
                    pass

            # 2. Per-IP Rate Limit (sliding 60s window)
            now = time.monotonic()
            ip = self._client_ip(scope, headers)
            recent = [t for t in self.hits[ip] if now - t < 60.0]
            if len(recent) >= RATE_LIMIT_PER_MIN:
                self.hits[ip] = recent
                resp = JSONResponse(
                    {"detail": "Bahut zyada requests aa rahi hain. 1 minute baad try karein."},
                    status_code=429,
                )
                await resp(scope, receive, send)
                return
            recent.append(now)
            self.hits[ip] = recent

            if len(self.hits) > 500:
                stale = [k for k, v in self.hits.items() if not v or now - v[-1] > 120.0]
                for k in stale:
                    del self.hits[k]

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                hdrs = list(message.get("headers", []))
                hdrs.extend([
                    (b"x-content-type-options", b"nosniff"),
                    (b"x-frame-options", b"SAMEORIGIN"),
                    (b"referrer-policy", b"strict-origin-when-cross-origin"),
                ])
                message["headers"] = hdrs
            await send(message)

        await self.app(scope, receive, send_with_headers)


def setup_production(app: FastAPI):
    app.add_middleware(ProductionGuardMiddleware)

    @app.get("/health")
    async def health_check():
        return {
            "status": "ok",
            "app": "PDF Studio",
            "tools": 19,
            "max_upload_mb": MAX_UPLOAD_MB,
            "rate_limit_per_min": RATE_LIMIT_PER_MIN,
        }
