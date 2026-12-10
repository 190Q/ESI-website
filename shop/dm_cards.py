import html as _html
import sys

import browser_render

CARD_WIDTH = 400


def _num(n):
    """Format an integer with comma separators."""
    return f"{int(n):,}"

_ICONS = {
    "check": (
        '<svg viewBox="0 0 24 24" fill="none" stroke-width="2.5" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<polyline points="20 6 9 17 4 12"/></svg>'
    ),
    "warning": (
        '<svg viewBox="0 0 24 24" fill="none" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M10.29 3.86L1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 '
        '1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z"/>'
        '<line x1="12" y1="9" x2="12" y2="13"/>'
        '<line x1="12" y1="17" x2="12.01" y2="17"/></svg>'
    ),
    "trophy": (
        '<svg viewBox="0 0 24 24" fill="none" stroke-width="1.8" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M6 9H4.5a2.5 2.5 0 0 1 0-5H6"/>'
        '<path d="M18 9h1.5a2.5 2.5 0 0 0 0-5H18"/>'
        '<path d="M4 22h16"/>'
        '<path d="M10 14.66V17c0 .55-.47.98-.97 1.21C7.85 18.75 7 20.24 7 22"/>'
        '<path d="M14 14.66V17c0 .55.47.98.97 1.21C16.15 18.75 17 20.24 17 22"/>'
        '<path d="M18 2H6v7a6 6 0 0 0 12 0V2Z"/></svg>'
    ),
    "x": (
        '<svg viewBox="0 0 24 24" fill="none" stroke-width="2.5" '
        'stroke-linecap="round">'
        '<line x1="18" y1="6" x2="6" y2="18"/>'
        '<line x1="6" y1="6" x2="18" y2="18"/></svg>'
    ),
    "ban": (
        '<svg viewBox="0 0 24 24" fill="none" stroke-width="2" '
        'stroke-linecap="round">'
        '<circle cx="12" cy="12" r="10"/>'
        '<line x1="4.93" y1="4.93" x2="19.07" y2="19.07"/></svg>'
    ),
    "clock": (
        '<svg viewBox="0 0 24 24" fill="none" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<circle cx="12" cy="12" r="10"/>'
        '<polyline points="12 6 12 12 16 14"/></svg>'
    ),
    "star": (
        '<svg viewBox="0 0 24 24" fill="none" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 '
        '12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"/></svg>'
    ),
    "pencil": (
        '<svg viewBox="0 0 24 24" fill="none" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<path d="M12 20h9"/>'
        '<path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"/></svg>'
    ),
    "send": (
        '<svg viewBox="0 0 24 24" fill="none" stroke-width="2" '
        'stroke-linecap="round" stroke-linejoin="round">'
        '<line x1="22" y1="2" x2="11" y2="13"/>'
        '<polygon points="22 2 15 22 11 13 2 9 22 2"/></svg>'
    ),
}

