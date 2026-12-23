# Qistara Inventory --- AI Agent Build Prompt

## 1. Role and mission

Act as a senior full-stack engineer, database architect, and pragmatic
product designer. Build **Qistara Inventory**, a reliable internal
inventory management application for a company that tracks electronic
components, factory-made modules, internally manufactured custom
modules, and finished devices.

This is an operational business system, not a public SaaS product or a
demo. Prioritize:

1.  Inventory accuracy and data integrity.
2.  Fast, simple daily workflows.
3.  Clear traceability of every stock movement.
4.  Easy maintenance and deployment.
5.  A clean, responsive interface without unnecessary visual effects.

Do not add unrelated ERP features, unnecessary abstractions,
microservices, or complicated infrastructure.

## 2. Required technology stack

Use this stack unless a genuine technical blocker is found:

### Frontend

-   React
-   TypeScript with strict mode
-   Vite
-   Tailwind CSS
-   shadcn/ui
-   React Router
-   TanStack Query for server state and caching
-   React Hook Form + Zod for forms and client-side validation
-   A small amount of local component state where appropriate

### Backend

-   Python 3.12+
-   FastAPI
-   Pydantic
-   SQLAlchemy 2.x
-   Alembic migrations
-   PostgreSQL

### Barcode

-   Support USB and Bluetooth barcode scanners that behave like keyboard
    input devices.
-   Support camera-based scanning using ZXing where browser/device
    permissions allow it.
-   Generate Code 128 barcodes and QR codes.
-   Use browser-based print layouts for thermal label printers. Do not
    assume a particular printer model or proprietary SDK.
-   Barcode values must identify records; never encode changing stock
    quantities in a barcode.

### Deployment and operations

-   Docker and Docker Compose
-   Caddy as reverse proxy and HTTPS manager
-   PostgreSQL persistent volume
-   Environment variables for secrets and configuration
-   Automated database backup procedure and documented restore procedure

Keep the application as a **modular monolith**: one React frontend, one
FastAPI backend, and one PostgreSQL database. Do not introduce
Kubernetes, Redis, message brokers, or microservices unless a
demonstrated requirement makes one necessary.

## 3. Core business model

The system manages four important inventory item categories:

1.  **Individual component** --- a loose component held separately, such
    as ESP32, LoRa module, PCB, battery, display, resistor, or casing.
2.  **Factory-made module** --- a ready-made module purchased from an
    external supplier. It may contain internal components, such as an
    ESP32 already installed on a factory-made board.
3.  **Custom-made module** --- a module assembled inside the company
    using components from company inventory.
4.  **Finished device** --- a complete device assembled using individual
    components and/or modules.

Use a unified inventory item model where sensible, with a clear item
type and type-specific fields. Do not confuse an item
definition/catalogue record with its physical stock.

### Important distinction: loose versus embedded components

The application must distinguish between: - Components available
separately (loose stock). - Components already incorporated into a
company-made custom module. - Components contained inside a factory-made
module. - Components incorporated into a finished device.

Example starting inventory:

-   10 loose ESP32 components.
-   5 loose LoRa modules.
-   5 factory-made modules, each containing one ESP32.

If the company manufactures 3 custom modules, each using one loose ESP32
and one loose LoRa module, the result must be:

**ESP32** - Loose: 7 - Inside custom modules: 3 - Inside factory-made
modules: 5 - Total accounted embedded + loose: 15

**LoRa** - Loose: 2 - Inside custom modules: 3 - Total: 5

The 5 ESP32s inside factory-made modules must not be deducted from the
10 loose ESP32s. The factory module is received as its own inventory
item. Its composition is descriptive/traceability information unless the
company explicitly performs a disassembly operation.

Embedded components must never be shown as available loose stock.
Reports must clearly label loose quantity, embedded quantity, and total
accounted quantity so users do not accidentally treat embedded
components as available for another assembly.

## 4. Inventory item catalogue

Each item should support appropriate fields:

-   Internal item ID
-   Item name
-   Item code / SKU (unique)
-   Item type: component, factory module, custom module, or finished
    device
-   Description
-   Brand / manufacturer
-   Supplier (optional)
-   Model / part number (optional)
-   Unit of measure
-   Minimum stock threshold
-   Active / archived status
-   Notes
-   Created and updated timestamps

