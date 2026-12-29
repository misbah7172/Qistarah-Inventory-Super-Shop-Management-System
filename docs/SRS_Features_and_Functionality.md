# Features and Functionality: Inventory and Super Shop Management System

**Source:** SRS dated 20 December 2026, prepared by Zipu (15 pages)

## Overview

A multi-branch inventory and super shop management system. The first deployment is a cookware and kitchenware retail shop. All modules are generic, so the product also serves super shops, grocery chains, wholesale depots and distribution houses.

**In scope:** point of sale, inventory, purchase and goods receiving, supplier and vendor management, wholesale credit trading, warehouse, multi-branch, quotation, shop expense, payments and accounting, reporting, sales visibility control.

**Out of scope (v1):** payroll/HR, manufacturing and BOM, e-commerce storefront, customer loyalty app, statutory VAT/Mushak filing (VAT fields are captured; filing is manual).

## 1. Users, Roles and Security Controls

- Role-based access control with per-module, per-action permissions: view, create, edit, delete, approve, print
- User-definable roles
- Users bound to one or more branches; data limited to those branches unless group scope is granted

| Default role | Data scope | Core rights |
|---|---|---|
| Super Admin | All branches and warehouses | Everything, plus masking configuration, true sales view, editing or deleting posted invoices, accounting settings |
| Admin / Owner | Assigned branches | Permitted operations and reports; sees only masked sales when masking is on |
| Branch Manager | One branch | POS, purchase, stock, expense approval, branch reports |
| Cashier / POS Operator | One branch, one counter | Sell, hold, print, collect payment; no cost price, profit report or voucher deletion |
| Store / Warehouse Keeper | Assigned warehouse | GRN, transfer, stock take, adjustment request |
| Accountant | Assigned branches | Ledgers, dues, payment entry, bank and bKash reconciliation, expenses |

**Mandatory controls**
- Masking configuration hidden from all roles except Super Admin
- Cost price and margin permissioned separately from stock quantity
- Approval required for price override, discount above limit and invoice cancellation
- Forced password change on first login, idle timeout, optional single active session, device/counter binding

## 2. Product and Inventory

### 2.1 Product catalogue
- Product master: code, name (English and Bangla), category, sub-category, brand, unit, HS/VAT code, image, status
- Multiple units with conversion factors (piece, dozen, carton, kg, set); buy by carton, sell by piece
- Variants by size, colour and material
- Per-product batch, serial and expiry tracking
  - FEFO at sale for expiry-tracked items
  - Serial capture at receipt and sale for warranty
- Price tiers: MRP/retail, wholesale, dealer, branch override
- Minimum selling price per tier to block loss-making sales
- Reorder level and quantity per product per branch, with low-stock alerts and purchase suggestions

### 2.2 Barcode handling
- Manufacturer barcodes accepted as they are, with no reprinting
- Scan at product entry to set the primary barcode
- Multiple barcodes per product (EAN/UPC, older sticker, carton code)
- Separate barcode per selling unit (a carton scan sells twelve pieces)
- Internal barcode generation and label printing for loose, repacked or unlabelled goods
- Weight-embedded barcodes from a weighing scale
- Duplicate barcodes rejected, naming the conflicting product

### 2.3 Stock control
- Real-time stock by product, batch, branch and warehouse
- No negative stock unless permitted by Super Admin
- Adjustments for damage, loss, expiry, sample and internal use, with reason code, approval and audit record
- Opening stock import from Excel/CSV with validation report
- Stock take with counting sheet, variance report and single reconciliation posting
- Weighted average costing by default; FIFO configurable per company

## 3. Point of Sale and Invoicing

### 3.1 Selling
- Barcode-driven POS with keyboard shortcuts, search by name or code, touch category grid
- Hold and recall multiple vouchers per counter, by voucher number or customer name
- Walk-in customer by default; lookup by phone; new customer creation from POS
- Return and exchange against the original invoice, with stock returned to the correct batch and credit note or refund
- A4 and 80mm thermal invoices with branch logo and VAT fields; optional copy marked "Copy"

