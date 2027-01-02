"""Core domain enumerations shared across models, schemas, and services."""

from enum import StrEnum


class UserRole(StrEnum):
    ADMIN = "admin"
    INVENTORY_MANAGER = "inventory_manager"
    OPERATOR = "operator"
    VIEWER = "viewer"


class RoleDataScope(StrEnum):
    """Branch data scope of a role: all branches, assigned branches, or the default only."""

    ALL = "all"
    ASSIGNED = "assigned"
    SINGLE = "single"


class ItemType(StrEnum):
    # Shop products use GOODS; the other physical types belong to the hidden assembly modules.
    GOODS = "goods"
    COMPONENT = "component"
    FACTORY_MODULE = "factory_module"
    CUSTOM_MODULE = "custom_module"
    FINISHED_DEVICE = "finished_device"
    SERVICE = "service"


# Plain bought-and-sold stock: never assembled, so no BOM and no disassembly.
SIMPLE_PRODUCT_TYPES: frozenset[str] = frozenset(
    {ItemType.GOODS.value, ItemType.COMPONENT.value}
)


class NegativeStockPolicy(StrEnum):
    """May sales take this item below zero? ``inherit`` = the company setting."""

    INHERIT = "inherit"
    ALLOW = "allow"
    BLOCK = "block"


class ItemStatus(StrEnum):
    """``discontinued``: sell what is left, but do not order more. ``archived``: hidden."""

    ACTIVE = "active"
    DISCONTINUED = "discontinued"
    ARCHIVED = "archived"


class VariantAxis(StrEnum):
    SIZE = "size"
    COLOUR = "colour"
    MATERIAL = "material"


class LocationType(StrEnum):
    WAREHOUSE = "warehouse"
    RACK = "rack"
    SHELF = "shelf"
    BOX = "box"


class MovementType(StrEnum):
    OPENING_BALANCE = "opening_balance"
    PURCHASE_RECEIVE = "purchase_receive"
    ASSEMBLY_CONSUMPTION = "assembly_consumption"
    ASSEMBLY_OUTPUT = "assembly_output"
    MANUAL_ADJUST_INCREASE = "manual_adjust_increase"
    MANUAL_ADJUST_DECREASE = "manual_adjust_decrease"
    TRANSFER_OUT = "transfer_out"
    TRANSFER_IN = "transfer_in"
    TRANSFER_SHORTFALL = "transfer_shortfall"
    RETURN_TO_STOCK = "return_to_stock"
    DISASSEMBLY_OUT = "disassembly_out"
    DISASSEMBLY_RECOVERY = "disassembly_recovery"
    DEFECT_SCRAP = "defect_scrap"
    REVERSAL = "reversal"
    SHIPMENT_OUT = "shipment_out"
    PURCHASE_RETURN_OUT = "purchase_return_out"
    SALES_OUT = "sales_out"


class MovementReferenceType(StrEnum):
    OPENING = "opening"
    RECEIPT = "receipt"
    MANUFACTURING = "manufacturing"
    ASSEMBLY = "assembly"
    ADJUSTMENT = "adjustment"
    TRANSFER = "transfer"
    DISASSEMBLY = "disassembly"
    DEFECT = "defect"
    SHIPMENT = "shipment"
    SHIPMENT_RETURN = "shipment_return"
    PURCHASE_RETURN = "purchase_return"
    SALES_INVOICE = "sales_invoice"
    SALES_RETURN = "sales_return"
    REVERSAL = "reversal"


class BatchEntryType(StrEnum):
    MOVEMENT = "movement"
    TRACKING_ON = "tracking_on"
    TRACKING_OFF = "tracking_off"
    MOVE = "move"


class BatchStatus(StrEnum):
    """Of a batch today, by its expiry date."""

    EXPIRED = "expired"
    SOON = "soon"
    OK = "ok"
    NO_DATE = "no_date"


class SerialStatus(StrEnum):
    IN_STOCK = "in_stock"
    RESERVED = "reserved"
    IN_TRANSIT = "in_transit"
    CONSUMED_IN_ASSEMBLY = "consumed_in_assembly"
    SHIPPED = "shipped"
    DELIVERED = "delivered"
    RETURNED_PENDING = "returned_pending"
    RETURNED_TO_VENDOR = "returned_to_vendor"
    DAMAGED = "damaged"
    SCRAPPED = "scrapped"
    DISASSEMBLED = "disassembled"


class RecipientType(StrEnum):
    VENDOR = "vendor"
    CUSTOMER = "customer"
    PARTNER = "partner"


class ShipmentStatus(StrEnum):
    DRAFT = "draft"
    PREPARED = "prepared"
    DISPATCHED = "dispatched"
    IN_TRANSIT = "in_transit"
    OUT_FOR_DELIVERY = "out_for_delivery"
    DELIVERED = "delivered"
    DELIVERY_FAILED = "delivery_failed"
    RETURNED = "returned"
    CANCELLED = "cancelled"


