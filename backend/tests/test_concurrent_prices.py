"""Two sessions changing prices, locks, units and drafts at the same time (see ``overlap``)."""

import uuid
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.engine import Engine

from app.core.exceptions import ConflictError, NotFoundError, ValidationDomainError
from app.domain.permissions import SYSTEM_ROLE_PERMISSIONS
from app.domain.pricing import WHOLESALE_TIER_ID
from app.models.price import ItemPrice
from app.schemas.branches import BranchUpdateRequest
from app.schemas.catalogue import ItemUpdateRequest
from app.schemas.prices import PriceBulkRequest, PriceTierUpdateRequest
from app.schemas.sales import SalesInvoicePostRequest, SalesInvoiceUpdateDraftRequest
from app.schemas.shipment import RecipientUpdateRequest
from app.services.branch_service import update_branch
from app.services.catalogue_service import delete_item, update_item
from app.services.price_list_service import (
    bulk_save_prices,
    import_prices,
    set_price_lock,
    update_price_tier,
)
from app.services.recipient_service import update_recipient
from app.services.sales_service import post_sales_invoice, update_draft_sales_invoice
from app.services.unit_service import delete_item_unit
from tests.test_concurrent_documents import Actor, Call, actor, overlap
from tests.test_document_posting_characterization import shop
from tests.test_prices import LINE, OVERRIDE, RETAIL, TODAY, WHOLESALE, Prices, prices

__all__ = ["actor", "prices", "shop"]  # fixtures


@dataclass(frozen=True)
class Role:
    effective_permissions: frozenset[str]


SUPER = Role(SYSTEM_ROLE_PERMISSIONS["super_admin"])
OWNER = Role(SYSTEM_ROLE_PERMISSIONS["owner_admin"])


def _save(p: Prices, actor: Actor, *rows: dict[str, Any]) -> Call:
    payload = PriceBulkRequest.model_validate({"rows": list(rows)})
    p.db.rollback()
    return lambda db: bulk_save_prices(
        db, payload, actor_id=actor.id, actor_role=SUPER, scope=actor.args["scope"]
    )


def _rows(p: Prices, **where: Any) -> list[Decimal | None]:
    p.db.rollback()
    return list(p.db.scalars(select(ItemPrice.price).filter_by(**where)).all())


def test_two_edits_of_one_price(prices: Prices, actor: Actor, test_engine: Engine) -> None:
    p = prices
    first, second = overlap(
        test_engine, _save(p, actor, p.row("120")), _save(p, actor, p.row("130"))
    )
    assert first.changed == 1
    assert isinstance(second, ConflictError) and "Somebody else" in second.message
    assert p.resolve() == 120


