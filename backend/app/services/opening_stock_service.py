"""Opening stock from a CSV file: stock movements and one balanced journal, no order or bill.

Every row of a product at a place is booked at the average cost of its rows there, because that
is what the stock is worth afterwards. The journal takes exactly the change of the stock value,
rounded once, so that stock and ledger agree to the last decimal.
"""

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from functools import partial

from pydantic import ValidationError
from sqlalchemy import exists, func, select, text, update
from sqlalchemy.orm import Session, aliased

from app.core.exceptions import AppError, ConflictError, NotFoundError, ValidationDomainError
from app.core.sql import in_array
from app.domain.barcodes import scan_key
from app.domain.batches import batch_key
from app.domain.branch_scope import BranchScope
from app.domain.enums import (
    ItemType,
    JournalSourceType,
    MovementReferenceType,
    MovementType,
    OpeningImportType,
)
from app.domain.permissions import PermissionHolder, has_permission
from app.models.accounting import Account, OpeningImportBatch
from app.models.batch import ItemBatch
from app.models.branch import Branch
from app.models.catalogue import InventoryItem, ItemUnit, Location
from app.models.inventory import InventoryBalance, StockMovement
from app.schemas.accounting import (
    CsvTextImportRequest,
    ImportCheckOut,
    ImportWarehouseOut,
    JournalLineInput,
    OpeningImportBatchOut,
)
from app.schemas.batches import BatchIn
from app.schemas.units import UnitQuantityIn, clean_unit_code
from app.services import batch_service
from app.services.accounting_service import (
    bootstrap_accounting_defaults,
    create_and_post_journal_entry,
)
from app.services.audit_service import record_audit
from app.services.branch_guard import can_access_branch, default_location_for_branch
from app.services.branch_service import default_branch_id
from app.services.csv_files import (
    COLUMN_LIMIT,
    CsvRow,
    csv_date,
    csv_number,
    csv_text,
    needs_date_order,
)
from app.services.idempotency_service import acquire_idempotency_guard, hash_request_payload
from app.services.inventory_service import (
    OPENING_STOCK_PREFIX,
    add_serial_units,
    apply_stock_movement,
    assert_serials_free,
    average_in,
    find_taken_serials,
    lock_balances,
    lock_item_costs,
    quantize_cost,
    sync_blended_unit_costs,
    typed_serials,
)
from app.services.opening_import_common import (
    ITEM_COSTS,
    MAX_STOCK_ROWS,
    ImportPlan,
    ItemFinder,
    Row,
    finish,
    limited,
    opening_date,
    read_only,
    repeated,
)
from app.services.sequence_service import next_sequence_codes
from app.services.settings_service import get_system_settings
from app.services.stock_count_guard import items_being_counted
from app.services.unit_service import (
    LineEntry,
    assert_cost_survives,
    entered_line,
    hold_items,
    usable_factor,
    with_price,
)

IMPORT_SCOPE = "setup_import_opening_stock"
COLUMNS = (
    "sku", "warehouse_code", "location_code", "quantity", "unit", "unit_cost", "serial_numbers",
    "batch_no", "mfg_date", "expiry_date", "notes",
)
ZERO = Decimal("0")
MAX_NEW_SERIALS = 20_000
Pair = tuple[uuid.UUID, uuid.UUID]  # item, location


def lock_opening_stock(db: Session) -> None:
    """One opening stock import or undo at a time."""
    db.execute(text("SELECT pg_advisory_xact_lock(hashtext('qistarah_opening_stock'))"))


@dataclass
class _Line:
    row: Row
    item: InventoryItem
    location: Location
    entry: LineEntry  # base quantity and cost
    serials: list[str]
    batch: BatchIn | None
    unit_cost: Decimal = ZERO  # average of the product at this place
    value: Decimal = ZERO  # share of the journal

    @property
    def pair(self) -> Pair:
        return self.item.id, self.location.id

    @property
    def file_value(self) -> Decimal:
        """What a check shows. ``value`` also depends on the stock that is there, by the rounding
        of the average."""
        return quantize_cost(self.entry.quantity * self.unit_cost)

    def reason(self, batch_code: str) -> str:
        notes = self.row.text("notes")
        parts = [notes] if notes else [f"Opening stock setup {batch_code} at {self.location.code}"]
        if self.entry.unit_factor is not None and self.entry.entered_quantity is not None:
            parts.insert(0, f"{self.entry.entered_quantity.normalize():f} {self.entry.unit_code}")
        return "; ".join(parts)