class ReturnCondition(StrEnum):
    GOOD_CONDITION = "good_condition"
    NEEDS_INSPECTION = "needs_inspection"
    DAMAGED = "damaged"
    DEFECTIVE = "defective"


class ReturnDisposition(StrEnum):
    PENDING_RELEASE = "pending_release"
    RELEASED_TO_STOCK = "released_to_stock"
    QUARANTINED_DEFECT = "quarantined_defect"
    SCRAPPED = "scrapped"


class PurchaseOrderStatus(StrEnum):
    DRAFT = "draft"
    ORDERED = "ordered"
    PARTIALLY_RECEIVED = "partially_received"
    RECEIVED = "received"
    CANCELLED = "cancelled"


class StockAdjustmentStatus(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    CANCELLED = "cancelled"
    REVERSED = "reversed"


class StockCountStatus(StrEnum):
    COUNTING = "counting"
    SUBMITTED = "submitted"
    POSTED = "posted"
    CANCELLED = "cancelled"


class StockCountScope(StrEnum):
    """Which items a count lists: every item, some categories, or only what is scanned."""

    ALL = "all"
    CATEGORIES = "categories"
    CHOSEN = "chosen"


class StockTransferStatus(StrEnum):
    DRAFT = "draft"
    IN_TRANSIT = "in_transit"
    PARTIALLY_RECEIVED = "partially_received"
    RECEIVED = "received"
    SHORTFALL_CLOSED = "shortfall_closed"
    CANCELLED = "cancelled"


class StockAdjustmentReason(StrEnum):
    CYCLE_COUNT = "cycle_count"
    DAMAGED = "damaged"
    DEFECT_SCRAP = "defect_scrap"
    FOUND_STOCK = "found_stock"
    SHRINKAGE = "shrinkage"
    ENTRY_CORRECTION = "entry_correction"
    INTERNAL_USE = "internal_use"
    EXPIRY = "expiry"
    LOSS = "loss"
    SAMPLE = "sample"


class AccountType(StrEnum):
    ASSET = "asset"
    LIABILITY = "liability"
    EQUITY = "equity"
    INCOME = "income"
    COGS = "cogs"
    EXPENSE = "expense"


class AccountSubtype(StrEnum):
    CASH_BANK = "cash_bank"
    ACCOUNTS_RECEIVABLE = "accounts_receivable"
    INVENTORY = "inventory"
    INVENTORY_IN_TRANSIT = "inventory_in_transit"
    OTHER_CURRENT_ASSET = "other_current_asset"
    FIXED_ASSET = "fixed_asset"
    ACCUMULATED_DEPRECIATION = "accumulated_depreciation"
    ACCOUNTS_PAYABLE = "accounts_payable"
    GRNI = "grni"
    OTHER_CURRENT_LIABILITY = "other_current_liability"
    OPENING_BALANCE_EQUITY = "opening_balance_equity"
    RETAINED_EARNINGS = "retained_earnings"
    OWNER_EQUITY = "owner_equity"
    SALES_REVENUE = "sales_revenue"
    OTHER_INCOME = "other_income"
    COGS = "cogs"
    INVENTORY_ADJUSTMENT = "inventory_adjustment"
    PREPAID_UNRECEIVED = "prepaid_unreceived"
    SHIPPED_NOT_INVOICED = "shipped_not_invoiced"
    PURCHASE_PRICE_VARIANCE = "purchase_price_variance"
    SALES_RETURNS = "sales_returns"
    OPERATING_EXPENSE = "operating_expense"
    BANK_CHARGES = "bank_charges"
    DEPRECIATION_EXPENSE = "depreciation_expense"
    VENDOR_ADVANCE = "vendor_advance"
    INTERBRANCH_CLEARING = "interbranch_clearing"


class NormalBalance(StrEnum):
    DEBIT = "debit"
    CREDIT = "credit"


class PeriodStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class JournalStatus(StrEnum):
    DRAFT = "draft"
    POSTED = "posted"
    REVERSED = "reversed"


class JournalSourceType(StrEnum):
    MANUAL_JOURNAL = "manual_journal"
    OPENING_BALANCE = "opening_balance"
    OPENING_STOCK = "opening_stock"
    PURCHASE_RECEIPT = "purchase_receipt"
    VENDOR_BILL = "vendor_bill"
    VENDOR_PAYMENT = "vendor_payment"
    EXPENSE = "expense"
    PURCHASE_RETURN = "purchase_return"
    SALES_INVOICE = "sales_invoice"
    CUSTOMER_PAYMENT = "customer_payment"
    SALES_RETURN = "sales_return"
    CUSTOMER_REFUND = "customer_refund"
    SHIPMENT = "shipment"
    STOCK_TRANSFER = "stock_transfer"
    STOCK_ADJUSTMENT = "stock_adjustment"
    BANK_TRANSACTION = "bank_transaction"
    DEPRECIATION = "depreciation"
    FIXED_ASSET = "fixed_asset"
    VENDOR_ADVANCE = "vendor_advance"
    DRAWER_SESSION = "drawer_session"
    REVERSAL = "reversal"


class VendorAdvanceStatus(StrEnum):
    OPEN = "open"  # some amount still available to apply or refund
    SETTLED = "settled"  # fully applied to bills and/or refunded
    REVERSED = "reversed"  # voided (only possible before any application/refund)


class OpeningImportType(StrEnum):
    PRODUCTS = "products"
    OPENING_STOCK = "opening_stock"
    OPENING_ACCOUNTS = "opening_accounts"
    BARCODES = "barcodes"


class VendorBillStatus(StrEnum):
    DRAFT = "draft"
    POSTED = "posted"
    PARTIALLY_PAID = "partially_paid"
    PAID = "paid"
    REVERSED = "reversed"


class PaymentMethod(StrEnum):
    BANK_TRANSFER = "bank_transfer"
    CASH = "cash"
    CHEQUE = "cheque"
    CARD = "card"
    OTHER = "other"


class PaymentModeKind(StrEnum):
    CASH = "cash"
    CARD = "card"
    BANK = "bank"
    MFS = "mfs"  # bKash, Nagad, Rocket


class DrawerSessionStatus(StrEnum):
    OPEN = "open"
    CLOSED = "closed"


class DayClosingStatus(StrEnum):
    CLOSED = "closed"
    REOPENED = "reopened"


class ExpenseStatus(StrEnum):
    POSTED = "posted"
    REVERSED = "reversed"


class AttachmentEntityType(StrEnum):
    """Documents that can carry uploaded files (invoice images / PDFs)."""

    VENDOR_BILL = "vendor_bill"
    EXPENSE = "expense"
    SALES_INVOICE = "sales_invoice"


class AttachmentPartyType(StrEnum):
    """Top-level folder inside each month: vendors (purchases/expenses) or clients (sales)."""

    VENDOR = "vendor"
    CLIENT = "client"


class PurchaseReturnStatus(StrEnum):
    POSTED = "posted"
    REVERSED = "reversed"


class QuotationStatus(StrEnum):
    DRAFT = "draft"
    SENT = "sent"
    ACCEPTED = "accepted"
    CONVERTED = "converted"
    CANCELLED = "cancelled"
    EXPIRED = "expired"


class SalesInvoiceStatus(StrEnum):
    DRAFT = "draft"
    POSTED = "posted"
    PARTIALLY_PAID = "partially_paid"
    PAID = "paid"
    REVERSED = "reversed"


class SalesReturnStatus(StrEnum):
    POSTED = "posted"
    REVERSED = "reversed"


# --- ERP Phase 5: Banking, Recurring Transactions, Fixed Assets -------------------------


class BankTransactionType(StrEnum):
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    TRANSFER = "transfer"


class BankTransactionStatus(StrEnum):
    POSTED = "posted"
    REVERSED = "reversed"


class BankReconciliationStatus(StrEnum):
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    VOIDED = "voided"


class RecurringTemplateType(StrEnum):
    JOURNAL_ENTRY = "journal_entry"
    VENDOR_BILL = "vendor_bill"
    SALES_INVOICE = "sales_invoice"


class RecurringFrequency(StrEnum):
    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"
    QUARTERLY = "quarterly"
    YEARLY = "yearly"


class RecurringTemplateStatus(StrEnum):
    ACTIVE = "active"
    PAUSED = "paused"
    ENDED = "ended"


class FixedAssetStatus(StrEnum):
    ACTIVE = "active"
    FULLY_DEPRECIATED = "fully_depreciated"
    DISPOSED = "disposed"
    VOIDED = "voided"


class FixedAssetAcquisitionMode(StrEnum):
    POST_JOURNAL = "post_journal"
    ALREADY_RECORDED = "already_recorded"


class DepreciationRunStatus(StrEnum):
    POSTED = "posted"
    REVERSED = "reversed"


class SessionRevokeReason(StrEnum):
    """Why a sign-in session ended (``user_sessions.revoke_reason``)."""

    LOGOUT = "logout"
    IDLE = "idle"
    REPLACED = "replaced"  # single active session: signed in on another device
    PASSWORD_CHANGE = "password_change"  # the user changed their own password elsewhere
    ADMIN = "admin"  # password reset, role change or deactivation by an administrator


class LoginAttemptKind(StrEnum):
    """What a ``login_attempts`` row counts towards; each kind has its own limits."""

    LOGIN = "login"
    PASSWORD_CHANGE = "password_change"
