# Twiggy Genie verification

| Requirement | Implementation | Evidence |
| --- | --- | --- |
| M1 | app/auth, app/api, app/db | Signup, login, logout, CSRF, token revocation and user isolation in tests/test_http.py |
| Checkout | app/api, app/commerce, app/static/app.js | Address validation, payment selection, demo-only online payment forms and order confirmation |
| M2 | app/commerce, app/policies, app/worker | Combined filters, opening hours, ETA, atomic cart changes, cancellation, browser delivery |
| M3 | app/mcp_server, scripts/mcp_smoke.py | 17 tools discovered with ClientSession over HTTP. Order placement, tracking, authentication, origin rejection and expiry tested. External desktop clients pending |
| M4 | app/agent, app/agent/prompt_v2.txt | Local assistant exercised through chat, MCP and PostgreSQL. Gemini streaming and tool request serialization tested with simulated responses. Live Gemini pending |
| M5 | app/policies, app/commerce, app/agent/constraints.py | Dietary rules, allergen aliases, strict budgets, real catalogue injection, failed swaps, replay, concurrent checkout and high-value boundary tests |
| M6 | evals/run.py, evals/scorer.py | 40 local requests, 39 successful. Live model results pending credentials. See README |
| G1 | app/main.py, app/static/app.js | Streaming chat replies and tool traces in evaluation reports |
| G2 | app/commerce.usual, get_usual | Latest compatible delivered order and clear-memory control. Live model recall pending |
| G3 | app/api.events, app/static/app.js | SSE reconnect test and browser delivery timeline |
| Voice and Hinglish | app/static/app.js, app/agent | Browser-dependent speech input and optional read-aloud. Basic Hinglish constraint parsing and Gemini language instructions. Speech and multilingual acceptance checks pending |
| Time of day | app/static/app.js | Meal suggestion based on the current India time |
| Group orders and weather | Optional | Pending |
| Release | Dockerfile, compose.yaml, deploy/aws, .github/workflows/ci.yml | Compose started successfully on AWS EC2. HTTPS storefront, readiness and unauthenticated MCP rejection verified. Public source publication and authenticated remote MCP testing pending. |

The browser test captured the home page at 375, 390, 768, 1024 and 1440 pixels. The local run used the isolated twiggy_test database and a simulator speed of 300. The test fixture restores the original restaurant hours and dish price after verification. The evaluator used the original catalogue.

Use a new public repository created after the brief unlock. Confirm the unlock date and publication authority before pushing. The repository includes the [local evaluation reports](evals/results/latest.md). Credentials, database files, the supplied data archive and developer environments stay private.
