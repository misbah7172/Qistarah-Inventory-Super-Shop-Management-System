"""Constants of the price list, and the one "today" that prices use."""

import uuid
from datetime import date, datetime
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Date, cast, func

BUSINESS_TIMEZONE = "Asia/Dhaka"

# Seeded by migration phase 34 with these fixed ids. Retail is the fallback of every tier.
RETAIL_TIER_ID = uuid.UUID("5b1f0c1e-0001-4000-8000-000000000001")
WHOLESALE_TIER_ID = uuid.UUID("5b1f0c1e-0001-4000-8000-000000000002")
DEALER_TIER_ID = uuid.UUID("5b1f0c1e-0001-4000-8000-000000000003")
CORPORATE_TIER_ID = uuid.UUID("5b1f0c1e-0001-4000-8000-000000000004")

# Start date of the price an item is created with: it also covers documents dated earlier.
PRICE_START = date(2000, 1, 1)

# The shared customer of counter sales always pays retail.
WALK_IN_NAME = "Walk-in Customer"


def shop_now() -> datetime:
    """The clock on the wall of the shop, whatever the time zone of the server is."""
    return datetime.now(ZoneInfo(BUSINESS_TIMEZONE))


def business_today() -> date:
    """Today in the shop, whatever the time zone of the server is."""
    return shop_now().date()


def business_today_sql() -> ColumnElement[date]:
    """``business_today`` inside a query."""
    return cast(func.timezone(BUSINESS_TIMEZONE, func.now()), Date)
