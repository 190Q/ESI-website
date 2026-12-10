# ESI Shop

Guild shop system for the ESI website. Members spend EP (Experience Points) earned from gameplay cycles to purchase items or bid in auctions. Admins manage the catalogue, fulfill orders, and moderate auctions.

## Modules

| File | Purpose |
|---|---|
| `__init__.py` | Package exports |
| `items.py` | Item catalogue loader — reads `shop_items.json`, applies DB overrides, filters by rank visibility and top-N position |
| `ep_balance.py` | EP balance computation — reads earned EP from `esi_points.db` (read-only), reservations + spending from `shop.db` |
| `bin.py` | Fixed-price purchases — item listing with cooldowns, single purchase, cart checkout |
| `auction.py` | Auction system — bidding, anti-snipe, settlement, ending-soon reminders, orphan cleanup |
| `cart.py` | Server-side cart persistence per user |
| `donate.py` | LE-to-EP donation tickets (pending until admin confirms) |
| `orders.py` | Order history queries |
| `api_keys.py` | Manually issued, Discord-bound shop API keys and request limits |
| `admin.py` | Admin operations — item CRUD, stock/active overrides, queue fulfillment, auction management, bid removal, logs |
| `leaderboard.py` | Cycle leaderboard persistence — lazily caches per-cycle positions from `esi_points.db` into `shop.db` for top-N visibility |
| `death_tax.py` | Death tax — 14 days after leaving, wipe EP + shop state and record the player in `cemetery.db` |
| `dm_cards.py` | Branded notification card renderer — HTML template → Playwright screenshot → PNG |

## Data stores

**`shop.db`** (SQLite WAL) — all shop transaction state:
- `bin_purchases` — purchase records with EP spend breakdown
- `auctions` — auction instances with status, highest bid, end time
- `bids` — individual bids per auction
- `ep_reservations` — EP holds for active auction bids (prevents double-spend)
- `cooldowns` — per-user item cooldown tracking
- `cart_items` — persisted cart contents
- `donation_tickets` — LE donation records
- `item_overrides` — admin stock/active toggles
- `cycle_leaderboard` — cached per-cycle leaderboard positions (for `visible_to_top_n` item gating)
- `shop_admin_log` — audit trail

**`esi_points.db`** (read-only from this app) — earned EP per cycle, owned by ESI-Bot.

**`shop_api_keys.db`** — hashed API keys, issuance metadata and shared request counters.

**`cemetery.db`** — permanent record of players whose EP was cleared by the death tax (`cemetery` table).

**`shop_items.json`** — item catalogue. Written atomically (temp file + rename) by admin operations. Read by `items.py` and merged with `item_overrides` from the DB.

## Death tax

When a member leaves ESI they are queued in `shop.db` (`death_tax_pending`) with `dies_at = left_at + 14 days`. Rejoining before that cancels the tax. After the grace period the background worker:
1. Snapshots and zeroes spendable EP via `ep_adjustments`
2. Releases reservations and clears cart / cooldowns / purchase limits
3. Writes a row to `cemetery.db`

`fetch_ep_balance` ignores cycles through `wiped_through_cycle` and pre-death shop rows so wiped EP never returns on rejoin.

## EP balance model

```
earned EP          ← esi_points.db (immutable, written by ESI-Bot)
+ donated dirty EP ← shop.db donation_tickets (confirmed)
- spent EP         ← shop.db bin_purchases (pending + fulfilled)
- reserved EP      ← shop.db ep_reservations (active auction bids)
= spendable EP
```

Balance checks for purchases and bids run inside `BEGIN IMMEDIATE` transactions to prevent TOCTOU double-spend.

## Auction lifecycle

1. Admin starts auction → row in `auctions` with `status='active'`
2. Users place bids → EP reserved in `ep_reservations`. An item can have several
   winners (`winner_count`), so only bidders pushed outside the top N have their
   reservation released - anyone still inside the winning set stays committed
3. Anti-snipe: bids in the last N seconds extend the end time (capped at cycle_end - 2h)
4. Background worker (`auction_close_loop`) runs every 60s:
   - Sends ending-soon reminders (~6h before close)
   - Settles expired auctions: the top `winner_count` bidders who can still cover
     their bid each get a `bin_purchases` row, everyone else gets EP released. A
     bidder who can no longer pay is disqualified and the next highest bidder takes
     their slot instead of leaving the auction short of winners
   - Cleans up orphaned reservations
