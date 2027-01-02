# Qistarah Inventory — Simple User Guide

This guide explains how to use every part of the platform in simple, everyday language.

---

## 1. Opening the Website & Signing In

1. Open your browser and go to the website address (`http://localhost/`).
2. Enter your **Username or Email** and **Password**.
3. Click **Sign In**.

**First sign-in:** when an administrator creates your login or resets your password, you must choose your own password before you can do anything else. Type the password you were given, then a new one twice (at least 8 characters, not the same as before, and not your username or email).

**Change your password any time:** click the **key** button next to *Sign out* in the top bar. You need your current password. Your other devices are signed out. After 10 wrong tries you have to wait 15 minutes.

**Too many wrong passwords:** after 10 wrong tries on one login from the same place, that login must wait 15 minutes. Colleagues in the same shop can still sign in.

**Signing out:** the screen is cleared at once, in all tabs of the browser. If the login page says *Sign-out did not finish on the server*, click **Try signing out again** before you leave the computer. If somebody else signs in on the same browser, tabs that still showed your screen are cleared and reloaded.

**Signed out after inactivity:** if you do not touch the mouse, screen or keyboard for a while (30 minutes unless your administrator changed it), a message asks *Are you still there?* one minute before the end. Click **Stay signed in** to go on; otherwise you are signed out and the screen is cleared. Typing in a long form counts as activity, so you are not signed out while you work. Anything you have not saved is lost when you are signed out.

**One device at a time:** some users (cashiers, unless changed) can be signed in on one device only. Signing in on a second device signs out the first, which then says *your account signed in on another device*. If that was not you, change your password and tell your administrator.

> Your account role controls what buttons you see. Roles are managed on the **Roles** page (see 11j); the built-in roles are:
> - **Super Admin** (was *Admin*): every permission, including reopening accounting periods and managing roles.
> - **Owner / Admin:** everything except the super-admin-only controls.
> - **Branch Manager** (was *Inventory Manager*): items, orders, receiving, transfers, sales and reports for their branches.
> - **Cashier** (was *Operator*): selling at the counter, scanning, receiving and transfers. Cannot add or change product barcodes.
> - **Warehouse Keeper:** receiving, transfers, stock counts and adjustment requests.
> - **Accountant:** accounting, payables, banking, fixed assets, recurring templates and reports.
> - **Viewer:** read-only.
>
> **Cost prices are private.** Cost price, stock value, cost of goods sold (COGS), profit and margin are shown only to roles with the permission *View cost prices and margins* (`costs:read`): Super Admin, Owner / Admin, Branch Manager and Accountant. Cashier, Warehouse Keeper and Viewer see quantities and selling prices, but cost columns, cards and report columns are hidden (CSV exports leave those cells empty, shown as "—", never 0). Purchase-order prices count as cost prices too, so warehouse staff can receive a PO without seeing what it cost. Users without this permission cannot type a cost either: the cost boxes are hidden and a receipt uses the current average cost. To let a custom role see costs, tick that permission on the Roles page. Note: *View accounting* (the ledger, profit & loss) also shows cost of goods sold, so give it only to roles that may see costs. Vendor bills, vendor payments, purchase returns, AP aging, purchases by vendor, bill attachments, recurring templates and paying PO advances all show what we pay suppliers, so their permissions (marked **Needs costs** on the Roles page) can only be given together with *View cost prices and margins*; the Roles page will not save a role that has one without the other. For the same reason the Viewer role no longer sees Vendor Bills, and on a purchase order the advance and payment amounts are shown as "—" to users who cannot see costs.

---

## 2. Understanding the Main Menu

Use the left sidebar to switch between areas:

- **Dashboard:** Today's overview. You only see the cards that your role may see.
  - **Total money in all accounts**, and how it is split: **Cash** (safes, cash drawers and Cash on Hand), **Mobile wallets** (bKash, Nagad, Rocket) and **Bank and other accounts**. When one branch is selected, the cards show what that branch received and paid; choose **All branches** for the real balances.
  - **Sales today**, **Customers owe us**, **We owe suppliers**, **Stock value**, units, products, open purchase orders, items to reorder, items below zero and expiring batches. Cashiers do not see money or sales, because they count the cash first.
- **Barcode Scanner** (also **Quick Scan** button at the top right): Instantly look up, edit, or add items by scanning barcodes or QR codes.
- **Inventory:** Master list of every product and service you buy, build, or sell.
- **Sort any list:** click a column heading to sort, click again to turn the order around, a third time for the usual order. Lists with pages are sorted over all pages. Empty values and totals stay at the end.
- **BOM / Composition:** Build lists (recipes) showing which parts make up a module or finished machine.
- **Manufacturing:** Turn parts into modules, or modules/parts into finished machines.
- **Purchase Orders:** Order items from suppliers and receive incoming deliveries.
- **Shipments & Recipients:** Save customer/vendor addresses and send finished products out for delivery.
- **Stock Take:** Count the goods at a location and correct the stock after a manager approves.
- **Cash Drawer** and **Day Close** (under *Sales*): open and count your cash drawer; close the day of the branch.
- **Expiry Dates:** Batches that are expired or expire soon, and all other batches.
- **Stock Movements:** Full history log of every stock addition, removal, transfer, or build.
- **Reports:** Financial value, stock health, build history, shipments, and spreadsheet (`CSV`) downloads.
- **Users & Settings:** Storage locations, categories, brands, user accounts, currency, and label prefixes.

---

## 3. Item Types Explained Simply

New items are one of two types:

- **Goods:** anything you buy and sell in the shop (pans, plates, storage boxes).
- **Service:** something without stock (delivery, installation, a subscription).

Older items may still have one of these assembly types. They keep working, but you no longer choose them for new shop items:

1. **Individual Component / Part:** Basic standalone parts or supplies (for example: motors, screws, batteries, cases, cables, sensors, packaging).
2. **Factory-Made Module:** Ready-made assemblies you buy complete from a supplier. You can optionally list what is inside them for reference, without deducting your own loose parts.
3. **Custom-Made Module:** Sub-assemblies that your team builds in-house using your own parts.
4. **Finished Machine:** Complete final products built from your parts and/or modules, ready to deliver to customers.
5. **Service:** Non-physical services you buy or sell (for example: domain registration, software subscriptions, cloud hosting, installation, maintenance, support). Services do not track warehouse stock or serial numbers and can be set as **One-Time** or **Recurring (e.g. 12-Month Period)**. When a recurring service is delivered on a Shipment or received on a Purchase Order, its renewal date (+12 months) is tracked in **Reports → Recurring Services & Renewals**.

