"""ORM models package. Import all models here so Alembic discovers metadata."""

from app.core.database import Base
from app.models.accounting import (
    Account,
    AccountingPeriod,
    FiscalYear,
    JournalEntry,
    JournalLine,
    OpeningImportBatch,
)
from app.models.attachments import DocumentAttachment
from app.models.auth import LoginAttempt, User, UserSession
from app.models.banking import BankReconciliation, BankReconciliationLine, BankTransaction
from app.models.barcode import Barcode
from app.models.batch import BatchBalance, ItemBatch, StockBatchEntry
from app.models.bom import BomHeader, BomLine, FactoryModuleComposition
from app.models.branch import Branch, UserBranch
from app.models.cash import BranchDayClosing, Counter, DrawerSession, PaymentMode
from app.models.catalogue import (
    Brand,
    Category,
    InventoryItem,
    ItemImage,
    ItemUnit,
    ItemVariantGroup,
    Location,
)
from app.models.disassembly import DisassemblyRecord, DisassemblyRecovery
from app.models.fixed_assets import DepreciationEntry, DepreciationRun, FixedAsset
from app.models.inventory import InventoryBalance, StockMovement
from app.models.manufacturing import (
    AssemblyBatch,
    AssemblyConsumption,
    IdempotencyKey,
    SerialGenealogy,
    SerialSequence,
    SerialUnit,
)
from app.models.payables import (
    Expense,
    ExpenseLine,
    PurchaseReturn,
    PurchaseReturnLine,
    VendorBill,
    VendorBillLine,
    VendorPayment,
    VendorPaymentAllocation,
)
from app.models.pos import PosApproval, PosHeldBill
from app.models.price import ItemPrice, PriceTier
from app.models.printing import DocumentPrint
from app.models.promotion import Promotion
from app.models.purchasing import (
    PurchaseOrder,
    PurchaseOrderItem,
    PurchaseOrderReceipt,
    PurchaseOrderReceiptLine,
)
from app.models.recurring import RecurringRun, RecurringTemplate
from app.models.role import Role, RolePermission
from app.models.sales import (
    CustomerCreditUse,
    CustomerPayment,
    CustomerPaymentAllocation,
    CustomerRefund,
    Quotation,
    QuotationLine,
    SalesInvoice,
    SalesInvoiceLine,
    SalesReturn,
    SalesReturnLine,
)
from app.models.service_subscription import ServiceSubscription
from app.models.settings import AuditLog, SystemSetting
from app.models.shipment import (
    Recipient,
    RecipientAddress,
    Shipment,
    ShipmentItem,
    ShipmentReturn,
    ShipmentReturnItem,
    ShipmentSerial,
    ShipmentTrackingEvent,
)
from app.models.stock_adjustment import StockAdjustment, StockAdjustmentLine
from app.models.stock_count import StockCount, StockCountEntry, StockCountLine
from app.models.stock_rules import ItemBranchSetting, StockCostSettlement
from app.models.transfer import (
    StockTransfer,
    StockTransferLine,
    StockTransferReceipt,
    StockTransferReceiptLine,
)
from app.models.vendor_advances import VendorAdvance, VendorAdvanceApplication

__all__ = [
    "DocumentPrint",
    "Promotion",
    "PosApproval",
    "PosHeldBill",
    "BranchDayClosing",
    "Counter",
    "DrawerSession",
    "PaymentMode",
    "BatchBalance",
    "ItemBatch",
    "StockBatchEntry",
    "DepreciationEntry",
    "DepreciationRun",
    "FixedAsset",
    "RecurringRun",
    "RecurringTemplate",
    "Role",
    "RolePermission",
    "Account",
    "BankReconciliation",
    "BankReconciliationLine",
    "BankTransaction",
    "AccountingPeriod",
    "AssemblyBatch",
    "AssemblyConsumption",
    "AuditLog",
    "Barcode",
    "Base",
    "BomHeader",
    "BomLine",
    "Branch",
    "Brand",
    "Category",
    "CustomerCreditUse",
    "CustomerPayment",
    "CustomerPaymentAllocation",
    "CustomerRefund",
    "DisassemblyRecord",
    "DisassemblyRecovery",
    "Expense",
    "ExpenseLine",
    "FactoryModuleComposition",
    "FiscalYear",
    "IdempotencyKey",
    "InventoryBalance",
    "InventoryItem",
    "ItemBranchSetting",
    "ItemImage",
    "ItemPrice",
    "ItemUnit",
    "ItemVariantGroup",
    "JournalEntry",
    "JournalLine",
    "Location",
    "LoginAttempt",
    "OpeningImportBatch",
    "PriceTier",
    "PurchaseOrder",
    "PurchaseOrderItem",
    "PurchaseOrderReceipt",
    "PurchaseOrderReceiptLine",
    "PurchaseReturn",
    "PurchaseReturnLine",
    "Quotation",
    "QuotationLine",
    "Recipient",
    "RecipientAddress",
    "SalesInvoice",
    "SalesInvoiceLine",
    "SalesReturn",
    "SalesReturnLine",
    "SerialGenealogy",
    "SerialSequence",
    "SerialUnit",
    "ServiceSubscription",
    "Shipment",
    "ShipmentItem",
    "ShipmentReturn",
    "ShipmentReturnItem",
    "ShipmentSerial",
    "ShipmentTrackingEvent",
    "StockAdjustment",
    "StockAdjustmentLine",
    "StockCostSettlement",
    "StockCount",
    "StockCountEntry",
    "StockCountLine",
    "StockMovement",
    "StockTransfer",
    "StockTransferLine",
    "StockTransferReceipt",
    "StockTransferReceiptLine",
    "VendorAdvance",
    "DocumentAttachment",
    "VendorAdvanceApplication",
    "SystemSetting",
    "User",
    "UserBranch",
    "UserSession",
    "VendorBill",
    "VendorBillLine",
    "VendorPayment",
    "VendorPaymentAllocation",
]
