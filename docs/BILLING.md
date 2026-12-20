# Tutoring-time billing

Clasrum sells **time**, not access. The billing unit is one second of active
live tutoring; the server clock is the only clock.

## 1. Product catalog

Prices live in `billing_products` + `billing_prices` (integer minor units +
ISO currency + region) and are admin-editable at runtime. The defaults are
seeded once by `app/billing/catalog.py`; a restart never overwrites an
administrator's price.

### Prepaid packs

| code | time | USD | GBP | EUR |
|---|---|---|---|---|
| `hour_single` | 60 min | $12.99 | £9.99 | €11.99 |
| `hours_3` | 180 min | $35.99 | configurable | configurable |
| `hours_5` | 300 min | $54.99 | configurable | configurable |
| `hours_10` | 600 min | $99.99 | configurable | configurable |

### Memberships (monthly allowance, no rollover)

| code | allowance | USD | GBP | EUR |
|---|---|---|---|---|
| `student` | 120 min | $19.99 | £15.99 | €18.99 |
| `pro` | 240 min | $39.99 | £29.99 | €34.99 |
| `premium` | 540 min | $79.99 | £59.99 | €69.99 |

### Top-ups (90-day expiry)

| code | time | USD |
|---|---|---|
| `topup_30` | 30 min | $4.99 |
| `topup_60` | 60 min | $9.99 |
| `topup_120` | 120 min | $17.99 |

A missing localized price falls back to the USD list price **and the UI shows
USD**, so the displayed currency is always the charged currency. The payment
provider computes VAT/sales tax; the checkout discloses it before payment.

## 2. Wallet and ledger

`billing_wallets` (one row per student) materialises two spendable buckets:

* `subscription_seconds` – the current membership allowance,
* `prepaid_seconds` – purchased packs and top-ups.

`billing_credits` stores every grant as a lot with source, expiry, payment and
period. `billing_ledger` is the append-only accounting truth: every entry has a
unique transaction id, student, lesson/session, type, signed seconds, source
wallet, idempotency key, payment/period reference and timestamp.

Spending order: **subscription allowance first, then prepaid**, and prepaid
lots are consumed earliest-expiry-first. Each debit records the per-lot
allocation in its ledger detail, so a refund or reconciliation can identify
exactly which purchased lot funded which seconds.

Guarantees:

* money is never a float (integer minor units only),
* balances never go negative (conditional SQL update + retry),
* a debit or grant is exactly-once by idempotency key,
* a top-up expires after its validity window unless the paying lot is under a
  refund/chargeback hold,
* subscription allowance does not roll over (it expires at the period end),
* prepaid credits survive membership cancellation.

## 3. Billing engine

`app/billing/engine.py` owns `billing_sessions`:

1. **Pre-flight** (before opening Grok): refuse when the wallet has less than
   `BILLING_MIN_START_SECONDS`.
2. **Start** after the authenticated Grok session is established. A
   conditional `active_session_id` claim means one student can have only one
   billable session.
3. **Tick** every `BILLING_TICK_SECONDS`: elapsed = server now − last tick,
   capped at three ticks so restart/stall downtime is never billed. The debit
   key is `session:<id>:<previous tick>`, so retries and duplicate events
   settle once.
4. **Warnings** at 10/5/1 minutes (`BILLING_WARNING_THRESHOLDS_SECONDS`); the
   client shows a snackbar and a persistent remaining-time chip. At one minute
   the tutor is asked to wrap up.
5. **Pause policy**: explicit `session.pause` / `session.resume` (the app
   pauses when backgrounded). Paused time is not billed.
6. **Zero balance**: the engine ends the session, the lesson is marked
   `paused` (not completed), the board/history stay, the client is told and the
   socket closes `4021`. Buying more time lets the student reconnect.
7. **Disconnect/reconnect**: final seconds are settled on teardown; a reconnect
   starts a new session with a new lease while already-consumed seconds remain
   consumed. No double charge.
8. **Restart**: at startup, sessions older than
   `BILLING_ORPHAN_TIMEOUT_SECONDS` are settled with the capped window,
   marked orphaned, and their wallet claim is released.

## 4. Payments

Provider-independent `billing_payments` records every purchase; only verified
webhooks (or a verified Play token) call `fulfill_payment`.

### Paddle (`app/billing/providers/paddle.py`)

* `Paddle-Signature` HMAC verification on the raw body with a replay window.
* `transaction.completed` is the payment truth → payment row → fulfillment.
* Subscription create/update/cancel mirror status and period but never grant
  an allowance by themselves.
