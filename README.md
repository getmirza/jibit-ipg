# Jibit payment adapter

This service adapts Jibit PPG to Shop's payment contract at
`/api/jibit/v1`. It records the Mirza payment UID separately from the Jibit
purchase ID, and marks a payment successful only after Jibit's verify call.
Payment amounts are rial.

Copy `.env.example` to `.env` and set `JIBIT_PPG_API_KEY` and
`JIBIT_PPG_SECRET_KEY`. The public callback origin is `PUBLIC_BASE_URL`.
Health is available at `/api/jibit/v1/health`; readiness returns unavailable
until both provider keys are configured.

Run the adapter tests with `PYTHONPATH=. uv run --with-requirements
requirements-dev.txt pytest -q`.
