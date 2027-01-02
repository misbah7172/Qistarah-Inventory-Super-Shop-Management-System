import {
  Armchair,
  ArrowLeftRight,
  BarChart3,
  BadgePercent,
  Banknote,
  BookOpen,
  Boxes,
  Building2,
  Calculator,
  CalendarCheck,
  CalendarX2,
  ChevronDown,
  ClipboardCheck,
  ClipboardList,
  CornerDownLeft,
  Cpu,
  Factory,
  FileBarChart,
  FileSpreadsheet,
  FileText,
  FolderTree,
  GitBranch,
  Landmark,
  LayoutDashboard,
  NotebookText,
  Package,
  QrCode,
  Receipt,
  ReceiptText,
  Repeat,
  Settings,
  ShieldCheck,
  ShoppingBag,
  ShoppingCart,
  SlidersHorizontal,
  Smartphone,
  Store,
  Tags,
  Truck,
  Undo2,
  UserCheck,
  Users,
  Wallet,
} from "lucide-react";
import { useEffect, useState } from "react";
import { NavLink, useLocation } from "react-router-dom";

import { useAuth } from "@/features/auth/useAuth";
import { isHiddenModulePath } from "@/lib/modules";
import { cn } from "@/lib/utils";

type Icon = React.ComponentType<{ className?: string }>;

interface NavItem {
  to: string;
  label: string;
  icon: Icon;
  permissions?: string[];
  /** Shown greyed out and not clickable. */
  disabled?: boolean;
}

interface NavGroup {
  id: string;
  label: string;
  icon: Icon;
  items: NavItem[];
}

const TOP_ITEMS: NavItem[] = [{ to: "/", label: "Dashboard", icon: LayoutDashboard }];