Support categories and optional attributes such as voltage, current,
frequency, interface, capacity, dimensions, and datasheet URL. Keep
attributes flexible, but do not build an overcomplicated dynamic schema.

Prevent accidental duplicate item codes. Allow search by name, SKU, part
number, category, and barcode.

## 5. Device and module definitions / bill of materials

Users must be able to define reusable assembly recipes (BOMs).

A BOM defines: - The module/device being produced. - Required child
items. - Quantity of each child item required per one output unit. -
Optional notes and revision/version. - Active/inactive status.

A custom module BOM may contain individual components and/or other
eligible modules.

A finished device BOM may contain: - Individual components. -
Factory-made modules. - Custom-made modules.

Support nested composition where needed. Prevent circular BOM
relationships. Validate that an item cannot contain itself, directly or
indirectly.

Keep BOM definitions separate from actual manufacturing records. Editing
a BOM later must not rewrite historical manufacturing consumption. Store
a snapshot of the BOM requirements used for each assembly operation.

## 6. Stock model and inventory ledger

Inventory accuracy is the highest priority.

Implement a stock movement ledger as the source of truth. Never silently
overwrite a stock quantity without recording a movement.

Every stock movement must record: - Unique movement ID - Item - Quantity
and unit - Movement type - Source and destination where relevant -
Related assembly, purchase, adjustment, return, or disassembly record -
User who performed it - Timestamp - Reason / notes - Optional scanned
barcode reference

Movement types should include: - Opening balance - Purchase /
receiving - Assembly consumption - Assembly output - Manual adjustment
increase - Manual adjustment decrease - Transfer between locations -
Return to stock - Disassembly recovery - Defective / damaged / scrapped
stock - Reversal of a previous operation

Maintain current balance records for fast reads, but ensure they are
updated transactionally with the ledger. Add reconciliation
tooling/tests to verify balances against ledger movements.

Support multiple storage locations such as warehouse, shelf, rack, or
box. Location tracking can be optional for initial setup but should be
represented cleanly in the data model.

Use decimal/numeric quantities where fractional units may be needed, but
default electronic component quantities to whole units. Validate units
and prevent invalid negative quantities.

## 7. Custom module manufacturing workflow

Create a dedicated **Manufacturing / Build Custom Module** workflow.

Example: - Output: Qistara LoRa Module V1 - BOM per module: 1 ESP32 + 1
LoRa + 1 PCB - Build quantity: 3

Before confirmation, show: - Output item and quantity. - Required
quantity for every component. - Available loose quantity. - Quantity
remaining after manufacturing. - Any shortage or validation error.

On confirmation, execute one database transaction:

1.  Lock or safely validate relevant stock balances to prevent
    concurrent overselling.
2.  Check all required loose quantities.
3.  Deduct the consumed components from loose stock.
4.  Create the custom module output stock.
5.  Create an assembly/manufacturing batch record.
6.  Record component consumption with exact quantities and item
    references.
7.  Create individual serial-number records if serialized tracking is
    enabled.
8.  Create barcode records for each serialized output unit.
9.  Record the user, timestamp, BOM revision/snapshot, and notes.
10. Commit all changes together.

If any step fails, roll back everything. Never leave partially deducted
components or partially created output stock.

### Batch and serial tracking

Support both: - Quantity-based stock for items that do not need
individual identity. - Individually serialized stock for custom modules
and finished devices.

For serialized custom modules, generate a unique serial number for every
physical module, even when multiple units are manufactured in one batch.
Example format:

`QST-CM-000001`

Use configurable prefixes by item type. Ensure uniqueness at database
level. Allow a user to configure whether a particular item is
serialized.

The manufacturing batch should link to every output serial number and
all component consumption records.

## 8. Factory-made modules

Factory-made modules are purchased and received as finished inventory
items.

Users must be able to: - Create a factory module item. - Record supplier
and manufacturer details. - Receive a quantity into stock. - Optionally
define its known internal composition for visibility and traceability. -
Scan its barcode and view the module record. - Track its own stock
separately from loose components.

Defining that a factory module contains an ESP32 must not automatically
deduct a loose ESP32 from company stock. The internal composition is
informational because the module arrived as a complete purchased item.

