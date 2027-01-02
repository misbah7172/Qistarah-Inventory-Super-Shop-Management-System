"""Permission catalogue (code) and system-role seed (data).

The catalogue of permission codes lives here; the database stores only role -> permission
assignments (``roles`` / ``role_permissions``). Unknown codes are rejected when a role is saved.
``SYSTEM_ROLES`` is the seed of the built-in roles; the phase-27 migration carries a literal
copy of it and later migrations (phase 28: ``costs:read`` for branch_manager; phase 29:
cost-bearing permissions revoked from roles without ``costs:read``) carry their grant / revoke
deltas (checked by ``tests/test_roles.py``).
"""

from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from app.domain.enums import RoleDataScope, UserRole


@dataclass(frozen=True)
class PermissionDef:
    """One permission code: ``module:action`` plus labels for the role editor."""

    module: str
    action: str
    label_en: str
    label_bn: str
    sensitive: bool


def _p(code: str, label_en: str, label_bn: str = "", *, sensitive: bool = False) -> PermissionDef:
    module, action = code.split(":", 1)
    return PermissionDef(
        module=module, action=action, label_en=label_en, label_bn=label_bn, sensitive=sensitive
    )


_DEFS: tuple[PermissionDef, ...] = (
    # Administration
    _p("users:manage", "Manage users", "ব্যবহারকারী ব্যবস্থাপনা", sensitive=True),
    _p("roles:manage", "Manage roles and permissions", "ভূমিকা ব্যবস্থাপনা", sensitive=True),
    _p("settings:manage", "Manage system settings", "সেটিংস", sensitive=True),
    _p("audit:read", "View audit log", "অডিট লগ", sensitive=True),
    _p("branches:read", "View own branches", "শাখা দেখা"),
    _p("branches:manage", "Manage branches", "শাখা ব্যবস্থাপনা", sensitive=True),
    _p("branches:all", "Work across all branches", "সকল শাখা", sensitive=True),
    _p("counters:manage", "Manage POS counters", "কাউন্টার ব্যবস্থাপনা"),
    _p("payment_modes:manage", "Manage payment modes", "পেমেন্ট মোড"),
    # Catalogue
    _p("items:read", "View items", "পণ্য দেখা"),
    _p("items:write", "Create and edit items", "পণ্য সম্পাদনা"),
    _p("items:force_delete", "Force-delete referenced items", sensitive=True),
    _p("categories:write", "Manage categories and brands", "ক্যাটাগরি ও ব্র্যান্ড"),
    _p("locations:write", "Manage locations", "লোকেশন"),
    _p("costs:read", "View cost prices and margins", "ক্রয়মূল্য দেখা", sensitive=True),
    _p("prices:write", "Set own-branch prices", "শাখার মূল্য", sensitive=True),
    _p("prices:manage", "Manage head-office prices", "মূল্য ব্যবস্থাপনা", sensitive=True),
    _p("promotions:read", "View offers", "অফার দেখা"),
    _p("promotions:manage", "Make, change and stop offers", "অফার", sensitive=True),
    _p("barcodes:scan", "Scan barcodes", "বারকোড স্ক্যান"),
    _p(
        "barcodes:write",
        "Add, change and delete barcodes",
        "বারকোড যোগ, পরিবর্তন ও মুছে ফেলা",
        sensitive=True,
    ),
    _p("labels:reprint", "Reprint labels", "লেবেল পুনঃমুদ্রণ"),
    # Stock
    _p("inventory:read", "View stock", "স্টক দেখা"),
    _p("movements:read", "View stock movements", "স্টক মুভমেন্ট"),
    _p("stock:receive", "Receive stock", "স্টক গ্রহণ"),
    _p("stock:transfer", "Transfer stock", "স্টক স্থানান্তর"),
    _p("stock:transfer_shortfall", "Close transfer shortfalls", sensitive=True),
    _p("stock:adjust_request", "Request stock adjustments", "সমন্বয় অনুরোধ"),
    _p("stock:adjust", "Approve stock adjustments", "সমন্বয় অনুমোদন", sensitive=True),
    _p("stock:reverse", "Reverse stock movements", sensitive=True),
    _p("stock:count", "Count stock", "স্টক গণনা"),
    _p("stock:count_approve", "Approve stock counts", sensitive=True),
    _p("stock:batches", "Move goods between batches", "ব্যাচ বদল", sensitive=True),
    # Owner decision: owner_admin and super_admin only. A later date makes expired goods sellable.
    _p(
        "stock:batch_correct",
        "Correct batch numbers and dates",
        "ব্যাচ সংশোধন",
        sensitive=True,
    ),
    _p("stock:negative_allow", "Allow negative stock", sensitive=True),
    _p("opening:import", "Import opening balances", sensitive=True),
    # Manufacturing (hidden module)
    _p("boms:read", "View BOMs"),
    _p("boms:write", "Edit BOMs"),
    _p("manufacturing:execute", "Run manufacturing"),
    _p("assembly:execute", "Run assembly"),
    _p("disassembly:execute", "Run disassembly"),
    # Shipments (hidden module)
    _p("recipients:write", "Manage recipients and customers", "গ্রাহক"),
    _p("shipments:read", "View shipments"),
    _p("shipments:prepare", "Prepare shipments"),
    _p("shipments:confirm", "Confirm shipments"),
    _p("shipments:dispatch", "Dispatch shipments"),
    _p("shipments:tracking", "Update shipment tracking"),
    _p("shipments:cancel", "Cancel shipments"),
    _p("shipments:return", "Record shipment returns"),
    _p("shipments:release", "Release shipments"),
    # Purchasing / payables
    _p("purchase_orders:read", "View purchase orders", "ক্রয় আদেশ দেখা"),
    _p("purchase_orders:write", "Create and edit purchase orders", "ক্রয় আদেশ"),
    _p("purchase_orders:advance", "Pay purchase order advances"),
    _p("purchase_orders:receive", "Receive purchase orders", "মাল গ্রহণ"),
    _p("purchase_orders:over_receive", "Over-receive purchase orders", sensitive=True),
    _p("purchasing:approve", "Approve purchases", sensitive=True),
    _p("purchasing:requisition", "Raise purchase requisitions"),
    _p("payables:read", "View vendor bills and payments", "দেনা দেখা"),
    _p("payables:write", "Create vendor bills and payments", "দেনা"),
    _p("payables:post", "Post vendor bills and payments", sensitive=True),
    _p("payables:override_discrepancy", "Override bill discrepancies", sensitive=True),
    _p("expenses:read", "View expenses", "খরচ দেখা"),
    _p("expenses:write", "Record expenses", "খরচ"),
    _p("expenses:approve", "Approve expenses", sensitive=True),
    _p("purchase_returns:write", "Record purchase returns", "ক্রয় ফেরত"),
    _p("cheques:manage", "Manage cheques", "চেক"),
    _p("principal_orders:write", "Principal orders"),
    # Sales / POS
    _p("sales:read", "View sales", "বিক্রয় দেখা"),
    _p("sales:write", "Create sales documents", "বিক্রয়"),
    _p("sales:post", "Post sales invoices", "বিক্রয় পোস্ট"),
    _p("sales:print", "Print bills of any day again", "পুরনো বিল প্রিন্ট"),
    _p("sales:cancel", "Cancel a bill of today at the counter", sensitive=True),
    _p("sales:override_credit_limit", "Override credit limit", sensitive=True),
    _p("sales:price_override", "Override selling price", sensitive=True),
    _p("sales:discount_override", "Override discount limit", sensitive=True),
    _p("sales:min_price_override", "Sell below minimum price", sensitive=True),
    _p("sales_returns:write", "Record sales returns", "বিক্রয় ফেরত"),
    _p("sales:return_late", "Take goods back after the last day for returns", sensitive=True),
    _p("wholesale:write", "Wholesale sales", "পাইকারি"),
    _p("pos:sell", "Sell at POS", "পিওএস বিক্রয়"),
    _p(
        "pos:approve",
        "Approve discounts, due bills and returns at the counter",
        "অনুমোদন",
        sensitive=True,
    ),
    _p("pos:hold", "Hold POS bills", "বিল হোল্ড"),
    _p("pos:return", "Take goods back at the counter", "কাউন্টারে ফেরত"),
    _p("pos:open_drawer", "Open cash drawer", "ড্রয়ার খোলা", sensitive=True),
    _p("pos:close_drawer", "Close cash drawer", "ড্রয়ার বন্ধ"),
    _p("pos:day_close", "Day close", "দিন সমাপ্তি", sensitive=True),
    _p("documents:read", "View attached documents", "ডকুমেন্ট"),
    # Accounting
    _p("accounting:read", "View accounting", "হিসাব দেখা"),
    _p("accounting:write", "Draft journals and accounting setup", "হিসাব"),
    _p("accounting:post", "Post and reverse journals", sensitive=True),
    _p("accounting:journal_manual", "Manual journal entries", sensitive=True),
    _p("accounting:close_period", "Close accounting periods", sensitive=True),
    _p("accounting:reopen_period", "Reopen accounting periods", sensitive=True),
    _p("banking:read", "View banking", "ব্যাংক দেখা"),
    _p("banking:write", "Record bank transactions", "ব্যাংক"),
    _p("banking:reconcile", "Reconcile bank statements", sensitive=True),
    _p("recurring:read", "View recurring templates"),
    _p("recurring:write", "Manage recurring templates"),
    _p("fixed_assets:read", "View fixed assets", "স্থায়ী সম্পদ"),
    _p("fixed_assets:write", "Manage fixed assets"),
    _p("fixed_assets:depreciate", "Run depreciation", sensitive=True),
    _p("reports:read", "View reports", "রিপোর্ট"),
)