### What does "Individually Serialized" mean?
- **Checked (ON):** Every single unit gets its own unique serial number (either scanned from the manufacturer's `S/N:` sticker when receiving stock/POs, or auto-generated like `QST-FD-000001`). Use this for **printers, finished machines, or any component/module** where you need to know which exact serial number is in stock versus installed inside which module or machine.
- **Unchecked (OFF):** Tracked only as a total number or measurement (for example, `40 pcs`, `10 m`, `5 kg`). Best for interchangeable bulk items like bolts, cables, or standard parts.

For goods with a batch number or an expiry date (food, medicine, cosmetics), tick **Batch numbers** and/or **Expiry dates** instead. See *Batches and expiry dates* in section 5.

---

## 4. Adding & Editing Items

You can add items from **Inventory**:

### Option A: Add a Basic Item (`+ New Item`)
1. Click **+ New Item**.
2. Fill in:
   - **Item Code / SKU:** A short unique code (e.g., `PART-001`).
   - **Item Type:** Goods or Service.
   - **Item Name:** Clear everyday name. **Name (Bangla)** is optional.
   - **Category, Brand, Supplier, Model / Part Number** (or Service Platform, Provider, Plan Code). Click **`+`** next to **Category**, **Unit of Measure**, or **Receiving Location** (or select **`+ Add new...`** in any dropdown across items, purchasing, shipments, and manufacturing) to add new options inline without leaving the form. Choose the **Brand** from the list. The **Supplier** field suggests names you used before.
   - **Unit of Measure** (`pcs`, `m`, `kg`, `reel`, `set`, or service units like `service`, `hr`, `month`, `year`, `license`) and **Default reorder level (all branches)** (for physical products; 0 = no alert). A branch can have its own level, see section 8.
   - **Barcode** (optional): scan it here. You see at once if another item has it.
   - **Unit Cost** & optional **Selling Price** (retail price for one base unit, VAT included). An item without a selling price can still be sold, but the price must be typed each time.
   - **VAT %** and **HS code** (optional). They are saved for later and are not added to bills yet.
   - **Photo** (optional). If the photo cannot be saved, the item is still saved and you see a message. Very large pictures are only accepted as JPG.
   - **Specifications & Reference Links (optional):** Use one-click presets for products (**Reference URL**, **Datasheet URL**, **Size**, **Color**, **Weight**, **Rating**) or services (**Reference URL**, **Portal URL**, **Domain Name**, **Service Tier**, **SLA**, **Support URL**), or click **+ Add Custom Field**. Any web address saved in a Reference/Portal/Datasheet URL opens as a clickable link in Catalogue tables, Item Details, and Barcode Scanner results.
   - **Initial Stock Quantity (optional):** Enter a starting count if you already have stock on the shelf (if **Individually Serialized** is checked, you can also scan each unit's supplier `S/N:` sticker right here).
3. Click **Create Item**.

### Option B: Add a Module or Machine Together With Its Build List (`With BOM`)
This is only for the older assembly types (**Factory-Made Module**, **Custom-Made Module**, **Finished Machine**), for example when you clone one:
1. Click **+ New Item**.
2. At the top of the box, click **With BOM**.
3. Fill in the SKU and Item Name.
4. Inside the **Bill of Materials (BOM)** box, pick each part or module needed to build **1 unit**, enter the quantity, and click **+ Add BOM Line** to add more.
5. You will see the **Est. BOM Cost** calculated automatically — click **Use as Unit Cost** if you want to copy that cost onto the item.
6. Click **Create Item**. Both the item and its active build recipe are saved together.

### Option C: Add by Scanning a QR Code (`Scan QR to Add Item`)
1. Click **Scan QR to Add Item** on the Inventory page (or scan an unknown QR code inside **Barcode Scanner**).
2. Scan using a handheld USB/Bluetooth scanner or your device camera.
3. If the code is new, click **Open Editable Popup to Add Item**, adjust any fields, and save.

### Option D: Clone an Existing Item or Add Multiple Similar Models (`Clone` & `Save & Add Similar`)
Useful when adding items that share the same name, pricing, specs, or BOM but have different model numbers or SKUs (for example, `PC` model `D10U` and `PC` model `D102`):
1. Click **Clone** on an existing item row (or on its Item Detail page) to copy its Name, Type, Category, Brand, Supplier, Pricing, Specs, Serialized setting, and active BOM/recipe while leaving **Item Code / SKU** and **Model / Part Number** blank.
2. Enter (or scan) the new **Item Code / SKU** and **Model / Part Number**.
3. Click **Save & Add Similar** to save the item and immediately keep the form open with all shared details intact to enter the next model, or click **Create Item** when done.

### Option E: Make Variants (sizes, colours, materials)
Use this when one product comes in several versions, for example a pan in 20, 24 and 28 cm:
1. Click **Make variants** on the item row or on the item page.
2. Type the sizes, colours or materials.
3. Check the list. You can change each code (SKU) and price, or leave out a version.
4. Create them. Each version is its own item, with its own stock, barcode and price. New versions start with no stock and a cost of 0.

If you keep the price, the new version gets all head-office prices of the first item. If you type another price, it gets only that retail price.

You can make up to 100 new versions at a time. The item page shows all versions under **Variants**.

### Pack Units (carton, box, dozen)
Do you buy or sell an item in cartons but count it in pieces? Add a pack unit.

1. Click **Edit** on the item and then **Add Pack Unit**.
2. Fill in the line, for example **1 carton = 12 pcs**.
3. Tick **Use when buying** to start purchase order lines in cartons. Tick **Use when selling** for sales lines.
4. Click **Save**.

The unit list now appears under the quantity on purchase orders, receiving, bills, quotations, invoices, Quick Sale, returns and transfers. Items without pack units look the same as before.

**Example:** you order **2 carton** at **1,000.00** each.
- The line total is 2,000.00. Below the quantity you see **= 24 pcs**.
- When the goods arrive, receive **2 carton**, or change the unit to pcs and type **24**. Stock goes up by 24 pieces.
- The print shows **2 carton (24 pcs)** and the price of one carton.
- You can sell 1 carton, 5 pieces or half a carton (0.5) from that stock.

Good to know:
- Stock is always counted in the base unit (pieces).
- If a carton changes from 12 to 10 pieces, edit the number. Only new documents use it; old documents and open orders keep 12.
- A pack unit with a barcode keeps its size (see section 6).
- A pack unit that is already on a document cannot be deleted. Untick **In use** instead.
- If the carton has its own price (in any price group or branch, today or later), its size cannot be changed. End that price in the **Price List** first: clear the price and save. If branch prices are locked, head office unlocks them for that moment. Afterwards enter a new carton price if you need one.
- The base unit cannot be changed once the item has stock history, documents, prices or pack units. Make a new item instead.
- **Whole units only** stops half pieces. It is on for items counted in pcs. Turn it off for things you cut or weigh. Items with serial numbers are always counted in whole units. You can switch it on only when no open order, draft or transfer has a part unit; the message names them.
- One piece of a 1,000.00 carton costs 83.3333, so a few poisha of rounding can appear in **Purchase Price Variance** when a carton bill is posted. This is normal. The vendor's balance is the exact total of the bill, so check that total against the vendor's paper.
- If an order in cartons arrives in odd parts (say 7 and 5 pieces), the bill has one line per receipt, and each line is rounded. Then a bill for 100,000.00 can come to 99,999.36. To bill the exact amount, bill whole cartons, or enter the bill from the order before the goods arrive.
- The cost of one piece has 4 decimals. For very cheap goods in big packs (1,000 screws for 0.04) that is not enough, and orders, receipts and bills refuse the price. Count such an item in a larger base unit, for example packs of 100.
- Two people can edit an item at the same time. If someone else changed the size of a pack while you had the form open, your change is refused. Open the item again.
- When a customer or vendor return uses the original price, leave the price empty. The credit is then exactly what was billed.
- A vendor return credits one bill line at a time. If the message says "Only 12 left on this bill line; split the return", enter a second line for the rest.

### Price List (`Sales → Price List`)
All selling prices are in one place. **They include VAT.**

- **Price groups:** Retail, Wholesale, Dealer and Corporate. Choose the group of a customer in the customer form. Customers without a group and walk-in customers pay the retail price. If an item has no price in the customer's group, the retail price is used.
- **Head office and branches:** a head-office price is valid in all branches. A branch can have its own price; leave it empty to use the head-office price.
- **Cartons:** a carton without its own price costs the piece price x the number of pieces. It is marked **Calculated**.

**Change prices:**
1. Choose the price group, whose prices you want to change, and the start date (**Prices from**). It can be today or later.
2. Type the new prices and click **Save**.

If someone else changed the same price in the meantime, nothing is saved and you are asked to reload. Old prices stay in the price history of the item.

**Minimum price:** you can set the lowest price for each item. A sale below it is refused, also when a discount causes it. If you leave the minimum blank, it is taken from the next price that applies (for a carton: the piece minimum x the number of pieces; then the retail minimum), but never above the price itself. The Price List shows this amount in grey. Enter **0** for no minimum. The carton minimum is for whole cartons; the pieces that are left need the minimum per piece. Example: minimum 950 per carton of 12 and 90 per piece. Then 1.5 cartons need 950 + 6 x 90 = 1,490, and half a carton needs 540. If you leave the carton minimum blank, the carton price itself can become the minimum (when 12 x the piece minimum is higher than the carton price). Then no discount on cartons is possible, so enter a carton minimum if you want to allow one. Only a Super Admin can approve a lower price, by typing a reason; this is kept in the Audit Log. Users who cannot see cost prices only read "Below minimum price", without the amount.

**Who can change prices:** Super Admin and Owner / Admin change all prices. A Branch Manager changes only the prices of the own branch, and cannot delete an item that is locked or has more than its first price. Head office can lock an item in the list, or a whole branch with **Price lock** on the branch. Then the head-office price is used there. When you unlock, you see the branch prices that are now below the head-office minimum. Change them, or sales there will be refused.

**Many prices at once:** click **Export CSV**, change the prices in Excel, save as CSV UTF-8 and click **Import CSV**. An empty branch means head office, an empty date means today, an empty minimum is the same as a blank one in the list. The column **unit_factor** is the carton size the price is for; a row is refused if the size has changed since the export. A file has at most 5,000 rows; if the export says "Too many rows", choose a category first. Errors are listed with their row number. Either all rows are saved or none.

### Item Status
Click **Edit** to change the status:
- **Active:** normal.
- **Discontinued:** you can sell what is left, but you cannot order it again.
- **Archived:** hidden from the normal lists. The history is kept.

### Editing, Deleting, or Archiving an Item
- Click **Edit** on any item row to change its name, pricing, specs, or alerts.
- Click the **Trash icon** (or **Delete** inside the item modal/detail page) to remove unused items.
- If an item already has stock history, recipes, or shipments, you will see options to **Archive Instead** (hides it from normal lists while keeping history) or — for Admins — **Force Delete All** (removes non-active history; active manufacturing batches or active shipments must still be reversed/cancelled first).

---

## 5. Receiving, Moving & Adjusting Stock

On any item row (or on an item's detail page):

- **Receive Stock (`Receive` button):** Use when items arrive from a supplier without a purchase order. For the stock you have when you start with the system, use **Opening Setup** instead (section 12 G), not *Opening Balance* here: that adds the goods without booking their value. Enter the quantity and **Unit Cost** — the system automatically recalculates the item's average cost. For serialized components or modules, scan each incoming supplier **Serial Number** (`S/N:...`) and Quantity updates automatically (or enter Quantity and leave blank to auto-generate QST serials).
- **Transfer Stock (Left/Right arrow icon):** Move stock from one storage location (for example, `MAIN`) to another (for example, `WH-A1`).
- **Stock Adjustments (Dedicated Sidebar Page — Maker-Checker Controlled):**
  - Open **Stock Adjustments** in the sidebar (hidden from Operators and Viewers to prevent unauthorized stock write-offs).
  - **Worksheet (Inventory Manager or Admin):** Choose a Location, pick a Reason Category (*Cycle Count*, *Damaged*, *Defective/Scrap*, *Found Stock*, *Count shortage*, *Expired*, *Lost or stolen*, *Sample / promotion*, *Internal use*, etc.), add a memo, scan or add items, and type **New Qty** or **Change (+/-)**. Decreasing serialized items requires selecting the exact affected serial numbers (`S/N`). Submitting creates a **Pending Approval** request without changing stock yet.
  - **Approval & Posting (users whose role has *Approve stock adjustments*, by default Super Admin and Owner / Admin):** Approvers review **Pending Approvals** (showing quantity variances, serials, and financial cost impact `$`) and click **Approve & Post** (a second approver must approve your own request whenever another active approver exists) or **Reject**.
  - *Expired*, *Lost or stolen* and *Sample / promotion* can only take stock out. Each reason has its own default account (samples: `6300 Samples & Promotion`, internal use: `6000`, all others: `5100`); you can choose another expense or cost of goods sold account, or an other income account when the adjustment only adds stock. The report **Stock Adjustments by Reason** shows what each reason cost in a period.
- **Selling below zero stock:** normally a sale needs enough stock. The Super Admin can allow selling before the goods are entered (**Users & Settings → System & Scale → Selling Below Zero Stock**), or for one item on its page (*Sell below zero*). A reason is asked and kept in the audit log.
  - Once it is on, everybody who may complete a sale can do it. The sales screens show *Stock will go below zero (-3 pcs)*.
  - Only sales can do this. Transfers, returns to a vendor and write-offs always need enough stock. Items with serial numbers, items with reserved stock and items without a cost price never go below zero.
  - To correct it, receive the goods on their purchase order, or count the item and make a stock adjustment. **Receive Stock** on the item page does not work while the item is below zero.
  - The sale uses the last known cost. If the goods then arrive at another cost, the difference is posted to `5050 Negative Stock Cost Difference` (part of Cost of Goods Sold) on the day they arrive. Example: 3 sold at a cost of 100, received at 120: 60 more cost.
  - Look at the report **Stock Below Zero** before you close a month.
- **Check History (`Stock Movements` page):** View every addition, removal, transfer, build, and shipment with its financial value.
  - Click **Reverse** (circular arrow) to post a balancing correction entry.
  - Click **Delete** (Trash icon, Admin/authorized users) to delete an eligible standalone receipt entry when those units have not yet been used (posted adjustments use Reversal rather than silent deletion). Reversals and transfers always stay in the history; correct them with a new document or a stock adjustment.

### Batches and expiry dates

**Switch it on**
- New item: tick **Batch numbers**, **Expiry dates**, or both, in the item form. Only goods without serial numbers can use this.
- Existing item: open the item page, **Batch tracking → Change**. Only the Owner and the Super Admin can do this. The stock you have now goes into one batch **No batch (older stock)**. Use **Move between batches** on the same page to put it into its real batches.
- It cannot be switched while the item is below zero, reserved, or on the way on a transfer.
- It cannot be switched off while a branch still has expired stock of the item. Write off or return that stock first.

**Receive goods**
- When you receive a purchase order, use **Receive Stock**, or find goods at a count, enter the batch number, the expiry date and the quantity. If one delivery has two batches, click **Add batch**. The quantities must add up to the line.
- **Receive Stock** (without a purchase order) for these items is only for Branch Managers, the Owner and the Super Admin. Cashiers and warehouse keepers receive them on a purchase order.
- With only **Expiry dates** ticked you enter just the date.
- If the batch is already known with another date, you see a message. Read the label again. If the first entry was wrong, ask the Owner to correct it.
- Expired goods cannot be received from a supplier.

**Sell**
- You do not have to do anything. The system takes older stock without a date first, then the batch that expires first. To pick another one, click **Choose batch** on the line.
- The printed date is the last day of sale. After that nobody can sell the goods, not even the Super Admin.
- **Available** does not count expired goods. *On Hand* still does.

**Example:** 10 pcs on hand, 4 of them expired. Available is 6. A sale of 7 is refused with "Only 6 of MILK can be sold; 4 are expired".

**Returns, transfers and adjustments**
- A customer return goes back into the batch that was sold. If it came from two batches, you can choose which one.
- If you undo a customer return of goods from before batches were tracked, the same goods must still be there: in **No batch (older stock)** or in the batch you moved them to. If they were sold, you see a message.
- A transfer leaves expired goods behind, unless you choose their batch (for example to send them back to head office). When goods arrive, you can say which batch arrived.
- A return to the vendor and a stock adjustment can take expired goods too.
- A return to the vendor for a purchase order takes the batches of that delivery, also when you moved goods to another batch later. From that other batch it takes only as much as you moved. If the goods can be from several deliveries, choose the delivery on the line.

**Expiry Dates page**
- It shows what is expired and what expires soon. Click **Write off** to open the stock adjustment with the reason *Expired* already filled in. The stock changes after somebody approves it.
- **Movements** shows where a batch came from and where it went, for example when a supplier recalls it.
- The dashboard shows the number of expired batches and of batches that expire soon.

**Correct a mistake** (item page, card **Batches**)
- **Move between batches:** the goods were entered in the wrong batch. Branch managers can do this in their branch. The stock and its value do not change. Only the Owner and the Super Admin can move goods to a batch with a later expiry date, or without one.
- **Correct:** the batch number or date was typed wrong. Only the Owner and the Super Admin can do this, because it changes the batch in all branches.

An item with batches cannot be sold below zero.

---

### Stock take (`Inventory → Stock Take`)

You count what is really on the shelf. You can go on selling. The stock changes only when a manager approves the count.

**Start**
1. First enter all goods that came in or went out. A delivery entered later looks like extra or missing stock.
2. Click **Start a stock take** and choose the location. Count everything, some categories, or *Only what I scan*.
3. **Hide the system quantity while counting** is on. Leave it on, so that people count what they see. Only a manager who may approve can switch it off. The printed sheet never shows the system quantity.

Only one stock take can be open at a location. Products with serial numbers are not part of it; correct them in Stock Adjustments.

**Count with a tablet or scanner**
- Scan every piece, or scan one piece and type the quantity. Packs have their own field: 3 cartons and 5 pieces.
- The item is saved when you press Enter, click **Save**, or scan the next product.
- Products with batches: choose the batch first. **Other batch** adds one that is not in the list. Every batch with stock needs a number; use **None of the others (0)** when they are gone.
- Nothing there? Enter **0**. An item without any number is *not counted* and keeps its stock.
- Counted before? Choose **Add (another place)** or **Count again (replace)**.
- *NOT saved yet* means the network failed. Click **Try again** before you close the page.
- Typed something wrong? Open the item and click **Take back** at your entry.
- No barcode? Find the item on the **Items** tab and click **Count**.

**Count on paper**
1. Click **Print sheet**. Write down when you start and when you finish.
2. On the **Paper sheet** tab enter both times, then for every row: code, Enter, quantity, Enter. Click **Save**.

The times are important. The system uses them to see which sales came after the counting.

**Send for approval**
- The **Problems** tab shows what must be solved first. An item that was sold or received while somebody counted it must be counted again.
- Then click **Send for approval**.

**Approve (Branch Manager for the own branch, Owner, Super Admin)**
- The manager sees expected, counted and difference, what was sold after the counting, and the value (only with the right to see costs). **CSV** and **Print differences** give the list.
- Choose items and click **Count again**, or **Leave out** to keep their stock as it is.
- Look at *Not counted*: these products keep their stock.
- **Approve and correct the stock** makes one stock adjustment. The loss or gain is booked on that day, so approve a year-end count before midnight. Approve a large count after closing time.
- You cannot approve a count that you submitted or helped to count, unless nobody else may approve in this branch. Taking your own entry back, or sending the item back yourself, does not change that: you still count as somebody who worked on it. If you want to stay free to approve, the **other** person must count the item with **Count again**.
- When goods of one batch are missing and there are more of a batch with a later expiry date, or without a date, only the Owner or the Super Admin can approve. Have the product counted again, or leave it out.
- Read the orange notes. *In the last 90 days* means that goods with an earlier date were written off and goods with a later date were found, in this count or an earlier one. The same goods may have a new date on them: look at the goods.
- To undo an approved count, reverse its adjustment on the Stock Adjustments page. Do it **before you buy these products again**; after a purchase at another price the stock value is no longer exact.

While an item is counted and not yet approved, it cannot be corrected by hand at that location. The message names the stock take. A manager can cancel a forgotten one. A count that was cancelled after it was sent for approval can still be read, with its differences. Its values are at **today's cost** (the screen, the print and the *cost_basis* column of the CSV say so); the values at the time of cancelling are in the audit log.

## 6. Barcodes, QR Codes & Printing Labels

### Add barcodes
1. Click the **QR icon** on an item row, or **Barcodes & Print** on the item page.
2. Scan or type the code printed on the product and click **Add**.
3. If the item has pack units, choose what the code is on: one piece or, for example, the carton. **Scanning a carton code counts as 1 carton (12 pcs).**
4. No code on the product? Click **Generate internal code**. You get a 13-digit code that starts with 29.

You can also scan the code in the **Barcode** field of the item form. It becomes the primary code.

- An item can have several codes. All of them can be scanned. The **primary** one of each unit is printed on its label; **Set primary** changes it.
- One code belongs to one item. If it is taken, the message names the item that has it.
- If you see that the last digit does not fit, scan again. For an old code that really looks like this, tick the box to add it anyway.
- While an item has a barcode, its base unit cannot be changed. Delete the barcode first.
- While a carton has a barcode, its size cannot be changed and it cannot be deleted. If the supplier changes the carton from 12 to 10 pieces, add a new pack unit with its own code. The old code keeps meaning 12.
- **Cashiers can scan and print barcodes, but not add, change, generate or delete them.** A swapped barcode would sell an expensive product at a cheap price. Your own roles are not changed; check the permission *Add, change and delete barcodes* in them.

### Scan
- On quotations, invoices, Quick Sale, purchase order receiving, transfers, adjustments and shipments there is a scan box. Scan one code after the other; you do not have to wait.
- A scan that was refused stays on the screen until you close its message (x) or scan the same code again with success. **Save** waits until all scans are looked up.
- If the order, the transfer or the stock is too small, the scan is **not** added and a message says how many are left.
- On an order line in cartons with a cost, a single piece cannot be added. Change the unit of the line to pieces first.
- On stock adjustments a scan only adds the item. Type the counted pieces.
- To look something up, click **Quick Scan** at the top right (or **Barcode Scanner** in the menu) and scan, or click **Start Camera Scan**. You see the stock, the price and buttons for the item. A serial number or shipment code opens that unit or shipment.
- When you receive goods, scan the **serial number**, not the product barcode. The SKU of an item or a scale label is refused as a serial number. A serial number that is also a valid product number can only be received by a user who may add barcodes.
- If nothing is found and the code shows Bangla letters, switch the keyboard to English and scan again.

### Print labels
1. Click **Print** next to a code, or **Print labels** for the primary codes of all units.
2. Choose the label size, the paper (A4 sheet or label roll) and how many of each label. You can print up to 500 at a time.
3. Print at **100 % scale**. Print one label and scan it before you print many.

A label shows the shop name, the product, the SKU, the barcode and today's retail price of the selected branch, for example **৳1,250.00 incl. VAT**. A carton label also shows **Carton = 12 pcs** and the price of the carton. A product sold by weight or measure shows the price per unit, for example **৳91.00 / kg**. With **All branches** selected the labels show head-office prices. Without a selling price the label has no price and you see a message. Untick **Show price** to leave the price out.

You can add a **Batch** and a **Best before** date as text. Type them, or fill them in from a batch of the item. The barcode stays the same.

### Labels from a weighing scale
Only needed if your scale prints a 13-digit barcode with the weight or the price.
1. Go to **Users & Settings → System & Scale → Weighing scale labels** and click **Add scale label**. The suggestion fits many scales: it starts with 20, then 5 digits for the item, 5 digits for the weight in grams.
2. Scan a real label into **Try a label**. Check the scale code and the weight, then save.
3. Edit each item that is sold by weight (unit kg or g, not whole units only) and enter its **Scale code**: the number the item has on the scale.

Each scanned label is its own line. A weight label uses today's price. A price label keeps the price on the label and works out the weight from today's retail price per kg, so set that price first. If the price changed after weighing, the money is right but the stock weight is slightly off; weight labels do not have this problem.

---

## 7. Build Recipes & Manufacturing

### Step 1: Review or Update Recipes (`BOM / Composition`)
- **Assembly BOMs:** Create or update versioned build recipes for Custom-Made Modules or Finished Machines, inspect estimated unit cost, and click **Tree** to see the full nested parts breakdown.
- **Factory Module Composition:** Record informational part lists for purchased ready-made modules.
- **Loose vs. Embedded Stock:** Shows how many units of each part are sitting loose on shelves versus already built inside modules or finished machines.

### Step 2: Build Modules or Machines (`Manufacturing`)
1. Open **Manufacturing** and choose either **Build Custom Modules** or **Assemble Finished Machines**.
2. Pick the item you want to make, enter **Build Quantity**, and select the storage location.
3. Click **Preview Requirements** to check whether you have enough parts in stock and see the exact estimated build cost.
   - For serialized components or modules, **only unattached (`In Stock`) serial numbers** appear in the selector (serials already installed in another module or machine are hidden and blocked from reuse).
   - You can scan or click specific component/module serial numbers (`S/N:...`) to attach them directly into the new module or machine.
4. If everything shows ready, click **Confirm & Build**.
   - Required parts are automatically deducted from shelf stock and any attached component/module serials are permanently linked to the output module or machine.
   - New modules or finished machines (plus serial numbers and barcodes if serialized) are added to stock with their rolled-up cost.
5. Need to undo a build? Click **Reverse** on a completed batch row in the history table (as long as those output units are still in stock) to put the parts and serials back on the shelf.

### Step 3: Serial Breakdown, Attachment Tracing, Defects & Disassembly (`Components` / `Modules` / `Machines`)
- Check **Components → Component Serial Numbers**, **Modules → Module Serial Numbers**, **Machines → Machine Serials**, or any **Item Detail → Tracked Serial Numbers** table to see which serials are **In Stock** vs. **Attached (In Assembly)** inside a specific Module or Machine.
- Click any **Serial Number** badge (or scan it in **Quick Scan**) to see both its **Installed / Attachment Hierarchy** (Component → Module → Machine) and its full **Component & Sub-Module Breakdown**.
- Under **Machines → Machine Serials & Disassembly**, click **Disassemble** to take a finished unit apart and return only inspected **Usable** parts back into available stock.

---

## 8. Ordering From Suppliers (`Purchase Orders`)

1. Open **Purchase Orders**:
   - **Purchase Orders tab:** View Draft, Ordered, Partially Received, Received, and Cancelled orders.
   - **Low-Stock Reorder tab:** Lists items whose stock, open orders and incoming transfers together are at or below the reorder level, one row per item and branch. The suggested quantity is rounded up to the pack you buy in, for example *2 carton (24 pcs)*. Rows that are already on a draft order start without a tick. Choose one supplier and click **Create PO** to pre-fill the order.
   - **Edit Levels tab:** the levels of the branch selected at the top: *Reorder at* (empty = company default, 0 = no alert), *Order quantity* and *Maximum* (both optional). Change several items and save them together. For many items click **Export**, change the numbers in Excel, save as CSV UTF-8 and click **Import**: the file is checked first and shows its problems. A row without any number stays as it is; a row with a number replaces all three levels, so an empty cell in it clears that level. Select **All branches** to change several branches with one file. The item page has the same for one item, in all your branches.
   - An item is **low** when its stock is at or below its reorder level, also when nothing is left. Items without a level are never "low"; find empty ones in Inventory with *Out of Stock*. A new branch only gets alerts for items it stocks or has a level for.
   - Only people who see all branches can change the company default of an existing item.
2. Click **+ New Purchase Order**, pick a saved vendor (or type a supplier name), add items/quantities/unit costs, and click **Save as Draft** or **Create & Place Order**.
   - Placed orders immediately increase each item's **On Order** count across Inventory.
3. When a delivery arrives:
   - Open the Purchase Order and click **Receive Goods**.
   - Scan barcodes (a piece adds 1, a carton adds the whole carton), click **Fill All Remaining**, or type partial quantities received and adjust actual invoice unit costs if needed.
   - Click **Confirm Stock Receipt** — stock increases, average costs update automatically, and partial orders move to **Partially Received** until 100% arrives.
4. Click **Print PO** anytime to print or save an A4 PDF copy for your supplier.

---

## 9. Customer Directory & Shipping (`Recipients` & `Shipments`)

1. **Save Customers & Vendors (`Recipients`):** Store company names, contact people, phone/email, and multiple delivery addresses.
2. **Prepare a Shipment (`Shipments → + New Shipment`):**
   - Pick a saved recipient/address (or type a one-time custom address — past shipments keep an exact snapshot even if the address is later edited).
   - Add courier/tracking details and expected delivery date.
   - Scan unit barcodes or manually select Custom-Made Modules or Finished Machines (and enter optional Unit Prices).
   - Click **Create Draft Shipment**.
3. **Confirm & Track Delivery:**
   - Open the shipment and click **Confirm Shipment** to reserve/deduct stock.
   - Click **Dispatch** when handed to the courier, **Update Tracking / Status** (`In Transit`, `Out for Delivery`, `Delivered`, `Delivery Failed`), or **Register Return** if items come back for inspection before returning to stock.
4. **Print Paperwork:**
   - Click **Print Label** for a shipping box barcode/address label.
   - Click **Print Packing Slip** for an A4 delivery slip listing serial numbers (with an optional toggle to show or hide prices).

---

## 10. Reports & Excel (`CSV`) Export

Open **Reports**, choose a report from the dropdown, and click **Export CSV** to download it for Excel or Google Sheets:

- **Inventory Valuation (Loose Assets)** — on-hand counts, unit costs, total stock value, and potential retail value.
- **Warehouse Valuation (Per-Location WAC)** — stock quantities and separate moving weighted-average cost per warehouse.
- **Loose vs. Embedded Component Valuation** — shelf value vs. value built inside custom modules and machines.
- **Shipped COGS & Gross Margin** — cost, billed price, and profit margin per shipped item.
- **Purchase Orders Summary** & **Open PO Items (On Order)** — supplier order tracking.
- **Recurring Services & Renewals (12-Mo)** — active, due-soon, and overdue client/vendor service renewal schedules.
- **Loose Stock**, **Low-Stock**, **Stock Adjustments by Reason**, **Batch and Expiry** (batches with their dates, days left, quantity and value), **Stock Below Zero**, **Negative Stock Cost Differences**, **Manufacturing History**, **Where-Used**, **Serial Number Traceability**, and **Shipment Reports** (History, In Transit, Delivered, By Customer/Vendor, By Serial, Returns).

---

## 11. Settings, Currency & Users (`Users & Settings`)

- **Locations:** Add extra warehouses, rooms or boxes alongside `MAIN`. Racks and shelves are not used for new locations; existing ones stay as they are.
- **Categories:** Organize your items into groups and sub-groups. Each can have a Bangla name.
- **Brands:** The list of brands you can choose on an item. Names that differ only in capital letters or spaces count as the same brand. Make a brand inactive to stop using it for new items.
- **Users:** Add staff logins and pick each user's **role** (the list comes from the Roles page). Branch access is set on the Branches page.
  - A new user gets a temporary password from you and must choose their own at the first sign-in.
  - **Reset password** gives another user a new temporary password: they are signed out everywhere and must choose their own again. For your own login the button is **Change password**.
- **Sign-in Security** (on the *System & Scale* tab; needs both *settings* and *user management* rights):
  - **Sign out after inactivity (minutes):** from 5 to 1440. It applies right away to everybody.
  - **Allow only one signed-in device per user:** signing in on a new device signs the user out everywhere else. It works from each user's next sign-in; people already signed in on two devices are not signed out when you tick it. To use it for some roles only, tick it on the role instead (see 11j).
- **Prefixes & Currency** (on the *System & Scale* tab): Change your Company Name, serial prefixes, and **Currency Code / Symbol** (for example `USD / $`, `BDT / ৳`, `EUR / €`) used across the entire site.
- **Warn this many days before expiry** (on the *System & Scale* tab): from 0 to 365, normally 30. Batches that expire within these days are shown as *Expires soon*.
- **Audit Log:** View a timestamped log of key actions performed by users. It also lists sign-ins (`auth.login`), sign-outs, failed sign-ins and blocked sign-ins, with the network address and browser. For a failed sign-in with an unknown name, the typed text is not kept, because people sometimes type their password there.

---

## 12. QuickBooks-Style Business & Costing Features (Where to Find & How to Use)

This platform includes QuickBooks-style purchasing, costing, valuation, recurring billing schedules, and profit margin tools built directly around your physical inventory and services.

### Quick Finder: Where Each Feature Lives

| Business / QuickBooks Tool | Where to Open in the Menu | What It Tracks |
| :--- | :--- | :--- |
| **Company Currency & Prefixes** | **Users & Settings → System & Scale** | Company name, currency code & symbol (`$`, `৳`, `€`), and code prefixes |
| **Item Cost & Selling Price** | **Inventory** (or **Components / Modules / Machines** → `+ New Item` / `Edit`) | Weighted-average unit cost, retail/selling price, and stock value |
| **Vendor & Customer Book** | **Recipients** | Saved supplier and customer contacts, emails, phones, and multiple addresses |
| **Supplier Orders & Restock List** | **Purchase Orders** (**Purchase Orders** & **Low-Stock Reorder** tabs) | Low-stock auto-reorder list, Draft → Ordered → Received tracking, On-Order qty, printable PO |
| **Delivery Pricing & Packing Slips** | **Shipments** | Line-item selling prices, printable A4 packing slips (with optional price toggle), and delivery tracking |
| **Cost of Goods Sold (COGS) & Margin** | **Reports → Shipped COGS & Gross Margin** | Cost vs. billed revenue and gross profit margin on shipped products and services |
| **Inventory Asset Valuation** | **Dashboard** & **Reports** | Total value of loose shelf stock plus parts built inside custom modules & machines |
| **Recurring Service Renewals (12-Mo)** | **Reports → Recurring Services & Renewals** | 12-month & custom renewal dates for clients and vendors (`Active`, `Due Soon ≤ 30d`, `Overdue`) |
| **Financial Ledger & Reconciliation** | **Stock Movements** | Full journal of every stock/cost change, **Reverse** entries, and **Verify Ledger Reconciliation** |
| **Accounting / Spreadsheet Export** | **Reports → Export CSV** | Downloads valuation, COGS, purchase orders, and renewals as `.csv` for Excel or bookkeeping |

---

### How to Use Each Feature Step by Step

#### A. Set Your Currency (`Users & Settings → System & Scale`)
1. Go to **Users & Settings** in the left menu and open the **System & Scale** tab.
2. Set your **Company Name**, **Currency Code** (e.g., `USD`, `BDT`, `EUR`), and **Currency Symbol** (e.g., `$`, `৳`, `€`), then save. A new installation starts with `BDT` and `৳`.
3. Every cost, stock value, purchase order, and report across the platform updates to use your chosen currency.

#### B. Track Unit Costs, Selling Prices & Stock Value (`Inventory`)
1. When creating or editing any item (`+ New Item` or `Edit`), fill in:
   - **Unit Cost (Avg / Standard)** (or **Service Cost** for services)
   - **Selling Price (optional)** (or **Service Price / Rate** for services). This is the head-office retail price. Other prices are in **Sales → Price List**.
2. As you receive new stock at updated supplier prices (**Receive Stock** or **Purchase Orders → Receive Goods**), the system recalculates the item's **weighted-average unit cost** automatically.
3. When creating a BOM in **With BOM** or **BOM / Composition**, click **Use as Unit Cost** to roll up the exact parts cost into the finished module or machine.
4. Check live totals anytime on the **Dashboard** (**Stock value** card) or on any **Item Detail** page (**Avg Unit Cost**, **On-Hand Stock Value**, **Selling Price**).

#### C. Order From Suppliers & Prevent Stockouts (`Purchase Orders`)
1. Open **Purchase Orders → Low-Stock Reorder** to see every product whose stock, open orders and incoming transfers are at or below its **reorder level**.
2. Choose the supplier, keep the ticks of the items you want to restock and click **Create PO** (or click **+ New Purchase Order** manually).
3. Pick your vendor from **Recipients** (or enter a supplier name), verify quantities and unit costs, and click **Create & Place Order**.
4. When the supplier delivers, open the PO, click **Receive Goods**, adjust actual invoice **Unit Cost** if supplier prices changed, and click **Confirm Stock Receipt**.
   - Partial deliveries keep the order as **Partially Received** until all lines arrive.
   - Click **Print PO** inside any Purchase Order to save/print a supplier copy.

#### D. Price Shipments & Check COGS / Profit Margin (`Shipments` & `Reports`)
1. Save customers and vendors under **Recipients**.
2. Create a shipment via **Shipments → + New Shipment**, add items/services, and enter or adjust the **Unit price** on each line.
3. Click **Print Packing Slip** inside a shipment and toggle **Show Unit Prices & Total Value** if you want prices printed on the customer slip.
4. After shipments are confirmed, open **Reports → Shipped COGS & Gross Margin** to see:
   - **Unit Cogs** and **Total Cogs** (weighted cost at time of shipping)
   - **Unit Price** and **Total Revenue** (shipped qty × unit price)
   - **Gross Margin** (`Total Revenue − Total Cogs`)
5. Click **Export CSV** to open the breakdown in Excel or import into external accounting software.

#### E. Track Asset Value & Ledger Accuracy (`Reports` & `Stock Movements`)
- **Inventory Valuation (Loose Assets):** In **Reports**, shows current shelf quantity, unit cost, total asset value, and potential retail value per item.
- **Loose vs. Embedded Component Valuation:** Shows both loose shelf stock value AND value currently sitting inside custom-made modules and finished machines.
- **Auditable Journal & Reversals (`Stock Movements`):** Every receipt, build, adjustment, return, and shipment is recorded in an append-only ledger with value impact. To fix a past mistake without erasing history, click **Reverse** on a row and enter a reason. Movements created by a document (PO receipts, stock adjustments, transfers, shipments, sales, purchase returns) cannot be reversed here — use that document's own reverse/return action so the document and the General Ledger stay in sync.
- **Verify Ledger Reconciliation:** Click **Verify Ledger Reconciliation** at the top right of **Stock Movements** to check that the stock of every item in every location equals the sum of its movements, and that batches add up. It only reads; nothing is changed. Every difference is listed with the item, the location and both quantities. People who may see costs and accounting also see the stock value next to the Inventory account. Goods received without a purchase order are not booked in accounting, so they show up there as a difference.

#### F. Manage 12-Month Recurring Services (`Inventory` & `Reports`)
1. Under **Inventory → + New Item → Service**, turn on **Recurring service** and keep **12 months** (or pick another period).
2. Confirming a client **Shipment** or receiving a supplier **Purchase Order** for that service automatically creates a renewal schedule.
3. See upcoming and overdue renewals in **Reports → Recurring Services & Renewals (12-Mo)**, where you can also export them. The separate Services page was removed.

> **ERP Phase 1 Active:** Full double-entry Chart of Accounts, General Ledger Journals, Fiscal Period locking, per-warehouse Weighted Average Cost, and one-time CSV Opening Setup are now live under **Accounting & GL** and **Opening Setup**.

#### G. Chart of Accounts, Journals, Fiscal Periods & One-Time CSV Setup (`Accounting & GL` & `Opening Setup`)
1. Open **Accounting & GL**:
   - **Chart of Accounts:** Review seeded control accounts (`1000` Cash, `1010` Operating Bank, `1100` AR, `1200` Inventory Asset, `2000` AP, `2100` GRNI, `3000` Opening Balance Equity, `4000` Sales Revenue, `5000` COGS, `6000` Operating Expenses) or add custom accounts (`+ New Account`).
   - **Journal Entries:** Create balanced double-entry journals (Debits must equal Credits before posting), save drafts, post, or **Reverse** posted entries without deleting history. Only manual and opening-balance journals can be reversed from this screen; journals created by bills, payments, invoices, receipts, returns, transfers or adjustments must be reversed from that document.
   - **Fiscal Years & Periods:** A new fiscal year is added by itself when the last one has ended; you can also create one earlier by hand. **Close / Reopen** monthly accounting periods to prevent unauthorized posting into closed months.
   - **Verify GL Integrity:** Checks that total posted Debits equal Credits, account projection balances match ledger lines, and Inventory Subledger value matches Inventory GL balance.
2. Open **Opening Setup** to bring your data in at the start (next section).

#### Start with your own data (`Opening Setup`)

Here you load your products, stock and balances from Excel files, once, before the shop starts to work with the system. Nothing is ordered, bought or sold by this.

**Load the files in this order:**

| Step | File | Where |
| :--- | :--- | :--- |
| 1 | Products | Opening Setup, tab 1 |
| 2 | Packs and barcodes | Opening Setup, tab 2 |
| 3 | Prices, if they are not in the product file | Sales → Price List → Import CSV |
| 4 | Reorder levels (can also wait) | Purchase Orders → Edit Levels → Import |
| 5 | Opening stock | Opening Setup, tab 3 |
| 6 | Account balances: cash, bank, loans | Opening Setup, tab 4 |

**For each file:**
1. Click **Download example file** and open it in Excel. Keep the first row (the column names). Replace the example rows with your own.
2. In Excel, choose **File → Save As** and the type **CSV UTF-8 (Comma delimited)**. The other CSV type destroys Bangla letters. Close the file in Excel.
3. In the system, select the branch at the top, click **Choose a file** and choose the saved file. It is checked at once. **The check saves nothing.**
4. If there are problems, you see the row, the column and what is wrong. **Download problem list** gives you all of them for Excel. Correct the file, save it and choose it again. The row numbers are those of Excel.
5. When the file is correct, look at the summary: number of rows, new categories, brands and units, and for stock the value in each warehouse. A wrong total is easy to see here. Then click **Import**. All rows are saved, or none.

If the connection breaks during an import, the page says *We do not know if it was saved*. Press **Import** again: it will not be saved twice. After changing the date, the file or the branch, the file is checked again.

**Good to know about Excel:**
- Long barcodes: format the column as **Text** before you type or paste. Otherwise Excel shortens them (8.94E+12) or drops zeros at the start. The check finds this.
- Write numbers without a thousands comma: `1250.00`, not `1,250.00`.
- Dates are best written as `2027-03-31`. If your file has dates like 31/12/2027, the page asks *How are dates written in this file?*

**Products:** only new products are added. An empty type means Goods. Write `yes` in `track_batch` or `track_expiry` for products with batch numbers or expiry dates. A file has at most 20,000 rows.

**Packs and barcodes:** one row for each pack or barcode, for example a carton with `12` in `unit_factor`. **Export** gives you all products with what they have now; fill in the empty rows. The file only adds. The same file can be loaded again without harm.

**Opening stock:**
- One row for each product and warehouse, with the quantity and what one costs. For a product with batches, one row for each batch. A file has at most 10,000 rows; use several files if you have more.
- An empty warehouse means the main place of the branch selected at the top. Select **All branches** for a file with several branches; then every row needs a warehouse.
- The date is normally the first day with the system. It must not be in the future or in a closed month.
- **Import when the shop is closed.** A large file takes about a minute, and sales wait meanwhile.
- **Do not use *Receive Stock → Opening Balance* for the start.** It adds the goods without booking their value, so your stock and your accounts would never agree. Load all opening stock with this file.

**Account balances:** enter what is in cash and bank, loans and so on, in `debit` or `credit`. Leave out the stock value (it was booked with the opening stock), money that customers owe you and money you owe suppliers. If the two sides differ, the difference goes to *Opening Balance Equity*. Select one branch first.

**Correct a mistake:**
- *Opening stock:* in **Import history**, click **Undo**, type a reason, correct the file and import it again.
  - The goods and their value are taken out again on the same date. Serial numbers that came with the file are deleted. A product without other stock gets back the cost price it had before the import, unless it was bought, sold or moved since.
  - It is refused when some of the goods were already sold, moved, reserved or corrected, while they are being counted, when a supplier bill changed their cost, or when the month is closed. Then use a stock adjustment for the wrong products.
  - **Wrong expiry date:** a batch number keeps its dates, also after an undo. Correct the date on the page of the product under *Batches* (only the owner can), or use another batch number in the new file.
  - If goods of the import are past their expiry date today, only the owner can undo it.
- *Account balances:* open **Accounting & GL → Journal Entries** and reverse the journal of the import **with the same date**. Then import the corrected file.
- *Products, packs and barcodes:* correct them on the page of the product.

**Who can do this:** the right *Import opening balances*. Products and opening stock also need *View cost prices*; products need *Create and edit items*; packs and barcodes need *Add, change and delete barcodes*, *Create and edit items* and the right to see items. New categories and brands need the right to manage them. Undo needs *View cost prices*. The page tells you what is missing.

#### H. Purchasing, Vendor Bills, Bill Payments, Expenses & Purchase Returns (ERP Phase 2)
1. **PO Receiving to General Ledger (`Purchase Orders`):** Receiving goods on a Purchase Order now automatically posts a balanced GL entry (**Dr Inventory Asset `1200` / Cr GRNI `2100`**). Admin & Inventory Manager users can also authorize over-receiving beyond ordered quantities with a mandatory reason.
2. **Vendors Directory (`Vendors`):** Track supplier payment terms, tax numbers, and live **Open AP** balances.
3. **3-Way Matched Vendor Bills & Payments (`Bills & Payables`):**
   - Load unbilled PO receipts directly into a draft or posted Vendor Bill (**Dr GRNI `2100` / Cr Accounts Payable `2000`**).
   - If bill unit cost differs from receipt cost, remaining warehouse stock WAC is revalued retroactively and any already-shipped/consumed variance is booked to **Purchase Price Variance (`5200`)**.
   - Excess billed quantity above unbilled receipts is flagged as a **Qty Discrepancy** and blocked unless an Admin overrides it (**Dr `1300` Unreceived Billed Clearing**).
   - Record partial or multi-bill payments (**Dr AP `2000` / Cr Cash or Bank**) and check the live **AP (2000) & GRNI (2100) Reconciliation** bar. Posted bills/payments can only be reversed, never edited or deleted.
4. **QuickBooks Immediate Expenses (`Expenses`):** Record instant paid operating costs (**Dr Expense Account / Cr Bank or Cash**) without going through AP bills, with full reversal support.
   - Each category line is just **Expense Account / Warehouse / Amount**; what the expense was for goes in the large **Description** box below the lines. Attach the receipt or invoice with **Attach invoice image / PDF**.
   - Click an **Expense #** to see its description, lines and attachments.
   - **Edit** a posted expense: changing only the payee name, method, reference or description saves in place. Changing an **amount, account, warehouse, vendor, date or payment account** reverses the original and posts a corrected expense (new number) linked to it; the list shows the original as *Edited → new number*, and attachments move to the corrected expense. Posted journals are never changed.
5. **Purchase Returns (`Purchase Returns`):** Return damaged/excess stock to a vendor (selecting serial numbers for serialized items). Deducts stock, marks serials as `returned_to_vendor`, and posts compensating **Dr AP / GRNI, Cr Inventory** + credit reduction on linked open bills.
   - **Credit price is automatic:** returns against a vendor bill are credited at the **billed price**; unbilled returns against a PO receipt clear GRNI at the **receipt cost**. Leave *Credit Price* blank. Only users with `payables:post` (admins) may override the price or record a vendor credit that is not linked to a PO or bill.
   - Returning billed goods requires selecting the **vendor bill**; the PO receipt line must belong to the same vendor/PO.
   - Reversing a return that credited Accounts Payable requires `payables:post`.
6. **Billing before receipt:** if a bill is posted for goods not yet received (approved quantity discrepancy), the later PO receipt automatically settles it (clears *Unbilled Clearing*, any price difference goes to PPV), so the same goods cannot be billed twice. Such a bill can no longer be reversed once those goods have been received — use a purchase return / vendor credit instead.

#### I. Customers, Quotations, Sales Invoices, Customer Payments & Sales Returns (ERP Phase 3)
1. **Customers Directory (`Customers`):** Maintain customer payment terms, optional Credit Limits, and live **Open AR** balances.
2. **Quotations / Estimates (`Quotations`):** Build proposals using QuickBooks-style **`+/-`** line controls and line discounts (`-`). Quotations have zero stock/GL impact and convert in one click into Sales Invoices without retyping.
3. **Sales Invoices & Collections (`Sales Invoices`):**
   - **Find an invoice or a payment:** type the number, or the customer's name or phone. The list shows 50 per page; search and sorting work over all of them.
   - **Standalone / Quote Invoice:** Posting deducts warehouse stock & serials and posts **Dr Accounts Receivable `1100` / Cr Sales Revenue `4000`** plus **Dr COGS `5000` / Cr Inventory `1200`**.
   - **Invoice from Confirmed Shipment:** Bills any dispatched shipment via **Invoice from Shipment** (clears `1400 Shipped Not Invoiced` into `5000 COGS` without deducting inventory a second time).
   - **Credit Limit & Collections:** Admin can override credit-limit blocks with a reason, collect partial or multi-invoice payments (**Dr Bank-Cash / Cr AR `1100`**), and monitor live **AR (1100)** and **SNI (1400)** reconciliation.
4. **Sales Returns (`Sales Returns`):** Process customer returns with **`+/-`** controls. Good-condition returns restock into inventory at original Invoice COGS; damaged/defective returns stay out of sellable stock and book shrinkage (`5100`). Both issue AR credits with full reversal support.

---

### 11c. Inter-Warehouse Transfers & GL Adjustments (Phase 4)
1. **Stock Transfers (`Stock Transfers`):** Inter-warehouse stock moves follow a controlled **Draft &rarr; Dispatch &rarr; In-Transit &rarr; Receive** workflow using **`+/-`** steppers and barcode/serial scanning:
   - **Dispatch:** Deducts stock from the Source warehouse at Source WAC and debits **`1210 Inventory In-Transit`** (preserving Source WAC).
   - **Partial / Full Receive:** Scan arriving serials or adjust quantities with **`+/-`** to receive into Destination physical stock, recalculate Destination moving weighted-average cost, and clear `1210`.
   - **Close / Write-off Shortfall:** Managers/Admins can close missing quantities with a mandatory audit reason (`Dr 5100 Inventory Adjustment & Shrinkage / Cr 1210 Inventory In-Transit`); lost serials are marked `scrapped`.
   - **Cancel before Receipt:** Unreceived in-transit transfers can be cancelled and returned to the Source warehouse cleanly.
   - **Between branches:** the Source warehouse must belong to your active branch; the Destination list shows every active branch's warehouses as `BRANCH · CODE — Name`. Each transfer card shows its branches (e.g. `B1 → B2`). The **source** branch dispatches and cancels (its journal posts on the source branch); the **destination** branch receives and closes shortfalls (those journals post on the destination branch). Switch the branch picker to the right branch to see the matching buttons. Both branches can see the transfer. Goods moved between branches pass through the **Inter-branch Clearing** account (`1495`): on receipt the source branch shows a clearing balance owed to it and the destination branch the matching opposite balance, so each branch's books balance; company-wide the clearing account nets to zero (the transfer reconciliation checks this). Post nothing to `1495` by hand: manual journals on it are refused. If a transfer is closed short, the **missing goods are charged to the source branch** (shrinkage on the source branch), even though the destination branch closes the shortfall.
2. **Stock Adjustments (`Stock Adjustments`):** Preserves Maker-Checker approval (Managers request, Admins approve & post to GL). Includes QuickBooks **`+/-`** steppers, barcode scanning, GL Offset Account selection (defaults to `5100 Inventory Adjustment & Shrinkage`, or non-control accounts such as `6000 Operating Expenses` for internal use), and full Admin Reversal. Every stock adjustment goes through this request → approve flow (the old direct `POST /api/inventory/adjust` shortcut was removed).

---

### 11d. Banking, Reconcile, Recurring Transactions & Fixed Assets (Phase 5)
Bank feeds / online banking import and sales tax are **not** part of this phase — bank activity is entered manually.

1. **Bank Transactions (`Bank Transactions`):** Pick a bank or cash account (any GL account of subtype *Cash / Bank*, e.g. `1010 Operating Bank`) to see its register with a running balance and each line's state (*Uncleared*, *Cleared*, *Reconciled*). It shows every posting that touched the account — bill payments, customer receipts, expenses and manual journals included.
   - **Deposit** (Dr Bank / Cr chosen account), **Withdrawal** (Dr chosen account / Cr Bank) or **Transfer** between two bank/cash accounts. Control accounts (AR, AP, Inventory, GRNI…) are blocked — use invoices, bills and payments for those.
   - Posted bank transactions are never edited; use **Reverse** (blocked once the line has been reconciled — void the reconciliation first).
   - Admins post; Inventory Managers can view.
2. **Reconcile (`Reconcile`):** Start a reconciliation with the statement end date and ending balance, tick the lines that appear on the statement, and **Finish** when the difference is `0.00`. Ticked lines become *Reconciled*. Only one reconciliation per account can be in progress; only the most recent completed one can be voided (which un-reconciles its lines).
3. **Recurring Transactions (`Recurring Transactions`):** Save a template for a **journal entry**, **vendor bill** or **sales invoice** with a schedule (daily / weekly / monthly / yearly, every *N*, optional end date or number of occurrences).
   - When due, the system creates a **draft** — nothing posts by itself. Someone with posting rights reviews and posts the draft from the usual Journals / Bills / Sales Invoices page.
   - Drafts are created when an Admin clicks **Run due now**, or by the scheduled command `uv run python -m app.cli run-recurring` (run it daily from Task Scheduler / cron; `--as-of YYYY-MM-DD` optional). Missed occurrences are caught up in order and never duplicated.
   - Templates can be paused, resumed or ended; a template can only be deleted before it has created anything. Errors (e.g. a closed period) are shown on the template and retried next run.
   - The scheduled command creates drafts in the name of the template's creator, and only while that user is still active and allowed to create that document type. If the creator leaves, recreate the template under an active user.
4. **Fixed Assets (`Fixed Assets`):**
   - **New asset:** name, category, tag, location, cost, salvage value, useful life (months), acquisition date and optional in-service date. Accounts default to `1500 Fixed Assets`, `1550 Accumulated Depreciation`, `6200 Depreciation Expense`.
     - *Post journal now:* Dr Fixed Assets / Cr the account it was paid from (bank / cash), or `3000 Opening Balance Equity` for assets owned before go-live. Imported assets can carry opening accumulated depreciation and the month it covers.
     - *Already recorded:* use when the purchase was entered as a vendor bill (bill line to `1500`) — no extra journal is posted. Assets bought on credit should be entered this way.
   - **Depreciation:** straight-line, monthly, starting with the in-service month (full-month convention); the last month absorbs rounding so the total always equals cost − salvage. **Run depreciation** (Admin) previews and then posts every pending month up to the chosen month end — one journal per month (Dr `6200` / Cr `1550`). Months already posted are skipped, so running it twice is safe. A run can be reversed (latest month per asset only).
   - **Dispose / sell:** first depreciate through the month before disposal. Enter the date and any sale proceeds (and the bank account they went to). The system removes cost and accumulated depreciation and books the difference to `4900 Gain / Loss on Asset Disposal`. **Undo disposal** reverses this.
   - **Void:** for assets entered by mistake with no depreciation posted; reverses the acquisition journal.
   - Admins create, depreciate and dispose; Inventory Managers can view the register and schedules.


---

### 11e. Quick Sale & Financial Reports (Phase 6)
1. **Quick Sale (`Quick Sale`):** a counter checkout for walk-in or known customers. In a branch with counters it works as described in 11k, "Selling at the counter". The points below are for branches without counters; there the right *Post sales invoices* is needed.
   - Scan a barcode / type a SKU or name and press **Enter**, or tap an item tile. Pieces and cartons of the same item are separate lines. Items sold by weight can have a quantity below 1. Adjust quantity with **`+/-`** and edit the price if needed. The price comes from the Price List for the customer's price group; if it is empty, type one. Serialized items need one serial number per unit.
   - Choose the customer (default **Walk-in Customer**, created automatically), warehouse, payment method and the account the money goes to (default `1000 Cash on Hand` for cash, otherwise the default bank). Enter the amount tendered to see the change due. For weighed goods the total is rounded to 2 decimals for this. While a sale is being saved the cart is locked; scan the next item when it is done.
   - **Complete sale** creates a **paid** sales invoice and a customer receipt in one step — both succeed or neither does — deducts stock at warehouse average cost, posts revenue, COGS and the deposit, then shows a printable 80 mm receipt. Corrections use the normal Sales Returns / payment reversal screens.
   - Part payments are not allowed here; use a regular Sales Invoice for credit sales.
2. **Financial Reports (`Financial Reports`):** computed live from posted journals; each report has **CSV** and **Print**.
   - **Profit & Loss** (date range): Income − Cost of Goods Sold = Gross Profit; − Expenses = Operating Profit; ± Other Income (e.g. `4900` disposal gains/losses) = Net Income.
   - **Balance Sheet** (as of a date): Assets = Liabilities + Equity, with a balanced/unbalanced check. There are no year-end closing entries: profit from earlier fiscal years is shown inside Retained Earnings and this year's profit as *Net Income (current year)*. It is always consolidated (all branches): when the company has several branches, select **All branches** in the top bar to open it.
   - **Trial Balance** (as of a date): debit/credit balance of every account; totals must match.
   - **Account Ledger** (account + date range): opening balance, every posting with its source document, running balance.
   - **AR Aging / AP Aging**: what customers owe and what you owe vendors, by days past due (Current, 1–30, 31–60, 61–90, over 90), with unapplied credits (unused returns / vendor credits). The badge confirms the total ties to the `1100` / `2000` control account. Aging uses today's open balances, aged as of the chosen date.
   - **Sales by Customer / Sales by Item** (date range): sales, returns, net sales, COGS, gross profit and margin.
   - **Purchases by Vendor** (date range): posted bills, vendor-linked expenses, returns, net purchases, payments made in the period and the current open balance.
   - Access: statements and the ledger need accounting access (Admin, Inventory Manager); AR reports need sales access, AP reports payables access.
3. **CSV safety:** exported cells that begin with `=`, `+`, `-` or `@` (and are not plain numbers) are prefixed with `'` so spreadsheet programs do not run them as formulas.

### 11f. Adding a Missing Vendor, Customer, Item, Account or Warehouse From a Dropdown
If what you need is not in a dropdown, you do not have to leave the screen:
1. Pick **`+ Add new …`** at the bottom of the dropdown, or click the **`+`** button next to it.
2. Fill in the short form and click **Save & select**. The new record is created and selected in that dropdown; the form you were filling in keeps everything you had already entered.
3. It is a normal record, saved the same way as from its own screen, with the same checks (e.g. duplicate SKU or account code is refused) and audit trail. It appears straight away in its home screen and in every other dropdown:

| Created from a… | Appears in | Who can add |
| --- | --- | --- |
| Vendor dropdown (Bills, Bill Payments, Expenses, Purchase Orders, Purchase Returns, Fixed Assets, Recurring) | **Vendors** | Admin, Inventory Manager, Operator |
| Customer dropdown (Quotations, Sales Invoices, Customer Payments, Quick Sale, Recurring) | **Customers** | Admin, Inventory Manager, Operator |
| Item dropdown (Purchase Orders, Quotations / Invoices lines, Stock Adjustments, BOMs, Recurring) | **Inventory** (item catalogue), with zero stock | Users with item edit rights |
| Account dropdown (Journal Entries, Banking, Expenses, Bills, Stock Adjustments, Fixed Assets, Recurring, payment / deposit accounts) | **Chart of Accounts** | Admin |
| Warehouse / location dropdown (Invoices, Quotations, Quick Sale, Sales Returns, Expenses, Transfers destination, Fixed Assets) | **Users & Settings → Locations** | Users with location edit rights |

Notes:
- The quick form only asks for the essentials (e.g. vendor name, phone, email, terms; item SKU, name, type, unit, cost, price). Add addresses, categories, barcodes and other details later on the record's own screen.
- Each dropdown only offers what it can use: a bank/payment account field creates a **Cash / Bank** account, a fixed-asset account field creates a **Fixed Asset** account, a "factory module" field creates a factory module, and so on. Control accounts (Accounts Receivable/Payable, Inventory, GRNI and similar) are never created from a dropdown — set those up in Chart of Accounts.
- The option is hidden if your role cannot create that kind of record, and in pickers that only list items already in stock (e.g. BOM lines with *In-Stock Only* ticked, transfer and return item pickers), since a new item has no stock yet. Document pickers (purchase orders, bills, invoices) and report filters do not have it.

### 11g. Advance Payments on Purchase Orders
You can pay a vendor part (or all) of a purchase order up front and settle the rest when the bill arrives. Admins and Inventory Managers can record advances.

**Paying an advance with a new order**
1. On **Purchase Orders → New Purchase Order**, pick a saved vendor and add the lines.
2. Tick **Pay an advance with this order** in the *Advance Payment* card. Enter the amount (or click 25% / 50% / 100%), the bank or cash account it was **Paid from**, the date, method and reference.
3. Click **Place Order & Pay Advance**. The order is placed and the advance is posted in one step. (Draft orders cannot carry an advance — save as draft first and record the advance from the order page once it is placed.)

**Paying an advance on an existing order**
Open the order. The **Payments & Advances** card shows *Order total*, *Advance paid*, *Applied to bills*, *Unused advance*, *Paid on bills* and *Due*. Click **Record Advance** (available while the order is Ordered, Partially Received or Received).

**Rules and figures**
- *Due* = order total − unused advances − everything paid or credited on the order's posted bills (advances applied to a bill count once). It is never below zero. The Purchase Orders list shows the **Advance** and **Due** for every order.
- A new advance can never be more than the current *Due*, so total advances never exceed the order total and you cannot pre-pay an order whose bill is already paid.
- Each advance gets a number (`QST-ADV-…`) and posts **Dr 1450 Advances to Vendors / Cr Bank**.
- When a bill for that order is posted, unused advances are applied to it automatically (oldest first): **Dr Accounts Payable / Cr 1450**, so the bill's balance due drops by the advance. Untick **Apply PO advance** in the bill or *Post* dialog to keep the advance for a later bill. The bill details list the advances applied.
- **Un-apply** (on the order's advance list) undoes an application and puts the amount back on the advance and on the bill's balance due.
- **Refund** records the vendor returning the whole unused amount of an advance (**Dr Bank / Cr 1450**); it can be done once per advance.
- **Reverse** cancels an advance recorded by mistake. It is only possible while the advance has not been applied or refunded.
- An order cannot be cancelled while it still holds an unused advance — refund or reverse it first. A bill that has advances applied cannot be reversed until they are un-applied.
- **Vendors** shows each vendor's open (unused) advances, and the Bills page checks that account 1450 agrees with the open advances.

**From receiving to paying (the normal flow)**
Purchase order → **Receive Goods** → vendor bill → bill payment. Receiving puts stock in and creates the liability for goods not yet billed (GRNI); the bill turns that into Accounts Payable; the payment settles it.
1. On the order, click **Receive Goods** and **Confirm Stock Receipt**.
2. A *Goods received* prompt appears. Click **Create Vendor Bill** to open a new bill already filled in from the order: vendor, order, the received-but-unbilled lines and the supplier invoice ref you typed when receiving. Click **Later** if the vendor's invoice has not arrived yet; use **Create Vendor Bill** on the order whenever it does.
3. Check the lines against the vendor's invoice and **Save & Post Bill**. Unused advances are applied automatically.
4. If the bill still has a balance, a *Bill posted* prompt offers **Pay Now** (opens the payment form for that bill) or **Pay Later** (pay it from **Bill Payments** by its due date).

### 11h. Invoice Images, Attachments & the Documents Folder
**Attaching files**
- **Vendor bills:** in *New Vendor Bill*, click **Attach invoice image / PDF** under *Vendor Invoice #*. Files can also be added or removed later in the bill's detail view (even after posting: attachments don't change the accounting).
- **Expenses:** in the expense form or the expense detail.
- **Sales invoices:** in the invoice detail (**Documents**).
- Accepted: photos/scans (JPG, PNG, WebP, GIF, BMP, TIFF) and PDF, up to 15 MB each, 20 per document.

**Image optimization:** every image is converted to **WebP**, turned upright (phone rotation), shrunk to at most 2400 px on the long side and stripped of metadata, typically a fraction of the original size while staying readable. PDFs are stored unchanged. The tile shows the new size and the original.

**Documents folder (`Reports → Documents`):** files are organised by **month → Clients / Vendors → party**, using the document's date (bill / expense / invoice date):
```
December 2026
  Clients / Bengal Retail Ltd / QST-INV-000040_….pdf
  Vendors / DESCO / QST-EXP-000006_….webp
```
Click a folder to see its files; click a file to open it, or its number to open the bill / expense / invoice. Bills and expenses go under **Vendors** (an expense without a saved vendor uses the payee name), sales invoices under **Clients**.

**Who sees what:** everyone with access to bills (`payables`), expenses or sales invoices sees those documents' files; uploading and removing needs the matching write permission. Removing a file hides it everywhere but keeps it on the server for the audit log.

**Server & backups:** files live in the `attachments` Docker volume (`qistarah_attachments` on the production server: create it once with `docker volume create qistarah_attachments`). The backup scripts now save a `qistarah_attachments_<date>.tar.gz` next to the database dump; restore it with `docker compose exec -T backend tar xzf - -C /app/data < qistarah_attachments_<date>.tar.gz`.

### 11i. Branches (`Administration → Branches`)
The system runs one company with several **branches** (shops / sites). After the upgrade everything existing belongs to the **Head Office** branch (`HO`).

**Managing branches (admins):** open **Branches** to add or edit a branch: code (letters/digits, saved in capitals), name, Bangla name, address, phone, invoice prefix, VAT BIN, *Price lock* (the branch must use head-office prices), *Head office* and *Active*. Codes and invoice prefixes must be unique.
- There is always exactly one head office. To move it, tick *Head office* on another branch; the old one is unset automatically. The head office cannot be deactivated.
- A branch whose locations still hold stock cannot be deactivated.
- A branch that is sending or receiving a transfer still in transit (or partially received) cannot be deactivated; receive it or close its shortfall first.

**User access** (needs both branch and user management rights): in the *User Access* list click **Edit access** next to a user, tick the branches they may work in and choose their **default** branch. New users start with the head office as their only (default) branch. Admins can see every branch.

**Choosing the active branch:** when you have more than one branch, a branch picker appears in the top bar. Locations and the stock screens follow the selected branch: stock balances, item stock totals, stock movements, stock adjustments, transfers and the scanner only show (and only act on) the selected branch's locations; a location of another branch is "not found". **Purchasing and payables are branch-aware too**: purchase orders and their receipts, vendor bills, vendor payments, PO advances, expenses (including edits) and purchase returns belong to the branch selected when they are created, post their accounting entries on that branch, and are only listed and opened in that branch (another branch's document is "not found"). A receipt, bill, payment, advance or return always stays in the branch of the order or bill it belongs to: receive and bill a branch's PO from that branch, pay only that branch's bills in one payment, and pick only that branch's warehouses. Vendors are shared by all branches; the vendor list shows each vendor's open balance for the selected branch(es). Attachments of bills and expenses follow their document's branch. **Sales is branch-aware too**: quotations, sales invoices, customer payments, sales returns and Quick Sale belong to the branch selected when they are created, post their accounting and stock entries on that branch, use only that branch's warehouses, and are only listed and opened in that branch. Converting a quotation keeps its branch (switch to the quotation's branch to convert it); a payment can only settle invoices of its own branch (record one payment per branch); a return is made in the invoice's branch and restocks into one of that branch's warehouses. Customers (including the Quick Sale *Walk-in Customer*) are shared by all branches; the customer list shows open balances for the selected branch(es), but a customer's **credit limit covers all branches together** (open invoices in every branch count). Invoice attachments follow the invoice's branch. **Banking, recurring templates, fixed assets and reports are branch-aware too**: bank transactions (deposits, withdrawals and transfers between two bank accounts) belong to the branch selected when they are recorded and post on it; bank accounts themselves are shared by all branches; registers and uncleared counts show the selected branch(es) only, and the account card shows the company balance under **All branches** but the branch's **net activity** on the account otherwise (labelled "Branch net activity (not the bank balance)"; it can be negative when the branch pays from a shared account). **Bank reconciliation is company-wide**: a bank statement covers every branch's entries, so only users who can see all branches reconcile; the Reconcile screen lists the account's entries of every branch with their branch code (one session in progress per account). The GL / AP / AR / transfer reconciliation checks and the chart of accounts' company balances are also for those users; others see account balances of their branch(es). A manual journal line on another branch is balanced automatically through Inter-branch Clearing (`1495`: two extra "Inter-branch clearing" lines), so each branch's books balance; a journal shows only the lines of the branches you can see, plus a note of how many lines of other branches are hidden. A branch cannot be deactivated while it holds fixed assets (not disposed or voided) or an open Inter-branch Clearing balance. Opening account balances cannot be imported on control accounts (receivables, payables, inventory, clearing...): enter opening invoices, bills or the opening stock import instead. Manufacturing, assembly, disassembly and shipments work on the **Head Office** only (select Head Office); serials and serial barcodes follow their warehouse's branch. A recurring template belongs to the branch it was created in, and its drafts are created in that branch. A fixed asset belongs to the branch it was registered in (its warehouse must be in that branch); assets from before branches count as Head Office. **Depreciation runs are company-wide**: only users who can see all branches run or reverse them; each asset's depreciation posts on its own branch. Opening stock imports may only use warehouses of the selected branch (admins choose **All branches** to import several branches in one file; a row without a warehouse code uses the branch's main warehouse); opening account balances post on the selected branch. Reports follow the selected branch and show which branches they cover ("Branches: …"): stock, valuation and purchase-order reports cover that branch's warehouses and orders; the P&L, trial balance, account ledger, AR / AP aging and sales / purchases reports cover that branch's entries and documents (each branch's trial balance balances on its own). **The balance sheet is consolidated**: with several branches it opens only under **All branches**. Reports of the hidden modules (manufacturing, shipments, components) are Head Office reports. CSV exports use the selected branch too. Admins also get **All branches** (view only: lists then show a small branch code next to each document number; to create, post, pay or reverse something, pick a single branch). The choice is per browser tab, so two tabs can work in different branches.

**Locations:** every location belongs to a branch. A new top-level location goes to the active branch; a child location always belongs to its parent's branch.

### 11j. Roles & Permissions (`Administration → Roles`)
Only the **Super Admin** (or a role holding *Manage roles*) sees this page.

- The list shows every role, its code, data scope, number of permissions and number of users. **System** roles are built in: they can be edited but not deleted. The **Super Admin** role is read-only apart from its name, description and discount limits: it always holds every permission.
- **New Role / Edit:** give a code (lower-case letters, digits and `_`, fixed once saved), a name, an optional Bangla name and description, the **data scope** and the permissions. The permission matrix is grouped by module; the module checkbox ticks or clears the whole module. Permissions marked **Sensitive** (posting, approvals, overrides, cost prices, user and role management...) deserve extra care. Permissions marked **Needs costs** (vendor bills and payments, purchase returns, recurring templates, PO advances) show supplier prices and require *View cost prices and margins* on the same role: if one is ticked without it, a red message explains why Save is disabled and an **Add costs:read** button fixes it.
- **Data scope:** *Assigned branches* (default) lets users switch between the branches assigned to them; *Default branch only* locks users to their default branch; *All branches* is only allowed for roles that hold *Work across all branches*.
- **Discount limits** count at the counter (see 11k): the highest discount on one product (%), on the whole bill with all its discounts together (%), and the highest amount per bill. Empty means no limit. They start with 5% for Cashier and 15% for Branch Manager; Owner and Super Admin have no limit. A role with *Override discount limit* has no limit either. They do not count on the Sales Invoices page.
- **Allow only one signed-in device per user:** signing in on a new device signs the user out of the others. It is on for **Cashier** and off for the other roles; a change works from the user's next sign-in. If the same rule is switched on in *Users & Settings*, it applies to everybody whatever the role says.
- Changes to permissions and data scope apply on the user's next action; no new login is needed.
- Safety rules: a role that users still hold cannot be deleted or deactivated (reassign them first); at least one active Super Admin must always remain, so the last one cannot be demoted or deactivated; you can only grant permissions you hold yourself, only a Super Admin can make someone a Super Admin, and a user who holds permissions you do not have cannot be edited by you. Every role change and every change of a user's role is written to the audit log.
- **Reopening an accounting period** now needs its own permission (*Reopen accounting periods*), held by the Super Admin only; closing a period still needs *Close accounting periods*.

### 11k. Cash Drawers, Payment Methods & Day Close

**First setup (owner, once per branch):** open `Administration → Counters & Payments` with one branch chosen at the top.

1. **Where is cash kept outside the drawers?** Choose the account of the safe or cash box and click **Save safe**. It must only hold cash, so no bank or bKash account.
2. **Add counter:** a short code (for example `C1`), a name and the usual change money. The branch manager can do this too.
3. **Payment methods:** Cash is always on. For Card, Bank transfer, bKash, Nagad and Rocket click **Edit**, choose where the money arrives, enter the charge in %, and switch it on.
   - The shop pays the charge: the customer pays the normal price, and the charge is booked as the cost *6110 Payment Charges*.
   - With "The cashier must enter the transaction ID" on, one bKash, Nagad or Rocket transaction can be used only once.

As soon as a branch has a counter, everybody who sells there with Quick Sale opens a cash drawer first. Branches without counters work as before.

**Every day (`Sales → Cash Drawer`):**

- **Open drawer:** choose the counter, count the change money from the safe and enter it. One person has one open drawer, and one counter is used by one person.
- **Move cash to safe / Get change from safe:** use these when the drawer is too full or has no change.
- **Close drawer:** count all cash in the drawer, by notes and coins or as one total, and put it all in the safe. Only then the page shows if it is short, over or exact. The difference is booked in *6400 Cash Over / Short*.

**Selling at the counter (`Sales → Quick Sale`):**

1. Scan or choose the products. The buttons above the products show one category. The price comes from the Price List. Only a role with *Override selling price* can type another price.
2. **Discount:** enter it next to a product, or under *Discount on the bill*. Click **%** to change to ৳ and back. The discount on the bill is shared over all products, so a product that comes back is refunded at the price that was really paid.
   - **Offers** come by themselves. The name of the offer and the saving are shown at the product and on the receipt. "1 more free" means the customer can take another piece at no cost. "Offer only" means no other discount is possible on this product.
3. **Payment:** choose the method. With **Split payment** the customer pays in several ways, for example ৳100 cash and the rest with bKash. Leave one amount empty: it takes what is left. Enter *Cash received* to see the change.
4. Click **Complete sale**. The invoice and all payments are saved together, or nothing is saved. If the connection is lost, press the button again: the sale is not saved twice.
5. **Print receipt** prints on 80 mm paper, or choose **A4 paper**. Tick *Print every receipt by itself on this computer* to skip this click. **Last receipt** at the top of the page shows the last bill again, until you leave the page.

**Print a bill again:** click **Print again** at the top of Quick Sale and type the last digits of the number, or the name or phone of the customer.

- Only the first print is the original. Every later print says COPY, and the system keeps who printed it and when.
- Cashiers can print bills and returns of today. For an older one ask the branch manager, the owner or the Super Admin.
- When the paper jams, print again. That paper says COPY too.
- Counter bills from before this function existed always print as COPY.
- The paper of an old bill also shows payments and returns since then, and what is still to be paid. A cancelled bill says CANCELLED.
- In the office, use the printer button in `Sales → Sales Invoices` and `Sales → Sales Returns`.

**Logo and language of the paper:** under `Users & Settings → System & Scale → Receipts and invoices` choose English, Bangla or both, and enter the shop name in Bangla and the logo. A branch can have its own logo under `Administration → Branches`; its address, phone and BIN are also entered there. Products, offers and payment methods print in Bangla only when their Bangla name is filled in.

**Keys at the counter.** The cursor waits in the search box, so you can scan at any time.

| Key | What it does |
|---|---|
| F2 or Esc | Back to the search box |
| F3 | Customer |
| F4 | Put the bill on hold |
| F6 | Bills on hold |
| F7 | Type the quantity of the chosen product |
| F8 | Payment |
| F9 | Customer pays exact cash |
| Ctrl + Enter | Complete sale |
| Up, Down | Choose a product on the bill (search box empty) |
| + and - of the number block | One more, one less |
| Delete | Remove the chosen product |

**Customer:** type the name or a part of the phone number and choose. For a new customer click the button beside the box and enter name and phone number. A number that is already known is not added twice. Without a customer the bill is for a walk-in customer.

**Bill on hold:** when a customer forgot something, click **Hold bill**, write a short note if you like (for example "red bag"), and serve the next customer. The bill gets a number. **On hold** shows all waiting bills of the branch; **Take back** brings one to your screen. Any cashier of the branch can take it, but only one. Remove a bill when the customer does not come back.

- A bill on hold keeps no goods back and no price. Both are checked again when you take it back.
- Finish or hold the bill on your screen before you take another one back.
- Day Close reminds the manager when bills are still on hold.

**Goods come back, or the customer wants something else:** click **Return / exchange** at the top of Quick Sale.

1. Find the bill: type the last digits of its number, or the name or phone of the customer. Only bills of your own branch are found.
2. Choose how many of each product come back and their condition. Only *Good, can be sold again* goes back into the stock. Enter a reason and click **Continue**.
3. **Return:** choose how the money goes back: cash, bKash or another method, or *Keep as credit* for a customer with a name. **Split the amount** uses several ways.
4. **Exchange:** scan the new products instead. Only the difference is paid or given back.
5. Click **Ask for approval**. A manager must approve every return. Then finish and print the paper.

- The customer gets the price that was really paid, after all discounts.
- **Goods of an offer:** the goods that the customer keeps must still earn the offer. With "buy 1, get 1 free", one of two cups gives nothing back, because the other cup alone costs its full price. Both cups give all the money back. To swap one cup, take both back and scan two new ones.
- If the old bill is not fully paid, the goods first lower what is still owed. Only the rest is given back.
- Goods can come back for 7 days after the sale. After that only the owner or the Super Admin can approve. The number of days is under `Users & Settings → System & Scale → Returns`; leave it empty for no limit.
- If you send money back with bKash or a similar method and pay a fee for it, enter the fee as an expense.

**Credit of a customer:** choose the customer at the counter and tick *Use the credit of this customer*. Credit can be used only in the branch where the goods came back. The office can pay it out under `Sales → Sales Returns` with **Give money back**. *Undo* beside a refund is only for a refund that did not really happen.

**Cancel a whole bill:** only on the same shop day, and a manager must approve. Click **Return / exchange**, choose the bill, then **Cancel the whole bill**. All goods go back into the stock, and the page shows what to give back and how: always the way it was paid. The bill stays in the books as cancelled. On a later day, or when a part came back already, take the goods back instead.

**When a manager must approve:** a return, a cancelled bill, a discount above your limit, or a customer who pays later. Click **Ask for approval**. The manager types their own username and password on your screen; you stay signed in. The approval counts for this bill only, for 10 minutes. If you change the bill, ask again. A manager can approve up to their own limit; above that, the owner must approve. Nobody can approve their own bill.

**The customer pays later:** first choose the customer by name, then tick *The customer pays the rest later* and enter what is paid now (or nothing). A walk-in customer cannot pay later. The credit limit of the customer still counts. Receive the rest later under `Sales → Customer Payments`.

**Minimum price:** a discount below the minimum price of a product is refused, also with an approval. Only the Super Admin can allow it, with a reason.

**Cash and bank book (`Accounting → Cash & Bank Book`):** shows all money that came in and went out. It is for the branch manager, the accountant, the owner and the Super Admin, and changes nothing.

1. Choose the days: *Today*, *Yesterday*, *Last 7 days*, *This month*, or your own dates (at most one year).
2. The list shows every cash drawer, safe, bKash/Nagad/Rocket wallet and bank account with the money at the start, in, out and at the end.
3. Click an account, or a whole group such as *All cash (drawers and safe)*. **Every entry** shows each bill, expense and payment with the balance after it. **Per day** and **What for** show totals.
4. **Print** prints what you see on A4 paper. **CSV** opens in Excel and has every entry.

- *All cash* leaves out money that only went from a drawer to the safe or back, so nothing counts twice. Click one account to see those moves. *Difference at closing* is cash that was missing or too much when a drawer was counted.
- For bKash and similar you see the amount that arrives in the wallet, after the charge. Compare the reference with the transaction id in the app.
- With one branch chosen you see only the entries of that branch. Choose *All branches* for the full balance of a shared bank account.

**Offers (`Sales → Offers`):** the owner and the Super Admin make them; cashiers and managers can see them.

1. Click **New offer** and enter the name as it should stand on the receipt.
2. Choose the kind:
   - *Percentage off*: for example 10% off all cups.
   - *Buy some, get some free*: for example buy 1, get 1 free. It counts pieces of the same product, and the cheapest pieces are free.
   - *More pieces, more discount*: for example 5% from 6 pieces and 10% from 12. The percentage counts for all pieces.
   - *Special price*: the price of one piece. A carton counts as its pieces. Goods that cost less already keep their price.
3. Choose the products, the categories (with everything below them) or every product. "Every product" leaves out services.
4. Choose the first and last day, and the branches. Without a last day the offer runs until you stop it.
5. If products go below their minimum price, the page lists them. Tick the box to allow it. Otherwise the offer cannot be saved.

- A product gets only one offer: the one that saves the customer the most.
- No other discount is possible on goods of an offer, unless you allow it in the offer. Then the usual limits count, and the minimum price holds.
- Customers with their own price group (wholesale, dealer) get an offer only when you tick it.
- A price typed by hand gets no offer.
- If you raise a minimum price later and the offer would go below it, the offer leaves that product out until you open the offer and allow it.
- **Change** and **Stop** count from the next bill. Old bills stay as they are, and a return uses the offer as it was at the sale.
- The list shows how many bills used each offer and how much customers saved.
- Offers work at the counter only, not for Sales Invoices, Quotations or branches without counters.

**End of the day (`Sales → Day Close`, manager and owner):**

1. Every drawer of the day must be closed. The manager can count and close a drawer that somebody left open.
2. If a drawer was counted wrong, click **Reopen**, give a reason, and count it again.
3. Count the cash in the safe and enter it. A difference of ৳1 or more, in the safe or in a drawer, needs a note. A difference in the safe is only written down; it does not change the accounts.
4. Click **Close the day**. After this, cash of the safe cannot change on that date or before it. Only the owner or Super Admin can reopen a day, and only the latest one.

**Sales after midnight** count for the day the shop opened. The day normally ends at 06:00. The Super Admin can change this in `Users & Settings → System & Scale → Shop Day`. A drawer that is still open after that time must be counted and closed before it can be used again.

**A wrong payment:** reverse it as usual. If its drawer is already closed, the cash is taken from the safe.

**If the safe is below zero in the accounts**, some cash was never entered (for example cash you started with). The shop can still work, and Day Close shows a warning. Ask your accountant to correct it.
