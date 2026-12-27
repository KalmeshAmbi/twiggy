# Twiggy Genie

Twiggy is a simulated food delivery service for six Indian cities. Browse menus as a guest, sign in to order, or connect an MCP client. The web assistant uses Gemini through Google's Python SDK. All orders are simulations.

See [ARCHITECTURE.md](ARCHITECTURE.md) for component boundaries, checkout, delivery tracking and deployment.

```mermaid
flowchart LR
  Browser --> FastAPI
  FastAPI --> Genie
  Genie --> Gemini
  Genie -->|ClientSession over HTTP| MCP
  ExternalClient --> MCP
  MCP --> Commerce
  FastAPI --> Commerce
  Commerce --> PostgreSQL
  Worker --> PostgreSQL
  PostgreSQL --> SSE
  SSE --> Browser
```

![Twiggy desktop](docs/storefront.png)

[Mobile storefront](docs/mobile.png) · [Delivery timeline](docs/delivery.png)

## Setup

Use Python 3.12 and uv. Copy .env.example to .env. Set TWIGGY_GEMINI_API_KEY in the local file and restart the server when changing it. The default model is gemini-3.1-flash-lite. Without a key Genie uses a limited local menu assistant for ordering and tracking. For API costs, configure TWIGGY_INPUT_PRICE and TWIGGY_OUTPUT_PRICE in USD per million tokens and TWIGGY_PRICE_SOURCE. Keep the file private.

```sh
uv sync --locked --all-groups
docker compose up -d db
uv run python -m scripts.download_dataset
uv run alembic upgrade head
uv run python -m scripts.seed
uv run uvicorn app.main:app --port 8000
```