PERMISSION_CATALOG: dict[str, PermissionDef] = {f"{d.module}:{d.action}": d for d in _DEFS}
ALL_PERMISSIONS: frozenset[str] = frozenset(PERMISSION_CATALOG)

COSTS_READ = "costs:read"

# Permissions whose screens / payloads carry vendor purchase prices or amounts derived from
# them (bill lines and totals, discrepancy notes, supplier-invoice attachments, purchase-return
# cost = WAC, AP aging, purchases by vendor, recurring bill templates, PO advance caps). Their
# outputs are NOT field-redacted: a role may only hold them together with ``costs:read``
# (enforced by ``role_service`` on create / update; see ``cost_redaction`` docstring).
COST_BEARING_PERMISSIONS: frozenset[str] = frozenset(
    {
        "payables:read",
        "payables:write",
        "payables:post",
        "payables:override_discrepancy",
        "purchase_returns:write",
        "purchase_orders:advance",
        "recurring:read",
        "recurring:write",
        # phase 34: price lists show minimum prices
        "prices:write",
        "prices:manage",
        "promotions:manage",  # phase 46: lists products below their minimum price
    }
)


def cost_bearing_without_costs(codes: set[str] | frozenset[str]) -> list[str]:
    """Cost-bearing codes in ``codes`` when ``costs:read`` is missing (else empty)."""
    if COSTS_READ in codes:
        return []
    return sorted(codes & COST_BEARING_PERMISSIONS)