### 3.2 Discounts
- Item-level discount (percentage or amount) on each line
- Invoice-level discount (percentage or amount), distributed proportionally across lines for costing and VAT
- Both levels allowed together and shown separately with net payable
- Maximum percentage and amount per role; excess is blocked or sent for approval
- Minimum selling price guard, overridable only by Super Admin
- Central scheme discounts: buy-one-get-one, slab, category offer, dated campaign; applied automatically
- Manual discount on top of schemes if permitted
- Every discount recorded by user; discount report by user, product and customer

## 4. Sales Visibility Control (Sales Masking)

The dashboard and selected reports show a reduced sales figure while true values are stored. Example: with a 30% hidden share, BDT 300,000 displays as BDT 210,000.

**Functions**
- Presentation layer only; invoices, stock movements, payments and ledgers are unchanged
- Ratio set as a percentage or a fixed amount per day
- Configurable scope: screens (dashboard tiles, daily sales summary, sales register, branch comparison), branches, date ranges
- Total sales, invoice count sampling and profit scaled together
- Only Super Admin can enable, change, scope, disable or switch to true view

**Safeguards**
- True values never overwritten or deleted; instant reversible toggle
- Excluded from masking: statutory and tax reports, stock ledger, supplier dues, customer dues, cash reconciliation
- Immutable log of configuration changes (user, time, old ratio, new ratio, scope), not editable by Super Admin
- Marker on masked screens, visible only to Super Admin

## 5. Purchasing and Goods Receiving

**Workflow:** requisition → purchase order → goods received note → purchase bill → payment

- Requisition from branch or warehouse, auto-filled from reorder levels and sales velocity
- Purchase order with rate, quantity, unit, delivery date, payment terms and destination
- PO statuses: draft, approved, sent, partially received, closed, cancelled
- GRN with scanned or keyed quantity, batch and expiry
- Partial receipt; short, excess and damaged quantities recorded with reason
- Approval required for rate or quantity variance
- Purchase bill from GRN, with freight, carrying cost, VAT and other landed costs apportioned by value or quantity
- Purchase return and debit note, updating stock and supplier ledger
- Direct purchase without PO, subject to permission
- Upload of supplier challan, bill and transport documents

## 6. Supplier and Vendor Management

- Master record: trade name, contacts, phone, address, TIN/BIN, bank and bKash details, credit period, credit limit, supplied categories
- Type distinction: goods supplier (posts to inventory) and service vendor (posts to expense)
- Supplier ledger with running and opening balance
- Due management with due dates, aging (0–30, 31–60, 61–90, 90+ days) and alerts
- Cash, bank or bKash payments: full, partial, advance
- Automatic or manual allocation across multiple bills
- Last three purchase rates shown before PO approval
- Performance view: on-time delivery, short-supply and return rates
- Printable and shareable supplier statement

## 7. Wholesale and Credit Trading

Separate from retail POS, with its own price tier, invoice format, approval chain and ledger.

### 7.1 Customer accounts
- Trade name, proprietor, phone, address, territory, sales representative, credit limit, credit period
- New due invoices blocked on limit breach or overdue bill; override by authorised approver, logged
- Opening due balance at go-live

### 7.2 Sales
- Cash, due or split payment in one entry
- Invoice with rate per unit and carton, trade discount, VAT, previous balance, current bill, total payable, due date
- Delivery challan with vehicle and driver details

### 7.3 Due orders with large principals (e.g. RFL)
- Register of quantity ordered, confirmed, lifted and pending, with credit period
- Separate dealer/principal ledger with scheme and incentive credits, rebates, target discounts
- Lifting schedule, pending delivery and pending payment balances

### 7.4 Collection and recovery
- Collection against one or many invoices: cash, bank, cheque, bKash
- Cheque lifecycle: received, post-dated, deposited, cleared, bounced (with bounce charge)
- Receivable aging by customer, territory and representative
- SMS due reminders; daily and weekly due list per representative
- Customer statement for a chosen period

## 8. Payments and Accounting