class _StockPlan(ImportPlan):
    def __init__(
        self,
        db: Session,
        payload: CsvTextImportRequest,
        *,
        actor: PermissionHolder,
        scope: BranchScope,
        lock: bool,
    ) -> None:
        super().__init__()
        self.db, self.scope, self.order = db, scope, payload.date_order
        self.is_import = lock
        self.may_be_product_number = has_permission(actor, "barcodes:write")
        self.lines: list[_Line] = []
        self.total_value = ZERO
        self.as_of_date = opening_date(db, self, payload.as_of_date)
        settings = get_system_settings(db)
        self.inventory_id = settings.default_inventory_account_id
        self.equity_id = settings.default_opening_equity_account_id
        if self.inventory_id is None or self.equity_id is None:
            self.problem("Default Inventory or Opening Equity accounts are not configured")
        sources = self.read(
            payload.csv_content, columns=COLUMNS, required=("sku", "quantity"),
            max_rows=MAX_STOCK_ROWS,
        )
        if not sources:
            return
        self._load_places(sources, lock=lock)
        rows = [r for r in (self._place(Row(self, s)) for s in sources) if r is not None]
        self._load_stock(rows, sources, lock=lock)
        for row, item_id, location, quantity in rows:
            self._read(row, self.items[item_id], location, quantity)
        self._check_places()
        self._check_accounts()
        if not self.problems:
            if self.lines:
                self._price()
            else:
                self.problem("Every quantity in the file is 0")
        if zeros := sum(q == ZERO for *_, q in rows):
            self.notes.append(f"Rows with quantity 0, left out: {zeros}")
        automatic = sum(
            int(ln.entry.quantity) for ln in self.lines if ln.item.is_serialized and not ln.serials
        )
        if automatic > MAX_NEW_SERIALS:
            self.problem(
                f"The system would make {automatic:,} serial numbers; one file can have at most "
                f"{MAX_NEW_SERIALS:,}"
            )
        elif automatic:
            self.notes.append(f"Serial numbers that the system will make: {automatic}")

    # ---------------------------------------------------------------- lookups

    def _load_places(self, sources: list[CsvRow], *, lock: bool) -> None:
        db = self.db
        if lock:
            lock_opening_stock(db)
        self.finder = ItemFinder(db, sources)
        if lock:
            hold_items(db, self.finder.ids.values())
        self.default_place = (
            self.attempt(lambda: default_location_for_branch(db, self._active_branch()))
            if self.scope.active_branch_id is not None
            and any(not self._code_of(s) for s in sources)
            else None
        )
        codes = {self._code_of(s) for s in sources} - {""}
        if self.default_place is not None:
            codes.add(self.default_place.code.upper())
        places = (
            select(Location)
            .where(in_array(func.upper(Location.code), codes))
            .order_by(Location.id)
            .execution_options(populate_existing=True)
        )
        if lock:
            places = places.with_for_update(read=True, of=Location)
        self.places = {loc.code.upper(): loc for loc in db.scalars(places)}
        self.branches = {b.id: b for b in db.scalars(select(Branch))}

    def _active_branch(self) -> uuid.UUID:
        assert self.scope.active_branch_id is not None
        return self.scope.active_branch_id

    @staticmethod
    def _code_of(source: CsvRow) -> str:
        cells = source.cells
        return csv_text(cells.get("warehouse_code") or cells.get("location_code") or "").upper()

    def _load_stock(
        self, rows: list[tuple[Row, uuid.UUID, Location, Decimal]], sources: list[CsvRow], *,
        lock: bool,
    ) -> None:
        """Balances first, then items; everything below is read under these locks."""
        db = self.db
        ids = {item_id for _, item_id, _, _ in rows}
        pairs = {(item_id, loc.id) for _, item_id, loc, quantity in rows if quantity != ZERO}
        if lock:
            self.balances = lock_balances(db, pairs)
            lock_item_costs(db, ids)
        else:
            self.balances = {
                (b.item_id, b.location_id): b
                for b in db.scalars(
                    select(InventoryBalance).where(
                        in_array(InventoryBalance.item_id, ids),
                        in_array(InventoryBalance.location_id, {p[1] for p in pairs}),
                    )
                )
                if (b.item_id, b.location_id) in pairs
            }
            # The check works out the new cost on copies that are never saved.
            for balance in self.balances.values():
                db.expunge(balance)
            for item_id, location_id in pairs - self.balances.keys():
                self.balances[item_id, location_id] = InventoryBalance(
                    item_id=item_id, location_id=location_id, quantity_on_hand=ZERO,
                    unit_cost=ZERO,
                )
        items = select(InventoryItem).where(in_array(InventoryItem.id, ids))
        self.items = {i.id: i for i in db.scalars(items)}
        self.units = {
            (u.item_id, u.unit_code): u
            for u in db.scalars(
                select(ItemUnit)
                .where(in_array(ItemUnit.item_id, ids))
                .execution_options(populate_existing=True)
            )
        }
        # What a batch number means, stored or in an earlier row of the file.
        self.batches: dict[tuple[uuid.UUID, str], batch_service.KnownBatch] = {}
        self.placeholders: dict[tuple[uuid.UUID, str], ItemBatch] = {}
        tracked = {i.id for i in self.items.values() if i.tracks_batches}
        if tracked:
            for batch in db.scalars(
                select(ItemBatch)
                .where(in_array(ItemBatch.item_id, tracked))
                .execution_options(populate_existing=True)
            ):
                key = (batch.item_id, batch.batch_key)
                self.batches[key] = batch_service.KnownBatch.of(batch)
                if batch.is_placeholder:
                    self.placeholders[key] = batch
        serials = {n for s in sources for n in self._serials_of(s.cells)}
        self.taken = find_taken_serials(db, serials)
        # Rows of the file seen so far.
        self.seen_serials: dict[str, int] = {}
        self.seen: dict[tuple[uuid.UUID, uuid.UUID, str, str], int] = {}

    @staticmethod
    def _serials_of(cells: dict[str, str]) -> list[str]:
        raw = csv_text(cells.get("serial_numbers", ""))
        return [s.strip() for s in raw.replace("|", ";").split(";") if s.strip()]

    # ------------------------------------------------------------------- rows

    def _place(self, row: Row) -> tuple[Row, uuid.UUID, Location, Decimal] | None:
        """Product, place and quantity; the locks need them before anything else."""
        item_id = self.finder.find(row)
        quantity = None
        if row.required("quantity") is not None:
            quantity = row.cell("quantity", lambda raw: csv_number(raw, "quantity"))
        location = row.attempt(lambda: self._location(row), "warehouse_code")
        if item_id is None or quantity is None or location is None:
            return None
        return row, item_id, location, quantity

    def _location(self, row: Row) -> Location | None:
        code = self._code_of(CsvRow(row.line, row.cells, False))
        if not code:
            if self.scope.active_branch_id is not None:
                return self.default_place  # None: already a problem of the whole file
            raise ValidationDomainError("'warehouse_code' is required under 'All branches'")
        location = self.places.get(code)
        if (
            location is None
            or not location.is_active
            or not can_access_branch(self.scope, location.branch_id)
        ):
            raise NotFoundError(f"active warehouse code '{code}' not found")
        if self.scope.active_branch_id not in (None, location.branch_id):
            raise ValidationDomainError(
                f"location '{location.code}' belongs to another branch than the active one"
            )
        if not self.branches[location.branch_id].is_active:
            raise ValidationDomainError(
                f"the branch of location '{location.code}' is switched off"
            )
        return location

    def _read(self, row: Row, item: InventoryItem, location: Location, quantity: Decimal) -> None:
        if item.is_archived:
            row.problem(f"archived item '{item.sku}' cannot receive opening stock", "sku")
            return
        if item.item_type == ItemType.SERVICE.value:
            row.problem(f"service item '{item.sku}' cannot hold warehouse stock", "sku")
            return
        unit = row.cell("unit", clean_unit_code) or item.unit_of_measure.lower()
        cost = row.cell("unit_cost", lambda raw: csv_number(raw, "unit_cost"))
        row.cell("notes", limited("notes", 500))
        batch = self._batch(row, quantity)
        if not row.ok or quantity == ZERO:
            return
        entry = row.attempt(lambda: self._entry(row, item, unit, quantity, cost))
        if entry is None:
            return
        serials = row.attempt(lambda: self._serials(row, item, entry), "serial_numbers")
        row.attempt(lambda: self._check_batch(item, batch, entry), "batch_no")
        if serials is None or not row.ok:
            return
        if not serials:
            number = batch_key(self._number(item, batch)) if batch is not None else ""
            first = self.seen.setdefault((item.id, location.id, unit, number), row.line)
            if first != row.line:
                row.problem(
                    f"'{item.sku}' is also in row {first} for the same place; put the quantities "
                    "together",
                    "sku",
                )
                return
        self.lines.append(_Line(row, item, location, entry, serials, batch))

    def _entry(
        self, row: Row, item: InventoryItem, unit: str, quantity: Decimal, cost: Decimal | None
    ) -> LineEntry:
        is_pack = unit != item.unit_of_measure.strip().lower()
        line = entered_line(
            item,
            quantity=quantity,
            entry=UnitQuantityIn(unit_code=unit, quantity=quantity) if is_pack else None,
            factor=usable_factor(item, unit, self.units.get((item.id, unit))) if is_pack else None,
        )
        if cost is None and item.unit_cost <= ZERO:
            raise ValidationDomainError(
                f"Enter the 'unit_cost' of '{item.sku}': the product has no cost yet"
            )
        line = with_price(line, cost, default_base_price=item.unit_cost)
        if cost is not None:
            assert_cost_survives(item, line)
            usual = item.unit_cost
            if usual > ZERO and not usual / 2 <= line.unit_price <= usual * 2:
                row.warn(
                    f"The cost is {line.unit_price.normalize():f} for one "
                    f"{item.unit_of_measure}; the product has {usual.normalize():f}",
                    "unit_cost",
                )
        return line

    def _serials(self, row: Row, item: InventoryItem, entry: LineEntry) -> list[str]:
        serials = typed_serials(item, entry.quantity, self._serials_of(row.cells))
        for serial in serials:
            for key in {serial.lower(), scan_key(serial)}:
                first = self.seen_serials.setdefault(key, row.line)
                if first != row.line:
                    raise ValidationDomainError(
                        f"Serial number '{serial}' is also in row {first}"
                    )
        assert_serials_free(
            serials, self.taken, may_be_product_number=self.may_be_product_number
        )
        return serials

    def _batch(self, row: Row, quantity: Decimal) -> BatchIn | None:
        """The batch of a row; None when the three columns are empty."""
        dates = {}
        for column in ("mfg_date", "expiry_date"):
            raw = row.text(column)
            if self.order is None and needs_date_order(raw):
                self.needs_date_order = True
            dates[column] = row.cell(column, partial(csv_date, column=column, order=self.order))
        number = row.text("batch_no") or None
        if not row.ok or quantity == ZERO or (number is None and not any(dates.values())):
            return None
        try:
            return BatchIn.model_validate({"batch_no": number, **dates, "quantity": quantity})
        except ValidationError as exc:
            error = exc.errors(include_url=False, include_context=False, include_input=False)[0]
            field = str(error["loc"][0]) if error["loc"] else None
            message = error["msg"].removeprefix("Value error, ")
            row.problem(f"'{field}': {message}" if field else message, field)
            return None

    @staticmethod
    def _number(item: InventoryItem, batch: BatchIn) -> str:
        return batch_service.typed_batch_no(item, batch)

    def _check_batch(self, item: InventoryItem, batch: BatchIn | None, entry: LineEntry) -> None:
        batch_service.arriving_quantities(item, [batch] if batch is not None else None, entry)
        if batch is None:
            return
        number = self._number(item, batch)
        key = (item.id, batch_key(number))
        if (stored := self.placeholders.get(key)) is not None:
            batch_service.refuse_placeholder(item, stored)
        known = self.batches.get(key)
        if known is None:
            self.batches[key] = batch_service.KnownBatch(
                number, batch.mfg_date, batch.expiry_date
            )
            return
        batch_service.check_same_dates(item, batch, known)
        batch_service.check_mfg_fits(batch, known)
        if known.mfg_date is None and batch.mfg_date is not None:
            self.batches[key] = batch_service.KnownBatch(
                known.batch_no, batch.mfg_date, known.expiry_date
            )

    # ----------------------------------------------------------- whole places

    def _check_places(self) -> None:
        """Rules about what is already there, reported at the first row of the product there."""
        first: dict[Pair, _Line] = {}
        quantities: dict[Pair, Decimal] = defaultdict(Decimal)
        for line in self.lines:
            first.setdefault(line.pair, line)
            quantities[line.pair] += line.entry.quantity
        counted: dict[uuid.UUID, dict[uuid.UUID, ConflictError]] = {}
        opened = self._opened(first)
        for location_id in {p[1] for p in first}:
            counted[location_id] = items_being_counted(
                self.db, {i for i, loc in first if loc == location_id}, location_id
            )
        for (item_id, location_id), line in first.items():
            row, sku, place = line.row, line.item.sku, line.location.code
            on_hand = self.balances[item_id, location_id].quantity_on_hand
            if on_hand < ZERO:
                row.problem(
                    ConflictError(
                        f"Stock of '{sku}' is below zero; correct it with a stock adjustment first"
                    )
                )
            elif (item_id, location_id) in opened and on_hand > ZERO:
                row.problem(
                    ConflictError(
                        f"'{sku}' already had opening stock at {place}. Undo that import first, "
                        "or correct the stock with a stock adjustment"
                    )
                )
            elif (item_id, location_id) in opened:
                row.warn(
                    f"'{sku}' already had opening stock at {place}; it is sold out now", "sku"
                )
            if (refusal := counted[location_id].get(item_id)) is not None:
                row.problem(refusal)
            # A check never says how much is there already; only the import adds it.
            held = on_hand if self.is_import else ZERO
            if held + quantities[item_id, location_id] >= COLUMN_LIMIT:
                row.problem(f"The quantity of '{sku}' is too large", "quantity")

    def _opened(self, pairs: Iterable[Pair]) -> set[Pair]:
        """Pairs with opening stock that was not taken back."""
        pairs = set(pairs)
        back = aliased(StockMovement)
        found = self.db.execute(
            select(StockMovement.item_id, StockMovement.location_id)
            .where(
                in_array(StockMovement.item_id, {p[0] for p in pairs}),
                in_array(StockMovement.location_id, {p[1] for p in pairs}),
                StockMovement.movement_type == MovementType.OPENING_BALANCE.value,
                ~exists().where(back.reversed_movement_id == StockMovement.id),
            )
            .distinct()
        ).tuples()
        return {(item_id, location_id) for item_id, location_id in found} & pairs

    def account_of(self, line: _Line) -> uuid.UUID | None:
        return (
            line.item.inventory_account_id
            or line.location.inventory_account_id
            or self.inventory_id
        )

    def _check_accounts(self) -> None:
        wanted = {self.account_of(ln) for ln in self.lines} | {self.equity_id}
        for account in self.db.scalars(
            select(Account)
            .where(in_array(Account.id, {a for a in wanted if a}), ~Account.is_active)
            .order_by(Account.code)
        ):
            self.problem(ConflictError(f"Account '{account.code} — {account.name}' is inactive"))

    def _price(self) -> None:
        """Average cost per product and place, and every row's share of the journal."""
        groups: dict[Pair, list[_Line]] = {}
        for line in self.lines:
            groups.setdefault(line.pair, []).append(line)
        self.lines = []
        exact = booked = ZERO
        for pair in sorted(groups, key=lambda p: (str(p[0]), str(p[1]))):
            lines = groups[pair]
            quantity = sum((ln.entry.quantity for ln in lines), ZERO)
            value = sum((ln.entry.quantity * ln.entry.unit_price for ln in lines), ZERO)
            cost = quantize_cost(value / quantity)
            rise = average_in(self.balances[pair], quantity=quantity, unit_cost=cost)
            done = ZERO
            for line in lines:
                done += line.entry.quantity
                share = rise if done == quantity else rise * done / quantity
                line.unit_cost = cost
                line.value = quantize_cost(exact + share) - booked
                booked += line.value
                self.lines.append(line)
            exact += rise
        self.total_value = booked
        if abs(booked) >= COLUMN_LIMIT:
            self.problem("The total value of the file is too large")

    # ----------------------------------------------------------------- answer

    def warehouses(self) -> list[ImportWarehouseOut]:
        found: dict[str, ImportWarehouseOut] = {}
        for line in self.lines:
            loc = line.location
            out = found.setdefault(
                loc.code,
                ImportWarehouseOut(
                    warehouse_code=loc.code, branch_code=self.branches[loc.branch_id].code,
                    rows=0, value=ZERO,
                ),
            )
            out.rows += 1
            out.value += line.file_value
        return [found[code] for code in sorted(found)]