If the company later disassembles a factory module, require an explicit
disassembly workflow. Record the source module deduction and the
recovered component quantities and condition. Do not automatically
assume all internal parts are reusable.

## 9. Finished device assembly

Create a workflow similar to custom module manufacturing.

A finished device can use: - Loose components. - Factory-made modules. -
Custom-made modules.

When a custom module is consumed to build a device: - Deduct the custom
module from available module stock. - Preserve its serial number and
manufacturing genealogy. - Link it to the finished device serial number
when serial tracking is enabled. - Preserve visibility of the components
inside that module through the composition/genealogy relationship. - Do
not count those components as loose stock.

The device assembly must be atomic and fully traceable. Support batch
output and individual serial numbers.

## 10. Barcode and scanning system

Barcode functionality is a core feature.

### Barcode assignment

-   Each inventory item/catalogue record may have a barcode for
    identifying the item type.
-   Each serialized custom module and serialized finished device must
    have a unique barcode.
-   Support unique barcodes for individual factory modules if the
    company needs unit-level tracking.
-   Store barcode value, symbology, linked item/serial record, creation
    date, and active status.
-   Do not use a quantity as the barcode identity.
-   Do not expose sensitive data in barcode values.

### Scanning workflow

Provide a persistent, easy-to-access scan action. After scanning,
identify the item and show its details and available actions.

Support workflows: - Scan a component to view stock. - Scan a component
to receive stock. - Scan a component to issue or consume stock. - Scan a
factory module to view or receive it. - Scan a custom module to view its
serial, batch, composition, and status. - Scan a module/component during
device assembly. - Scan a finished device to view its serial and
history. - Scan unknown barcode and offer a safe item registration flow
if the user has permission.

For USB/Bluetooth keyboard-wedge scanners, provide a focused scan input
that handles scanner input ending in Enter. Avoid stealing normal
keyboard input when the scan field is not active. Include a clear
manual-entry fallback.

Camera scanning is an additional option, not a dependency. Ask for
camera permission only after the user starts camera scanning. Provide
useful error messages when camera access is unavailable.

### Barcode labels and printing

After a custom module is manufactured, allow the user to print labels
immediately.

Label should include: - Company/system name: Qistara Inventory - Module
name - Serial number - Barcode and/or QR code - Optional short item code

Support configurable label dimensions and a print preview. Start with
browser print and CSS print styles. Do not claim direct printer control
unless a supported printer integration is actually implemented.

Allow reprinting labels with permission and record reprint events if
practical. Reprinting must not create a new serial number or barcode.

## 11. Main application pages

Build a clean internal dashboard with a simple left sidebar and
responsive content area.

Required pages:

1.  **Dashboard**
    -   Total inventory item types.
    -   Loose component quantities.
    -   Custom module quantities.
    -   Factory module quantities.
    -   Finished device quantities.
    -   Low-stock alerts.
    -   Recent inventory movements.
    -   Recent manufacturing activity.
2.  **Inventory**
    -   Searchable/filterable item list.
    -   Filter by item type, category, stock status, and location.
    -   Show loose and embedded quantities separately where relevant.
    -   Item detail page with stock breakdown and movement history.
3.  **Components**
    -   Component catalogue and stock.
    -   Receiving, adjustment, and movement history.
4.  **Modules**
    -   Separate views or filters for factory-made and custom-made
        modules.
    -   Show internal composition where known.
    -   Show custom module serial numbers and manufacturing batches.
5.  **Devices**
    -   Device definitions, BOMs, stock, and serial numbers.
6.  **BOM / Composition**
    -   Create and edit module/device recipes.
    -   View nested composition.
    -   Validate circular relationships.
7.  **Manufacturing / Assembly**
    -   Build custom modules.
    -   Assemble finished devices.
    -   Preview stock requirements before confirmation.
    -   Show shortages clearly.
8.  **Barcode Scanner**
    -   USB/Bluetooth scanner input.
    -   Optional camera scanner.
    -   Scan result and permitted actions.
9.  **Stock Movements**
    -   Searchable, filterable, auditable ledger.
    -   Filter by item, movement type, user, date, and reference.
10. **Reports**
    -   Loose stock report.
    -   Embedded component report grouped by custom/factory module and
        finished device.
    -   Total accounted component report.
    -   Low-stock report.
    -   Manufacturing history.
    -   Component usage / where-used report.
    -   Serial number traceability report.