# ----------------------------------------------------------------------------- system roles

SUPER_ADMIN = "super_admin"
OWNER_ADMIN = "owner_admin"
BRANCH_MANAGER = "branch_manager"
CASHIER = "cashier"
WAREHOUSE_KEEPER = "warehouse_keeper"
ACCOUNTANT = "accountant"
VIEWER = "viewer"

# Codes only the super admin holds by default (owner_admin gets everything else).
SUPER_ADMIN_ONLY: frozenset[str] = frozenset(
    {
        "sales:min_price_override",
        "stock:negative_allow",
        "accounting:reopen_period",
        "roles:manage",
    }
)

_VIEWER = frozenset(
    {
        "branches:read",
        "items:read",
        "inventory:read",
        "movements:read",
        "boms:read",
        "reports:read",
        "shipments:read",
        "purchase_orders:read",
        # payables:read removed in phase 29: vendor bills carry purchase cost (no costs:read)
        "expenses:read",
        "sales:read",
        "documents:read",
    }
)

_CASHIER = frozenset(
    {
        "branches:read",
        "items:read",
        "inventory:read",
        "stock:receive",
        "stock:transfer",
        "movements:read",
        "boms:read",
        "manufacturing:execute",
        "assembly:execute",
        "barcodes:scan",
        # No barcodes:write (owner decision, phase 35): a swapped code sells at a wrong price.
        "shipments:read",
        "shipments:prepare",
        "shipments:tracking",
        "purchase_orders:read",
        "purchase_orders:receive",
        "sales:read",
        "documents:read",
        "sales:write",
        "pos:sell",  # phase 42: the counter only; other invoices still need sales:post
        "pos:hold",  # phase 44
        "pos:return",  # phase 45: each one with the approval of a manager
        "promotions:read",  # phase 46
        "pos:open_drawer",  # phase 41: the own drawer
        "pos:close_drawer",
    }
)

