"""Two sessions changing barcodes, packs and items at the same time (see ``overlap``)."""

import uuid
from decimal import Decimal
from typing import Any

import pytest
from sqlalchemy import func, select
from sqlalchemy.engine import Engine

from app.core.exceptions import ConflictError, NotFoundError
from app.domain.barcodes import build_internal
from app.models.barcode import Barcode
from app.models.catalogue import ItemUnit
from app.models.inventory import StockMovement
from app.models.manufacturing import SerialUnit
from app.schemas.barcode import BarcodeCreateRequest
from app.schemas.catalogue import ItemUpdateRequest
from app.schemas.inventory import ReceiveStockRequest
from app.schemas.settings import SystemSettingUpdateRequest
from app.schemas.units import ItemUnitUpdateRequest
from app.services.barcode_service import (
    create_barcode,
    delete_barcode,
    generate_item_barcode,
    set_primary_barcode,
)
from app.services.catalogue_service import delete_item, update_item
from app.services.inventory_service import receive_stock
from app.services.settings_service import update_system_settings
from app.services.unit_service import delete_item_unit, update_item_unit
from tests.test_concurrent_documents import Actor, Call, actor, overlap
from tests.test_concurrent_prices import SUPER
from tests.test_document_posting_characterization import shop
from tests.test_prices import Prices, prices

__all__ = ["actor", "prices", "shop"]  # fixtures
CODE = "8901234567890"


def _add(p: Prices, actor: Actor, value: str = CODE, **extra: Any) -> Call:
    body = {"barcode_value": value, "entity_type": "item", "item_id": p.pan, **extra}
    payload = BarcodeCreateRequest.model_validate(body)
    p.db.rollback()
    return lambda db: create_barcode(db, payload, **actor.args)


def _codes(p: Prices, item: str | None = None) -> dict[str, bool]:
    p.db.rollback()
    rows = p.db.execute(
        select(Barcode.barcode_value, Barcode.is_primary).where(
            Barcode.item_id == uuid.UUID(item or p.pan)
        )
    )
    return {value: primary for value, primary in rows}


def test_one_code_for_two_items(prices: Prices, actor: Actor, test_engine: Engine) -> None:
    p = prices
    lid = p.item("LID")
    # Another form of the number, so only the lookup key is equal.
    first, second = overlap(
        test_engine,
        _add(p, actor, "012345678905"),
        _add(p, actor, "0012345678905", item_id=lid),
    )
    assert first.barcode_value == "012345678905"
    assert isinstance(second, ConflictError) and "SKU PAN (PAN)" in second.message
    assert _codes(p, lid) == {}


def test_double_click_on_generate(prices: Prices, actor: Actor, test_engine: Engine) -> None:
    p = prices
    item = uuid.UUID(p.pan)

    def generate(db: Any) -> Any:
        return generate_item_barcode(db, item, actor_id=actor.id)

    p.db.rollback()
    first, second = overlap(test_engine, generate, generate)
    assert first.id == second.id
    assert _codes(p) == {build_internal(1): True}


def test_generate_for_two_items(prices: Prices, actor: Actor, test_engine: Engine) -> None:
    p = prices
    items = [uuid.UUID(p.pan), uuid.UUID(p.item("LID"))]
    p.db.rollback()
    first, second = overlap(
        test_engine,
        *(lambda db, i=i: generate_item_barcode(db, i, actor_id=actor.id) for i in items),
    )
    assert [first.barcode_value, second.barcode_value] == [build_internal(1), build_internal(2)]


def _receive(p: Prices, actor: Actor, item: str, serial: str) -> Call:
    payload = ReceiveStockRequest(
        item_id=uuid.UUID(item), quantity=Decimal("1"), serial_numbers=[serial]
    )
    p.db.rollback()
    return lambda db: receive_stock(db, payload, **actor.args)


