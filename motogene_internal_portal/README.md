# MotoGene Internal Portal

Version: 18.0.1.3.3

## Phase 1A — Foundation

- Administrator and Operations security groups
- Contact access levels: Disabled, Staff, Boss
- Independent internal product publication
- Product availability by access level
- Company and source warehouse configuration
- Existing Odoo pricelist configuration
- Company-level configuration record rules

## Installation Safety

All contacts are disabled by default.
All products are unpublished by default.
The portal is disabled by default.

No automated sales orders, stock movements, emails,
external API calls or public portal routes exist in this version.

After installation, an authorized system administrator must
assign the Internal Portal Administrator group to the intended
backend user.

Configure only the HQ company and WH warehouse for Phase 1A.

## Future Development

- Portal authentication
- Product catalogue
- Shopping cart and checkout
- Sales order automation
- Price override approval
- GDEX recipient integration
- Purchase limits
- Notifications and purchase emails
- Order history and cancellation requests
- Consignment
- Event management

## Version 18.0.1.1.0

- Authenticated internal dashboard at /internal.
- Contact whitelist and access level validation.
- Company-specific assigned pricelist validation.
- One enabled configuration supported in Phase 1A.
- Mobile-responsive QWeb interface.
- HTTP 403 for unauthorized users.
- No-store cache policy for protected pages.
- Purchase and consignment transactions not enabled.

## Version 18.0.1.2.0

- Authenticated product catalogue at /internal/shop.
- Dynamic contact pricelist; no fallback retail price when no matching rule.
- Published storable products only, with role and company restrictions.
- HQ free stock status only; no numeric inventory disclosed.
- Product images, name and SKU search, stock filters.
- Cart and order creation remain disabled.

## Version 18.0.1.3.0 — Cart foundation

- Persistent cart per authenticated user, contact and company.
- Add, update and remove quantities via CSRF-protected POST routes.
- Revalidate publication, role, price and HQ free stock on cart operations and display.
- No portal ORM access granted to cart models; controller scopes all access by owner.
- Whole-number quantities, technical ceiling 1,000,000 per line; no business purchase limit yet.
- Product subtotal only; no reservations, checkout, sales orders or delivery yet.

## Version 18.0.1.3.1 — Purchase limits

- Admin-controlled Staff and Boss quantity caps on product templates, applied per variant per cart/order.
- Zero means no business cap; technical quantity ceiling still applies.
- Validate the accumulated quantity on add/update and revalidate existing cart lines on display.
- Display only the current user's applicable limit. No numeric inventory exposed.
- No historical, daily or monthly quotas; no order creation yet. Revalidate again at future order confirmation.

## Version 18.0.1.3.2 — Delivery details

- Configurable Self Collection and GDEX Normal Delivery.
- Owner-scoped saved Malaysian recipient details, without modifying the purchaser contact.

## Version 18.0.1.3.3 — Checkout review

- Authenticated read-only review at /internal/checkout.
- Revalidate current cart ownership, price rules, product eligibility, quantities, limits, HQ free stock and saved delivery details.
- Display current product subtotal, delivery method and recipient details.
- Review uses saved cart values; quantity and delivery changes must be saved first.
- No order creation, tax or GDEX charge calculation, stock reservation or payment.

## Version 18.0.1.4.0 — Individual delivery permissions and order automation

- Contact-level pickup (default enabled) and GDEX (default disabled) permissions intersect with global settings.
- Purchase confirmation is disabled by default. Enable only in staging after inspecting installed loyalty overrides and confirming isolation.
- Free delivery by default; authorized backend shipping adjustments remain possible.
- Internal order marker and persistent submission fingerprint; owner-scoped confirmation and success routes.
- Create and confirm a standard SO and reserve outgoing DOs; rollback on missing delivery, incomplete reservation, rewards or total mismatch.
- Create a separate delivery-address child contact for each successful GDEX purchase; do not overwrite purchaser details.
- No invoice, payment, AWB or DO validation automation.
- Promotion program eligibility and loyalty program evaluation hooks exclude internal orders. Installed third-party overrides require runtime verification, including loyalty balances and coupon creation.
- Taxes use standard Odoo order computation; confirmation fails closed if final total differs from reviewed subtotal. Taxed products require a tax-aware review before use.