_BRANCH_MANAGER = frozenset(
    {
        "branches:read",
        "items:read",
        "items:write",
        "categories:write",
        "locations:write",
        "inventory:read",
        "costs:read",  # phase 28 (owner decision): branch managers see cost prices
        "prices:write",  # phase 34: prices of their own branch only
        "stock:receive",
        "stock:transfer",
        "stock:transfer_shortfall",
        "stock:adjust_request",
        "stock:batches",  # phase 37: move quantity between batches of their own branch
        "stock:count",
        "stock:count_approve",  # phase 39 (owner decision): counts of their own branch
        "movements:read",
        "boms:read",
        "boms:write",
        "manufacturing:execute",
        "assembly:execute",
        "disassembly:execute",
        "barcodes:scan",
        "barcodes:write",
        "labels:reprint",
        "reports:read",
        "recipients:write",
        "shipments:read",
        "shipments:prepare",
        "shipments:confirm",
        "shipments:dispatch",
        "shipments:tracking",
        "shipments:cancel",
        "shipments:return",
        "shipments:release",
        "purchase_orders:read",
        "purchase_orders:write",
        "purchase_orders:advance",
        "purchase_orders:receive",
        "purchase_orders:over_receive",
        "payables:read",
        "payables:write",
        "expenses:read",
        "purchase_returns:write",
        "sales:read",
        "documents:read",
        "sales:write",
        "sales_returns:write",
        "accounting:read",
        "banking:read",
        "recurring:read",
        "fixed_assets:read",
        "pos:sell",  # phase 42
        "pos:hold",  # phase 44
        "pos:return",  # phase 45
        "promotions:read",  # phase 46
        "sales:cancel",  # phase 45 (owner decision): bills of the same day
        "sales:print",  # phase 47 (owner decision); cashiers print bills of today (pos:sell)
        "pos:approve",  # phase 42: up to the discount limits of the role
        "pos:open_drawer",
        "pos:close_drawer",
        "pos:day_close",  # phase 41: every drawer and the day close of their own branch
        "counters:manage",
    }
)

_WAREHOUSE_KEEPER = frozenset(
    {
        "branches:read",
        "items:read",
        "inventory:read",
        "movements:read",
        "stock:receive",
        "stock:transfer",
        "stock:adjust_request",
        "stock:count",
        "barcodes:scan",
        "barcodes:write",
        "labels:reprint",
        "purchase_orders:read",
        "purchase_orders:receive",
        "documents:read",
    }
)

