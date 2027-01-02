import {
  createBrowserRouter,
  Navigate,
  type RouteObject,
} from "react-router-dom";

import { AppShell } from "@/components/layout/AppShell";
import { AccountingPage } from "@/features/accounting/AccountingPage";
import { OpeningSetupPage } from "@/features/accounting/OpeningSetupPage";
import { ChangePasswordPage } from "@/features/auth/ChangePasswordPage";
import { LoginPage } from "@/features/auth/LoginPage";
import { BankingPage } from "@/features/banking/BankingPage";
import { CashBookPage } from "@/features/cash-book/CashBookPage";
import { ReconcilePage } from "@/features/banking/ReconcilePage";
import { ProtectedRoute } from "@/features/auth/useAuth";
import { BomsPage } from "@/features/boms/BomsPage";
import { BranchesPage } from "@/features/branches/BranchesPage";
import { DashboardPage } from "@/features/inventory/DashboardPage";
import { ExpiryDatesPage } from "@/features/inventory/ExpiryDatesPage";
import { StockTransfersPage } from "@/features/inventory/StockTransfersPage";
import { ComponentsPage } from "@/features/items/ComponentsPage";
import { DevicesPage } from "@/features/items/DevicesPage";
import { ItemDetailPage } from "@/features/items/ItemDetailPage";
import { ItemsCataloguePage } from "@/features/items/ItemsCataloguePage";
import { ModulesPage } from "@/features/items/ModulesPage";
import { SerialDetailPage } from "@/features/items/SerialDetailPage";
import { StockAdjustmentsPage } from "@/features/items/StockAdjustmentsPage";
import { ManufacturingPage } from "@/features/manufacturing/ManufacturingPage";
import { MovementsPage } from "@/features/movements/MovementsPage";
import { ExpensesPage } from "@/features/payables/ExpensesPage";
import { PurchaseReturnsPage } from "@/features/payables/PurchaseReturnsPage";
import { VendorBillsPage } from "@/features/payables/VendorBillsPage";
import { VendorsPage } from "@/features/payables/VendorsPage";
import { CreatePurchaseOrderPage } from "@/features/purchasing/CreatePurchaseOrderPage";
import { PurchaseOrderDetailPage } from "@/features/purchasing/PurchaseOrderDetailPage";
import { PurchaseOrdersListPage } from "@/features/purchasing/PurchaseOrdersListPage";
import { CustomersPage } from "@/features/sales/CustomersPage";
import { PromotionsPage } from "@/features/promotions/PromotionsPage";
import { PricesPage } from "@/features/prices/PricesPage";
import { QuotationsPage } from "@/features/sales/QuotationsPage";
import { SalesInvoicesPage } from "@/features/sales/SalesInvoicesPage";
import { SalesReturnsPage } from "@/features/sales/SalesReturnsPage";
import { RecurringPage } from "@/features/recurring/RecurringPage";
import { FixedAssetsPage } from "@/features/fixed-assets/FixedAssetsPage";
import { FinancialReportsPage } from "@/features/reports/FinancialReportsPage";
import { DocumentsPage } from "@/features/documents/DocumentsPage";
import { QuickSalePage } from "@/features/sales/QuickSalePage";
import { ReportsPage } from "@/features/reports/ReportsPage";
import { ScannerPage } from "@/features/scanner/ScannerPage";
import { CreateShipmentPage } from "@/features/shipments/CreateShipmentPage";
import { RecipientsPage } from "@/features/shipments/RecipientsPage";
import { ShipmentDetailPage } from "@/features/shipments/ShipmentDetailPage";
import { ShipmentsListPage } from "@/features/shipments/ShipmentsListPage";
import { StockCountPage } from "@/features/stock-counts/StockCountPage";
import { StockCountsPage } from "@/features/stock-counts/StockCountsPage";
import { RolesPage } from "@/features/users/RolesPage";
import { SettingsPage } from "@/features/users/SettingsPage";
import { CashDrawerPage } from "@/features/pos/CashDrawerPage";
import { CountersPage } from "@/features/pos/CountersPage";
import { DayClosePage } from "@/features/pos/DayClosePage";
import { isHiddenModulePath } from "@/lib/modules";

/** Out-of-scope modules (see lib/modules.ts) and unknown URLs redirect to the dashboard. */
function withHiddenModulesRedirected(routes: RouteObject[]): RouteObject[] {
  const home = <Navigate to="/" replace />;
  return [
    ...routes.map((route) =>
      isHiddenModulePath(route.path) ? { ...route, element: home } : route,
    ),
    { path: "*", element: home },
  ];
}

