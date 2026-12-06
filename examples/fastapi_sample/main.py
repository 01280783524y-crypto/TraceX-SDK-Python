from __future__ import annotations

from contextlib import asynccontextmanager
import os
from typing import Any, Dict

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel

import tracex
from tracex.integrations.asgi import TraceXMiddleware


@asynccontextmanager
async def lifespan(app: FastAPI):
    tracex.init(
        project_key=os.getenv("TRACEX_PROJECT_KEY", "tracex_live_demo_project_key"),
        endpoint=os.getenv(
            "TRACEX_ENDPOINT",
            "https://tracex-edge-ingest.kareemadel10110.workers.dev/api/v1/crashes",
        ),
        environment=os.getenv("TRACEX_ENV", "development"),
        app_version="1.0.0",
    )
    yield
    tracex.flush(timeout=2.0)


app = FastAPI(title="TraceX FastAPI Showcase", version="1.0.0", lifespan=lifespan)
app.add_middleware(TraceXMiddleware)


class CheckoutRequest(BaseModel):
    user_id: str
    email: str
    card_token: str
    amount: float


@app.get("/health")
async def health() -> Dict[str, str]:
    tracex.add_breadcrumb(message="Health check invoked", category="system")
    return {"status": "ok"}


@app.post("/checkout")
async def checkout(payload: CheckoutRequest) -> Dict[str, Any]:
    tracex.add_breadcrumb(
        message="Starting checkout flow",
        category="business.checkout",
        data={
            "user_id": payload.user_id,
            "email": payload.email,
            "card_token": payload.card_token,
            "amount": payload.amount,
        },
    )
    if payload.amount <= 0:
        raise ValueError(f"Invalid checkout amount {payload.amount} for {payload.email}")
    return {"order_status": "confirmed", "user_id": payload.user_id}


@app.get("/crash/unhandled")
async def trigger_unhandled_crash(divisor: int = Query(default=0)) -> Dict[str, float]:
    tracex.add_breadcrumb(
        message="About to execute division endpoint",
        category="debug",
        data={"divisor": divisor},
    )
    ratio = 100 / divisor
    return {"ratio": ratio}


@app.get("/crash/manual")
async def trigger_manual_capture() -> Dict[str, str]:
    try:
        raise RuntimeError("Upstream payment gateway timeout (token=sk_live_secret999)")
    except RuntimeError as exc:
        tracex.capture_exception(
            exc,
            extra_context={"gateway": "stripe-eu", "api_key": "sk_live_secret999"},
        )
        raise HTTPException(status_code=502, detail="Payment gateway unavailable") from exc