* `adjustment.created` handles refunds/chargebacks (lots are put on hold).
* Checkout creates a Paddle transaction with the DB-mapped price id and
  returns the hosted checkout URL.

Requires `PADDLE_API_KEY`, `PADDLE_WEBHOOK_SECRET`, `PADDLE_ENVIRONMENT`, the
Paddle price ids in `billing_prices.provider_price_id`, and the webhook URL
`https://<host>/api/v1/webhooks/paddle`.

### Google Play (`app/billing/providers/google_play.py`)

* Service-account RS256 JWT → OAuth2 access token (no extra SDK).
* Verifies subscription/product purchase tokens through the Android Publisher
  API before granting anything.
* `POST /api/v1/billing/google-play/verify` is called by the app after a Play
  purchase; the backend verifies, grants once, and acknowledges/consumes.
* RTDN (`POST /api/v1/webhooks/google-play?secret=…`) re-verifies renewals,
  cancellations, revocations and grace periods; the notification payload is
  never trusted as proof.
* The Flutter client uses `in_app_purchase` (`store_billing.dart`) with
  restore-purchases support.

Requires `GOOGLE_PLAY_PACKAGE_NAME`, `GOOGLE_PLAY_SERVICE_ACCOUNT_JSON`,
`GOOGLE_PLAY_RTDN_SECRET`, Play Console products/price mappings in
`billing_prices`, and a Pub/Sub push subscription configured with the secret.
Android customers are kept inside Play Billing; the app never sends them to an
external checkout.

### Bachs (legacy)

The existing Bachs integration stays live for current customers. The
`subscriptions` table remains the provider mirror; `app/billing/migration.py`
copies it into `billing_subscriptions` and grants the remaining period pool
exactly once. Bachs `invoice.paid` renewals grant the new allowance once per
period. New catalog plans are not sold through Bachs (the API returns a clear
`payments_unavailable`) rather than charging the old price silently.

## 5. Migration

`alembic/versions/0012_tutoring_billing.py`:

* creates the billing tables and adds cost columns to
  `provider_usage_records`,
* copies legacy wallet money into `billing_wallets.legacy_*` (never deleted),
* copies current `subscriptions` into `billing_subscriptions` as
  `legacy_unlimited`.

At startup `backfill_legacy_entitlements` computes the remaining old pool
(limit − used in period) and converts legacy USD wallet money to seconds at the
current hourly list price, both with deterministic idempotency keys. Running it
again grants nothing. Historical migrations and rows are untouched.

## 6. Admin configuration and reporting

`ADMIN_EMAILS` gates the admin API (empty = closed).

* `GET/PUT /api/v1/billing/admin/config` – runtime JSON config.
* `PATCH /api/v1/billing/admin/products/{code}` – product fields + localized
  prices + provider price ids + availability.
* `POST /api/v1/billing/admin/adjust` – audited credit/debit.
* `POST /api/v1/billing/admin/reconcile/{student_id}` – rebuild wallet from lots.
* `GET /api/v1/billing/admin/sessions` – recent sessions.
* `GET /api/v1/billing/admin/usage-report` – revenue by package/membership and
  currency, Grok/Qwen costs (estimated vs actual), infrastructure allocation,
  gross contribution, revenue and AI cost per tutoring hour, most expensive
  users/sessions and unusual usage.

Provider cost data is never returned by a customer endpoint.

## 7. Customer API

* `GET /api/v1/billing/overview?currency=&region=`
* `GET /api/v1/billing/products?kind=&currency=&region=&provider=`
* `POST /api/v1/billing/checkout` `{product_code, provider?, currency?, region?}`
* `POST /api/v1/billing/google-play/verify`
* `GET /api/v1/billing/history`

The Flutter sheet shows total available time, membership/prepaid split,
renewal, next expiration, consumed time, current membership, memberships,
packs, top-ups, history and tax disclosure.

## 8. Testing

Backend suites: `test_billing_wallet.py` (atomicity, idempotency, expiry,
disputes, races), `test_billing_engine.py` (seconds, cap, warnings, pause,
concurrency, restart, zero balance), `test_billing_providers.py` (Paddle
signature/fulfillment/dedupe, Google JWT/RTDN/grants/refund hold),
`test_billing_api.py` (overview, localization, checkout, admin gate, rate
limit, webhooks), `test_billing_migration.py` (legacy preservation exactly
once), `test_live_billing.py` (legacy gate + voice ticker).
Flutter: `subscription_sheet_test.dart` and `contract_parity_test.dart`.
