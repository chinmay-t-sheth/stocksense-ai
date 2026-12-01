"""Admin authentication and browser security headers."""

import hmac

from fastapi import Header, HTTPException

from config import settings

CONTENT_SECURITY_POLICY = (
    "default-src 'self'; img-src 'self' data:; object-src 'none'; base-uri 'none'; "
    "form-action 'self'; frame-ancestors 'self' https://huggingface.co"
)
# The interactive API docs load scripts from a CDN, which this policy would block.
_NO_CSP_PATHS = ("/docs", "/redoc", "/openapi.json")


def require_admin(x_admin_key: str | None = Header(default=None)) -> None:
    if not settings.admin_api_key:
        raise HTTPException(status_code=503, detail="Administration is disabled: set ADMIN_API_KEY.")
    supplied = (x_admin_key or "").encode()
    if not hmac.compare_digest(supplied, settings.admin_api_key.encode()):
        raise HTTPException(status_code=401, detail="A valid X-Admin-Key header is required.")


class SecurityHeaders:
    """Plain ASGI middleware, so streamed responses are not buffered."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                headers.append((b"x-content-type-options", b"nosniff"))
                headers.append((b"referrer-policy", b"no-referrer"))
                if not scope["path"].startswith(_NO_CSP_PATHS):
                    headers.append((b"content-security-policy", CONTENT_SECURITY_POLICY.encode()))
                if scope["path"].startswith("/static/") or scope["path"] == "/":
                    headers.append((b"cache-control", b"no-cache"))  # revalidate after deploys
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)
