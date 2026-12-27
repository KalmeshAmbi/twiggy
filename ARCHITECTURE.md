# Twiggy Genie architecture

Twiggy is a simulated food delivery platform. The storefront and authenticated MCP clients share the same commerce rules and PostgreSQL data.

```mermaid
flowchart LR
    Browser -->|HTTPS and SSE| Proxy[Caddy on AWS EC2]
    Client[External MCP client] -->|Streamable HTTP| Proxy
    Proxy --> Web[FastAPI]
    Web --> API[Commerce API]
    Web --> Genie[Genie assistant]
    Web --> MCP[Authenticated MCP endpoint]
    Genie -->|Streaming model calls| Gemini
    Genie -->|MCP ClientSession over HTTP| MCP
    API --> Commerce[Commerce and policy services]
    MCP --> Commerce
    Commerce --> DB[(PostgreSQL)]
    Worker[Delivery simulator] --> DB
    Setup[Catalogue import and migrations] --> DB
```

## Application components

| Component | Responsibility |
| --- | --- |
| [Storefront](app/templates/index.html) | Serves a responsive web UI with guest browsing, account management, cart review and delivery tracking. |
| [FastAPI and Commerce API](app/main.py) | Serves pages, JSON APIs and authenticated streams. [Commerce services](app/commerce/__init__.py) apply pricing, eligibility and checkout rules shared with MCP. |
| [MCP server](app/mcp_server/__init__.py) | Exposes authenticated commerce tools over Streamable HTTP. Genie uses the same endpoint through its own MCP client. |
| [Genie](app/agent/__init__.py) | Streams Gemini replies and tool traces. A local assistant supports basic ordering and tracking when the provider is unavailable. |
| [PostgreSQL models](app/db/models.py) | Store catalogue, accounts, credentials, carts, confirmations, orders and delivery events. [Alembic](migrations/versions/) manages the schema. |
| [Delivery worker](app/worker/__init__.py) | Advances simulated orders from placement to delivery using stored due times. |

## Checkout and access control

1. Browser sessions use HTTP-only cookies and CSRF checks for mutations. External MCP clients use scoped, expiring bearer tokens. The server derives ownership from the authenticated identity. [Authentication code](app/auth/__init__.py)
2. Checkout validates availability, dietary rules, allergens, budget and the delivery address. The preview binds the cart version, items, prices, address and payment method to a single-use confirmation that expires after five minutes. Orders above ₹2,000 require a second affirmative approval. [Commerce code](app/commerce/__init__.py)
3. The placement transaction locks and revalidates the confirmation, consumes it, creates the order and its first delivery event, and clears the cart. Genie keeps approval IDs server-side and keeps order placement outside the model's callable tool list. [Genie code](app/agent/__init__.py)

The simulator models prep time and travel time. Its worker locks due orders with `SKIP LOCKED` and persists each delivery transition. The authenticated event stream supports `Last-Event-ID` for reconnecting clients. [Delivery stream](app/api/__init__.py)

## Deployment and verification

The AWS deployment runs Caddy, the web app, the delivery worker and PostgreSQL on one EC2 instance. Caddy terminates HTTPS and streams responses without buffering. The production Compose override keeps the web and database ports inside the Docker network. A one-time setup job validates the dataset checksum, applies migrations and seeds the catalogue before the web service starts. [Compose files](deploy/aws/compose.yaml) · [Live readiness endpoint](https://twiggy-kalmesh.duckdns.org/ready)

The readiness endpoint verified 120 restaurants and 3,000 dishes. The committed evaluation covers 40 local-assistant cases. Live Gemini evaluation and authenticated MCP testing on the public host remain pending. [Requirements checklist](REQUIREMENTS.md) · [Evaluation report](evals/results/latest.md)
