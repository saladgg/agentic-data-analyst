import os
from typing import Any

import requests
from dotenv import load_dotenv

load_dotenv()

API_KEY = os.getenv("API_KEY")
API_BASE_URL = os.getenv("API_BASE_URL", "http://localhost:8000").rstrip("/")
TIMEOUT_SECONDS = 60


class ApiError(Exception):
    """A failed call, with what the API said about it."""

    def __init__(
        self,
        message: str,
        *,
        status: int | None = None,
        code: str | None = None,
        request_id: str | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        self.status = status
        self.code = code
        self.request_id = request_id


def _error_from_response(response: requests.Response) -> ApiError:
    try:
        body = response.json()
    except ValueError:
        body = {}
    detail = body.get("detail") if isinstance(body, dict) else None
    if isinstance(detail, list):  # FastAPI request validation errors
        detail = "; ".join(str(item.get("msg", item)) for item in detail)
    if response.status_code == 429:
        retry = response.headers.get("Retry-After")
        detail = "Rate limit reached." + (f" Try again in {retry}s." if retry else "")
    return ApiError(
        str(detail or f"The API returned HTTP {response.status_code}."),
        status=response.status_code,
        code=body.get("code") if isinstance(body, dict) else None,
        request_id=response.headers.get("x-request-id"),
    )


def _request(method: str, path: str, **kwargs: Any) -> requests.Response:
    if not API_KEY:
        raise ApiError("Set API_KEY (a client key from API_KEYS) for the demo UI.")
    try:
        response = requests.request(
            method,
            f"{API_BASE_URL}/api/v1{path}",
            headers={"x-api-key": API_KEY},
            timeout=TIMEOUT_SECONDS,
            **kwargs,
        )
    except requests.RequestException as exc:
        raise ApiError(f"Can't reach the API at {API_BASE_URL}: {exc}") from exc
    if not response.ok:
        raise _error_from_response(response)
    return response


def call_backend(question: str, *, explain: bool = True) -> dict:
    body = {"question": question, "explain": explain}
    return _request("POST", "/query", json=body).json()


# Analysis runs (the Investigate tab). The API has them with AGENT_ENABLED.


def start_run(objective: str, as_of: str) -> dict:
    return _request(
        "POST", "/runs", json={"objective": objective, "as_of": as_of}
    ).json()


def cancel_run(run_id: str) -> dict:
    return _request("POST", f"/runs/{run_id}/cancel").json()


def get_run(run_id: str, part: str = "") -> dict:
    """The run, or one part of it: plan, steps, findings, evidence/<id>, ..."""
    return _request("GET", f"/runs/{run_id}" + (f"/{part}" if part else "")).json()


def get_events(run_id: str, after: int) -> dict:
    return _request("GET", f"/runs/{run_id}/events", params={"after": after}).json()


def get_report(run_id: str, profile: str) -> dict:
    """The report as data. Profiles the run didn't make are made now."""
    params = {"profile": profile}
    try:
        return _request("GET", f"/runs/{run_id}/report", params=params).json()
    except ApiError as exc:
        if exc.code != "report_not_found":
            raise
    return _request("POST", f"/runs/{run_id}/report", params=params).json()


def download_report(run_id: str, profile: str, format: str) -> bytes:
    params = {"profile": profile, "format": format}
    return _request("GET", f"/runs/{run_id}/report", params=params).content