Run the simulator in a second terminal with `uv run python -m app.worker`. Alternatively, `docker compose up --build` starts PostgreSQL, a one-time setup job, the web service and worker. The standalone instructions use the database URL in .env.example. For the portable Windows test cluster already installed locally, run `pwsh -File scripts/start-local.ps1` and open [the local storefront](http://127.0.0.1:8011/). If the port is in use, pass `-Port 8012` and open the corresponding URL. The launcher reads the Gemini credential from the local .env file.

Open [Twiggy](http://127.0.0.1:8000/), [API docs](http://127.0.0.1:8000/docs), [health](http://127.0.0.1:8000/health) or [readiness](http://127.0.0.1:8000/ready). For an alternate port, set TWIGGY_BASE_URL, TWIGGY_MCP_URL and TWIGGY_ALLOWED_ORIGINS consistently.

## Delivery and payment

For signed-in customers, checkout checks the saved address before taking payment. Enter a street address and a six-digit PIN when prompted. The simulator uses approximate city prefixes (Bengaluru 560, Mumbai 400, Delhi 110, Hyderabad 500, Chennai 600 and Pune 411) and checks supplied coordinates within 30 km of the city centre. It does not verify individual streets. Switching cities clears the previous address. Evaluation accounts retain the simulated city-centre fallback for the official contract.

Choose cash on delivery, demo UPI or demo card. The online forms accept only the displayed sample values and run in the browser. Only the method is sent to the server. Review the address, total and method, then confirm. Orders above ₹2,000 require a second approval. The confirmation screen includes the delivery timeline.

The suggested profile budget is optional. A spending limit from chat can be changed with a new amount or removed using Remove limit in the cart. Clearing the cart or completing an order releases the limit. The API accepts DELETE /api/cart/budget and PUT /api/profile/address with city, address and pin.

## MCP

In an evaluation deployment set TWIGGY_EVAL_ENABLED=true. Each request creates an isolated account and returns a two-hour token.

```sh
curl -X POST http://127.0.0.1:8000/api/eval/token -H "Content-Type: application/json" -d '{"diet":"veg","allergens":["peanuts"],"city":"Bengaluru","budget":500}'
```

In MCP Inspector, select Streamable HTTP, enter `http://127.0.0.1:8000/mcp`, and set `Authorization: Bearer <token>`. Alternatively, create a seven-day credential in Profile and revoke it there. Use `uv run python -m scripts.mcp_smoke` for an automated ClientSession probe.

1. Search with search_restaurants or get_menu and select a compatible dish.
2. Call add_to_cart and view_cart. Check the payable total and warnings.
3. Call preview_order with paymentMethod set to COD, UPI or CARD. Existing MCP clients default to COD. Show the complete result including items, quantities, prices, fees, address, method and ETA. Wait for explicit approval.
4. Pass confirmationId to place_order. An amount over ₹2,000 returns a warning and a challengeId. Display the warning and obtain a second affirmative action before confirm_high_value_order. The server verifies the challenge and checkout state. External clients must collect the user's consent.
5. Use track_order or cancel_order. Cancellation is available through ACCEPTED.

The server uses a five-minute single-use confirmation, locks the owner and confirmation, and checks the snapshot against current availability, price, city, constraints and cart version. An order and its initial event commit together. Genie keeps approval IDs server-side and excludes placement tools from model access.

## Catalogue and pricing

The importer validates the official archive against SHA-256 `c05d33d4d9099778d618b759b38c6c995690047e83b50cb12ba56ad35ce5c68f`. JSON and CSV rows must match. Only JSON is imported, preserving 120 restaurant IDs, 3,000 dish IDs and references. Raw files stay local. The supplied 40 intents are read by the evaluator.

Restaurant coordinates use decimal degrees. Dish prices are integer rupees converted to paise. The API reports rupees with zero simulated fees. A default budget guides recommendations. Explicit limits apply to the payable total. “Under” subtracts one paise from the maximum. The catalogue has spice scores 0–5, a vegetarian/egg/nonvegetarian marker and a separate Jain flag. Empty allergen arrays indicate no listed tags. Missing or unknown safety metadata blocks restricted selections. No real kitchen guarantees apply. Descriptions are excluded from public and model results.

ETA uses maximum concurrent prep time plus rounded-up Haversine travel time at 24 km/h. Missing coordinates use city centres in app/policies. Bangalore, Bombay, New Delhi, Madras and Poona map to canonical names. Opening hours use Asia/Kolkata and handle overnight intervals. A false is_open flag always blocks ordering.

The worker persists due times and locks eligible orders with SKIP LOCKED. The stages are PLACED → ACCEPTED → PREPARING → OUT_FOR_DELIVERY → DELIVERED. TWIGGY_SIMULATION_SPEED scales waiting time. Authenticated SSE supports Last-Event-ID for reconnects.

## Verification

Use a separate seeded database ending in _test. Set TWIGGY_TEST_URL to the running test server. Tests temporarily modify one restaurant's hours and one dish's price in that database and restore them. Use a simulation speed of 300 for browser tests.

```sh
uv run ruff check .
uv run mypy app
uv run playwright install chromium
uv run pytest
uv run python -m scripts.mcp_smoke
uv run python -m evals.run --limit 25
uv run python -m evals.run
```

The evaluator issues fresh tokens, streams replies and traces, inspects the final cart and orders, and submits one approval after a preview. Reports are written to evals/results/latest.{json,csv,md}. The scorer uses automated checks and heuristics. Review the traces for semantic accuracy.

The committed local run is available as a [Markdown report](evals/results/latest.md), [CSV report](evals/results/latest.csv) and [JSON report](evals/results/latest.json).

### Measured results

On 27 December 2026 the local menu assistant completed all 40 official requests through HTTP, MCP and seeded PostgreSQL. The automated scorer recorded 39 successes (97.5%), zero detected constraint violations and 1.375 tool calls per case. Mean latency was 259 ms, median 204.5 ms and p95 651 ms. This run used zero model tokens and cost $0 in provider fees. The one failed request asked for chicken biryani in Pune. The catalogue contains no chicken biryani in Pune, so the assistant asked for an alternative instead of placing an order.

Live Gemini runs remain pending. Set TWIGGY_GEMINI_API_KEY on the server and evaluator. The configured model is gemini-3.1-flash-lite. The SDK test uses a simulated response to verify the protocol, and the local evaluation uses the rule-based assistant. Neither result measures live model performance.

The Python MCP smoke client discovered 17 tools and placed and tracked a simulated order on localhost. The responsive browser checks save screenshots in evidence/.

## Deployment

The AWS EC2 demo is available at [twiggy-kalmesh.duckdns.org](https://twiggy-kalmesh.duckdns.org/). The [readiness endpoint](https://twiggy-kalmesh.duckdns.org/ready) confirmed 120 restaurants and 3,000 dishes. The public MCP endpoint returned HTTP 401 when called without a token.

On an Ubuntu server with Docker and the Compose plugin, point your DNS record at its public IP and permit inbound TCP on ports 80 and 443. From a fresh copy of the project, configure the private environment and start the production stack.

```sh
bash deploy/aws/configure.sh
sudo docker compose -f compose.yaml -f deploy/aws/compose.yaml up -d --build --wait
```

The AWS override uses Caddy for HTTPS and an unbuffered reverse proxy for SSE and MCP, enables secure cookies, restricts browser origins and keeps PostgreSQL on the internal network. When EC2 assigns a new public IP after a stop and start, update the DNS record for the same hostname.

The evaluation token endpoint is disabled on the public demo. For an authorized evaluation deployment set `TWIGGY_EVAL_ENABLED=true`, recreate the web service and run `uv run python -m scripts.mcp_smoke --base https://your-hostname`. A complete remote authenticated MCP and live Gemini evaluation are still pending. Public submission requires a repository created after the brief unlock and publication approval.