5. Admin can cancel auctions or remove any currently winning bid at any time

`bids.is_winning` tracks the current top `winner_count` bidders for the whole
auction, so the shop UI, the bid DMs and the orphan-reservation cleanup all agree
on who is winning.

## DM notification cards

All Discord DMs use branded image cards rendered by `dm_cards.py`:
- HTML/CSS template with ESI colour palette
- Playwright screenshots the `.card` element with transparent background
- 15 card types covering all shop events (bid placed, outbid, won, lost, cancelled, fulfilled, etc.)
- Falls back to plain text if Playwright is unavailable
- All content sanitized to strip @everyone, role pings, and invite links before sending

Test cards: `python test_dm_cards.py --help`

## API endpoints

### Manually issued API keys

Shop API keys allow a script to act as one linked Discord member without Discord OAuth. Keys are issued only by an operator on the server. They do not grant access to shop administration, Creator Studio, or other authenticated website routes. The key uses the member's current Discord roles and the same ordinary-shop visibility, membership, ban, maintenance, purchase, balance and cooldown checks as the website. Even if the account is an administrator, the key cannot access administrator-only catalogue visibility or actions. Discord membership is checked on every request; if Discord is unavailable, requests fail closed.

Generate a key into a **new file inside a private directory**, then deliver it to the intended member over a secure channel. The secret is never printed by the CLI and cannot be retrieved again from the database. On Unix the file is owner-only; on Windows the CLI removes inherited permissions and grants the current user access. Check the directory's access controls as well, and securely remove the delivery copy when no longer needed. Never put a key in a URL, command history, source control, logs or an automated test.

```bash
python3 scripts/shop_api_keys.py create 123456789012345678 --output /home/esi/private/member.key --label "renewal script" --days 365
python3 scripts/shop_api_keys.py list
python3 scripts/shop_api_keys.py suspend KEY_ID --minutes 1440
python3 scripts/shop_api_keys.py resume KEY_ID
python3 scripts/shop_api_keys.py expiry KEY_ID --days 90
python3 scripts/shop_api_keys.py limit KEY_ID --rate 5
python3 scripts/shop_api_keys.py limit KEY_ID --default
python3 scripts/shop_api_keys.py limits --default-rate 20 --global-rate 300
python3 scripts/shop_api_keys.py revoke KEY_ID
python3 scripts/shop_api_keys.py remove KEY_ID
```

`KEY_ID` is the non-secret identifier shown by `create` and `list`, not the key itself. Revocation is permanent but retains metadata; `remove` deletes the record. Issue a new key if it is lost or exposed. Keys expire after 365 days by default; `expiry` sets a new expiry relative to now. Rates are requests per minute: keys use the default unless individually overridden, and all valid keys also share the global limit. The defaults are 20 per key and 300 globally; permitted CLI values are 1–2,000. Additional gateway caps of 60 attempts per IP and 600 attempts in total per minute apply before authentication, as do the existing per-route limits. A `429` response has a `Retry-After` header. Fixed-minute counters may permit bursts across a minute boundary. Gateway attempt caps are per process and reset when it restarts; key and global counters are shared through SQLite.

In production, the gateway must be behind a trusted HTTPS-terminating nginx or Cloudflare proxy, and the routes service must remain bound to loopback. Configure nginx to overwrite incoming `X-Forwarded-For` and `X-Forwarded-Proto` with trustworthy values; do not expose the gateway directly to the internet. Block plain HTTP at the edge rather than redirecting requests carrying credentials. The gateway rejects key requests unless they come through a trusted HTTPS proxy (local loopback HTTP is allowed only in development). Ensure reverse proxies and monitoring do not log `Authorization` headers, bodies, or secrets. Keep CDN/WAF and upstream network protections enabled: application rate limits cannot prevent volumetric DDoS attacks.

Send the key in `Authorization: Bearer <key>` over HTTPS. The following example reads it from a protected file without putting it in command-line arguments. Set `ESI_SHOP_BASE_URL` to the HTTPS site origin and `ESI_SHOP_KEY_FILE` to the private key file before running it:

```python
import os
from pathlib import Path

import requests

base = os.environ["ESI_SHOP_BASE_URL"].rstrip("/")
if not base.startswith("https://"):
    raise ValueError("HTTPS is required")
key = Path(os.environ["ESI_SHOP_KEY_FILE"]).read_text(encoding="ascii").strip()
client = requests.Session()
client.headers["Authorization"] = f"Bearer {key}"

response = client.get(f"{base}/api/shop/bin", timeout=15)
response.raise_for_status()
print(response.json())

response = client.get(f"{base}/api/shop/auctions", timeout=15)
response.raise_for_status()
print(response.json())
```

