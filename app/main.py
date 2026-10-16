import os
import sqlite3
import uuid
from contextlib import closing
from importlib.metadata import version as package_version
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from pydantic import AnyHttpUrl, BaseModel, ConfigDict, Field

from app.tracing import install_tracing

BASE = (os.getenv("JIBIT_BASE_URL") or "https://napi.jibit.ir/ppg/v3").rstrip("/")
API_KEY = os.getenv("JIBIT_PPG_API_KEY", "")
SECRET_KEY = os.getenv("JIBIT_PPG_SECRET_KEY", "")
PUBLIC_BASE_URL = (os.getenv("PUBLIC_BASE_URL") or "https://getmirza.ir").rstrip("/")
DB = os.getenv("JIBIT_DB", "/data/jibit-ipg.sqlite3")
PREFIX = "/api/jibit/v1"
app = FastAPI(
    title="Mirza Jibit Payment Provider",
    description="Jibit payment adapter for Mirza. Amounts are in IRR.",
    version=package_version("mirza-jibit-ipg"),
    docs_url=f"{PREFIX}/docs",
    openapi_url=f"{PREFIX}/openapi.json",
)
install_tracing(app)


class PaymentRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    amount: int = Field(ge=5000, description="Payment amount in IRR")
    callback_url: AnyHttpUrl
    description: str = Field(default="Mirza", max_length=256)
    phone: str | None = None


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB, timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS payments (uid TEXT PRIMARY KEY, purchase_id TEXT, amount INTEGER, callback TEXT, status TEXT, url TEXT)")
    return conn


def configured() -> bool:
    return bool(BASE and API_KEY and SECRET_KEY and PUBLIC_BASE_URL)


def result_url(base: str, uid: str, success: bool) -> str:
    parsed = urlparse(base)
    query = dict(parse_qsl(parsed.query, keep_blank_values=True))
    query.update({"success": str(success).lower(), "payment_id": uid})
    return urlunparse(parsed._replace(query=urlencode(query)))


async def token(client: httpx.AsyncClient) -> str:
    response = await client.post(f"{BASE}/tokens", json={"apiKey": API_KEY, "secretKey": SECRET_KEY})
    response.raise_for_status()
    access_token = response.json().get("accessToken")
    if not isinstance(access_token, str) or not access_token:
        raise HTTPException(status_code=502, detail="Jibit did not issue an access token")
    return access_token


@app.get(f"{PREFIX}/health")
async def health() -> dict[str, str]:
    return {"status": "up", "provider": "jibit"}


@app.get(f"{PREFIX}/ready")
async def ready() -> dict[str, str]:
    if not configured():
        raise HTTPException(status_code=503, detail="provider not configured")
    return {"status": "ready", "provider": "jibit"}


@app.post(f"{PREFIX}/payments")
async def create_payment(payload: PaymentRequest) -> dict[str, str | int]:
    if not configured():
        raise HTTPException(status_code=503, detail="provider not configured")
    uid = str(uuid.uuid4())
    callback = str(payload.callback_url)
    provider_callback = f"{PUBLIC_BASE_URL}{PREFIX}/payments/{uid}/callback"
    request_data = {
        "amount": payload.amount,
        "wage": 0,
        "currency": "IRR",
        "callbackUrl": provider_callback,
        "clientReferenceNumber": uid,
        "description": payload.description,
        "payerMobileNumber": payload.phone,
    }
    async with httpx.AsyncClient(timeout=20) as client:
        access_token = await token(client)
        response = await client.post(f"{BASE}/purchases", json=request_data, headers={"Authorization": f"Bearer {access_token}"})
        response.raise_for_status()
        result = response.json()
    purchase_id = result.get("purchaseId")
    payment_url = result.get("pspSwitchingUrl")
    if not isinstance(purchase_id, str) or not isinstance(payment_url, str):
        raise HTTPException(status_code=502, detail="Jibit returned an invalid purchase response")
    with closing(db()) as conn:
        conn.execute("INSERT INTO payments VALUES (?,?,?,?,?,?)", (uid, purchase_id, payload.amount, callback, "PENDING", payment_url))
        conn.commit()
    return {"uid": uid, "status": "PENDING", "amount": payload.amount, "payment_url": payment_url, "callback_url": callback}


@app.get(f"{PREFIX}/payments/{{uid}}", response_model=None)
async def get_payment(uid: str) -> dict[str, str | int] | JSONResponse:
    with closing(db()) as conn:
        row = conn.execute("SELECT uid,purchase_id,amount,status,url FROM payments WHERE uid=?", (uid,)).fetchone()
    if row is None:
        return JSONResponse({"detail": "payment not found"}, status_code=404)
    return {"uid": row[0], "provider_id": row[1], "amount": row[2], "status": row[3], "payment_url": row[4]}


@app.get(f"{PREFIX}/payments/{{uid}}/start", response_model=None)
async def start_payment(uid: str) -> RedirectResponse | JSONResponse:
    with closing(db()) as conn:
        row = conn.execute("SELECT url,status FROM payments WHERE uid=?", (uid,)).fetchone()
    if row is None:
        return JSONResponse({"detail": "payment not found"}, status_code=404)
    if row[1] != "PENDING":
        raise HTTPException(status_code=409, detail="payment cannot be started")
    return RedirectResponse(row[0], status_code=303)


@app.api_route(
    f"{PREFIX}/payments/{{uid}}/callback",
    methods=["GET", "POST"],
    response_model=None,
    include_in_schema=False,
)
async def payment_callback(uid: str, request: Request) -> RedirectResponse | JSONResponse:
    with closing(db()) as conn:
        row = conn.execute("SELECT purchase_id,amount,callback,status FROM payments WHERE uid=?", (uid,)).fetchone()
    if row is None:
        return JSONResponse({"detail": "payment not found"}, status_code=404)
    if row[3] == "SUCCESS":
        return RedirectResponse(result_url(row[2], uid, True), status_code=303)
    values = await request.form() if request.method == "POST" else request.query_params
    callback_purchase_id = str(values.get("purchaseId", values.get("purchase_id", "")))
    success = False
    if callback_purchase_id == row[0] and configured():
        async with httpx.AsyncClient(timeout=20) as client:
            access_token = await token(client)
            response = await client.post(
                f"{BASE}/purchases/{row[0]}/verify",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            response.raise_for_status()
            result = response.json()
        success = result.get("status") in {"SUCCESSFUL", "ALREADY_VERIFIED"}
    status_value = "SUCCESS" if success else "FAILED"
    with closing(db()) as conn:
        conn.execute("UPDATE payments SET status=? WHERE uid=?", (status_value, uid))
        conn.commit()
    return RedirectResponse(result_url(row[2], uid, success), status_code=303)