### 8.1 Payment methods
Split payment across cash, card, bank transfer, cheque, bKash, Nagad, Rocket, due, gift voucher and advance adjustment. Each mode posts to its own account head.

| Mode | Captured fields | Settles into |
|---|---|---|
| Cash | Amount, change | Counter cash drawer |
| Bank | Account, reference, date | Bank ledger |
| Cheque | Number, bank, date, status | Cheque-in-hand, then bank on clearing |
| bKash / MFS | Wallet, transaction ID, amount | Ledger per wallet |
| Due | Customer account, due date | Accounts receivable |

- MFS transaction ID uniqueness check
- MFS and bank reconciliation by statement import or entry, with unmatched items flagged
- MFS and card charges posted to a configurable charge account

### 8.2 Core accounting
- User-definable chart of accounts
- Automatic double-entry posting from all transactions
- Cash book, bank book, daily closing per counter and branch, variance notes
- Manual journal vouchers (Accountant and Super Admin only)
- Trial balance, income statement, balance sheet, receivables, payables, daily profit
- Financial year and period lock; reopening by Super Admin, logged

## 9. Warehouse Management

- Multiple warehouses (central, branch store, transit), each with keeper and address
- ~~Optional bin/rack/shelf location, set at GRN and shown on picking list~~ (removed by the owner, 2026-12-26)
- Branch requisition: request, approve, issue, despatch, confirm receipt
- In-transit stock between issue and confirmation
- Transfers (warehouse–warehouse, warehouse–branch, branch–branch) with challan and acknowledgement
- Warehouse-wise and consolidated stock views
- Stock take with count sheet, optional blind count and approved variance posting
- Quarantine of damaged and expired batches

## 10. Multi-Branch Management

- Single database with shared product, customer and supplier records; transactions, stock and cash held per branch
- Branch master: name, address, phone, logo, invoice prefix, VAT registration, hours
- Branch data isolation; branch selector and consolidated figures for group users
- Branch price override, with optional central price lock
- Inter-branch transfer with issue, in-transit, receive and reconciliation report
- Consolidated dashboard: sales, stock value, due, expense, profit, branch comparison
- Counters and cash drawers per branch with opening float and daily closing
- Central control of policy; local selling, receiving and expense entry

## 11. Quotations

- Retail, wholesale, corporate and institutional quotations with any price tier
- Item-level and total discounts
- Validity date, automatic expiry, revise and reissue with version history
- Approval when rate falls below configured margin
- Branded print and PDF with terms, delivery timeline, payment terms and signature
- One-step conversion to order, invoice or delivery challan
- Stock availability per line
- Quotation register, win/loss report, follow-up reminders

## 12. Shop Expenses

- Expense heads mapped to accounts (rent, utilities, salary, food, transport, packaging, maintenance, marketing and others)
- Voucher with date, head, branch, amount, payment mode, payee, receipt number and bill photo
- Recurring expenses generated for confirmation before posting
- Approval limits for high-value expenses
- Petty cash float per branch with running balance
- Reports by head, branch, period and mode; month-on-month and expense-to-sales ratio
- Direct feed into profit figures

## 13. Dashboard and Reports

**Dashboard (branch and consolidated):** today's sales, cash in hand, bank and bKash balance, receivable, payable, low-stock count, top sellers, sales trend. Only sales tiles are masked; stock, cash and due tiles never are.

| Group | Reports |
|---|---|
| Sales | Daily/periodic, item, category, brand, counter, user, hourly, returns, discounts |
| Profit | Gross and net by day, product, category, branch, invoice |
| Stock | Current stock, value, batch and expiry, slow/non-moving, reorder due, movement ledger, adjustments |
| Purchase | Purchase register, pending PO, GRN register, returns, supplier price comparison |
| Receivable | Customer due, aging, collections, cheque status, representative recovery |
| Payable | Supplier due, aging, payments, principal/dealer ledger |
| Cash and bank | Cash book, bank book, MFS register, day closing, reconciliation |
| Expense | By head and branch, recurring due, expense vs sales |
| Quotation | Register, pending follow-up, conversion rate |
| Audit | User activity, price and discount overrides, invoice edits and deletions, masking changes |