To purchase, `POST /api/shop/bin/purchase` with `{"item_id": "ITEM_ID"}`, or use `POST /api/shop/bin/cart/checkout` with `{"items": [{"item_id": "ITEM_ID", "quantity": 1, "variant_index": 0}]}` for a specific variant. `variant_index` is required for items with multiple variants; a single variant is selected automatically. Optional `acknowledged_spend` values (`clean_ep` and `dirty_ep`) let a script reject a changed server-computed spend. Purchases can succeed even if a connection times out before the response arrives: inspect `/api/shop/orders` before retrying rather than blindly submitting another purchase.

Multi-variant stock is stored in the catalogue separately from purchase records. Run one routes process (it may use threads): the lock coordinating checkout with catalogue edits is process-local. A crash between writing the catalogue and committing the database can conservatively reduce stock without creating an order; an operator should reconcile stock if this happens. Existing refund and rejection handling restores total stock, not individual variant stock, so those variants must be restocked manually.

For example, after creating `client` and `base` as above, set `ESI_SHOP_ITEM_ID`, `ESI_SHOP_EXPECT_CLEAN` and `ESI_SHOP_EXPECT_DIRTY` to the chosen item and expected EP split. Set `ESI_SHOP_VARIANT_INDEX` only if selecting a variant:

```python
line = {
    "item_id": os.environ["ESI_SHOP_ITEM_ID"],
    "quantity": 1,
    "acknowledged_spend": {
        "clean_ep": int(os.environ["ESI_SHOP_EXPECT_CLEAN"]),
        "dirty_ep": int(os.environ["ESI_SHOP_EXPECT_DIRTY"]),
    },
}
if "ESI_SHOP_VARIANT_INDEX" in os.environ:
    line["variant_index"] = int(os.environ["ESI_SHOP_VARIANT_INDEX"])
response = client.post(f"{base}/api/shop/bin/cart/checkout", json={"items": [line]}, timeout=15)
response.raise_for_status()
print(response.json())
```

The key also permits the ordinary cart, auction bid, donation, refund-request, order-history, balance and shop-state endpoints listed below. It cannot be used to sign in, create keys or manage anything. Key metadata, but never the secret or its hash, is included in the existing GDPR export; deletion removes the user's keys.

### User endpoints (guild members)
- `GET /api/shop/state` — shop state and access flags
- `GET /api/shop/bin` — item listing with balance and cooldowns
- `POST /api/shop/bin/purchase` — single item purchase
- `POST /api/shop/bin/cart/checkout` — multi-item cart checkout
- `GET /api/shop/cart` / `PUT /api/shop/cart` — cart persistence
- `GET /api/shop/auctions` — active + recent auctions
- `POST /api/shop/auctions/bid` — place a bid
- `POST /api/shop/donate` — submit LE donation
- `GET /api/shop/donations` — donation history
- `GET /api/shop/orders` — full order history
- `POST /api/shop/orders/refund` — request a refund
- `GET /api/me/ep-balance` — EP balance breakdown
- `GET /api/me/shop-stats` — personal shop activity summary

### Admin endpoints (Chief+ / Parliament+)
- `GET /api/admin/shop/items` — full catalogue
- `POST /api/admin/shop/items` — create item (Parliament+)
- `PUT /api/admin/shop/items/<id>` — edit item (Parliament+)
- `DELETE /api/admin/shop/items/<id>` — delete item (Parliament+)
- `POST /api/admin/shop/items/reorder` — reorder catalogue (Parliament+)
- `POST /api/admin/shop/items/<id>/override` — toggle active / set stock
- `POST /api/admin/shop/items/upload-image` — upload item image (Parliament+)
- `POST /api/admin/shop/auctions/start` — start an auction
- `POST /api/admin/shop/auctions/<id>/extend` — adjust end time
- `POST /api/admin/shop/auctions/<id>/close` — cancel auction
- `POST /api/admin/shop/bids/<id>/remove` — remove a bid
- `GET /api/admin/shop/queue` — pending purchases + donations
- `POST /api/admin/shop/queue/fulfill` — fulfill a ticket
- `POST /api/admin/shop/queue/reject` — reject a ticket
