"""
API Gateway
===========
Single entry point for all client requests.

Responsibilities:
  1. JWT pre-validation (fast local check before forwarding)
  2. Rate limiting per user (Redis token bucket)
  3. Request routing to downstream microservices
  4. Security headers injection
  5. Health aggregation

All media bytes bypass the gateway via presigned MinIO URLs.
"""

import time
from typing import Optional

import httpx
import redis as _redis
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, StreamingResponse
from jose import JWTError, jwt

from app.config import settings

app = FastAPI(title="BI Properties API Gateway", version="1.0.0")
redis_client = _redis.from_url(settings.REDIS_URL, decode_responses=True)

# ─── CORS ─────────────────────────────────────────────────────────────
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # tighten in production
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# ─── Route table ─────────────────────────────────────────────────────
ROUTES = {
    "/api/auth":          settings.AUTH_SERVICE_URL,
    "/api/media":         settings.MEDIA_SERVICE_URL,
    "/api/sync":          settings.SYNC_SERVICE_URL,
    "/api/notifications": settings.NOTIFICATION_SERVICE_URL,
}

# Public paths that don't require auth
PUBLIC_PATHS = {
    "/api/auth/login",
    "/api/auth/register",
    "/health",
}


# ─── Rate Limiting ────────────────────────────────────────────────────
def _check_rate_limit(user_id: str) -> bool:
    """
    Sliding window rate limiter using Redis.
    Returns True if request is allowed.
    """
    key = f"rate_limit:{user_id}"
    pipe = redis_client.pipeline()
    now = time.time()
    window_start = now - 60  # 1-minute window

    pipe.zremrangebyscore(key, 0, window_start)
    pipe.zadd(key, {str(now): now})
    pipe.zcard(key)
    pipe.expire(key, 60)
    results = pipe.execute()

    request_count = results[2]
    return request_count <= settings.RATE_LIMIT_PER_MINUTE


def _extract_user_id(token: str) -> Optional[str]:
    """Fast local JWT decode for rate limiting (no DB call)."""
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET,
            algorithms=[settings.JWT_ALGORITHM],
        )
        return payload.get("sub")
    except JWTError:
        return None


# ─── Core proxy logic ─────────────────────────────────────────────────

async def _proxy(request: Request, target_url: str) -> StreamingResponse:
    async with httpx.AsyncClient(timeout=30) as client:
        # Build upstream URL
        # Strip the leading "/api" prefix (always exactly 4 chars)
        downstream_path = request.url.path[4:]  # "/api/auth/register" → "/auth/register"
        url = target_url + downstream_path + (
            "?" + request.url.query if request.url.query else ""
        )

        headers = dict(request.headers)
        headers.pop("host", None)  # remove original host header

        # Add security tracing header
        headers["X-Gateway-Request-Id"] = str(id(request))

        body = await request.body()

        resp = await client.request(
            method=request.method,
            url=url,
            headers=headers,
            content=body,
        )

        return StreamingResponse(
            content=resp.aiter_bytes(),
            status_code=resp.status_code,
            headers=dict(resp.headers),
        )


# ─── Main catch-all handler ───────────────────────────────────────────

@app.api_route("/api/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def gateway(path: str, request: Request):
    full_path = f"/api/{path}"

    # 1. Auth check (skip public endpoints)
    token = None
    if full_path not in PUBLIC_PATHS:
        auth_header = request.headers.get("Authorization", "")
        if not auth_header.startswith("Bearer "):
            raise HTTPException(status_code=401, detail="Missing bearer token")
        token = auth_header.split(" ", 1)[1]

        # Fast local JWT validation
        user_id = _extract_user_id(token)
        if not user_id:
            raise HTTPException(status_code=401, detail="Invalid or expired token")

        # 2. Rate limiting
        if not _check_rate_limit(user_id):
            raise HTTPException(
                status_code=429,
                detail=f"Rate limit exceeded: max {settings.RATE_LIMIT_PER_MINUTE} requests/minute",
            )

    # 3. Route to upstream service
    target_base = None
    for prefix, upstream in ROUTES.items():
        if full_path.startswith(prefix):
            target_base = upstream
            break

    if not target_base:
        raise HTTPException(status_code=404, detail=f"No route for path: {full_path}")

    # 4. Proxy request
    try:
        return await _proxy(request, target_base)
    except httpx.RequestError as e:
        raise HTTPException(status_code=503, detail=f"Upstream service unavailable: {str(e)}")


# ─── Health check ─────────────────────────────────────────────────────

@app.get("/health")
async def health():
    """Aggregate health from all downstream services."""
    services = {
        "auth": settings.AUTH_SERVICE_URL + "/health",
        "media": settings.MEDIA_SERVICE_URL + "/health",
        "sync": settings.SYNC_SERVICE_URL + "/health",
        "notifications": settings.NOTIFICATION_SERVICE_URL + "/health",
    }

    results = {}
    async with httpx.AsyncClient(timeout=3) as client:
        for name, url in services.items():
            try:
                resp = await client.get(url)
                results[name] = "healthy" if resp.status_code == 200 else "degraded"
            except Exception:
                results[name] = "unavailable"

    overall = "healthy" if all(v == "healthy" for v in results.values()) else "degraded"
    return {"gateway": "healthy", "services": results, "overall": overall}