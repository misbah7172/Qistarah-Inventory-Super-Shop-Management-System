# Implementation Prompt: Shipment & Delivery Tracking for Qistara Inventory

Act as a senior full-stack engineer. Extend the existing **Qistara Inventory** application with a complete Shipment & Delivery Tracking module.

**Important:** This is an extension of the existing system. Do not rebuild the application, change its technology stack, or break existing inventory, manufacturing, barcode, serial-number, and stock movement functionality.

## 1. Objective

Implement a shipment management system that allows company employees to prepare custom modules and finished devices for shipment, register vendor/customer delivery information, update inventory automatically, and track where each device or module has been shipped.

The system must maintain complete shipment history and connect every shipment to its corresponding inventory records.

## 2. Shipment Management Module

Create a dedicated **Shipments** section in the sidebar.

Required functionality:

- Create a new shipment.
- Select custom modules or finished devices from available inventory.
- Select multiple items in one shipment.
- Specify shipment quantities.
- Select existing vendors or create new shipment recipients.
- Enter delivery address and contact information.
- Add shipment date and expected delivery date.
- Add shipping provider/courier information.
- Add tracking/reference number.
- Add shipment notes.
- Generate a unique shipment ID.

Suggested shipment ID format:

`QST-SHP-000001`

## 3. Vendor / Recipient Management

Create a reusable vendor and recipient directory.

Each record should support:

- Vendor/recipient name.
- Company name.
- Contact person.
- Phone number.
- Email address.
- Full delivery address.
- City.
- District/state.
- Postal code.
- Country.
- Additional notes.

Allow users to save multiple delivery addresses for the same vendor.

When creating a shipment, users should be able to select a saved recipient and address or enter a new address.

Keep shipment address information as a historical snapshot. If a vendor's address changes later, previously created shipments must retain their original delivery address.

## 4. Inventory Update During Shipment

This is a critical requirement.

When a shipment is confirmed:

1. Validate available inventory.
2. Reserve or deduct the selected devices/modules from available stock.
3. Create the shipment record.
4. Create shipment item records.
5. Record corresponding stock movements.
6. Link the shipment to the selected inventory items and serial numbers.
7. Update inventory availability.
8. Record the user who prepared and confirmed the shipment.

All operations must execute within a single database transaction.

Prevent shipping more units than available.

### Important inventory rules

- Shipped devices must no longer appear as available inventory.
- Shipped custom modules must no longer appear as available inventory.
- Their serial numbers must remain in the database.
- Their component genealogy must remain accessible.
- Components embedded inside shipped devices/modules must not be returned to loose inventory.
- Shipment must not delete historical manufacturing or assembly records.

Support both quantity-based inventory and individually serialized devices/modules.

For serialized inventory, require selecting the actual serial numbers being shipped.

## 5. Shipment Status Management

Implement the following shipment statuses:

- Draft
- Prepared
- Dispatched
- In Transit
- Out for Delivery
- Delivered
- Delivery Failed
- Returned
- Cancelled

Allow authorized employees to update shipment status.

Every status change must create a shipment tracking event containing:

- Previous status.
- New status.
- Timestamp.
- Updated by.
- Location (optional).
- Description/notes.

Display shipment status as a clear timeline.

Do not allow arbitrary status changes that violate the shipment lifecycle.

## 6. Shipment Location Tracking

The system should record where the shipment is going and its current known location.

Support:

- Destination address.
- Origin address.
- Current shipment location.
- Courier/provider name.
- Courier tracking number.
- Dispatch date.
- Expected delivery date.
- Actual delivery date.

Allow employees to manually update shipment locations.

If courier API integration is unavailable, manual tracking must work independently.

Design the backend so courier API integrations can be added later without changing the core shipment architecture.

Do not implement fake live GPS tracking or claim automatic courier updates without a real integration.

## 7. Barcode Integration

Integrate shipment management with the existing barcode scanner.

Required workflows:

### Scan before shipment
- Scan a custom module or finished device.
- Automatically identify its item and serial number.
- Add it to the shipment preparation list.
- Verify its availability.
- Prevent duplicate scanning of the same serialized unit.

### Scan shipment barcode
Generate a unique barcode or QR code for every shipment.

Example:

`QST-SHP-000001`

Scanning this barcode should display:

- Shipment ID.
- Recipient/vendor.
- Destination address.
- Shipment status.
- Shipment items.
- Serial numbers.
- Tracking number.
- Shipment history.

### Label printing

Generate printable shipment labels containing:

- Qistara Inventory branding.
- Shipment ID.
- Recipient name.
- Delivery address.
- Contact number.
- Shipment barcode/QR code.
- Courier tracking number, when available.

Support browser-based printing and thermal label printers.

## 8. Shipment Details Page

Create a detailed shipment page with the following sections:

**Shipment Information**
- Shipment ID.
- Status.
- Creation date.
- Dispatch date.
- Expected delivery date.
- Actual delivery date.

**Recipient Information**
- Recipient/vendor name.
- Contact details.
- Delivery address.

**Shipment Items**
- Item name.
- Item type.
- Quantity.
- Serial number.
- Barcode.
- Manufacturing batch reference.

**Shipping Information**
- Courier/provider.
- Tracking number.
- Origin.
- Destination.
- Current known location.

**Shipment Timeline**
- Shipment created.
- Items prepared.
- Inventory updated.
- Shipment dispatched.
- Transit updates.
- Delivery confirmation.

**Actions**
- Edit draft shipment.
- Confirm shipment.
- Print shipment label.
- Update status.
- Add tracking update.
- Cancel shipment where permitted.
- Register returned items.

## 9. Returned Shipment Handling

Implement a controlled return workflow.

When a shipment is returned:

