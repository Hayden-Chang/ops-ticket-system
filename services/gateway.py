"""Static operations workspace and same-origin Ops API proxy."""
import os
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse

from ops.proxy import proxy as ops_proxy


app = FastAPI(title="Operations Workspace")
WEB_ROOT = Path(os.getenv("WEB_ROOT", "web/dist")).resolve()


@app.api_route("/api/ops/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
async def ops_api(path: str, request: Request):
    return await ops_proxy(request, path)


@app.get("/{path:path}", include_in_schema=False)
def static(path: str):
    if path == "api" or path.startswith("api/"):
        return JSONResponse({"detail": "API route not found"}, 404)
    candidate = (WEB_ROOT / path).resolve()
    if candidate.is_relative_to(WEB_ROOT) and candidate.is_file():
        return FileResponse(candidate)
    index = WEB_ROOT / "index.html"
    if not path.startswith("assets/") and index.is_file():
        return FileResponse(index, headers={"Cache-Control": "no-cache"})
    return JSONResponse({"detail": "Site path not found"}, 404)