_TYPES = {
    "bid_placed": {
        "badge": "LEADING", "badge_color": "#4a9a5a",
        "icon": "check", "icon_color": "#4a9a5a",
        "title": "Bid Placed",
        "action": "BID CONFIRMED", "action_bg": "#1a4a3a",
        "amount_color": "#c9a227",
    },
    "outbid": {
        "badge": "OUTBID", "badge_color": "#c98a30",
        "icon": "warning", "icon_color": "#c98a30",
        "title": "You Were Outbid",
        "action": "OUTBID", "action_bg": "#5a2a1a",
        "amount_color": "#c98a30",
    },
    "still_winning": {
        "badge": "STILL WINNING", "badge_color": "#c9a227",
        "icon": "warning", "icon_color": "#c9a227",
        "title": "Outbid, Still Winning",
        "action": "STILL WINNING", "action_bg": "#3a3010",
        "amount_color": "#c9a227",
    },
    "auction_won": {
        "badge": "WON", "badge_color": "#c9a227",
        "icon": "trophy", "icon_color": "#c9a227",
        "title": "Congratulations",
        "action": "AUCTION WON", "action_bg": "#3a3010",
        "amount_color": "#c9a227",
    },
    "auction_lost": {
        "badge": "LOST", "badge_color": "#7a7a50",
        "icon": "x", "icon_color": "#7a7a50",
        "title": "Auction Ended",
        "action": "AUCTION ENDED", "action_bg": "#2a2a20",
        "amount_color": "#7a7a50",
    },
    "auction_cancelled": {
        "badge": "VOID", "badge_color": "#a04040",
        "icon": "ban", "icon_color": "#a04040",
        "title": "Auction Cancelled",
        "action": "CANCELLED", "action_bg": "#4a1515",
        "amount_color": "#7a7a50",
    },
    "ending_soon": {
        "badge": "ENDING", "badge_color": "#c9a227",
        "icon": "clock", "icon_color": "#c9a227",
        "title": "Ending Soon",
        "action": "ENDING SOON", "action_bg": "#3a3010",
        "amount_color": "#c9a227",
    },
    "snipe_extension": {
        "badge": "EXTENDED", "badge_color": "#c9a227",
        "icon": "clock", "icon_color": "#c9a227",
        "title": "Auction Extended",
        "action": "EXTENDED", "action_bg": "#3a3010",
        "amount_color": "#c9a227",
    },
    "admin_time_adjusted": {
        "badge": "UPDATED", "badge_color": "#c9a227",
        "icon": "clock", "icon_color": "#c9a227",
        "title": "Auction Time Updated",
        "action": "TIME UPDATED", "action_bg": "#3a3010",
        "amount_color": "#c9a227",
    },
    "disqualified": {
        "badge": "VOID", "badge_color": "#a04040",
        "icon": "x", "icon_color": "#a04040",
        "title": "Disqualified",
        "action": "DISQUALIFIED", "action_bg": "#4a1515",
        "amount_color": "#a04040",
    },
    "no_winner": {
        "badge": "CLOSED", "badge_color": "#7a7a50",
        "icon": "x", "icon_color": "#7a7a50",
        "title": "No Winner",
        "action": "AUCTION ENDED", "action_bg": "#2a2a20",
        "amount_color": "#7a7a50",
    },
    "purchase_rejected": {
        "badge": "REJECTED", "badge_color": "#a04040",
        "icon": "ban", "icon_color": "#a04040",
        "title": "Purchase Rejected",
        "action": "REJECTED", "action_bg": "#4a1515",
        "amount_color": "#a04040",
    },
    "donation_rejected": {
        "badge": "REJECTED", "badge_color": "#a04040",
        "icon": "ban", "icon_color": "#a04040",
        "title": "Donation Rejected",
        "action": "REJECTED", "action_bg": "#4a1515",
        "amount_color": "#a04040",
    },
    "bid_removed": {
        "badge": "REMOVED", "badge_color": "#a04040",
        "icon": "ban", "icon_color": "#a04040",
        "title": "Bid Removed",
        "action": "REMOVED", "action_bg": "#4a1515",
        "amount_color": "#a04040",
    },
    "purchase_fulfilled": {
        "badge": "FULFILLED", "badge_color": "#4a9a5a",
        "icon": "check", "icon_color": "#4a9a5a",
        "title": "Order Fulfilled",
        "action": "FULFILLED", "action_bg": "#1a4a3a",
        "amount_color": "#4a9a5a",
    },
    "purchase_refunded": {
        "badge": "REFUNDED", "badge_color": "#c98a30",
        "icon": "check", "icon_color": "#c98a30",
        "title": "Purchase Refunded",
        "action": "EP RETURNED", "action_bg": "#3a2a10",
        "amount_color": "#c98a30",
    },
    "donation_confirmed": {
        "badge": "CONFIRMED", "badge_color": "#4a9a5a",
        "icon": "check", "icon_color": "#4a9a5a",
        "title": "Donation Confirmed",
        "action": "CONFIRMED", "action_bg": "#1a4a3a",
        "amount_color": "#4a9a5a",
    },
    "shop_banned": {
        "badge": "BANNED", "badge_color": "#a04040",
        "icon": "ban", "icon_color": "#a04040",
        "title": "Shop Access Revoked",
        "action": "BANNED", "action_bg": "#4a1515",
        "amount_color": "#a04040",
    },
    "shop_unbanned": {
        "badge": "RESTORED", "badge_color": "#4a9a5a",
        "icon": "check", "icon_color": "#4a9a5a",
        "title": "Shop Access Restored",
        "action": "UNBANNED", "action_bg": "#1a4a3a",
        "amount_color": "#4a9a5a",
    },
    "ep_granted": {
        "badge": "ADJUSTED", "badge_color": "#4a9a5a",
        "icon": "check", "icon_color": "#4a9a5a",
        "title": "EP Adjusted",
        "action": "EP GRANTED", "action_bg": "#1a4a3a",
        "amount_color": "#4a9a5a",
    },
    "ep_deducted": {
        "badge": "ADJUSTED", "badge_color": "#c98a30",
        "icon": "warning", "icon_color": "#c98a30",
        "title": "EP Adjusted",
        "action": "EP DEDUCTED", "action_bg": "#3a2a10",
        "amount_color": "#c98a30",
    },
    "creator_application_submitted": {
        "badge": "SUBMITTED", "badge_color": "#5b8dd9",
        "icon": "send", "icon_color": "#5b8dd9",
        "title": "Application Received",
        "action": "APPLICATION SUBMITTED", "action_bg": "#1a2a4a",
        "amount_color": "#5b8dd9",
    },
    "creator_application_approved": {
        "badge": "APPROVED", "badge_color": "#4a9a5a",
        "icon": "star", "icon_color": "#c9a227",
        "title": "Welcome, Creator!",
        "action": "CREATOR STATUS GRANTED", "action_bg": "#1a4a3a",
        "amount_color": "#4a9a5a",
    },
    "creator_application_rejected": {
        "badge": "REJECTED", "badge_color": "#a04040",
        "icon": "x", "icon_color": "#a04040",
        "title": "Application Rejected",
        "action": "APPLICATION REJECTED", "action_bg": "#4a1515",
        "amount_color": "#a04040",
    },
    "creator_granted": {
        "badge": "GRANTED", "badge_color": "#c9a227",
        "icon": "star", "icon_color": "#c9a227",
        "title": "Creator Status Granted",
        "action": "CREATOR STATUS GRANTED", "action_bg": "#3a3010",
        "amount_color": "#c9a227",
    },
    "creator_revoked": {
        "badge": "REVOKED", "badge_color": "#a04040",
        "icon": "x", "icon_color": "#a04040",
        "title": "Creator Status Revoked",
        "action": "CREATOR STATUS REVOKED", "action_bg": "#4a1515",
        "amount_color": "#a04040",
    },
    "creator_request_submitted": {
        "badge": "SUBMITTED", "badge_color": "#5b8dd9",
        "icon": "pencil", "icon_color": "#5b8dd9",
        "title": "Request Received",
        "action": "ITEM REQUEST SUBMITTED", "action_bg": "#1a2a4a",
        "amount_color": "#5b8dd9",
    },
    "creator_request_approved": {
        "badge": "APPROVED", "badge_color": "#4a9a5a",
        "icon": "check", "icon_color": "#4a9a5a",
        "title": "Request Approved",
        "action": "ITEM REQUEST APPROVED", "action_bg": "#1a4a3a",
        "amount_color": "#4a9a5a",
    },
    "creator_request_rejected": {
        "badge": "REJECTED", "badge_color": "#a04040",
        "icon": "x", "icon_color": "#a04040",
        "title": "Request Rejected",
        "action": "ITEM REQUEST REJECTED", "action_bg": "#4a1515",
        "amount_color": "#a04040",
    },
    "creator_item_sold": {
        "badge": "SOLD", "badge_color": "#c9a227",
        "icon": "star", "icon_color": "#c9a227",
        "title": "One of Your Items Sold",
        "action": "AWAITING FULFILLMENT", "action_bg": "#3a3010",
        "amount_color": "#c9a227",
    },
    "quest_claim_submitted": {
        "source_label": "ESI QUESTS",
        "badge": "SUBMITTED", "badge_color": "#5b8dd9",
        "icon": "send", "icon_color": "#5b8dd9",
        "title": "Quest Claim Submitted",
        "action": "AWAITING REVIEW", "action_bg": "#1a2a4a",
        "amount_color": "#5b8dd9",
    },
    "quest_approved": {
        "source_label": "ESI QUESTS",
        "badge": "APPROVED", "badge_color": "#4a9a5a",
        "icon": "trophy", "icon_color": "#c9a227",
        "title": "Quest Reward Granted",
        "action": "QUEST COMPLETE", "action_bg": "#1a4a3a",
        "amount_color": "#4a9a5a",
    },
    "quest_rejected": {
        "source_label": "ESI QUESTS",
        "badge": "REJECTED", "badge_color": "#a04040",
        "icon": "x", "icon_color": "#a04040",
        "title": "Quest Claim Rejected",
        "action": "REVIEW REQUIRED", "action_bg": "#4a1515",
        "amount_color": "#a04040",
    },
    "quest_le_ready": {
        "source_label": "ESI QUESTS",
        "badge": "READY", "badge_color": "#c9a227",
        "icon": "star", "icon_color": "#c9a227",
        "title": "LE Reward Ready",
        "action": "CONTACT HR / STRAT / CHIEF", "action_bg": "#3a3010",
        "amount_color": "#c9a227",
    },
    "quest_le_paid": {
        "source_label": "ESI QUESTS",
        "badge": "PAID", "badge_color": "#4a9a5a",
        "icon": "check", "icon_color": "#4a9a5a",
        "title": "LE Reward Paid",
        "action": "REWARD COMPLETE", "action_bg": "#1a4a3a",
        "amount_color": "#4a9a5a",
    },
}

