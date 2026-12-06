# TraceX Python SDK - FastAPI Showcase

Runnable FastAPI sample demonstrating automatic exception capture via TraceXMiddleware, breadcrumb trails, PII redaction, and graceful shutdown flushing.

## Quickstart

1. Install dependencies (or install the local SDK from repo root with `pip install -e .`):
   pip install -r requirements.txt

2. Set your TraceX Project Key and start the server:
   export TRACEX_PROJECT_KEY="tracex_live_your_key_here"
   uvicorn main:app --reload --port 8000

3. Test endpoints:
   - GET [http://127.0.0.1:8000/health](http://127.0.0.1:8000/health) : Healthy response with system breadcrumb.
   - GET [http://127.0.0.1:8000/crash/unhandled?divisor=0](http://127.0.0.1:8000/crash/unhandled?divisor=0) : Triggers an unhandled ZeroDivisionError captured automatically by TraceXMiddleware while preserving HTTP 500 propagation.
   - GET [http://127.0.0.1:8000/crash/manual](http://127.0.0.1:8000/crash/manual) : Demonstrates manual tracex.capture_exception() with automatic PII scrubbing (token, api_key, email).