def test_code_against_an_incoming_serial(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices
    phone = p.item("PHONE", is_serialized=True)
    first, second = overlap(
        test_engine, _receive(p, actor, phone, "SN-1"), _add(p, actor, "sn-1")
    )
    assert not isinstance(first, Exception), first
    assert isinstance(second, ConflictError) and "serial SN-1" in second.message
    # The other way round the receipt fails as a whole.
    first, second = overlap(
        test_engine, _add(p, actor, "SN-2"), _receive(p, actor, phone, "SN-2")
    )
    assert first.barcode_value == "SN-2"
    assert isinstance(second, ConflictError)
    p.db.rollback()
    assert p.db.scalars(select(SerialUnit.serial_number)).all() == ["SN-1"]
    moves = select(func.count()).select_from(StockMovement)
    assert p.db.scalar(moves.where(StockMovement.item_id == uuid.UUID(phone))) == 1


@pytest.mark.parametrize("change", ["resize", "delete"])
@pytest.mark.parametrize("code_first", [True, False])
def test_code_on_a_pack_that_changes(
    prices: Prices, actor: Actor, test_engine: Engine, change: str, code_first: bool
) -> None:
    p = prices
    item, unit = uuid.UUID(p.pan), uuid.UUID(p.carton)
    add = _add(p, actor, item_unit_id=p.carton)
    if change == "resize":
        new = ItemUnitUpdateRequest(factor_to_base=Decimal("10"), expected_factor=Decimal("12"))

        def edit(db: Any) -> Any:
            return update_item_unit(db, item, unit, new, actor_id=actor.id)
    else:

        def edit(db: Any) -> Any:
            return delete_item_unit(db, item, unit, actor_id=actor.id)

    first, second = overlap(test_engine, *((add, edit) if code_first else (edit, add)))
    assert not isinstance(first, Exception), first
    p.db.rollback()
    factor = p.db.scalar(select(ItemUnit.factor_to_base).where(ItemUnit.id == unit))
    if code_first:
        # The code stands for 12 pieces, so the pack stays 12.
        assert isinstance(second, ConflictError) and CODE in second.message
        assert factor == 12 and _codes(p) == {CODE: True}
    elif change == "resize":
        # Added after the change: a code for the new size.
        assert second.unit_factor == 10 and factor == 10
    else:
        assert isinstance(second, NotFoundError) and factor is None
        assert _codes(p) == {}


@pytest.mark.parametrize("code_first", [True, False])
def test_code_on_an_item_that_is_deleted(
    prices: Prices, actor: Actor, test_engine: Engine, code_first: bool
) -> None:
    p = prices
    lid = p.item("LID")
    add = _add(p, actor, item_id=lid)

    def remove(db: Any) -> Any:
        return delete_item(db, uuid.UUID(lid), actor_id=actor.id, actor_role=SUPER)

    first, second = overlap(test_engine, *((add, remove) if code_first else (remove, add)))
    assert not isinstance(first, Exception), first
    if code_first:
        assert second is None
    else:
        assert isinstance(second, NotFoundError)
    assert _codes(p, lid) == {}


def test_two_primaries_at_once(prices: Prices, actor: Actor, test_engine: Engine) -> None:
    p = prices
    ids = [
        uuid.UUID(p.ok("/api/barcodes", {
            "barcode_value": value, "entity_type": "item", "item_id": p.pan
        })["id"])
        for value in ("ONE", "TWO", "THREE")
    ]
    p.db.rollback()
    calls = [
        lambda db, i=i: set_primary_barcode(db, i, actor_id=actor.id) for i in ids[1:]
    ]
    first, second = overlap(test_engine, *calls)
    assert first.is_primary and second.is_primary
    assert _codes(p) == {"ONE": False, "TWO": False, "THREE": True}
    # Deleting the primary code while another one is made primary.
    first, second = overlap(
        test_engine,
        lambda db: delete_barcode(db, ids[2], **actor.args),
        lambda db: set_primary_barcode(db, ids[0], actor_id=actor.id),
    )
    assert first is None and second.is_primary
    assert _codes(p) == {"ONE": True, "TWO": False}
    # The same code deleted twice.
    first, second = overlap(
        test_engine,
        lambda db: delete_barcode(db, ids[0], **actor.args),
        lambda db: delete_barcode(db, ids[0], **actor.args),
    )
    assert first is None and isinstance(second, NotFoundError)
    assert _codes(p) == {"TWO": True}


def test_scale_prefix_against_a_new_code(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices
    payload = SystemSettingUpdateRequest.model_validate({"scale_barcode_formats": [{
        "prefix": "20", "item_digits": 5, "value_type": "weight", "value_digits": 5,
        "divisor": 1000,
    }]})

    def switch_on(db: Any) -> Any:
        from app.models.auth import User

        return update_system_settings(db, payload, actor=db.get(User, actor.id))

    first, second = overlap(test_engine, _add(p, actor, "2012345012509"), switch_on)
    assert first.is_primary
    assert isinstance(second, ConflictError) and "2012345012509 (PAN)" in second.message


def test_one_scale_code_for_two_items(
    prices: Prices, actor: Actor, test_engine: Engine
) -> None:
    p = prices
    items = [p.item(sku, unit_of_measure="kg") for sku in ("RICE", "SALT")]
    p.db.rollback()
    calls = [
        lambda db, i=i: update_item(
            db, uuid.UUID(i), ItemUpdateRequest(scale_code=5), actor_id=actor.id
        )
        for i in items
    ]
    first, second = overlap(test_engine, *calls)
    assert first.scale_code == 5
    assert isinstance(second, ConflictError) and "SKU RICE" in second.message
