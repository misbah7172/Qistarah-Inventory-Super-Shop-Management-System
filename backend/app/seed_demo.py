"""Idempotent demo dataset seeder covering all Qistarah Inventory workflows."""

from datetime import date, timedelta
from decimal import Decimal
from typing import cast

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.database import SessionLocal
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    ItemType,
    LocationType,
    MovementType,
    RecipientType,
    ShipmentStatus,
)
from app.domain.permissions import SUPER_ADMIN
from app.models.auth import User
from app.models.catalogue import Category, InventoryItem, Location
from app.models.role import Role
from app.models.shipment import Recipient
from app.schemas.bom import (
    BomCreateRequest,
    BomLineInput,
    FactoryCompositionLineInput,
    FactoryCompositionSetRequest,
)
from app.schemas.catalogue import CategoryCreateRequest, ItemCreateRequest, LocationCreateRequest
from app.schemas.inventory import AdjustStockRequest, ReceiveStockRequest
from app.schemas.manufacturing import AssemblyExecuteRequest
from app.schemas.purchasing import (
    PurchaseOrderCreateRequest,
    PurchaseOrderItemInput,
    PurchaseOrderReceiveLineInput,
    PurchaseOrderReceiveRequest,
)
from app.schemas.shipment import (
    RecipientAddressCreateRequest,
    RecipientCreateRequest,
    ShipmentCreateRequest,
    ShipmentDispatchRequest,
    ShipmentItemInput,
    ShipmentStatusUpdateRequest,
)
from app.schemas.transfer import (
    StockTransferCreateRequest,
    StockTransferLineCreate,
    StockTransferReceiveLineInput,
    StockTransferReceiveRequest,
)
from app.services.audit_service import record_audit
from app.services.barcode_service import generate_item_barcode
from app.services.bom_service import create_bom, set_factory_composition
from app.services.catalogue_service import (
    create_category,
    create_item,
    create_location,
    get_default_location,
)
from app.services.inventory_service import (
    adjust_stock,
    receive_stock,
    reconcile_balances,
)
from app.services.manufacturing_service import execute_assembly
from app.services.purchasing_service import (
    create_purchase_order,
    receive_purchase_order_items,
)
from app.services.recipient_service import create_recipient
from app.services.shipment_service import (
    confirm_shipment,
    create_shipment,
    dispatch_shipment,
    update_shipment_status,
)
from app.services.transfer_service import create_transfer, receive_transfer


def _get_or_create_category(db: Session, name: str, actor_id: object) -> Category:
    existing = db.scalar(select(Category).where(func.lower(Category.name) == name.lower()))
    if existing is not None:
        return existing
    from uuid import UUID

    return create_category(
        db,
        CategoryCreateRequest(name=name),
        actor_id=actor_id if isinstance(actor_id, UUID) else UUID(str(actor_id)),
    )