def test_two_first_prices_for_one_key(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices
    new = {"tier_id": WHOLESALE, "unit_code": "carton"}
    first, second = overlap(
        test_engine, _save(p, actor, p.row("900", **new)), _save(p, actor, p.row("950", **new))
    )
    assert first.changed == 1 and isinstance(second, ConflictError)
    assert _rows(p, tier_id=WHOLESALE_TIER_ID) == [900]
    # An import has no expected values: the later file wins, on the same row.
    first, second = overlap(
        test_engine,
        _save(p, actor, p.row("80", tier_id=WHOLESALE)),
        lambda db: import_prices(
            db, "sku,tier,price\nPAN,wholesale,85\n", file_name=None, actor_id=actor.id,
            actor_role=SUPER, scope=actor.args["scope"],
        ),
    )
    assert first.changed == second.changed == 1
    assert _rows(p, tier_id=WHOLESALE_TIER_ID, item_unit_id=None) == [85]


@pytest.mark.parametrize("lock", ["item", "branch"])
def test_lock_toggled_during_a_price_edit(
    prices: Prices, actor: Actor, test_engine: Engine, lock: str
) -> None:
    p = prices

    def toggle(on: bool) -> Call:
        if lock == "item":
            return lambda db: set_price_lock(db, uuid.UUID(p.pan), on, actor_id=actor.id)
        return lambda db: update_branch(
            db, uuid.UUID(p.ho), BranchUpdateRequest(price_lock=on), actor_id=actor.id
        )

    # The edit came first: saved, then ignored because of the lock.
    first, _locked = overlap(
        test_engine, _save(p, actor, p.row("120", branch_id=p.ho)), toggle(True)
    )
    assert first.changed == 1
    assert p.resolve(branch=p.ho) == 100
    toggle(False)(p.db)
    assert p.resolve(branch=p.ho) == 120
    # The lock came first: the edit waited and is refused.
    _locked, refused = overlap(
        test_engine, toggle(True), _save(p, actor, p.row("130", branch_id=p.ho))
    )
    assert isinstance(refused, ConflictError) and "Head office locked" in refused.message


def test_unit_deleted_while_it_gets_a_price(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices

    def delete(db: Any) -> None:
        delete_item_unit(db, uuid.UUID(p.pan), uuid.UUID(p.carton), actor_id=actor.id)

    row = p.row("1100", unit_code="carton")
    first, refused = overlap(test_engine, _save(p, actor, row), delete)
    assert first.changed == 1
    assert isinstance(refused, ConflictError) and "own prices" in refused.message

    p.db.rollback()
    p.db.query(ItemPrice).filter(ItemPrice.item_unit_id == uuid.UUID(p.carton)).delete()
    p.db.commit()
    deleted, refused = overlap(test_engine, delete, _save(p, actor, row))
    assert deleted is None
    assert isinstance(refused, ValidationDomainError) and "no unit 'carton'" in refused.message


def test_base_unit_changed_while_the_item_gets_a_price(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices

    def rename(item: str) -> Call:
        return lambda db: update_item(
            db, uuid.UUID(item), ItemUpdateRequest(unit_of_measure="box"), actor_id=actor.id
        )

    one, two = p.item("ONE"), p.item("TWO")
    row = p.row("50", item_id=one, unit_code="pcs")
    first, refused = overlap(test_engine, _save(p, actor, row), rename(one))
    assert first.changed == 1
    assert isinstance(refused, ConflictError) and "prices" in refused.message
    # The other way round the price per piece is not saved as a price per box.
    row = p.row("50", item_id=two, unit_code="pcs")
    renamed, refused = overlap(test_engine, rename(two), _save(p, actor, row))
    assert renamed.unit_of_measure == "box"
    assert isinstance(refused, ValidationDomainError) and "no unit 'pcs'" in refused.message


def test_item_deleted_while_it_gets_a_price(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices
    one, two = p.item("ONE"), p.item("TWO")

    def delete(item: str) -> Call:
        return lambda db: delete_item(
            db, uuid.UUID(item), actor_id=actor.id, actor_role=SUPER
        )

    saved, deleted = overlap(
        test_engine, _save(p, actor, p.row("50", item_id=one)), delete(one)
    )
    assert saved.changed == 1 and deleted is None and _rows(p, item_id=uuid.UUID(one)) == []
    deleted, refused = overlap(
        test_engine, delete(two), _save(p, actor, p.row("50", item_id=two))
    )
    assert deleted is None and isinstance(refused, NotFoundError)


def test_item_form_waits_for_the_price_list(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices
    first, refused = overlap(
        test_engine,
        _save(p, actor, p.row("120", "95")),
        lambda db: update_item(
            db, uuid.UUID(p.pan), ItemUpdateRequest(selling_price=Decimal("90")),
            actor_id=actor.id, actor_role=SUPER,
        ),
    )
    assert first.changed == 1
    assert isinstance(refused, ValidationDomainError) and "minimum" in refused.message
    assert p.stored(p.pan, RETAIL, None, None, TODAY) == ("120.0000", "95.0000")


def test_price_group_switched_off_while_a_customer_joins(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices
    joined, refused = overlap(
        test_engine,
        lambda db: update_recipient(
            db, uuid.UUID(p.customer), RecipientUpdateRequest(price_tier_id=WHOLESALE_TIER_ID),
            actor_id=actor.id, actor_role=SUPER,
        ),
        lambda db: update_price_tier(
            db, WHOLESALE_TIER_ID, PriceTierUpdateRequest(is_active=False), actor_id=actor.id
        ),
    )
    assert joined.price_tier_id == WHOLESALE_TIER_ID
    assert isinstance(refused, ConflictError) and "1 customers" in refused.message


def _post(p: Prices, actor: Actor, invoice: Any) -> Call:
    return lambda db: post_sales_invoice(
        db, uuid.UUID(invoice["id"]), SalesInvoicePostRequest(), actor_role=OWNER, **actor.args
    )


def _edit(p: Prices, actor: Actor, invoice: Any, role: Role, **body: Any) -> Call:
    payload = SalesInvoiceUpdateDraftRequest.model_validate(
        {"lines": [{"item_id": p.pan, **LINE}], **body}
    )
    return lambda db: update_draft_sales_invoice(
        db, uuid.UUID(invoice["id"]), payload, actor_role=role, **actor.args
    )


def test_posting_while_the_draft_or_the_minimum_changes(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices
    p.set("100", "90")
    po = p.order({"item_id": p.pan, "quantity_ordered": "10", "unit_cost": "50"})
    p.receive(po, {"quantity_received": "10"})
    draft = p.sell(lines=[{"quantity": "1", "unit_price": "100"}])
    # The posting sees the line as it was approved a moment ago, not the one it had loaded.
    edited, posted = overlap(
        test_engine, _edit(p, actor, draft, SUPER, **OVERRIDE), _post(p, actor, draft)
    )
    assert edited.lines[0].min_price_overridden is True
    assert (posted.status, posted.total) == ("posted", Decimal("89.99"))

    draft = p.sell(lines=[{"quantity": "1", "unit_price": "100"}])
    posted, refused = overlap(
        test_engine, _post(p, actor, draft), _edit(p, actor, draft, SUPER, **OVERRIDE)
    )
    assert posted.total == 100 and isinstance(refused, ConflictError)

    # Sales do not wait for a price edit: the saved minimum counts until it is committed.
    draft = p.sell(lines=[{"quantity": "1", "unit_price": "92"}])
    saved, posted = overlap(
        test_engine, _save(p, actor, p.row("100", "95")), _post(p, actor, draft)
    )
    assert saved.changed == 1 and posted.status == "posted"
    p.sell(lines=[{"quantity": "1", "unit_price": "92"}], status=422)
    p.reconcile()


def test_edits_of_the_same_items_in_another_order_do_not_deadlock(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices
    items = [p.item(f"DL-{n}") for n in range(4)]
    there = [p.row("10", item_id=i) for i in items]
    back = [p.row("20", item_id=i, tier_id=WHOLESALE) for i in reversed(items)]
    first, second = overlap(test_engine, _save(p, actor, *there), _save(p, actor, *back))
    assert first.changed == second.changed == 4