export const router = createBrowserRouter([
  {
    path: "/login",
    element: <LoginPage />,
  },
  {
    path: "/change-password",
    element: (
      <ProtectedRoute>
        <ChangePasswordPage />
      </ProtectedRoute>
    ),
  },
  {
    path: "/",
    element: (
      <ProtectedRoute>
        <AppShell />
      </ProtectedRoute>
    ),
    children: withHiddenModulesRedirected([
      { index: true, element: <DashboardPage /> },
      {
        path: "scanner",
        element: <ScannerPage />,
      },
      {
        path: "inventory",
        element: <ItemsCataloguePage />,
      },
      {
        path: "inventory/:itemId",
        element: <ItemDetailPage />,
      },
      {
        path: "components",
        element: <ComponentsPage />,
      },
      {
        path: "modules",
        element: <ModulesPage />,
      },
      {
        path: "serials/*",
        element: <SerialDetailPage />,
      },
      {
        path: "devices",
        element: <DevicesPage />,
      },
      {
        path: "stock-adjustments",
        element: <StockAdjustmentsPage />,
      },
      {
        path: "stock-counts",
        element: <StockCountsPage />,
      },
      {
        path: "stock-counts/:countId",
        element: <StockCountPage />,
      },
      {
        path: "expiry-dates",
        element: <ExpiryDatesPage />,
      },
      {
        path: "transfers",
        element: <StockTransfersPage />,
      },
      {
        path: "boms",
        element: <BomsPage />,
      },
      {
        path: "manufacturing",
        element: <ManufacturingPage />,
      },
      {
        path: "purchase-orders",
        element: <PurchaseOrdersListPage />,
      },
      {
        path: "purchase-orders/new",
        element: <CreatePurchaseOrderPage />,
      },
      {
        path: "purchase-orders/:poId",
        element: <PurchaseOrderDetailPage />,
      },
      {
        path: "vendors",
        element: <VendorsPage />,
      },
      {
        path: "bills",
        element: <VendorBillsPage />,
      },
      {
        path: "expenses",
        element: <ExpensesPage />,
      },
      {
        path: "purchase-returns",
        element: <PurchaseReturnsPage />,
      },
      {
        path: "customers",
        element: <CustomersPage />,
      },
      {
        path: "prices",
        element: <PricesPage />,
      },
      {
        path: "promotions",
        element: <PromotionsPage />,
      },
      {
        path: "quotations",
        element: <QuotationsPage />,
      },
      {
        path: "invoices",
        element: <SalesInvoicesPage />,
      },
      {
        path: "sales-returns",
        element: <SalesReturnsPage />,
      },
      {
        path: "shipments",
        element: <ShipmentsListPage />,
      },
      {
        path: "shipments/new",
        element: <CreateShipmentPage />,
      },
      {
        path: "shipments/:shipmentId",
        element: <ShipmentDetailPage />,
      },
      {
        path: "recipients",
        element: <RecipientsPage />,
      },
      {
        path: "movements",
        element: <MovementsPage />,
      },
      {
        path: "accounting",
        element: <AccountingPage />,
      },
      {
        path: "banking",
        element: <BankingPage />,
      },
      {
        path: "cash-book",
        element: <CashBookPage />,
      },
      {
        path: "reconcile",
        element: <ReconcilePage />,
      },
      {
        path: "recurring",
        element: <RecurringPage />,
      },
      {
        path: "fixed-assets",
        element: <FixedAssetsPage />,
      },
      {
        path: "financial-reports",
        element: <FinancialReportsPage />,
      },
      {
        path: "documents",
        element: <DocumentsPage />,
      },
      {
        path: "quick-sale",
        element: <QuickSalePage />,
      },
      {
        path: "cash-drawer",
        element: <CashDrawerPage />,
      },
      {
        path: "day-close",
        element: <DayClosePage />,
      },
      {
        path: "counters",
        element: <CountersPage />,
      },
      {
        path: "opening-setup",
        element: <OpeningSetupPage />,
      },
      {
        path: "reports",
        element: <ReportsPage />,
      },
      {
        path: "branches",
        element: <BranchesPage />,
      },
      {
        path: "roles",
        element: <RolesPage />,
      },
      {
        path: "settings",
        element: <SettingsPage />,
      },
    ]),
  },
]);