def seed_demo_data(db: Session) -> dict[str, int | bool]:
    """Populate 14 items across all types, BOMs, batches, POs, shipments, and barcodes."""
    admin = db.scalar(
        select(User)
        .join(Role, Role.id == User.role_id)
        .where(Role.code == SUPER_ADMIN, User.is_active.is_(True))
        .order_by(User.created_at.asc())
    )
    if admin is None:
        raise RuntimeError("No active admin user found; log in / bootstrap admin first.")

    if db.scalar(select(InventoryItem.id).where(InventoryItem.sku == "CMP-CTRL-01")) is not None:
        rec = reconcile_balances(db)
        return {"already_seeded": True, "reconciled": rec.is_reconciled}

    actor_id = admin.id
    main_loc = get_default_location(db)

    shelf_a1 = db.scalar(select(Location).where(Location.code == "WH-A1"))
    if shelf_a1 is None:
        shelf_a1 = create_location(
            db,
            LocationCreateRequest(
                code="WH-A1",
                name="Warehouse Shelf A1",
                location_type=LocationType.SHELF,
                description="Primary parts storage rack",
            ),
            actor_id=actor_id,
        )

    lab_loc = db.scalar(select(Location).where(Location.code == "LAB-01"))
    if lab_loc is None:
        lab_loc = create_location(
            db,
            LocationCreateRequest(
                code="LAB-01",
                name="Assembly Workshop 1",
                location_type=LocationType.WAREHOUSE,
                description="Module & machine build station",
            ),
            actor_id=actor_id,
        )

    cat_ctrl = _get_or_create_category(db, "Control Units", actor_id)
    cat_sens = _get_or_create_category(db, "Sensors", actor_id)
    cat_pwr = _get_or_create_category(db, "Power Supply", actor_id)
    cat_hw = _get_or_create_category(db, "Enclosures & Hardware", actor_id)
    cat_mod = _get_or_create_category(db, "Assemblies", actor_id)
    cat_mch = _get_or_create_category(db, "Finished Machines", actor_id)

    # 1. Create 14 items across all 4 core types
    item_specs = [
        ItemCreateRequest(
            sku="CMP-CTRL-01",
            name="Main Controller Board",
            item_type=ItemType.COMPONENT,
            category_id=cat_ctrl.id,
            brand="CoreTech",
            supplier="Global Components Supply",
            part_number="CT-MB-200",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("10"),
            unit_cost=Decimal("12.50"),
            attributes={"size": "65 x 30 mm", "rating": "5V DC"},
            description="Primary programmable control board for custom modules.",
        ),
        ItemCreateRequest(
            sku="CMP-SENS-01",
            name="Environmental Multi-Sensor",
            item_type=ItemType.COMPONENT,
            category_id=cat_sens.id,
            brand="SensePro",
            supplier="Global Components Supply",
            part_number="SP-ENV-410",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("8"),
            unit_cost=Decimal("9.00"),
            attributes={"range": "-40C to 85C", "housing": "Sealed"},
            description="Temperature and humidity measurement unit.",
        ),
        ItemCreateRequest(
            sku="CMP-PWR-01",
            name="Rechargeable Battery Pack 24Wh",
            item_type=ItemType.COMPONENT,
            category_id=cat_pwr.id,
            brand="VoltPack",
            supplier="Global Components Supply",
            part_number="VP-24WH-B",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("10"),
            unit_cost=Decimal("16.00"),
            attributes={"capacity": "24Wh", "weight": "180 g"},
        ),
        ItemCreateRequest(
            sku="CMP-DISP-01",
            name="Front Status Display Panel",
            item_type=ItemType.COMPONENT,
            category_id=cat_ctrl.id,
            brand="ViewTech",
            supplier="Global Components Supply",
            part_number="VT-DSP-24",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("10"),
            unit_cost=Decimal("8.50"),
            attributes={"size": "2.4 inch", "finish": "Matte"},
        ),
        ItemCreateRequest(
            sku="CMP-CASE-01",
            name="Aluminum Protective Enclosure",
            item_type=ItemType.COMPONENT,
            category_id=cat_hw.id,
            brand="MechShield",
            supplier="Global Components Supply",
            part_number="MS-ENC-AL1",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("8"),
            unit_cost=Decimal("11.00"),
            attributes={"material": "Aluminum", "color": "Charcoal"},
        ),
        ItemCreateRequest(
            sku="CMP-CABL-01",
            name="Shielded Power & Data Harness",
            item_type=ItemType.COMPONENT,
            category_id=cat_hw.id,
            brand="LinkWire",
            supplier="Global Components Supply",
            part_number="LW-HRN-15",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("15"),
            unit_cost=Decimal("3.50"),
            attributes={"length": "1.5 m", "color": "Black"},
        ),
        ItemCreateRequest(
            sku="FM-NET-01",
            name="Factory Communication Unit",
            item_type=ItemType.FACTORY_MODULE,
            category_id=cat_mod.id,
            brand="NetBridge",
            supplier="Global Components Supply",
            part_number="NB-COM-500",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("5"),
            unit_cost=Decimal("24.00"),
            selling_price=Decimal("38.00"),
            is_serialized=False,
            attributes={"mounting": "DIN / Screw"},
        ),
        ItemCreateRequest(
            sku="FM-REG-01",
            name="Factory Power Regulation Module",
            item_type=ItemType.FACTORY_MODULE,
            category_id=cat_pwr.id,
            brand="VoltPack",
            supplier="Global Components Supply",
            part_number="VP-REG-12",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("5"),
            unit_cost=Decimal("15.00"),
            selling_price=Decimal("26.00"),
            is_serialized=False,
        ),
        ItemCreateRequest(
            sku="CM-CORE-01",
            name="Custom Control Core Module",
            item_type=ItemType.CUSTOM_MODULE,
            category_id=cat_mod.id,
            brand="Qistarah",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("3"),
            selling_price=Decimal("55.00"),
            is_serialized=True,
        ),
        ItemCreateRequest(
            sku="CM-POWER-01",
            name="Custom Power & Display Module",
            item_type=ItemType.CUSTOM_MODULE,
            category_id=cat_mod.id,
            brand="Qistarah",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("2"),
            selling_price=Decimal("48.00"),
            is_serialized=True,
        ),
        ItemCreateRequest(
            sku="CM-SENSE-01",
            name="Custom Multi-Sensor Pod",
            item_type=ItemType.CUSTOM_MODULE,
            category_id=cat_mod.id,
            brand="Qistarah",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("2"),
            selling_price=Decimal("39.00"),
            is_serialized=True,
        ),
        ItemCreateRequest(
            sku="MCH-PRO-100",
            name="Automated Monitoring Machine Pro",
            item_type=ItemType.FINISHED_DEVICE,
            category_id=cat_mch.id,
            brand="Qistarah",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("2"),
            selling_price=Decimal("220.00"),
            is_serialized=True,
            description="Flagship multi-module monitoring machine.",
        ),
        ItemCreateRequest(
            sku="MCH-LITE-50",
            name="Compact Field Machine Lite",
            item_type=ItemType.FINISHED_DEVICE,
            category_id=cat_mch.id,
            brand="Qistarah",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("2"),
            selling_price=Decimal("145.00"),
            is_serialized=True,
        ),
        ItemCreateRequest(
            sku="MCH-HUB-200",
            name="Multi-Sensor Master Hub",
            item_type=ItemType.FINISHED_DEVICE,
            category_id=cat_mch.id,
            brand="Qistarah",
            unit_of_measure="pcs",
            min_stock_threshold=Decimal("1"),
            selling_price=Decimal("260.00"),
            is_serialized=True,
        ),
    ]

    items_by_sku = {}
    for spec in item_specs:
        created = create_item(db, spec, actor_id=actor_id, can_create_brand=True)
        items_by_sku[spec.sku] = created
        generate_item_barcode(db, created.id, actor_id=actor_id)

    # 2. Receive opening & purchase stock (leaves CMP-DISP-01 low & CMP-CABL-01 at 0)
    stock_receipts = [
        ("CMP-CTRL-01", Decimal("36"), Decimal("12.50"), MovementType.OPENING_BALANCE, "INIT-01"),
        ("CMP-SENS-01", Decimal("30"), Decimal("9.00"), MovementType.OPENING_BALANCE, "INIT-02"),
        ("CMP-PWR-01", Decimal("28"), Decimal("16.00"), MovementType.PURCHASE_RECEIVE, "PO-SEED-1"),
        ("CMP-DISP-01", Decimal("8"), Decimal("8.50"), MovementType.PURCHASE_RECEIVE, "PO-SEED-2"),
        (
            "CMP-CASE-01",
            Decimal("20"),
            Decimal("11.00"),
            MovementType.PURCHASE_RECEIVE,
            "PO-SEED-3",
        ),
        ("FM-NET-01", Decimal("14"), Decimal("24.00"), MovementType.PURCHASE_RECEIVE, "PO-SEED-4"),
        ("FM-REG-01", Decimal("12"), Decimal("15.00"), MovementType.PURCHASE_RECEIVE, "PO-SEED-5"),
    ]
    # Demo stock lives in the head office (MAIN and its shelves).
    seed_scope = BranchScope.single(main_loc.branch_id)
    for sku, qty, ucost, mtype, ref_id in stock_receipts:
        receive_stock(
            db,
            ReceiveStockRequest(
                item_id=items_by_sku[sku].id,
                location_id=main_loc.id,
                quantity=qty,
                unit_cost=ucost,
                movement_type=mtype,
                reference_id=ref_id,
                reason="Demo seed initial stock",
            ),
            actor_id=actor_id,
            scope=seed_scope,
        )

    # Multi-location transfer (Dispatch -> In-Transit -> Receive) + adjustment sample
    demo_xfr = create_transfer(
        db,
        StockTransferCreateRequest(
            source_location_id=main_loc.id,
            dest_location_id=shelf_a1.id,
            notes="Move reserve boards to Shelf A1",
            dispatch_immediately=True,
            lines=[
                StockTransferLineCreate(
                    item_id=items_by_sku["CMP-CTRL-01"].id,
                    quantity=Decimal("5"),
                )
            ],
        ),
        actor_id=actor_id,
        scope=seed_scope,
    )
    receive_transfer(
        db,
        demo_xfr.id,
        StockTransferReceiveRequest(
            notes="Shelf A1 received transferred reserve boards",
            lines=[
                StockTransferReceiveLineInput(
                    transfer_line_id=demo_xfr.lines[0].id,
                    quantity_received=Decimal("5"),
                )
            ],
        ),
        actor_id=actor_id,
        scope=seed_scope,
    )
    adjust_stock(
        db,
        AdjustStockRequest(
            item_id=items_by_sku["CMP-CASE-01"].id,
            location_id=main_loc.id,
            direction="increase",
            quantity=Decimal("2"),
            reason="Cycle count verification adjustment",
        ),
        actor_id=actor_id,
        scope=seed_scope,
    )

    # 3. Define BOMs & Factory Module informational compositions
    set_factory_composition(
        db,
        items_by_sku["FM-NET-01"].id,
        FactoryCompositionSetRequest(
            lines=[
                FactoryCompositionLineInput(
                    component_item_id=items_by_sku["CMP-CTRL-01"].id,
                    quantity_per_module=Decimal("1"),
                ),
                FactoryCompositionLineInput(
                    component_item_id=items_by_sku["CMP-SENS-01"].id,
                    quantity_per_module=Decimal("1"),
                ),
            ]
        ),
        actor_id=actor_id,
    )
    set_factory_composition(
        db,
        items_by_sku["FM-REG-01"].id,
        FactoryCompositionSetRequest(
            lines=[
                FactoryCompositionLineInput(
                    component_item_id=items_by_sku["CMP-PWR-01"].id,
                    quantity_per_module=Decimal("1"),
                ),
            ]
        ),
        actor_id=actor_id,
    )

    bom_specs = [
        (
            "CM-CORE-01",
            [("CMP-CTRL-01", "1"), ("CMP-SENS-01", "1")],
            "Standard core control assembly",
        ),
        (
            "CM-POWER-01",
            [("CMP-PWR-01", "1"), ("CMP-DISP-01", "1")],
            "Power & status display assembly",
        ),
        (
            "CM-SENSE-01",
            [("CMP-SENS-01", "2"), ("CMP-CASE-01", "1")],
            "Dual-sensor encased pod",
        ),
        (
            "MCH-PRO-100",
            [
                ("CM-CORE-01", "1"),
                ("CM-POWER-01", "1"),
                ("FM-NET-01", "1"),
                ("CMP-CASE-01", "1"),
            ],
            "Pro machine full BOM",
        ),
        (
            "MCH-LITE-50",
            [("CM-CORE-01", "1"), ("FM-REG-01", "1"), ("CMP-CASE-01", "1")],
            "Compact field machine BOM",
        ),
        (
            "MCH-HUB-200",
            [
                ("CM-SENSE-01", "1"),
                ("FM-NET-01", "1"),
                ("CMP-DISP-01", "1"),
                ("CMP-CASE-01", "1"),
            ],
            "Master sensor hub BOM",
        ),
    ]
    for out_sku, lines, notes in bom_specs:
        create_bom(
            db,
            BomCreateRequest(
                output_item_id=items_by_sku[out_sku].id,
                lines=[
                    BomLineInput(
                        child_item_id=items_by_sku[child_sku].id,
                        quantity_per_unit=Decimal(qty),
                    )
                    for child_sku, qty in lines
                ],
                notes=notes,
                activate=True,
            ),
            actor_id=actor_id,
        )

    # 4. Execute Custom Module Manufacturing & Finished Machine Assembly Batches
    cm_core_batch = execute_assembly(
        db,
        AssemblyExecuteRequest(
            output_item_id=items_by_sku["CM-CORE-01"].id,
            quantity=5,
            location_id=main_loc.id,
            notes="Seed batch for custom control modules",
        ),
        expected_item_type=ItemType.CUSTOM_MODULE,
        actor_id=actor_id,
        idempotency_key="seed-cm-core-1",
    )
    execute_assembly(
        db,
        AssemblyExecuteRequest(
            output_item_id=items_by_sku["CM-POWER-01"].id,
            quantity=4,
            location_id=main_loc.id,
            notes="Seed batch for custom power modules (leaves display stock low)",
        ),
        expected_item_type=ItemType.CUSTOM_MODULE,
        actor_id=actor_id,
        idempotency_key="seed-cm-power-1",
    )

    mch_pro_batch = execute_assembly(
        db,
        AssemblyExecuteRequest(
            output_item_id=items_by_sku["MCH-PRO-100"].id,
            quantity=2,
            location_id=main_loc.id,
            notes="Seed assembly batch for Pro machines",
        ),
        expected_item_type=ItemType.FINISHED_DEVICE,
        actor_id=actor_id,
        idempotency_key="seed-mch-pro-1",
    )
    mch_lite_batch = execute_assembly(
        db,
        AssemblyExecuteRequest(
            output_item_id=items_by_sku["MCH-LITE-50"].id,
            quantity=1,
            location_id=main_loc.id,
            notes="Seed assembly batch for Lite machine",
        ),
        expected_item_type=ItemType.FINISHED_DEVICE,
        actor_id=actor_id,
        idempotency_key="seed-mch-lite-1",
    )

    # 5. Create Recipients (Vendor + Customers)
    vendor = db.scalar(select(Recipient).where(Recipient.name == "Global Components Supply"))
    if vendor is None:
        vendor_out = create_recipient(
            db,
            RecipientCreateRequest(
                recipient_type=RecipientType.VENDOR,
                name="Global Components Supply",
                company_name="Global Components Supply Ltd.",
                contact_person="Purchasing Desk",
                phone="+1-555-0140",
                email="orders@globalcomponents.example",
                initial_address=RecipientAddressCreateRequest(
                    label="Distribution Hub",
                    address_line="400 Commerce Blvd",
                    city="Austin",
                    district_state="TX",
                    postal_code="78701",
                    country="USA",
                    is_default=True,
                ),
            ),
            actor_id=actor_id,
        )
        vendor_id = vendor_out.id
    else:
        vendor_id = vendor.id

    cust_apex = create_recipient(
        db,
        RecipientCreateRequest(
            recipient_type=RecipientType.CUSTOMER,
            name="Apex Industrial Operations",
            company_name="Apex Industrial Corp.",
            contact_person="Operations Manager",
            phone="+1-555-0192",
            email="receiving@apexindustrial.example",
            initial_address=RecipientAddressCreateRequest(
                label="Main Facility",
                address_line="1200 Harbor Parkway",
                city="Seattle",
                district_state="WA",
                postal_code="98101",
                country="USA",
                is_default=True,
            ),
        ),
        actor_id=actor_id,
    )
    cust_nordic = create_recipient(
        db,
        RecipientCreateRequest(
            recipient_type=RecipientType.CUSTOMER,
            name="Nordic Field Systems",
            company_name="Nordic Systems AB",
            contact_person="Logistics Lead",
            phone="+46-8-555-0100",
            email="warehouse@nordicsystems.example",
            initial_address=RecipientAddressCreateRequest(
                label="Central Depot",
                address_line="Industrivagen 18",
                city="Stockholm",
                postal_code="11143",
                country="Sweden",
                is_default=True,
            ),
        ),
        actor_id=actor_id,
    )

    # 6. Purchase Orders (Ordered, Partially Received, Draft)
    create_purchase_order(
        db,
        PurchaseOrderCreateRequest(
            vendor_id=vendor_id,
            destination_location_id=main_loc.id,
            expected_date=date.today() + timedelta(days=5),
            supplier_ref="QT-GCS-441",
            notes="Restock out-of-stock harness & low-stock display panels",
            submit_immediately=True,
            items=[
                PurchaseOrderItemInput(
                    item_id=items_by_sku["CMP-CABL-01"].id,
                    quantity_ordered=Decimal("20"),
                    unit_cost=Decimal("3.50"),
                ),
                PurchaseOrderItemInput(
                    item_id=items_by_sku["CMP-DISP-01"].id,
                    quantity_ordered=Decimal("10"),
                    unit_cost=Decimal("8.50"),
                ),
            ],
        ),
        actor_id=actor_id,
        scope=seed_scope,
    )

    partial_po = create_purchase_order(
        db,
        PurchaseOrderCreateRequest(
            vendor_id=vendor_id,
            destination_location_id=main_loc.id,
            expected_date=date.today() + timedelta(days=3),
            supplier_ref="QT-GCS-452",
            notes="Controller board replenishment (partial batch received)",
            submit_immediately=True,
            items=[
                PurchaseOrderItemInput(
                    item_id=items_by_sku["CMP-CTRL-01"].id,
                    quantity_ordered=Decimal("12"),
                    unit_cost=Decimal("14.50"),
                ),
            ],
        ),
        actor_id=actor_id,
        scope=seed_scope,
    )
    receive_purchase_order_items(
        db,
        partial_po.id,
        PurchaseOrderReceiveRequest(
            location_id=main_loc.id,
            supplier_invoice_ref="INV-GCS-9001",
            notes="First partial box received",
            lines=[
                PurchaseOrderReceiveLineInput(
                    po_item_id=partial_po.items[0].id,
                    quantity_received=Decimal("4"),
                    unit_cost=Decimal("14.50"),
                )
            ],
        ),
        actor_id=actor_id,
        scope=seed_scope,
    )

    create_purchase_order(
        db,
        PurchaseOrderCreateRequest(
            vendor_id=vendor_id,
            destination_location_id=main_loc.id,
            expected_date=date.today() + timedelta(days=10),
            supplier_ref="DRAFT-EST-10",
            notes="Upcoming telemetry module restock draft",
            submit_immediately=False,
            items=[
                PurchaseOrderItemInput(
                    item_id=items_by_sku["FM-NET-01"].id,
                    quantity_ordered=Decimal("10"),
                    unit_cost=Decimal("24.00"),
                ),
            ],
        ),
        actor_id=actor_id,
        scope=seed_scope,
    )

    # 7. Shipments (1 Delivered, 1 In Transit, 1 Draft ready to print/confirm)
    pro_serial_1 = mch_pro_batch.output_serials[0].serial_number
    shp1 = create_shipment(
        db,
        ShipmentCreateRequest(
            recipient_id=cust_apex.id,
            address_id=cust_apex.addresses[0].id,
            source_location_id=main_loc.id,
            courier_name="Express Freight",
            tracking_number="EXP-9948102",
            expected_delivery_date=date.today() - timedelta(days=1),
            notes="Seed delivered machine order",
            items=[
                ShipmentItemInput(
                    item_id=items_by_sku["MCH-PRO-100"].id,
                    quantity=Decimal("1"),
                    unit_price=Decimal("220.00"),
                    serial_numbers=[pro_serial_1],
                )
            ],
        ),
        actor_id=actor_id,
    )
    confirm_shipment(db, shp1.id, actor_id=actor_id, idempotency_key="seed-shp-conf-1")
    dispatch_shipment(
        db,
        shp1.id,
        ShipmentDispatchRequest(
            courier_name="Express Freight",
            tracking_number="EXP-9948102",
            shipment_date=date.today() - timedelta(days=2),
            location="Origin Dispatch Gate",
            description="Picked up by courier",
        ),
        actor_id=actor_id,
    )
    update_shipment_status(
        db,
        shp1.id,
        ShipmentStatusUpdateRequest(
            status=ShipmentStatus.DELIVERED,
            location="Seattle Main Facility",
            description="Signed and received at customer dock",
            actual_delivery_date=date.today() - timedelta(days=1),
        ),
        actor_id=actor_id,
    )

    # Pick one in-stock custom control module serial (2 remain after building 3 machines)
    from app.models.manufacturing import SerialUnit

    _unused = cm_core_batch.batch_code

    cm_avail_sn = db.scalar(
        select(SerialUnit.serial_number).where(
            SerialUnit.item_id == items_by_sku["CM-CORE-01"].id,
            SerialUnit.status == "in_stock",
        )
    )
    if cm_avail_sn:
        shp2 = create_shipment(
            db,
            ShipmentCreateRequest(
                recipient_id=cust_nordic.id,
                address_id=cust_nordic.addresses[0].id,
                source_location_id=main_loc.id,
                courier_name="Global Air Parcel",
                tracking_number="GAP-551209",
                expected_delivery_date=date.today() + timedelta(days=3),
                notes="Replacement control module dispatch",
                items=[
                    ShipmentItemInput(
                        item_id=items_by_sku["CM-CORE-01"].id,
                        quantity=Decimal("1"),
                        unit_price=Decimal("55.00"),
                        serial_numbers=[cm_avail_sn],
                    )
                ],
            ),
            actor_id=actor_id,
        )
        confirm_shipment(db, shp2.id, actor_id=actor_id, idempotency_key="seed-shp-conf-2")
        dispatch_shipment(
            db,
            shp2.id,
            ShipmentDispatchRequest(
                courier_name="Global Air Parcel",
                tracking_number="GAP-551209",
                shipment_date=date.today(),
                location="International Air Hub",
                description="Departed warehouse",
            ),
            actor_id=actor_id,
        )
        update_shipment_status(
            db,
            shp2.id,
            ShipmentStatusUpdateRequest(
                status=ShipmentStatus.IN_TRANSIT,
                location="Regional Transit Hub",
                description="In transit to Stockholm depot",
            ),
            actor_id=actor_id,
        )

    lite_sn = mch_lite_batch.output_serials[0].serial_number
    create_shipment(
        db,
        ShipmentCreateRequest(
            recipient_id=cust_apex.id,
            address_id=cust_apex.addresses[0].id,
            source_location_id=main_loc.id,
            courier_name="Standard Ground",
            notes="Draft shipment ready to confirm and print packing slip",
            items=[
                ShipmentItemInput(
                    item_id=items_by_sku["MCH-LITE-50"].id,
                    quantity=Decimal("1"),
                    unit_price=Decimal("145.00"),
                    serial_numbers=[lite_sn],
                )
            ],
        ),
        actor_id=actor_id,
    )

    record_audit(
        db,
        actor_id=actor_id,
        action="demo.seed",
        entity_type="system",
        entity_id="seed_demo",
        details={"items_created": len(items_by_sku), "sample_batch": _unused},
    )
    db.commit()

    rec = reconcile_balances(db)
    total_items = int(db.scalar(select(func.count()).select_from(InventoryItem)) or 0)
    return cast(
        dict[str, int | bool],
        {
            "already_seeded": False,
            "items": total_items,
            "reconciled": rec.is_reconciled,
        },
    )


def main() -> None:
    with SessionLocal() as db:
        result = seed_demo_data(db)
        print("Seed result:", result)


if __name__ == "__main__":
    main()