11. **Users and Settings**
    -   User management.
    -   Roles and permissions.
    -   Company details, serial prefixes, barcode settings, units, and
        stock thresholds.

## 12. Component genealogy and traceability

The system must answer questions such as: - Which components were used
to manufacture custom module `QST-CM-000023`? - Which custom modules
contain an ESP32? - Which finished device contains custom module
`QST-CM-000023`? - Which batch consumed a particular component? - What
is the current status and location of a serialized module/device?

Maintain parent-child genealogy links between manufacturing inputs and
outputs. A finished device may contain a custom module, which itself
contains components. Preserve this hierarchy instead of flattening away
the relationships.

Provide a clear item detail history showing its origin, composition,
assembly, movement, current status, and parent/child relationships where
applicable.

## 13. Disassembly, defects, and reversals

Support controlled workflows for: - Disassembling a custom module. -
Disassembling a finished device. - Recovering components after
inspection. - Marking an item defective, damaged, scrapped, or under
repair. - Reversing an incorrect assembly or stock movement.

Never automatically return every component from a disassembled item to
usable stock. The user must record recovered quantities and conditions
(usable, damaged, scrap, or unknown).

Do not delete historical manufacturing or stock records. Use reversal
movements with a reason and user attribution. Restrict sensitive actions
by role.

## 14. Users, authentication, and permissions

Implement secure login and role-based access control.

Suggested roles: - **Admin:** Full access, user management, settings,
adjustments, reversals. - **Inventory Manager:** Manage items,
receiving, stock, BOMs, manufacturing, and reports. - **Operator:**
Scan, perform permitted receiving/assembly operations, and view
inventory. - **Viewer:** Read-only access.

Enforce permissions in backend endpoints/services, not only by hiding
frontend buttons.

Security requirements: - Hash passwords using a modern password hashing
algorithm such as Argon2. - Use secure session/token handling. Prefer
secure, HttpOnly, SameSite cookies for browser authentication rather
than storing long-lived access tokens in localStorage. - Apply CSRF
protection where required by the chosen cookie/session approach. -
Validate all input on the backend. - Use parameterized ORM queries. -
Apply rate limiting to login attempts where practical. - Keep secrets
out of source control. - Log important administrative actions. - Use
HTTPS in production.

## 15. UI/UX requirements

The interface should feel like practical internal business software.

Design principles: - Minimal, clean, professional. - Fast page loads and
responsive interactions. - Clear typography and spacing. - Simple tables
with useful filters and search. - Clear stock status labels. - No
unnecessary animations, gradients, glass effects, or decorative
dashboards. - Make common actions reachable in a few clicks. - Confirm
destructive or irreversible actions. - Show clear success, warning, and
error states. - Never use color as the only indicator of stock status. -
Provide loading, empty, and error states. - Support desktop first, while
remaining usable on tablets and mobile devices.

Prioritize these daily workflows: 1. Scan and identify an item. 2. Check
available loose stock. 3. Receive components/modules. 4. Manufacture
custom modules. 5. Assemble finished devices. 6. Print labels. 7. Trace
an item and review its history.

## 16. Database and transaction requirements

Design a normalized PostgreSQL schema with proper foreign keys, indexes,
unique constraints, and check constraints.

Important constraints: - Unique item codes/SKUs. - Unique barcode
values. - Unique serial numbers. - Valid positive quantities for normal
stock movements. - No negative available stock unless an explicitly
approved adjustment policy allows it. - Prevent duplicate or conflicting
assembly submissions. - Use database transactions for every multi-record
stock operation. - Use row-level locking or another safe concurrency
strategy when consuming stock. - Store timestamps consistently in UTC
and display them in the user's local timezone. - Use soft archive for
catalogue records referenced by historical transactions.

Avoid storing only a mutable quantity without a corresponding ledger.
Current balance tables are allowed as transactional projections/caches,
but the movement ledger must make reconciliation possible.

Use idempotency keys or another reliable duplicate-submission protection
for manufacturing and assembly requests. A double click, browser retry,
or network retry must not manufacture the same batch twice.

## 17. Testing requirements

Write automated tests, especially for inventory correctness.

At minimum test:

### Stock and manufacturing