# Uses $PLACEHOLDER markers replaced via str.replace to avoid CSS {} conflicts.
_TEMPLATE = r'''<!DOCTYPE html>
<html><head><meta charset="utf-8">
<style>
*{margin:0;padding:0;box-sizing:border-box}
body{background:transparent;font-family:'Segoe UI',system-ui,-apple-system,sans-serif}

.card{
  width:400px;
  background:#111a0f;
  border:1px solid rgba(201,162,39,0.22);
  border-radius:12px;
  overflow:hidden;
}
.inner{padding:22px 24px 0}

/* top row */
.top{display:flex;justify-content:space-between;align-items:center;margin-bottom:18px}
.shop-lbl{font-size:11px;font-weight:600;letter-spacing:2.5px;text-transform:uppercase;color:#c9a227;opacity:.75}
.badge{font-size:10px;font-weight:700;letter-spacing:1.5px;text-transform:uppercase;
  padding:3px 10px;border:1.5px solid;border-radius:4px}

/* icon */
.ico{width:44px;height:44px;border-radius:8px;display:flex;align-items:center;
  justify-content:center;margin-bottom:14px}
.ico svg{width:22px;height:22px}

/* text */
.title{font-size:20px;font-weight:700;color:#e0dcc8;margin-bottom:2px}
.sub{font-size:13px;color:#7a7a5a;margin-bottom:14px}
.amt{font-size:34px;font-weight:700;line-height:1.1;margin-bottom:2px}
.amt-lbl{font-size:11px;color:#5a5a42;margin-bottom:18px}

/* divider */
.div{height:1px;background:rgba(201,162,39,0.15);margin-bottom:14px}

/* stats grid */
.stats{display:grid;grid-template-columns:1fr 1fr;gap:10px 20px;margin-bottom:20px;min-height:70px}
.st-lbl{font-size:9px;font-weight:600;letter-spacing:1.5px;text-transform:uppercase;color:#5a5a42;margin-bottom:2px}
.st-val{font-size:14px;font-weight:600;color:#d0cbb8}

/* action bar */
.act{padding:13px 24px;text-align:center;font-size:12px;font-weight:700;
  letter-spacing:1.5px;text-transform:uppercase;color:#e0dcc8}

/* comment (spans full stats grid width, description style) */
.st-cmt{grid-column:1/-1;margin-top:4px}
.st-cmt .st-lbl{margin-bottom:3px}
.st-cmt .st-val{font-family:Georgia,'Times New Roman',serif;font-style:italic;
  font-size:12px;font-weight:400;color:#9a9478;line-height:1.45;
  word-wrap:break-word;padding-left:10px;border-left:2px solid rgba(201,162,39,0.25)}

/* footer */
.foot{padding:8px 24px 0;text-align:center;font-size:8px;letter-spacing:2.5px;
  text-transform:uppercase;color:#4a4a35}
.pref{padding:6px 24px 14px;text-align:center;font-size:9px;color:#3a3a28;
  font-style:italic;line-height:1.3}
</style>
</head>
<body>
<div class="card">
  <div class="inner">
    <div class="top">
      <span class="shop-lbl">$SOURCE_LABEL</span>
      <span class="badge" style="border-color:$BADGE_COLOR;color:$BADGE_COLOR">$BADGE_TEXT</span>
    </div>
    <div class="ico" style="background:$ICON_BG">
      $ICON_SVG
    </div>
    <div class="title">$TITLE</div>
    <div class="sub">$SUBTITLE</div>
    <div class="amt" style="color:$AMOUNT_COLOR">$AMOUNT_DISPLAY</div>
    <div class="amt-lbl">$AMOUNT_LABEL</div>
    <div class="div"></div>
    <div class="stats">
$STATS_HTML
    </div>
  </div>
  <div class="act" style="background:$ACTION_BG">$ACTION_TEXT</div>
  <div class="foot">EMPIRE OF SINDRIA &mdash; OFFICIAL NOTIFICATION</div>
  <div class="pref">You can manage notification preferences in your website settings.</div>
</div>
</body></html>'''