## Version 18.0.1.5.0 — Purchase request foundation (Step 07A)

- Dedicated request and line snapshots with original/requested prices, delivery details, status and review metadata.
- Admin-only read access and company record rules; no direct portal ORM access or manual CRUD.
- Read-only backend Purchase Requests menu, default pending filter.
- No submission, approval, cancellation or notification actions yet. Existing checkout remains unchanged.
- RM0 supported; negative and nonfinite prices rejected. Runtime validation is required before enabling any new workflow.

## Version 18.0.1.5.1 — Boss custom price draft (Step 07B)

- Boss-only owner-scoped CSRF-protected custom price editing, including RM0; prices equal to the current rounded price clear the override.
- Display original and requested subtotals in cart and checkout; ordinary pricing remains unchanged.
- Any saved override blocks standard checkout server-side, even after role changes. Owners may clear overrides.
- No purchase request submission or approval yet. Technical input limit: 12 integer digits and currency decimal precision.

## Version 18.0.1.5.2 — Purchase request submission (Step 07C)

- Boss-only CSRF-protected submission with mandatory reason and confirmation, bound to owner, exact reviewed prices, warehouse, currency and cart revision.
- Entire cart saved as a pending immutable price and delivery snapshot; no SO, DO, shipping contact or reservation created.
- Owner-scoped receipt and idempotent replay; cart cleared only after successful request creation inside a savepoint.
- Standard confirmation still rejects any custom price. Admin approval, cancellation, history and notifications are not yet implemented.

## Version 18.0.1.5.3 — Admin approval and rejection (Step 07D)

- Admin-only checked review methods with request row locking; request and line ACLs remain read-only.
- Approve preserves submitted unit prices and revalidates access, configuration, products, limits, stock and delivery. Current pricelist price is shown for comparison only.
- Creates confirmed SO and reserved outgoing DOs in a savepoint, verifies price/quantity/rewards and actual reservations, and links the reviewer and order only after success.
- Reject requires a reason through an admin-only wizard; no SO or DO created.
- No notification, owner cancellation or history implementation yet. Tax mismatch fails closed. Runtime testing required for RM0, third-party overrides, rollback and concurrency.

## Version 18.0.1.5.4 — Request history and owner cancellation (Step 07E)

- Boss-only owner-scoped history, status filters, 20-record pagination and request detail with saved price and delivery snapshots, rejection reason and linked order references.
- CSRF-protected confirmed cancellation of pending requests only; same request row lock as admin approval and rejection. Repeated cancellation is harmless.
- Cancelled records remain for audit; no cart restoration or SO/DO changes. History requires current Boss access.
- Notification badge and email remain separate upcoming steps.

## Version 18.0.1.5.5 — Persistent request badges (Step 07F)

- Admin home tile counts pending requests under normal company rules; badge opens pending list and refreshes every 60 seconds or on visibility change.
- Boss dashboard counts own unread approved/rejected decisions. History shows New and the detail page provides a CSRF-protected Mark as Read action.
- Decisions after upgrade generate unread flags; historical decisions are not backfilled. No notification email yet.

## Version 18.0.1.5.6 — Backend startup hotfix

- Remove unavailable user service dependency; use existing server-side group and company checks instead.
- Start optional badge synchronously without awaiting RPC, and guard observer setup. No database reset or changes to purchase workflow.

## Version 18.0.1.5.7 — Automatic email notifications (Step 07G)

