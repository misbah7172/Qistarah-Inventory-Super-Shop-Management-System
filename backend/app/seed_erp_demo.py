"""ERP demo dataset: about 5 records per module, posted through the real API.

Every document goes through the same endpoints, validation and GL posting as the UI,
so the ledger, stock and all reconciliation checks stay consistent. Records use a
``DEMO`` prefix / "(Demo)" names and never touch existing data. Idempotent: it does
nothing if the demo data is already present.

Run from ``backend/`` on the host (needs the dev dependencies for the HTTP client):

    uv run python -m app.seed_erp_demo

It acts as the first active admin, and as an active inventory manager (if one exists)
for the maker-checker stock adjustment request.

NOTE: posted documents are immutable. Demo data in a real company database can only be
removed with reversals, so run this against a test / training database.
"""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import select

from app.core.database import SessionLocal
from app.domain.permissions import BRANCH_MANAGER, SUPER_ADMIN
from app.models.auth import User
from app.models.catalogue import InventoryItem
from app.models.role import Role

Y = 2026
MARKER_SKU = "DEMO-RTR-01"


def d(month: int, day: int) -> str:
    return date(Y, month, day).isoformat()


class DemoSeeder:
    def __init__(self, client: Any, users: dict[str, User], holder: dict[str, User]) -> None:
        self.c = client
        self.users = users
        self.holder = holder
        self.log: list[str] = []

    # ------------------------------------------------------------------ http
    def as_user(self, key: str) -> None:
        self.holder["user"] = self.users[key]

    def req(self, method: str, path: str, body: Any = None, *, key: str | None = None) -> Any:
        headers = {"Idempotency-Key": key} if key else None
        r = self.c.request(method, f"/api{path}", json=body, headers=headers)
        if r.status_code >= 400:
            raise RuntimeError(f"{method} {path} -> {r.status_code}: {r.text}")
        return r.json() if r.content else None

    def post(self, path: str, body: Any = None, **kw: Any) -> Any:
        return self.req("POST", path, body, **kw)

    def get(self, path: str) -> Any:
        return self.req("GET", path)

    def note(self, msg: str) -> None:
        self.log.append(msg)
        print(f"  - {msg}")

    # ------------------------------------------------------------------ run
    def run(self) -> None:
        self.as_user("admin")
        acc = {a["code"]: a["id"] for a in self.get("/accounting/accounts")}
        self.acc = acc
        locs = {loc["code"]: loc["id"] for loc in self.get("/locations")}
        main = locs.get("MAIN") or next(iter(locs.values()))

        print("Setup")
        if "3200" not in acc:
            acc["3200"] = self.post("/accounting/accounts", {
                "code": "3200", "name": "Owner's Capital", "account_type": "equity",
                "account_subtype": "owner_equity",
                "description": "Capital contributed by the owners",
            })["id"]
        self.post("/banking/transactions", {
            "transaction_type": "deposit", "bank_account_id": acc["1010"],
            "offset_account_id": acc["3200"], "transaction_date": d(1, 2),
            "amount": "5000000", "payee_name": "Owner capital (Demo)",
            "memo": "Opening capital injection",
        })
        self.post("/banking/transactions", {
            "transaction_type": "transfer", "bank_account_id": acc["1010"],
            "to_bank_account_id": acc["1000"], "transaction_date": d(1, 3),
            "amount": "50000", "memo": "Petty cash float",
        })
        ctg = self.post("/locations", {"code": "DEMO-CTG", "name": "Chattogram Warehouse (Demo)"})
        syl = self.post("/locations", {"code": "DEMO-SYL", "name": "Sylhet Warehouse (Demo)"})
        self.note("capital 5,000,000 + petty cash 50,000; 2 warehouses")

        vendors = [
            self.post("/recipients", {"recipient_type": "vendor", "name": n,
                                      "payment_terms_days": t, "phone": p})
            for n, t, p in [
                ("Dhaka Network Supplies (Demo)", 30, "01711000001"),
                ("Bengal Power Systems (Demo)", 45, "01711000002"),
                ("Delta Cable Co. (Demo)", 30, "01711000003"),
                ("Rahman Office Mart (Demo)", 15, "01711000004"),
                ("CloudHost BD (Demo)", 30, "01711000005"),
            ]
        ]
        customers = [
            self.post("/recipients", {
                "recipient_type": "customer", "name": n, "payment_terms_days": t,
                "credit_limit": cl, "phone": p,
                "initial_address": {"label": "HQ", "address_line": addr, "city": city,
                                    "country": "Bangladesh", "is_default": True},
            })
            for n, t, cl, p, addr, city in [
                ("Apex Textiles Ltd (Demo)", 15, "1500000", "01811000001", "12 Tejgaon I/A",
                 "Dhaka"),
                ("Green Valley School (Demo)", 30, "500000", "01811000002", "Road 7, Uttara",
                 "Dhaka"),
                ("Metro Clinic (Demo)", 15, "400000", "01811000003", "Agrabad C/A",
                 "Chattogram"),
                ("Sunrise Hotels (Demo)", 30, None, "01811000004", "Zindabazar", "Sylhet"),
                ("Karim Traders (Demo)", 15, "200000", "01811000005", "Station Road",
                 "Rajshahi"),
            ]
        ]
        V = {v["name"].split(" (")[0]: v["id"] for v in vendors}
        C = {c["name"].split(" (")[0]: c["id"] for c in customers}
        self.note("5 vendors, 5 customers")

        items = {}
        for sku, name, itype, cost, price, minq in [
            ("DEMO-RTR-01", "Wi-Fi 6 Router (Demo)", "finished_device", "2800", "4200", "10"),
            ("DEMO-SW-24", "24-Port Gigabit Switch (Demo)", "finished_device", "9500", "13500",
             "4"),
            ("DEMO-CAT6", "Cat6 Cable Box 305m (Demo)", "component", "6000", "8500", "5"),
            ("DEMO-UPS-1K", "Online UPS 1kVA (Demo)", "finished_device", "7200", "10500", "3"),
            ("DEMO-SVC-INST", "Network Installation Service (Demo)", "service", "0", "3000",
             "0"),
        ]:
            items[sku] = self.post("/items", {
                "sku": sku, "name": name, "item_type": itype, "unit_of_measure": "pcs",
                "is_serialized": False, "unit_cost": cost, "selling_price": price,
                "min_stock_threshold": minq,
            })["id"]
        self.note("5 products (4 stocked + 1 service)")

        # ------------------------------------------------------------- buying
        print("Purchasing")

        def po(vendor: str, lines: list[tuple[str, str, str]], ref: str) -> Any:
            return self.post("/purchase-orders", {
                "vendor_id": V[vendor], "destination_location_id": main,
                "submit_immediately": True, "supplier_ref": ref,
                "items": [{"item_id": items[s], "quantity_ordered": q, "unit_cost": c}
                          for s, q, c in lines],
            })

        def receive(p: dict[str, Any], qty: str, when: str) -> Any:
            return self.post(f"/purchase-orders/{p['id']}/receive", {
                "receipt_date": when,
                "lines": [{"po_item_id": p["items"][0]["id"], "quantity_received": qty}],
            })

        po1 = receive(po("Dhaka Network Supplies", [("DEMO-RTR-01", "40", "2800")], "DNS-881"),
                      "40", d(9, 5))
        po2 = receive(po("Dhaka Network Supplies", [("DEMO-SW-24", "15", "9500")], "DNS-902"),
                      "15", d(9, 10))
        po3 = receive(po("Delta Cable Co.", [("DEMO-CAT6", "20", "6000")], "DC-55"), "20",
                      d(9, 12))
        po4 = receive(po("Bengal Power Systems", [("DEMO-UPS-1K", "20", "7200")], "BPS-17"),
                      "12", d(9, 15))
        po("Bengal Power Systems", [("DEMO-UPS-1K", "10", "7300")], "BPS-31")  # open PO
        self.note("5 POs: 3 fully received, 1 partially received (12/20), 1 open")

        def bill_for(p: dict[str, Any], when: str, due: str, inv_no: str) -> Any:
            rl = p["receipts"][0]["lines"][0]
            return self.post("/payables/bills", {
                "vendor_id": p["vendor_id"], "purchase_order_id": p["id"],
                "vendor_invoice_number": inv_no, "bill_date": when, "due_date": due,
                "post_immediately": True,
                "lines": [{"po_receipt_line_id": rl["id"], "quantity": rl["quantity_received"],
                           "unit_price": rl["unit_cost"]}],
            })

        b1 = bill_for(po1, d(9, 6), d(10, 6), "DNS-INV-1001")
        b2 = bill_for(po2, d(9, 11), d(10, 11), "DNS-INV-1012")
        b3 = bill_for(po3, d(9, 13), d(10, 13), "DC-INV-310")
        bill_for(po4, d(9, 16), d(11, 30), "BPS-INV-77")
        self.post("/payables/bills", {
            "vendor_id": V["CloudHost BD"], "vendor_invoice_number": "CH-2026-12",
            "bill_date": d(12, 1), "due_date": d(12, 31), "post_immediately": True,
            "lines": [{"account_id": acc["6000"], "description": "Cloud hosting Dec 2026",
                       "quantity": "1", "unit_price": "18000"}],
        })
        self.note("5 vendor bills (4 matched to PO receipts, 1 hosting expense)")

        self.post("/payables/payments", {
            "vendor_id": V["Dhaka Network Supplies"], "payment_date": d(9, 20),
            "payment_account_id": acc["1010"], "payment_method": "bank_transfer",
            "reference_number": "TRF-0920",
            "allocations": [{"bill_id": b1["id"], "amount_applied": b1["total"]}],
        })
        self.post("/payables/payments", {
            "vendor_id": V["Dhaka Network Supplies"], "payment_date": d(10, 15),
            "payment_account_id": acc["1010"], "payment_method": "cheque",
            "reference_number": "CHQ-4471",
            "allocations": [{"bill_id": b2["id"], "amount_applied": "100000"}],
        })
        self.note("2 bill payments (1 full, 1 partial); 3 bills left open for AP aging")

        self.post("/payables/purchase-returns", {
            "vendor_id": V["Delta Cable Co."], "purchase_order_id": po3["id"],
            "vendor_bill_id": b3["id"], "location_id": main, "return_date": d(9, 25),
            "reason": "2 cable boxes with damaged reels",
            "lines": [{"item_id": items["DEMO-CAT6"],
                       "po_receipt_line_id": po3["receipts"][0]["lines"][0]["id"],
                       "quantity": "2"}],
        })
        self.note("1 purchase return (2 cable boxes credited on the Delta bill)")

        for when, payee, vendor, account, pay, method, desc, amount in [
            (d(10, 5), "DESCO", None, "6000", "1010", "bank_transfer", "Electricity Sep",
             "8500"),
            (d(10, 7), "Link3 Internet", None, "6000", "1010", "bank_transfer",
             "Office internet", "3500"),
            (d(11, 3), "Padma Filling Station", None, "6000", "1000", "cash",
             "Delivery van fuel", "4200"),
            (d(11, 12), None, "Rahman Office Mart", "6000", "1010", "card",
             "Printer paper & toner", "2750"),
            (d(12, 5), "Sundarban Courier", None, "6000", "1000", "cash", "Courier charges",
             "1800"),
        ]:
            self.post("/expenses", {
                "payee_name": payee, "vendor_id": V[vendor] if vendor else None,
                "expense_date": when, "payment_account_id": acc[pay],
                "payment_method": method,
                "lines": [{"account_id": acc[account], "description": desc, "amount": amount}],
            })
        self.note("5 expenses (bank, cash, card)")

        # ------------------------------------------------------- stock moves
        print("Stock")
        x1 = self.post("/transfers", {
            "source_location_id": main, "dest_location_id": ctg["id"],
            "notes": "Stock Chattogram branch", "dispatch_immediately": True,
            "lines": [{"item_id": items["DEMO-RTR-01"], "quantity": "10"},
                      {"item_id": items["DEMO-SW-24"], "quantity": "3"}],
        })
        self.post(f"/transfers/{x1['id']}/receive", {"lines": [
            {"transfer_line_id": ln["id"], "quantity_received": ln["quantity_dispatched"]}
            for ln in x1["lines"]
        ]})
        x2 = self.post("/transfers", {
            "source_location_id": main, "dest_location_id": syl["id"],
            "notes": "UPS units for Sylhet hotel project", "dispatch_immediately": True,
            "lines": [{"item_id": items["DEMO-UPS-1K"], "quantity": "4"}],
        })
        self.post(f"/transfers/{x2['id']}/receive", {"lines": [
            {"transfer_line_id": x2["lines"][0]["id"], "quantity_received": "4"}
        ]})
        self.post("/transfers", {
            "source_location_id": main, "dest_location_id": ctg["id"],
            "notes": "Cable boxes on the way to Chattogram", "dispatch_immediately": True,
            "lines": [{"item_id": items["DEMO-CAT6"], "quantity": "4"}],
        })
        self.note("3 transfers (2 received, 1 still in transit)")

        requester = "manager" if "manager" in self.users else "admin"
        self.as_user(requester)
        adj = self.post("/inventory/adjustments", {
            "location_id": main, "reason_category": "shrinkage",
            "reason_notes": "Cycle count: one router missing",
            "lines": [{"item_id": items["DEMO-RTR-01"], "counted_qty": "29"}],
        })
        self.as_user("admin")
        self.post(f"/inventory/adjustments/{adj['id']}/approve",
                  {"decision_notes": "Confirmed by recount"})
        self.note(f"stock adjustment requested by {self.users[requester].username}, "
                  "approved by admin")

        # -------------------------------------------------------------- selling
        print("Sales")

        def quote(cust: str, lines: list[tuple[str, str]], when: str,
                  disc: str = "0") -> Any:
            return self.post("/sales/quotations", {
                "customer_id": C[cust], "location_id": main, "quote_date": when,
                "valid_until": None, "terms": "50% advance, balance on delivery",
                "lines": [{"item_id": items[s], "quantity": q, "discount_percent": disc}
                          for s, q in lines],
            })

        q1 = quote("Apex Textiles Ltd", [("DEMO-RTR-01", "10"), ("DEMO-SW-24", "4"),
                                         ("DEMO-SVC-INST", "1")], d(10, 3), "5")
        q2 = quote("Green Valley School", [("DEMO-UPS-1K", "6"), ("DEMO-CAT6", "2")], d(10, 15))
        q3 = quote("Metro Clinic", [("DEMO-SW-24", "3"), ("DEMO-UPS-1K", "2")], d(11, 10))
        q4 = quote("Sunrise Hotels", [("DEMO-RTR-01", "8")], d(12, 8))
        quote("Karim Traders", [("DEMO-CAT6", "2")], d(12, 12))
        self.req("PATCH", f"/sales/quotations/{q4['id']}", {"status": "sent"})

        def convert(q: dict[str, Any], when: str, due: str) -> Any:
            return self.post(f"/sales/quotations/{q['id']}/convert-to-invoice",
                             {"invoice_date": when, "due_date": due, "post_immediately": True})

        i1 = convert(q1, d(10, 10), d(10, 25))
        i2 = convert(q2, d(10, 20), d(11, 19))
        convert(q3, d(11, 15), d(11, 30))
        self.note("5 quotations: 3 converted to posted invoices, 1 sent, 1 draft")

        self.post("/sales/invoices", {
            "customer_id": C["Karim Traders"], "location_id": main, "post_immediately": True,
            "invoice_date": d(12, 10), "due_date": d(12, 25),
            "lines": [{"item_id": items["DEMO-RTR-01"], "quantity": "5"}],
        })
        i5 = self.post("/sales/invoices", {
            "customer_id": C["Sunrise Hotels"], "location_id": syl["id"],
            "post_immediately": True, "invoice_date": d(12, 15), "due_date": d(12, 30),
            "lines": [{"item_id": items["DEMO-UPS-1K"], "quantity": "2"}],
        })
        self.note("2 direct invoices (one from the Sylhet warehouse)")

        def receipt(cust: str, inv: dict[str, Any], amount: str, when: str, method: str,
                    ref: str) -> None:
            self.post("/sales/payments", {
                "customer_id": C[cust], "payment_date": when, "deposit_account_id": acc["1010"],
                "payment_method": method, "reference_number": ref,
                "allocations": [{"invoice_id": inv["id"], "amount_applied": amount}],
            })

        receipt("Apex Textiles Ltd", i1, i1["total"], d(10, 28), "bank_transfer", "APX-PAY-1")
        receipt("Green Valley School", i2, "30000", d(11, 25), "cheque", "GVS-CHQ-88")
        receipt("Sunrise Hotels", i5, i5["total"], d(12, 18), "bank_transfer", "SUN-TRF-5")
        self.note("3 customer payments (2 full, 1 partial); others open for AR aging")

        rtr_line = next(ln for ln in i1["lines"] if ln["item_id"] == items["DEMO-RTR-01"])
        self.post("/sales/returns", {
            "customer_id": C["Apex Textiles Ltd"], "sales_invoice_id": i1["id"],
            "location_id": main, "return_date": d(11, 2), "reason": "Unit not needed",
            "lines": [{"sales_invoice_line_id": rtr_line["id"], "quantity": "1",
                       "condition": "good_condition"}],
        })
        self.note("1 sales return (good condition, restocked; credit left unapplied)")

        for lines, method, deposit, cust in [
            ([("DEMO-RTR-01", "1")], "cash", None, None),
            ([("DEMO-SW-24", "1")], "card", acc["1010"], None),
            ([("DEMO-CAT6", "1")], "cash", None, None),
            ([("DEMO-RTR-01", "2"), ("DEMO-SVC-INST", "1")], "cash", None, None),
            ([("DEMO-RTR-01", "1")], "bank_transfer", acc["1010"], C["Karim Traders"]),
        ]:
            self.post("/sales/quick-sale", {
                "customer_id": cust, "location_id": main, "payment_method": method,
                "deposit_account_id": deposit,
                "lines": [{"item_id": items[s], "quantity": q} for s, q in lines],
            })
        self.note("5 quick sales (4 walk-in, 1 to Karim Traders)")

        # ------------------------------------------------------------ banking
        print("Banking & accounting")
        for when, ttype, extra, amount, memo in [
            (d(10, 31), "withdrawal", {"offset_account_id": acc["6100"]}, "450",
             "Bank charges Oct"),
            (d(11, 30), "withdrawal", {"offset_account_id": acc["6100"]}, "380",
             "Bank charges Nov"),
            (d(12, 1), "transfer", {"to_bank_account_id": acc["1010"]}, "20000",
             "Cash deposited to bank"),
        ]:
            src = acc["1000"] if ttype == "transfer" else acc["1010"]
            self.post("/banking/transactions", {
                "transaction_type": ttype, "bank_account_id": src, "transaction_date": when,
                "amount": amount, "memo": memo, **extra,
            })
        self.note("5 bank transactions in total (capital, 2 transfers, 2 bank charges)")

        # ------------------------------------------------------- fixed assets
        assets = []
        for name, cat, when, cost, salvage, life, offset in [
            ("Office Furniture Set (Demo)", "Furniture", d(1, 15), "150000", "0", 84, "3000"),
            ("Dell Latitude Laptops x4 (Demo)", "IT Equipment", d(2, 10), "180000", "0", 36,
             "1010"),
            ("Delivery Van (Demo)", "Vehicles", d(3, 5), "2400000", "400000", 60, "1010"),
            ("Rack Server (Demo)", "IT Equipment", d(4, 20), "320000", "20000", 48, "1010"),
            ("Split Air Conditioner (Demo)", "Office Equipment", d(6, 1), "95000", "5000", 60,
             "1010"),
        ]:
            assets.append(self.post("/fixed-assets", {
                "name": name, "category": cat, "location_id": main, "acquisition_date": when,
                "cost": cost, "salvage_value": salvage, "useful_life_months": life,
                "acquisition_offset_account_id": acc[offset],
            }))
        self.post("/fixed-assets/depreciation/run", {"period_end": d(11, 30)})
        self.post(f"/fixed-assets/{assets[4]['id']}/dispose", {
            "disposal_date": d(12, 10), "proceeds": "70000",
            "proceeds_account_id": acc["1010"], "notes": "Sold to staff",
        })
        self.note("5 fixed assets, depreciation Jan-Nov posted, AC disposed (Dec left to run)")

        # ----------------------------------------------------------- reconcile
        reg = self.get(f"/banking/accounts/{acc['1010']}/register")
        stmt = d(9, 30)
        reg_lines = [ln for ln in reg["lines"] if ln["entry_date"] <= stmt]
        ending = sum((Decimal(ln["deposit"]) - Decimal(ln["payment"]) for ln in reg_lines),
                     Decimal("0"))
        rec = self.post("/banking/reconciliations", {
            "bank_account_id": acc["1010"], "statement_date": stmt,
            "statement_ending_balance": str(ending), "notes": "September statement (Demo)",
        })
        self.req("PUT", f"/banking/reconciliations/{rec['id']}/lines",
                 {"journal_line_ids": [ln["journal_line_id"] for ln in reg_lines]})
        self.post(f"/banking/reconciliations/{rec['id']}/complete")
        self.note(f"bank reconciliation to {stmt} completed ({len(reg_lines)} lines)")

        # ------------------------------------------------------------ recurring
        je = {"memo": "Office rent (Demo)", "lines": [
            {"account_id": acc["6000"], "debit": "45000", "credit": "0"},
            {"account_id": acc["1010"], "debit": "0", "credit": "45000"},
        ]}
        templates: list[tuple[str, str, str, str, int | None, dict[str, Any]]] = [
            ("Office rent (Demo)", "journal_entry", "monthly", d(10, 1), None, je),
            ("CloudHost hosting bill (Demo)", "vendor_bill", "monthly", f"{Y + 1}-01-01", 30, {
                "vendor_id": V["CloudHost BD"], "notes": "Monthly hosting",
                "lines": [{"account_id": acc["6000"], "description": "Cloud hosting",
                           "quantity": "1", "unit_price": "18000"}],
            }),
            ("Apex network support (Demo)", "sales_invoice", "monthly", d(12, 1), 15, {
                "customer_id": C["Apex Textiles Ltd"], "location_id": main,
                "lines": [{"item_id": items["DEMO-SVC-INST"], "quantity": "2",
                           "unit_price": "3000"}],
            }),
            ("Annual insurance (Demo)", "journal_entry", "yearly", f"{Y + 1}-01-15", None, {
                "memo": "Insurance premium (Demo)", "lines": [
                    {"account_id": acc["6000"], "debit": "60000", "credit": "0"},
                    {"account_id": acc["1010"], "debit": "0", "credit": "60000"},
                ]}),
            ("Weekly cleaning (Demo)", "journal_entry", "weekly", d(12, 1), None, {
                "memo": "Office cleaning (Demo)", "lines": [
                    {"account_id": acc["6000"], "debit": "2000", "credit": "0"},
                    {"account_id": acc["1000"], "debit": "0", "credit": "2000"},
                ]}),
        ]
        created = []
        for name, ttype, freq, start, due, payload in templates:
            created.append(self.post("/recurring/templates", {
                "name": name, "template_type": ttype, "frequency": freq, "start_date": start,
                "due_in_days": due, "payload": payload,
            }))
        self.req("PATCH", f"/recurring/templates/{created[4]['id']}", {"status": "paused"})
        res = self.post("/recurring/run-due", {})
        self.note(f"5 recurring templates (1 paused); run-due created "
                  f"{len(res['generated'])} draft(s) awaiting approval")

        # ------------------------------------------------- pending for testing
        bal = self.get(f"/inventory/balances?item_id={items['DEMO-CAT6']}&location_id={main}")
        on_hand = Decimal(bal[0]["quantity_on_hand"]) if bal else Decimal("0")
        self.as_user(requester)
        self.post("/inventory/adjustments", {
            "location_id": main, "reason_category": "damaged",
            "reason_notes": "Water-damaged cable box found in store",
            "lines": [{"item_id": items["DEMO-CAT6"], "counted_qty": str(on_hand - 1)}],
        })
        self.as_user("admin")
        self.note("1 stock adjustment left PENDING approval")