_HIDE_AMOUNT_TYPES = {
    "shop_banned", "shop_unbanned", "ep_granted", "ep_deducted",
    "creator_application_submitted", "creator_application_approved",
    "creator_application_rejected", "creator_granted", "creator_revoked",
    "creator_request_submitted", "creator_request_approved",
    "creator_request_rejected", "quest_claim_submitted", "quest_rejected",
}

def _build_html(
    cfg: dict,
    item_name: str,
    amount: int,
    amount_label: str,
    fields: list[tuple[str, str]],
    comment: str = "",
    card_type: str = "",
    amount_unit: str = "EP",
) -> str:
    esc = _html.escape
    icon_color = cfg["icon_color"]
    icon_svg = _ICONS.get(cfg["icon"], "")
    # Inject stroke colour into the SVG
    icon_svg = icon_svg.replace("<svg ", f'<svg stroke="{icon_color}" ')

    # Compute a low-opacity background tint from the icon colour
    # Parse hex to rgb
    hc = icon_color.lstrip("#")
    r, g, b = int(hc[0:2], 16), int(hc[2:4], 16), int(hc[4:6], 16)
    icon_bg = f"rgba({r},{g},{b},0.08)"

    stats_html = ""
    for label, value in fields:
        stats_html += (
            f'      <div><div class="st-lbl">{esc(label)}</div>'
            f'<div class="st-val">{esc(value)}</div></div>\n'
        )
    if comment:
        stats_html += (
            f'      <div class="st-cmt"><div class="st-lbl">COMMENT</div>'
            f'<div class="st-val">{esc(comment)}</div></div>\n'
        )

    hide_amount = card_type in _HIDE_AMOUNT_TYPES

    html = _TEMPLATE
    html = html.replace("$SOURCE_LABEL", esc(cfg.get("source_label", "ESI SHOP")))
    html = html.replace("$BADGE_TEXT", esc(cfg["badge"]))
    html = html.replace("$BADGE_COLOR", cfg["badge_color"])
    html = html.replace("$ICON_BG", icon_bg)
    html = html.replace("$ICON_SVG", icon_svg)
    html = html.replace("$TITLE", esc(cfg["title"]))
    html = html.replace("$SUBTITLE", esc(item_name))
    if hide_amount:
        html = html.replace(
            '    <div class="amt" style="color:$AMOUNT_COLOR">$AMOUNT_DISPLAY</div>\n'
            '    <div class="amt-lbl">$AMOUNT_LABEL</div>\n',
            '    <div style="height:56px"></div>\n',
        )
    else:
        html = html.replace("$AMOUNT_DISPLAY", esc(f"{_num(amount)} {amount_unit}"))
        html = html.replace("$AMOUNT_COLOR", cfg["amount_color"])
        html = html.replace("$AMOUNT_LABEL", esc(amount_label))
    html = html.replace("$STATS_HTML", stats_html)
    html = html.replace("$ACTION_TEXT", esc(cfg["action"]))
    html = html.replace("$ACTION_BG", cfg["action_bg"])
    return html