1. Identify the original shipment.
2. Identify returned devices/modules.
3. Verify their serial numbers.
4. Record return reason.
5. Record physical condition.
6. Update their inventory status.
7. Create corresponding stock movement records.
8. Preserve the original shipment history.

Returned devices should not automatically become available stock.

Allow the employee to classify returned items as:

- Good condition.
- Needs inspection.
- Damaged.
- Defective.

Only authorized employees should be able to release inspected items back into available inventory.

## 10. Database Changes

Extend the existing PostgreSQL database using SQLAlchemy and Alembic migrations.

Add appropriate tables, adapting existing models where possible:

### `recipients`
Stores vendor/customer/recipient information.

### `recipient_addresses`
Stores multiple reusable addresses per recipient.

### `shipments`
Stores shipment-level information.

### `shipment_items`
Stores items and quantities associated with each shipment.

### `shipment_serials`
Links individual serialized devices/modules to shipment records.

### `shipment_tracking_events`
Stores shipment status and location history.

### `shipment_returns`
Stores shipment return information.

### `shipment_return_items`
Stores returned items, quantities, serial numbers, and inspection conditions.

Use proper foreign keys, indexes, unique constraints, and relationships.

Avoid duplicating existing inventory data unnecessarily.

## 11. Backend API

Add endpoints following the existing FastAPI architecture.

Suggested endpoints:

```text
/api/recipients
/api/recipients/{id}
/api/recipients/{id}/addresses

/api/shipments
/api/shipments/{id}
/api/shipments/{id}/items
/api/shipments/{id}/confirm
/api/shipments/{id}/dispatch
/api/shipments/{id}/status
/api/shipments/{id}/tracking
/api/shipments/{id}/label

/api/shipments/scan/{barcode}
/api/shipments/{id}/return
/api/shipments/{id}/return-items
```

Use Pydantic validation and keep business logic inside service modules.

## 12. Dashboard Integration

Extend the existing dashboard with:

- Total shipments.
- Prepared shipments.
- In-transit shipments.
- Successfully delivered shipments.
- Returned shipments.
- Recent shipment activity.
- Pending deliveries.

Add a shipment overview table with filters:

- Shipment ID.
- Recipient.
- Shipment status.
- Date range.
- Item type.
- Courier/provider.

## 13. Reports

Add the following reports:

- Shipment history.
- Items currently in transit.
- Delivered devices/modules.
- Devices/modules shipped to each vendor.
- Shipment history by serial number.
- Shipment history by recipient.
- Returned shipment report.
- Shipment activity by date range.

Allow CSV export.

## 14. Permissions

Integrate with the existing role-based access control.

Suggested permissions:

- Admin: Full shipment access.
- Inventory Manager: Create, prepare, confirm, dispatch and manage shipments.
- Operator: Prepare shipments and scan items.
- Viewer: Read-only shipment access.

Only authorized users can confirm shipments, dispatch shipments, process returns, or restore returned inventory.

Enforce permissions in backend services and API endpoints.

## 15. UI/UX Requirements

Follow the existing Qistara Inventory interface.

- Minimal and professional design.
- Simple shipment creation workflow.
- Searchable recipient selection.
- Barcode scanning integration.
- Clear shipment status indicators.
- Timeline-based shipment tracking.
- Responsive tables.
- Printable shipment labels.
- Clear confirmation dialogs for inventory-changing operations.

Avoid unnecessary animations and decorative UI elements.

## 16. Testing Requirements

Implement automated tests covering:

1. Creating a shipment.
2. Adding multiple devices/modules.
3. Preventing shipment of unavailable stock.
4. Preventing duplicate serial numbers in a shipment.
5. Atomic inventory deduction during shipment confirmation.
6. Correct shipment status transitions.
7. Recording tracking events.
8. Preserving historical delivery addresses.
9. Scanning shipment barcodes.
10. Processing returned shipments.
11. Preventing defective returned items from entering available stock.
12. Maintaining component genealogy after shipment.
13. Enforcing user permissions.
14. Preventing duplicate shipment confirmation.

## 17. Implementation Instructions

Follow these steps:

**Phase 1:** Inspect the existing repository, database schema, inventory services, stock ledger, authentication and barcode implementation.

**Phase 2:** Design the shipment database models and relationships. Present the migration plan before implementation.

**Phase 3:** Implement recipient and address management.

**Phase 4:** Implement shipment creation, item selection, inventory validation and atomic shipment confirmation.

**Phase 5:** Implement shipment status management, tracking timeline and location updates.

**Phase 6:** Integrate barcode scanning, shipment barcode generation and label printing.

**Phase 7:** Implement returns, inspection and inventory restoration workflows.

**Phase 8:** Integrate dashboard, reports, permissions and automated tests.

After every phase:
- Run database migrations.
- Run relevant automated tests.
- Check frontend TypeScript compilation.
- Check backend validation and error handling.
- Verify existing inventory functionality remains unaffected.

Do not proceed if critical tests fail.

## 18. Final Requirements

- Do not rebuild existing functionality.
- Do not introduce a new technology stack.
- Do not create duplicate inventory records unnecessarily.
- Never delete historical shipment or inventory records.
- Every inventory-changing operation must create an auditable stock movement.
- Shipment confirmation must be atomic and idempotent.
- Preserve serial numbers and component genealogy.
- Never claim live courier tracking unless an actual integration exists.
- Keep the implementation modular and maintainable.

**Definition of Done:**

An employee can select a custom module or finished device, scan its barcode, prepare a shipment, select a recipient and delivery address, confirm the shipment, automatically update available inventory, print a shipment label, track its delivery status and location, and later retrieve the complete shipment history using its shipment ID, device serial number, or barcode.

Implement this as a seamless extension of Qistara Inventory.