def seed() -> None:
    from fastapi.testclient import TestClient

    from app.api.deps import get_current_user
    from app.main import app

    with SessionLocal() as db:
        if db.scalar(select(InventoryItem.id).where(InventoryItem.sku == MARKER_SKU)):
            print("ERP demo data already present - nothing to do.")
            return
        admin = db.scalar(
            select(User).join(Role, Role.id == User.role_id)
            .where(Role.code == SUPER_ADMIN, User.is_active.is_(True))
            .order_by(User.created_at)
        )
        if admin is None:
            raise SystemExit("No active admin user. Create one with: python -m app.cli "
                             "create-admin ...")
        manager = db.scalar(
            select(User).join(Role, Role.id == User.role_id)
            .where(Role.code == BRANCH_MANAGER, User.is_active.is_(True))
            .order_by(User.created_at)
        )
        users = {"admin": admin}
        if manager is not None:
            users["manager"] = manager
        db.expunge_all()

    holder = {"user": users["admin"]}
    app.dependency_overrides[get_current_user] = lambda: holder["user"]
    try:
        with TestClient(app) as client:
            print(f"Seeding ERP demo data as '{admin.username}'...")
            DemoSeeder(client, users, holder).run()
    finally:
        app.dependency_overrides.pop(get_current_user, None)
    print("Done.")


if __name__ == "__main__":
    seed()