-   Receiving increases loose stock.
-   Manufacturing deducts the correct component quantities.
-   Manufacturing creates the correct output quantity.
-   Insufficient stock blocks the entire operation.
-   A failed operation leaves all balances unchanged.
-   Concurrent assembly requests cannot consume the same stock twice.
-   A duplicate request cannot create duplicate manufacturing output.
-   BOM changes do not alter historical consumption records.

### Composition

-   Custom module embedded components are not counted as loose stock.
-   Factory module composition is informational on receipt.
-   A custom module used in a finished device remains traceable through
    genealogy.
-   Nested compositions display correct relationships.
-   Circular BOMs are rejected.

### Barcode

-   Barcode resolves to the correct item or serial record.
-   Unknown barcode is handled safely.
-   Reprinting does not create a new serial.
-   Duplicate barcode values are rejected.

### Permissions

-   Viewer cannot modify stock.
-   Operator cannot access admin-only actions.
-   Backend rejects unauthorized requests even if the frontend is
    bypassed.

### Reconciliation

-   Ledger-derived balances match stored balances.
-   Reversal operations restore the correct stock and preserve history.

Use realistic test fixtures, not fake hardcoded dashboard data in
production.

## 18. Performance and reliability

-   Use pagination for large tables.
-   Add indexes for SKU, item name, barcode, serial number, movement
    date, and foreign keys.
-   Avoid N+1 database queries.
-   Use TanStack Query sensibly; invalidate affected queries after stock
    operations.
-   Keep API responses predictable and typed.
-   Use database transactions for critical operations.
-   Add structured backend logging.
-   Provide health-check endpoints.
-   Configure database backups and document restore testing.
-   Do not optimize prematurely or introduce extra infrastructure
    without evidence.

## 19. API design

Organize FastAPI routes by domain, for example: - `/api/auth` -
`/api/items` - `/api/inventory` - `/api/locations` - `/api/boms` -
`/api/manufacturing` - `/api/assemblies` - `/api/barcodes` -
`/api/serials` - `/api/movements` - `/api/reports` - `/api/users` -
`/api/settings`

Use clear request and response schemas. Return useful validation errors.
Keep business rules in service/domain modules rather than putting all
logic inside route handlers.

## 20. Suggested project structure

``` text
qistara-inventory/
├── frontend/
│   ├── src/
│   │   ├── app/
│   │   ├── components/
│   │   ├── features/
│   │   │   ├── inventory/
│   │   │   ├── items/
│   │   │   ├── boms/
│   │   │   ├── manufacturing/
│   │   │   ├── assemblies/
│   │   │   ├── scanner/
│   │   │   ├── movements/
│   │   │   ├── reports/
│   │   │   └── users/
│   │   ├── lib/
│   │   ├── hooks/
│   │   ├── routes/
│   │   └── types/
│   └── ...
├── backend/
│   ├── app/
│   │   ├── api/
│   │   ├── core/
│   │   ├── models/
│   │   ├── schemas/
│   │   ├── services/
│   │   ├── repositories/
│   │   ├── domain/
│   │   └── reports/
│   ├── alembic/
│   ├── tests/
│   └── ...
├── deploy/
│   ├── Caddyfile
│   └── backup/
├── docker-compose.yml
├── .env.example
├── .gitignore
└── README.md
```

Adjust the structure if a simpler organization is justified, but
preserve separation between API routes, business logic, database models,
and frontend features.

## 21. Development approach --- follow this sequence

Do not attempt to generate the entire application in one giant step.
Work in phases, keeping the application runnable at each phase.

### Phase 1 --- Foundation

-   Inspect the repository and existing environment before changing
    anything.
-   Initialize frontend and backend.
-   Configure PostgreSQL, Docker Compose, environment variables, and
    health checks.
-   Set up migrations, linting, formatting, and tests.
-   Create the initial application shell and navigation.

**Checkpoint:** Both frontend and backend run, database connects, and
migrations work.

### Phase 2 --- Data model and inventory core

-   Implement item catalogue, categories, locations, users, balances,
    and stock movement ledger.
-   Add receiving and controlled adjustment workflows.
-   Add item search and item detail pages.

**Checkpoint:** Receiving stock creates correct ledger entries and
balances.

### Phase 3 --- BOM and composition

