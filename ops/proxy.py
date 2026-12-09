"""Streaming gateway proxy to the independently deployed ops API."""
import os
import re

import httpx
from fastapi.responses import JSONResponse, StreamingResponse


_ID = r"[A-Za-z0-9_-]+"
_WEB_READS = re.compile(
    rf"(?:me|incidents|injections|injection-options|catalog/(?:teams|operators)|"
    rf"incidents/{_ID}(?:/events)?|injections/{_ID}|ai-tasks/{_ID}(?:/events|/stream)?|"
    rf"(?:reports|proposals|evidence)/{_ID})"
)
_WEB_WRITES = re.compile(
    rf"(?:injections|incidents/{_ID}/(?:acknowledge|ai-tasks|conclusions)|"
    rf"ai-tasks/{_ID}/(?:resume|cancel)|reports/{_ID}/reviews)"
)


def workspace_request(method, path):
    pattern = _WEB_READS if method == "GET" else _WEB_WRITES if method == "POST" else None
    return bool(pattern and pattern.fullmatch(path))


async def proxy(request, path):
    target = os.getenv("OPS_API_TARGET")
    if not target:
        return JSONResponse({"error": {"code": "OPS_UNAVAILABLE", "message": "Operations API is not configured"}}, 503)
    body = await request.body()
    if len(body) > 2_000_000:
        return JSONResponse({"error": {"code": "PAYLOAD_TOO_LARGE"}}, 413)
    headers = {name: value for name, value in request.headers.items()
               if name.lower() in {"authorization", "content-type", "idempotency-key", "last-event-id", "accept"}}
    if "authorization" not in headers and workspace_request(request.method, path):
        token = os.getenv("OPS_WEB_TOKEN", "")
        if not token:
            return JSONResponse({"error": {"code": "OPS_WEB_UNAVAILABLE", "message": "Workspace access is not configured"}}, 503)
        origin = request.headers.get("origin")
        if request.headers.get("sec-fetch-site") == "cross-site" or (origin and origin != str(request.base_url).rstrip("/")):
            return JSONResponse({"error": {"code": "FORBIDDEN", "message": "Workspace requests must use the same origin"}}, 403)
        # The browser never receives this credential. Other API and worker routes keep their own authentication.
        headers["authorization"] = "Bearer " + token
    client = httpx.AsyncClient(timeout=httpx.Timeout(35, connect=2), follow_redirects=False)
    try:
        upstream = client.build_request(request.method, target.rstrip("/") + "/api/ops/" + path,
                                        params=request.query_params, headers=headers, content=body)
        response = await client.send(upstream, stream=True)
    except httpx.HTTPError:
        await client.aclose()
        return JSONResponse({"error": {"code": "OPS_UNAVAILABLE", "message": "Operations API cannot be reached"}}, 503)

    async def content():
        try:
            async for chunk in response.aiter_raw():
                yield chunk
        finally:
            await response.aclose()
            await client.aclose()
    return StreamingResponse(content(), status_code=response.status_code,
                             headers={name: value for name, value in response.headers.items()
                                      if name.lower() in {"content-type", "cache-control", "x-accel-buffering", "content-encoding"}})