_ACCOUNTANT = frozenset(
    {
        "branches:read",
        "items:read",
        "inventory:read",
        "movements:read",
        "costs:read",
        "reports:read",
        "documents:read",
        "purchase_orders:read",
        "sales:read",
        "accounting:read",
        "accounting:write",
        "accounting:post",
        "accounting:journal_manual",
        "accounting:close_period",
        "payables:read",
        "payables:write",
        "payables:post",
        "payables:override_discrepancy",
        "expenses:read",
        "expenses:write",
        "expenses:approve",
        "purchase_returns:write",
        "cheques:manage",
        "banking:read",
        "banking:write",
        "banking:reconcile",
        "recurring:read",
        "recurring:write",
        "fixed_assets:read",
        "fixed_assets:write",
        "fixed_assets:depreciate",
    }
)


@dataclass(frozen=True)
class SystemRoleSeed:
    code: str
    name: str
    name_bn: str
    description: str
    data_scope: RoleDataScope
    permissions: frozenset[str]
    # Used only when the role is first created; admins may change it afterwards.
    single_active_session: bool = False
    # Discount at the counter without approval, per line and for the whole bill. None = no limit.
    max_discount_pct: Decimal | None = None


SYSTEM_ROLES: tuple[SystemRoleSeed, ...] = (
    SystemRoleSeed(
        SUPER_ADMIN,
        "Super Admin",
        "সুপার অ্যাডমিন",
        "Full access to every permission; cannot be edited.",
        RoleDataScope.ALL,
        ALL_PERMISSIONS,
    ),
    SystemRoleSeed(
        OWNER_ADMIN,
        "Owner / Admin",
        "মালিক / অ্যাডমিন",
        "Business owner: everything except the super-admin-only controls.",
        RoleDataScope.ALL,
        ALL_PERMISSIONS - SUPER_ADMIN_ONLY,
    ),
    SystemRoleSeed(
        BRANCH_MANAGER,
        "Branch Manager",
        "শাখা ব্যবস্থাপক",
        "Runs a branch: stock, purchasing and sales.",
        RoleDataScope.ASSIGNED,
        _BRANCH_MANAGER,
        max_discount_pct=Decimal("15"),
    ),
    SystemRoleSeed(
        CASHIER,
        "Cashier",
        "ক্যাশিয়ার",
        "Front-desk sales and basic stock work.",
        RoleDataScope.ASSIGNED,
        _CASHIER,
        single_active_session=True,
        max_discount_pct=Decimal("5"),
    ),
    SystemRoleSeed(
        WAREHOUSE_KEEPER,
        "Warehouse Keeper",
        "গুদাম রক্ষক",
        "Receives, transfers and counts stock.",
        RoleDataScope.ASSIGNED,
        _WAREHOUSE_KEEPER,
    ),
    SystemRoleSeed(
        ACCOUNTANT,
        "Accountant",
        "হিসাবরক্ষক",
        "Accounting, payables, banking, fixed assets and reports.",
        RoleDataScope.ASSIGNED,
        _ACCOUNTANT,
    ),
    SystemRoleSeed(
        VIEWER,
        "Viewer",
        "দর্শক",
        "Read-only access.",
        RoleDataScope.ASSIGNED,
        _VIEWER,
    ),
)

SYSTEM_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {r.code: r.permissions for r in SYSTEM_ROLES}

# Pre-phase-27 string roles -> system role codes (migration backfill and test helpers).
LEGACY_ROLE_MAP: dict[str, str] = {
    UserRole.ADMIN.value: SUPER_ADMIN,
    UserRole.INVENTORY_MANAGER.value: BRANCH_MANAGER,
    UserRole.OPERATOR.value: CASHIER,
    UserRole.VIEWER.value: VIEWER,
}


class PermissionHolder(Protocol):
    """Anything exposing an effective permission set (a ``User`` or a ``Role``)."""

    @property
    def effective_permissions(self) -> frozenset[str]: ...


def has_permission(holder: PermissionHolder | None, permission: str) -> bool:
    """Return True if the holder (user or role) effectively grants ``permission``."""
    if holder is None:
        return False
    return permission in holder.effective_permissions


def unknown_permissions(codes: set[str] | frozenset[str]) -> list[str]:
    return sorted(c for c in codes if c not in PERMISSION_CATALOG)