def check_opening_stock_csv(
    db: Session, payload: CsvTextImportRequest, *, actor: PermissionHolder, scope: BranchScope
) -> ImportCheckOut:
    """Everything ``import_opening_stock_csv`` would refuse, and its value; saves nothing."""
    bootstrap_accounting_defaults(db)
    read_only(db)
    try:
        plan = _StockPlan(db, payload, actor=actor, scope=scope, lock=False)
        if plan.problems:
            return plan.check_out()
        warehouses = plan.warehouses()
        return plan.check_out(
            total_value=sum((w.value for w in warehouses), ZERO), warehouses=warehouses
        )
    finally:
        db.rollback()


def import_opening_stock_csv(
    db: Session,
    payload: CsvTextImportRequest,
    *,
    actor_id: uuid.UUID,
    actor: PermissionHolder,
    scope: BranchScope,
    idempotency_key: str | None = None,
) -> OpeningImportBatchOut:
    """Bring the counted stock in, all rows or none.

    With one active branch every place must belong to it, and a row without a code means its
    default place; under 'All branches' rows may span branches. Journal lines are split per
    branch of the place; the header sits on the active branch, the only branch of the rows, or
    the head office.
    """
    bootstrap_accounting_defaults(db)  # may commit, so before the locks
    req_hash = hash_request_payload(
        {
            "branch_id": str(scope.active_branch_id) if scope.active_branch_id else "all",
            **payload.model_dump(mode="json"),
        }
    )
    cached = acquire_idempotency_guard(
        db, scope=IMPORT_SCOPE, key=idempotency_key, request_hash=req_hash
    )
    if cached is not None:
        return repeated(db, cached)
    plan = _StockPlan(db, payload, actor=actor, scope=scope, lock=True)
    plan.refuse()

    batch_code = next_sequence_codes(db, prefix=OPENING_STOCK_PREFIX, count=1, width=5)[0]
    items = {ln.item.id: ln.item for ln in plan.lines}
    costs_before = {i: item.unit_cost for i, item in items.items()}
    movement_ids: list[uuid.UUID] = []
    for line in plan.lines:
        try:
            movement_ids.append(
                _book(db, line, plan.balances[line.pair], batch_code=batch_code, actor_id=actor_id)
            )
        except AppError as exc:
            exc.message = f"Row {line.row.line}: {exc.message}"
            raise
    sync_blended_unit_costs(db, items.values())
    branch_ids = {ln.location.branch_id for ln in plan.lines}
    journal_id: uuid.UUID | None = None
    number: str | None = None
    if journal_lines := _journal_lines(plan, batch_code):
        journal = create_and_post_journal_entry(
            db,
            entry_date=plan.as_of_date,
            memo=f"One-time opening warehouse stock import {batch_code} (no PO/Bill created)",
            lines=journal_lines,
            source_type=JournalSourceType.OPENING_STOCK,
            source_id=batch_code,
            source_reference=batch_code,
            actor_id=actor_id,
            branch_id=(
                scope.active_branch_id
                or (next(iter(branch_ids)) if len(branch_ids) == 1 else default_branch_id(db))
            ),
            is_opening=True,
            post_immediately=True,
            commit=False,
        )
        journal_id, number = journal.id, journal.entry_number
        db.execute(
            update(StockMovement)
            .where(in_array(StockMovement.id, movement_ids))
            .values(journal_entry_id=journal_id)
            .execution_options(synchronize_session=False)
        )

    settings = get_system_settings(db)
    if settings.accounting_go_live_date is None:
        settings.accounting_go_live_date = plan.as_of_date
    batch = OpeningImportBatch(
        batch_code=batch_code,
        import_type=OpeningImportType.OPENING_STOCK.value,
        file_name=payload.file_name or "opening_stock.csv",
        as_of_date=plan.as_of_date,
        row_count=len(plan.lines),
        total_value=plan.total_value,
        journal_entry_id=journal_id,
        branch_id=next(iter(branch_ids)) if len(branch_ids) == 1 else None,
        summary={
            "warehouses": sorted({ln.location.code for ln in plan.lines}),
            "journal_entry_number": number,
            ITEM_COSTS: {
                str(i): [str(costs_before[i]), str(item.unit_cost)] for i, item in items.items()
            },
        },
        imported_by=actor_id,
    )
    db.add(batch)
    db.flush()
    record_audit(
        db,
        actor_id=actor_id,
        action="setup.import_opening_stock",
        entity_type="opening_import_batch",
        entity_id=str(batch.id),
        details={
            "batch_code": batch_code,
            "rows": len(plan.lines),
            "total_value": str(plan.total_value),
            "journal_entry_number": number,
        },
    )
    return finish(
        db, batch, scope=IMPORT_SCOPE, key=idempotency_key, request_hash=req_hash,
        actor_id=actor_id,
    )