const NAV_GROUPS: NavGroup[] = [
  {
    id: "inventory",
    label: "Inventory",
    icon: Package,
    items: [
      { to: "/inventory", label: "Inventory", icon: Package },
      { to: "/components", label: "Components", icon: Cpu },
      { to: "/modules", label: "Modules", icon: Boxes },
      { to: "/devices", label: "Finished Goods", icon: Smartphone },
      { to: "/scanner", label: "Barcode Scanner", icon: QrCode },
      {
        to: "/transfers",
        label: "Stock Transfers",
        icon: Repeat,
        permissions: ["inventory:read"],
      },
      {
        to: "/stock-adjustments",
        label: "Stock Adjustments",
        icon: SlidersHorizontal,
        permissions: ["stock:adjust_request", "stock:adjust"],
      },
      {
        to: "/stock-counts",
        label: "Stock Take",
        icon: ClipboardList,
        permissions: ["stock:count", "stock:count_approve"],
      },
      {
        to: "/expiry-dates",
        label: "Expiry Dates",
        icon: CalendarX2,
        permissions: ["inventory:read"],
      },
      { to: "/movements", label: "Stock Movements", icon: ArrowLeftRight },
    ],
  },
  {
    id: "manufacturing",
    label: "Manufacturing",
    icon: Factory,
    items: [
      { to: "/boms", label: "BOM / Composition", icon: GitBranch },
      { to: "/manufacturing", label: "Manufacturing", icon: Factory },
    ],
  },
  {
    id: "purchasing",
    label: "Purchasing",
    icon: ShoppingCart,
    items: [
      { to: "/purchase-orders", label: "Purchase Orders", icon: ShoppingCart },
      { to: "/vendors", label: "Vendors", icon: Building2, permissions: ["payables:read"] },
      { to: "/bills", label: "Bills & Payables", icon: Receipt, permissions: ["payables:read"] },
      { to: "/expenses", label: "Expenses", icon: Banknote, permissions: ["expenses:read"] },
      {
        to: "/purchase-returns",
        label: "Purchase Returns",
        icon: Undo2,
        permissions: ["payables:read"],
      },
    ],
  },
  {
    id: "sales",
    label: "Sales",
    icon: ShoppingBag,
    items: [
      { to: "/customers", label: "Customers", icon: UserCheck, permissions: ["sales:read"] },
      { to: "/prices", label: "Price List", icon: Tags, permissions: ["items:read"] },
      {
        to: "/promotions",
        label: "Offers",
        icon: BadgePercent,
        permissions: ["promotions:read"],
      },
      {
        to: "/quick-sale",
        label: "Quick Sale",
        icon: ShoppingBag,
        permissions: ["pos:sell", "sales:post"],
      },
      {
        to: "/cash-drawer",
        label: "Cash Drawer",
        icon: Wallet,
        permissions: ["pos:open_drawer"],
      },
      {
        to: "/day-close",
        label: "Day Close",
        icon: CalendarCheck,
        permissions: ["pos:day_close"],
      },
      { to: "/quotations", label: "Quotations", icon: FileText, permissions: ["sales:read"] },
      { to: "/invoices", label: "Sales Invoices", icon: ReceiptText, permissions: ["sales:read"] },
      {
        to: "/sales-returns",
        label: "Sales Returns",
        icon: CornerDownLeft,
        permissions: ["sales:read"],
      },
    ],
  },
  {
    id: "shipping",
    label: "Shipping",
    icon: Truck,
    items: [
      { to: "/shipments", label: "Shipments", icon: Truck, disabled: true },
      { to: "/recipients", label: "Recipients", icon: Users },
    ],
  },
  {
    id: "accounting",
    label: "Accounting",
    icon: BookOpen,
    items: [
      {
        to: "/accounting",
        label: "Accounting & GL",
        icon: BookOpen,
        permissions: ["accounting:read"],
      },
      {
        to: "/cash-book",
        label: "Cash & Bank Book",
        icon: NotebookText,
        permissions: ["banking:read"],
      },
      {
        to: "/banking",
        label: "Bank Transactions",
        icon: Landmark,
        permissions: ["banking:read"],
      },
      {
        to: "/reconcile",
        label: "Reconcile",
        icon: ClipboardCheck,
        permissions: ["banking:read"],
      },
      {
        to: "/recurring",
        label: "Recurring Transactions",
        icon: Repeat,
        permissions: ["recurring:read"],
      },
      {
        to: "/fixed-assets",
        label: "Fixed Assets",
        icon: Armchair,
        permissions: ["fixed_assets:read"],
      },
    ],
  },
  {
    id: "reports",
    label: "Reports",
    icon: BarChart3,
    items: [
      {
        to: "/financial-reports",
        label: "Financial Reports",
        icon: FileBarChart,
        permissions: ["accounting:read", "sales:read", "payables:read"],
      },
      { to: "/reports", label: "Reports", icon: BarChart3 },
      {
        to: "/documents",
        label: "Documents",
        icon: FolderTree,
        permissions: ["documents:read"],
      },
    ],
  },
  {
    id: "admin",
    label: "Administration",
    icon: Settings,
    items: [
      {
        to: "/opening-setup",
        label: "Opening Setup",
        icon: FileSpreadsheet,
        permissions: ["opening:import"],
      },
      {
        to: "/counters",
        label: "Counters & Payments",
        icon: Calculator,
        permissions: ["counters:manage", "payment_modes:manage"],
      },
      { to: "/branches", label: "Branches", icon: Store, permissions: ["branches:manage"] },
      { to: "/roles", label: "Roles", icon: ShieldCheck, permissions: ["roles:manage"] },
      { to: "/settings", label: "Users & Settings", icon: Settings },
    ],
  },
];

const STORAGE_KEY = "qistarah.sidebar.openGroups";

function isItemActive(item: NavItem, pathname: string): boolean {
  if (item.to === "/") return pathname === "/";
  return pathname === item.to || pathname.startsWith(`${item.to}/`);
}

function loadOpenGroups(): Set<string> {
  try {
    const raw = window.localStorage.getItem(STORAGE_KEY);
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return new Set(Array.isArray(parsed) ? parsed.filter((v) => typeof v === "string") : []);
  } catch {
    return new Set();
  }
}