def _screenshot_html(html: str) -> bytes | None:
    """Render HTML to PNG bytes using the shared headless Chromium page."""
    return browser_render.screenshot_html(
        html,
        width=CARD_WIDTH,
        height=1,
        selector=".card",
        omit_background=True,
    )

def render_card(
    card_type: str,
    item_name: str = "",
    amount: int = 0,
    amount_label: str = "amount",
    fields: list[tuple[str, str]] | None = None,
    comment: str = "",
    amount_unit: str = "EP",
) -> bytes | None:
    """Render a notification card to PNG bytes.

    Parameters
    ----------
    card_type : str
        One of the keys in ``_TYPES``.
    item_name : str
        Displayed as the subtitle line.
    amount : int
        The large EP number.
    amount_label : str
        Tiny label below the amount (default "amount").
    fields : list of (label, value) tuples
        Two-column stats section below the divider.
    comment : str
        Optional comment/reason shown as a full-width row in the stats section.

    Returns
    -------
    bytes or None
        PNG image bytes, or None if rendering fails or card_type is unknown.
    """
    cfg = _TYPES.get(card_type)
    if not cfg:
        print(f"[DM_CARDS] Unknown card type: {card_type!r}", file=sys.stderr)
        return None
    html = _build_html(
        cfg, item_name, amount, amount_label, fields or [], comment,
        card_type=card_type, amount_unit=amount_unit,
    )
    png = _screenshot_html(html)
    if png:
        return png
    return _screenshot_html(html)