def _book(
    db: Session, line: _Line, balance: InventoryBalance, *, batch_code: str, actor_id: uuid.UUID
) -> uuid.UUID:
    movement = apply_stock_movement(
        db,
        item=line.item,
        location_id=line.location.id,
        quantity_delta=line.entry.quantity,
        movement_type=MovementType.OPENING_BALANCE,
        performed_by=actor_id,
        dest_location_id=line.location.id,
        reference_type=MovementReferenceType.OPENING,
        reference_id=batch_code,
        unit_cost=line.unit_cost,
        total_cost=line.value,
        reason=line.reason(batch_code),
        locked=balance,
        # Expired goods are counted in too, to be written off properly.
        batches=batch_service.arrivals(
            db,
            line.item,
            [line.batch] if line.batch is not None else None,
            line.entry,
            actor_id=actor_id,
            allow_expired=True,
        ),
    )
    add_serial_units(
        db,
        item=line.item,
        location=line.location,
        quantity=line.entry.quantity,
        serials=line.serials,
        source_movement_id=movement.id,
        actor_id=actor_id,
    )
    return movement.id


def _journal_lines(plan: _StockPlan, batch_code: str) -> list[JournalLineInput]:
    """Dr Inventory per account and branch / Cr Opening Balance Equity per branch."""
    stock: dict[tuple[uuid.UUID, uuid.UUID], Decimal] = defaultdict(Decimal)
    equity: dict[uuid.UUID, Decimal] = defaultdict(Decimal)
    for line in plan.lines:
        account_id = plan.account_of(line)
        assert account_id is not None  # a problem of the plan otherwise
        stock[account_id, line.location.branch_id] += line.value
        equity[line.location.branch_id] += line.value
    assert plan.equity_id is not None
    amounts = [
        (account_id, branch_id, amount, f"Opening stock valuation ({batch_code})")
        for (account_id, branch_id), amount in stock.items()
    ] + [
        (plan.equity_id, branch_id, -amount, f"Opening stock equity offset ({batch_code})")
        for branch_id, amount in equity.items()
    ]
    # Rounding of the average can turn a tiny amount the other way round.
    return [
        JournalLineInput(
            account_id=account_id,
            debit=max(amount, ZERO),
            credit=max(-amount, ZERO),
            branch_id=branch_id,
            description=text_,
        )
        for account_id, branch_id, amount, text_ in amounts
        if amount != ZERO
    ]