function NavEntry({ item, nested, onNavigate }: {
  item: NavItem;
  nested?: boolean;
  onNavigate?: () => void;
}) {
  const Icon = item.icon;
  const base = cn(
    "flex items-center gap-2.5 rounded-md py-2 text-sm font-medium transition-colors",
    nested ? "pl-9 pr-3" : "px-3"
  );
  if (item.disabled) {
    return (
      <span
        aria-disabled="true"
        title={`${item.label} is disabled`}
        className={cn(base, "cursor-not-allowed text-muted-foreground opacity-40")}
      >
        {!nested && <Icon className="h-4 w-4 shrink-0" />}
        <span>{item.label}</span>
      </span>
    );
  }
  return (
    <NavLink
      to={item.to}
      end={item.to === "/"}
      onClick={onNavigate}
      className={({ isActive }) =>
        cn(
          base,
          isActive
            ? "bg-primary/10 text-primary"
            : "text-muted-foreground hover:bg-accent hover:text-foreground"
        )
      }
    >
      {!nested && <Icon className="h-4 w-4 shrink-0" />}
      <span>{item.label}</span>
    </NavLink>
  );
}

/** Sidebar navigation: Dashboard on top, everything else in collapsible categories. */
export function SidebarNav({ onNavigate }: { onNavigate?: () => void }) {
  const { hasPermission } = useAuth();
  const { pathname } = useLocation();
  const [openGroups, setOpenGroups] = useState<Set<string>>(loadOpenGroups);

  const canSee = (item: NavItem) =>
    !isHiddenModulePath(item.to) &&
    (!item.permissions || item.permissions.some((perm) => hasPermission(perm)));
  const groups = NAV_GROUPS.map((g) => ({ ...g, items: g.items.filter(canSee) })).filter(
    (g) => g.items.length > 0
  );
  const activeGroupId = groups.find((g) => g.items.some((i) => isItemActive(i, pathname)))?.id;

  // Make sure the category holding the current page is expanded.
  useEffect(() => {
    if (activeGroupId) {
      setOpenGroups((prev) => (prev.has(activeGroupId) ? prev : new Set(prev).add(activeGroupId)));
    }
  }, [activeGroupId]);

  useEffect(() => {
    try {
      window.localStorage.setItem(STORAGE_KEY, JSON.stringify([...openGroups]));
    } catch {
      // Storage unavailable (private mode): the open state just isn't remembered.
    }
  }, [openGroups]);

  const toggle = (id: string) =>
    setOpenGroups((prev) => {
      const next = new Set(prev);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });

  return (
    <>
      {TOP_ITEMS.filter(canSee).map((item) => (
        <NavEntry key={item.to} item={item} onNavigate={onNavigate} />
      ))}
      {groups.map((group) => {
        const GroupIcon = group.icon;
        const isOpen = openGroups.has(group.id);
        const hasActive = group.id === activeGroupId;
        return (
          <div key={group.id}>
            <button
              type="button"
              onClick={() => toggle(group.id)}
              aria-expanded={isOpen}
              aria-controls={`nav-group-${group.id}`}
              className={cn(
                "flex w-full items-center gap-2.5 rounded-md px-3 py-2 text-sm font-medium transition-colors hover:bg-accent hover:text-foreground",
                hasActive && !isOpen ? "text-primary" : "text-muted-foreground"
              )}
            >
              <GroupIcon className="h-4 w-4 shrink-0" />
              <span className="flex-1 text-left">{group.label}</span>
              <ChevronDown
                className={cn("h-4 w-4 shrink-0 transition-transform", isOpen ? "" : "-rotate-90")}
              />
            </button>
            {isOpen && (
              <div id={`nav-group-${group.id}`} className="mt-0.5 space-y-0.5">
                {group.items.map((item) => (
                  <NavEntry key={item.to} item={item} nested onNavigate={onNavigate} />
                ))}
              </div>
            )}
          </div>
        );
      })}
    </>
  );
}
