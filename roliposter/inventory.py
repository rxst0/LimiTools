"""Which limiteds a player owns, from Roblox's public inventory API (collectibles).

Rolimons' player assets API now refuses apps ("use the Roblox Inventory API instead along with our itemdetails
endpoint"), so the inventory comes from Roblox and values from Rolimons' item list."""
import time
from collections import Counter
from dataclasses import dataclass, field

import requests

from .config import Ad
from .items import USER_AGENT

COLLECTIBLES_URL = "https://inventory.roblox.com/v1/users/{}/assets/collectibles"
MAX_PAGES = 60  # 100 copies a page


@dataclass
class Inventory:
    counts: dict[int, int] = field(default_factory=dict)   # item id -> copies owned
    on_hold: dict[int, int] = field(default_factory=dict)  # item id -> copies on trade hold
    private: bool = False
    fetched_at: float = field(default_factory=time.time)

    def age_seconds(self) -> float:
        return time.time() - self.fetched_at


def parse_collectibles(pages: list[dict]) -> Inventory:
    """Pages of a /v1/users/{id}/assets/collectibles reply: one entry per copy, with isOnHold."""
    counts, on_hold = Counter(), Counter()
    for page in pages:
        for copy in page.get("data") or []:
            try:
                asset_id = int(copy["assetId"])
            except (KeyError, TypeError, ValueError):
                continue
            counts[asset_id] += 1
            if copy.get("isOnHold"):
                on_hold[asset_id] += 1
    return Inventory(dict(counts), dict(on_hold))


def fetch_inventory(session: requests.Session, user_id: int, timeout: float = 20) -> Inventory:
    """All of a player's limiteds. A private inventory comes back as Inventory(private=True)."""
    pages, cursor = [], ""
    for _ in range(MAX_PAGES):
        params = {"limit": 100, "sortOrder": "Asc"}
        if cursor:
            params["cursor"] = cursor
        for attempt in range(3):
            resp = session.get(COLLECTIBLES_URL.format(int(user_id)), params=params,
                               headers={"User-Agent": USER_AGENT}, timeout=timeout)
            if resp.status_code != 429:
                break
            time.sleep(3 * (attempt + 1))  # Roblox rate limit: wait and retry
        if resp.status_code == 403:  # "You don't have permissions to view the specified user's inventory."
            return Inventory(private=True)
        resp.raise_for_status()
        page = resp.json()
        pages.append(page)
        cursor = page.get("nextPageCursor") or ""
        if not cursor:
            break
    return parse_collectibles(pages)


def missing_offer_items(ad: Ad, inventory: Inventory | None) -> list[int]:
    """Offered item IDs you don't own enough copies of. Empty when unknown (private/unfetched)."""
    if inventory is None or inventory.private:
        return []
    missing = []
    for item_id, wanted in Counter(ad.offer_item_ids).items():
        if inventory.counts.get(item_id, 0) < wanted:
            missing.append(item_id)
    return missing


@dataclass
class TradableItem:
    """One item from Roblox's signed-in trade inventory (v2 tradableItems)."""
    asset_id: int
    name: str
    roblox_price: int   # Roblox's recent average price (0 when it has none)
    copies: int
    on_hold: int


def parse_tradable(pages: list[dict]) -> list[TradableItem]:
    """Pages of a /v2/users/{id}/tradableItems reply, merged by item."""
    found: dict[int, TradableItem] = {}
    for page in pages:
        for item in page.get("items") or []:
            try:
                asset_id = int((item.get("itemTarget") or {}).get("targetId"))
            except (TypeError, ValueError):
                continue
            copies = item.get("instances") or []
            entry = found.setdefault(asset_id, TradableItem(asset_id, str(item.get("itemName") or asset_id),
                                                            int(item.get("recentAveragePrice") or 0), 0, 0))
            entry.copies += len(copies) or 1
            entry.on_hold += sum(1 for c in copies if c.get("isOnHold"))
    return sorted(found.values(), key=lambda t: -t.roblox_price)
