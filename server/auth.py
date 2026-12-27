import hmac
import os
from pathlib import Path

from fastapi import HTTPException, Request


def readToken(name: str) -> str:
    token_file = os.getenv(name + "_FILE")
    try:
        return (Path(token_file).read_text(encoding="utf-8").strip()
                if token_file else os.getenv(name, "").strip())
    except (OSError, UnicodeError):
        raise HTTPException(status_code=503, detail="authentication unavailable") from None


def requireRole(request: Request, name: str, other_name: str) -> None:
    expected = readToken(name)
    other = readToken(other_name)
    if (len(expected) < 32 or
            hmac.compare_digest(expected.encode("utf-8"), other.encode("utf-8"))):
        raise HTTPException(status_code=503, detail="authentication unavailable")
    authorization = request.headers.get("authorization", "").split()
    if (len(authorization) != 2 or authorization[0].lower() != "bearer" or
            not hmac.compare_digest(authorization[1].encode("utf-8"), expected.encode("utf-8"))):
        raise HTTPException(status_code=401, detail="invalid credentials",
                            headers={"WWW-Authenticate": "Bearer"})


def requireClient(request: Request) -> None:
    requireRole(request, "DH_API_TOKEN", "DH_WORKER_TOKEN")


def requireWorker(request: Request) -> None:
    requireRole(request, "DH_WORKER_TOKEN", "DH_API_TOKEN")