-   Implement BOM creation and versioning.
-   Add composition views and nested composition validation.
-   Add circular dependency protection.
-   Add loose versus embedded stock reporting.

**Checkpoint:** The example inventory in this prompt produces the
expected loose and embedded quantities.

### Phase 4 --- Custom module manufacturing

-   Implement manufacturing preview.
-   Implement atomic component consumption and module output.
-   Add batches, serial numbers, genealogy, and idempotency.
-   Add manufacturing history.

**Checkpoint:** Manufacturing 3 modules consumes exactly the specified
components and creates exactly 3 traceable outputs.

### Phase 5 --- Factory modules and device assembly

-   Implement factory module receiving and optional informational
    composition.
-   Implement finished device BOMs and assembly.
-   Preserve nested genealogy when custom modules are used in devices.

**Checkpoint:** Device assembly does not incorrectly make embedded
components available as loose stock.

### Phase 6 --- Barcode workflows

-   Implement barcode generation and lookup.
-   Implement keyboard-wedge scanner support.
-   Add camera scanning as an optional path.
-   Add print preview and label printing.
-   Add scan-to-view and scan-to-operation workflows with permission
    checks.

**Checkpoint:** A printed custom module label resolves to the correct
serial record and history.

### Phase 7 --- Reports, permissions, and hardening

-   Implement reports and role permissions.
-   Add reconciliation checks and tests.
-   Add audit logging, error handling, backup/restore documentation, and
    deployment configuration.
-   Review security and performance.

**Checkpoint:** Critical inventory tests pass and deployment/restore
procedures are documented.

## 22. Agent working rules

Follow these rules throughout implementation:

1.  First inspect the existing repository, installed tools, runtime, and
    project conventions. Do not overwrite existing work without
    understanding it.
2.  Before coding, produce a concise implementation plan, proposed
    schema, and list of assumptions.
3.  If a business rule is ambiguous and could affect inventory
    correctness, ask one focused question before implementing it. Do not
    invent stock behavior.
4.  Build in small, verifiable phases. Do not skip checkpoints.
5.  After each phase, run relevant tests, type checks, linting, and
    migrations.
6.  Report what changed, commands run, test results, and any known
    limitations.
7.  Do not claim a feature works unless it has been implemented and
    verified.
8.  Do not use mock data as real production inventory. Seed data must be
    clearly marked as development-only.
9.  Do not silently delete stock history or alter historical records.
10. Do not use floating-point arithmetic for stock quantities. Use
    appropriate decimal/integer database types.
11. Keep business logic in backend services and enforce all critical
    rules on the server.
12. Use database transactions for all operations that change more than
    one inventory record.
13. Add tests before or alongside critical inventory logic.
14. Keep dependencies minimal and explain any new dependency.
15. Update the README and `.env.example` as the project evolves.
16. Never commit secrets, production data, or real credentials.
17. Do not proceed to the next phase if a checkpoint fails. Diagnose and
    fix the failure first.

## 23. Required initial deliverables

Before starting implementation, provide:

1.  Repository/environment assessment.
2.  Proposed architecture.
3.  Initial database ERD or relationship description.
4.  Inventory accounting rules, especially loose versus embedded
    components.
5.  API/module breakdown.
6.  Phase-by-phase task checklist.
7.  Key assumptions and unresolved business questions.

Then begin Phase 1 only after the plan is reviewed or the user instructs
you to proceed.

## 24. Definition of done

Qistara Inventory is ready for internal pilot use only when:

-   Users can create and manage components, factory modules, custom
    modules, and finished devices.
-   Users can define and revise BOMs.
-   Users can receive, manufacture, assemble, adjust, and trace stock.
-   Loose and embedded quantities are clearly distinguished.
-   Custom manufacturing and device assembly are atomic and
    concurrency-safe.
-   Every stock change is auditable.
-   Serial numbers and barcodes uniquely identify serialized units.
-   Scanning and label printing work with the selected supported
    hardware/browser.
-   Permissions are enforced by the backend.
-   Critical inventory tests pass.
-   Database backup and restore procedures are tested and documented.
-   The application can be deployed with Docker Compose using documented
    steps.

**Final instruction:** Build Qistara Inventory as dependable internal
company software. Correct inventory accounting is more important than
visual polish or feature count. Prefer a small, tested, understandable
solution over an impressive but fragile one.