- Opt-in company configuration, explicit approval and purchase recipient contacts, independent Boss approval/rejection toggles.
- Queue individual Odoo mail records on successful submission, approval, rejection or standard purchase; custom approval also queues purchase information.
- Private helper, per-recipient savepoints and unique event/recipient audit prevent duplicate queue entries. No synchronous SMTP call. Audit model has no direct ACL; inspect via authorized staging shell.
- No retroactive emails. Recipients must be configured manually; no inferred contacts or addresses. Test queue in neutralized staging, not actual delivery.

## Version 18.0.1.6.0 — My Orders history (Step 08A)

- Staff and Boss can view their own confirmed/cancelled Internal Portal sales orders only, scoped to authenticated user, exact linked contact and configured company.
- Displays recorded order total, date, delivery method and standard/approved custom type; filters by actual sales order state and paginates 20 orders per page.
- No new ORM access, order writes or customer order exposure. Existing portal authorization still applies. Detail page, fulfillment status, AWB and cancellation are separate upcoming steps.

## Version 18.0.1.6.1 — My Orders detail (Step 08B)

- Read-only detail route checks the same exact owner/company/internal order domain as the list; malformed or unauthorized IDs return 403.
- Clickable history cards and purchase success link; actual SO line pricing, tax, delivery fee, active outgoing DO references and current GDEX shipping contact. Custom request snapshot shown separately from live order values, with Boss-only link to owned request.
- No stock, order, payment or access changes. Fulfillment status and AWB tracking remain separate steps.

## Version 18.0.1.6.2 — Delivery status mapping (Step 08C)

- Separate SO and warehouse fulfillment status, per outgoing DO state, including cancelled transfers and partial/backorder handling.
- Completion requires all non-cancelled outgoing transfers done and gross completed outbound quantity covering current storable SO demand. Returns and courier receipt are not tracked by this status.
- Owner-scoped delivery status filters apply before pagination; filtered views evaluate the user's matching order history in memory. No new stored status or write operations.
- Reserved does not mean ready for collection. Dispatched means warehouse validation, not courier delivery confirmation.

## Version 18.0.1.7.0 — Combined Step 08 GDEX

- Reuses existing GDEX consignment creation, AWB field and hourly tracking sync. Direct AWB links and current stored tracking status on owned orders.
- New confirmed/reserved GDEX purchases (standard and approved custom price) register one durable job. No historical order auto-creation. Manual or conditional automatic mode; default manual.
- Conditional mode counts all physical order units (default limit 20, configurable). Positive configured per-unit kg and packing tare, maximum parcel weight, matching base UOM, one fully reserved outgoing Normal DO and valid domestic address required; otherwise manual review. Automatic pieces = 1, MPS remains manual.
- Both new cron actions start inactive. Enable after sandbox verification, compatible GDEX module audit, packing configuration and email neutralization. Existing GDEX engine reserves in a private transaction and blocks uncertain/duplicate attempts. Existing wizard is the controlled manual retry route. No blind automatic retry.
- Read-only admin queue and separate amber attention badge, exact company rule; purchaser and configured Operations recipients receive deduplicated queued emails for manual/failed/unknown shipment, purchaser for AWB available, dispatch and distinct carrier statuses. Email setting must be enabled. Historical orders display tracking but are not registered for notifications. No PWA push yet; Step 10.
- Existing GDEX tracking refresh is hourly, not real-time. Switching to manual stops pending automatic processing at next evaluation; cannot interrupt a request already in flight. A manually held job is not automatically released when re-enabling.
- Validate the full combined Step 08 in staging before considering production deployment.

## Version 18.0.1.7.1 — Standard product weight

- Automatic AWB planning reads the standard variant product weight and converts the database weight UOM to kg using Odoo's UOM conversion without per-unit rounding. Packing tare and maximum parcel weight remain in kg.
- Missing or nonpositive standard weight requires manual review. Legacy custom weight is retained for compatibility but hidden and unused. No product data migration or historical job requeue.