- Filters: date range, branch, warehouse, category, brand, user
- Excel and PDF export and print on all reports
- Scheduled daily summary to owner by email or SMS

## 14. Non-Functional Requirements

| Area | Requirement |
|---|---|
| Performance | Scan to line-add under 300 ms; invoice save and print under 2 s; one-year report under 10 s |
| Year-one scale | 1 branch, 3–5 warehouses, 3–5 counters |
| Scale ceiling | 100,000+ products, 50,000+ invoices/month, 20 counters per branch, 50 branches |
| Offline | POS sells during outages from local cache; auto-sync with conflict resolution by invoice number |
| Security | Hashed passwords, RBAC, optional 2FA for Super Admin, HTTPS, IP/device restriction on admin screens |
| Audit | Undeletable log of logins, price and discount overrides, invoice edits and deletions, stock adjustments, masking |
| Backup | Daily automated, off-site copy, point-in-time restore, documented restore drill |
| Localization | English and Bangla UI, Bangla invoices, BDT, Asia/Dhaka |
| Usability | Full keyboard POS, cashier training under 30 minutes, plain-language validation |
| Availability | 99.5% monthly uptime; local-network deployment option |
| Devices | Desktop browser for all modules; tablet/Android app for stock take, requisition, collection |

## 15. Technology and Integrations

- Cloud-hosted responsive web application with Android companion app
- PostgreSQL or MySQL; multi-tenant schema with branch keys
- REST API shared by all clients
- USB/Bluetooth barcode scanner, label printer
- 80mm thermal and A4 printers
- Weighing scale with embedded-weight barcodes
- SMS gateway (due reminders, invoice confirmation, OTP)
- bKash merchant API and other payment gateways
- Optional cash drawer trigger and customer display
- Excel import of opening products, stock and balances, with validation report

## 16. Delivery Phases

| Phase | Modules | Exit gate |
|---|---|---|
| 1. Core retail and dashboard | Product, barcode, stock, POS, discounts, cash/bank/bKash entry, roles, masking and its log, core reports | One branch live 14 days; stock matches count; masking verified |
| 2. Buying and payables | Supplier, requisition, PO, GRN, bill, return, ledger, aging | Landed cost and balances match manual records |
| 3. Wholesale and credit | Wholesale invoice, credit limits, due orders, collection, cheques, aging, quotation | Accountant accepts receivable statement |
| 4. Warehouse and accounts | Warehouses, transfers, stock take, expenses, full accounting, multi-branch readiness | Parallel run for one month |
| 5. Integrations | Payment gateways, SMS, offline sync, Android app, audit dashboard | Gateway receipts reconcile with statements |

## Appendix: Analysis Observations

These points are not features in the SRS. They are conflicts and gaps to resolve before development.

| # | Issue | Suggested action |
|---|---|---|
| 1 | Offline POS is relied on for outages (sections 15, 16) but delivered only in Phase 5 | Move offline sync to Phase 1, or accept the outage risk in writing |
| 2 | A local-network deployment option (section 15) conflicts with the confirmed "no local server" decision | Remove one |
| 3 | SMS is needed for Phase 3 reminders and daily summaries, but the gateway arrives in Phase 5 | Move SMS earlier |
| 4 | Offline sales can create negative stock; resolution by invoice number does not address this | Define stock conflict rules |
| 5 | Super Admin can edit or delete posted invoices, which weakens audit and ledger integrity | Use cancellation and reversal entries |
| 6 | Unmasked cash, bank and due figures may let users infer true sales | Decide which roles see these figures |
| 7 | Masking of exports, prints and scheduled summaries is not specified | Define it; prevent masked figures from being passed to partners, lenders or auditors as actual sales |
| 8 | 3–5 warehouses are expected in year one and Phase 2 delivers to warehouses, but the warehouse module is Phase 4 | Include basic warehouse setup earlier |
| 9 | "Multi-tenant schema" is stated, but no tenant management requirements are given | Confirm whether multiple companies are in scope |
