"""Comprehensive tests for Inventory Manager routes, DB integrity, and features."""

import json
import os
import re
import sqlite3
import tempfile
import unittest
from pathlib import Path
from urllib.parse import unquote

_BOOTSTRAP_DIR = tempfile.TemporaryDirectory()
os.environ.setdefault("DATABASE_PATH", os.path.join(_BOOTSTRAP_DIR.name, "bootstrap.db"))

from app import app, csv_cell
from database import db as database


class InventoryAppTestCase(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.db_path = os.path.join(self.tmpdir.name, "test_inventory.db")
        app.config["DATABASE"] = self.db_path
        app.config["TESTING"] = True
        app.config["CSRF_ENABLED"] = True
        database.init_db(self.db_path)
        self.client = app.test_client()

    def tearDown(self):
        self.tmpdir.cleanup()

    def get_csrf(self, path="/"):
        response = self.client.get(path)
        match = re.search(rb'name="csrf_token" value="([^"]+)"', response.data)
        self.assertIsNotNone(match, f"Expected csrf_token on {path}")
        return match.group(1).decode("utf-8")

    def login(self, username="admin", password="admin123"):
        token = self.get_csrf("/login")
        return self.client.post(
            "/login",
            data={"csrf_token": token, "username": username, "password": password},
            follow_redirects=True,
        )

    def test_csrf_required_on_post(self):
        response = self.client.post("/login", data={"username": "admin", "password": "admin123"})
        self.assertEqual(response.status_code, 400)

        self.login()
        bad = self.client.post("/categories", data={"csrf_token": "wrong-token", "name": "Tools"})
        self.assertEqual(bad.status_code, 400)

    def test_login_preserves_username_and_account_password_change(self):
        token = self.get_csrf("/login")
        bad = self.client.post(
            "/login",
            data={"csrf_token": token, "username": "alice", "password": "wrong"},
        )
        self.assertIn(b'value="alice"', bad.data)

        self.login()
        token = self.get_csrf("/account")
        res = self.client.post(
            "/account",
            data={
                "csrf_token": token,
                "current_password": "admin123",
                "new_password": "newpass123",
                "confirm_password": "newpass123",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Password updated.", res.data)

        self.client.post("/logout", data={"csrf_token": token})
        token = self.get_csrf("/login")
        self.assertNotIn(b"admin123", self.client.get("/login").data)
        ok = self.client.post(
            "/login",
            data={"csrf_token": token, "username": "admin", "password": "newpass123"},
            follow_redirects=True,
        )
        self.assertIn(b"Inventory pulse", ok.data)

    def test_case_insensitive_uniqueness_and_missing_deletes(self):
        self.login()
        token = self.get_csrf("/categories")
        self.client.post("/categories", data={"csrf_token": token, "name": "Tools"}, follow_redirects=True)
        dup_cat = self.client.post("/categories", data={"csrf_token": token, "name": "tools"}, follow_redirects=True)
        self.assertIn(b"already exists", dup_cat.data)

        missing_cat = self.client.post("/categories/99999/delete", data={"csrf_token": token}, follow_redirects=True)
        self.assertIn(b"Category not found.", missing_cat.data)

        token = self.get_csrf("/products/new")
        dup_sku = self.client.post(
            "/products/new",
            data={
                "csrf_token": token,
                "name": "Duplicate Mouse",
                "sku": "mse-100",
                "category_id": "",
                "supplier_id": "",
                "cost_price": "5",
                "sell_price": "10",
                "quantity": "1",
                "reorder_level": "1",
                "description": "",
            },
        )
        self.assertIn(b"A product with that SKU already exists.", dup_sku.data)
        self.assertIn(b'value="Duplicate Mouse"', dup_sku.data)
        self.assertIn(b'value="mse-100"', dup_sku.data)

    def test_suppliers_and_customers_crud_and_linking(self):
        self.login()
        token = self.get_csrf("/suppliers")
        bad_email = self.client.post(
            "/suppliers",
            data={"csrf_token": token, "name": "Delta Corp", "phone": "555", "email": "bad@email"},
            follow_redirects=True,
        )
        self.assertIn(b"Enter a valid email", bad_email.data)

        ok_sup = self.client.post(
            "/suppliers",
            data={"csrf_token": token, "name": "Delta Corp", "phone": "555-9999", "email": "sales@delta.example"},
            follow_redirects=True,
        )
        self.assertIn(b"Supplier created.", ok_sup.data)

        token = self.get_csrf("/customers")
        ok_cust = self.client.post(
            "/customers",
            data={"csrf_token": token, "name": "Beacon Studio", "phone": "555-8888", "email": "ap@beacon.example"},
            follow_redirects=True,
        )
        self.assertIn(b"Customer created.", ok_cust.data)

        conn = database.get_connection(self.db_path)
        beacon = [c for c in database.list_customers(conn) if c["name"] == "Beacon Studio"][0]
        mouse = database.list_products(conn, "MSE-100")[0]
        conn.close()

        token = self.get_csrf("/transactions/new?type=sale")
        sale = self.client.post(
            "/transactions/new",
            data={
                "csrf_token": token,
                "type": "sale",
                "customer_id": str(beacon["id"]),
                "party_name": "",
                "txn_date": "2026-11-27",
                "product_id": str(mouse["id"]),
                "quantity": "2",
                "unit_price": "20",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Transaction recorded.", sale.data)
        self.assertIn(b"Beacon Studio", sale.data)
        self.assertIn(b"Linked customer", sale.data)

        token = self.get_csrf("/customers")
        blocked_del = self.client.post(
            f"/customers/{beacon['id']}/delete",
            data={"csrf_token": token},
            follow_redirects=True,
        )
        self.assertIn(b"linked to recorded transactions", blocked_del.data)

    def test_transaction_form_preserves_lines_on_error_and_rejects_mismatched_arrays(self):
        self.login()
        conn = database.get_connection(self.db_path)
        mouse = database.list_products(conn, "MSE-100")[0]
        conn.close()

        token = self.get_csrf("/transactions/new?type=sale")
        oversell = self.client.post(
            "/transactions/new",
            data={
                "csrf_token": token,
                "type": "sale",
                "party_name": "Preserved Buyer",
                "txn_date": "2026-11-25",
                "product_id": str(mouse["id"]),
                "quantity": "9999",
                "unit_price": "19.50",
            },
        )
        self.assertIn(b"Not enough stock", oversell.data)
        self.assertIn(b'value="Preserved Buyer"', oversell.data)
        self.assertIn(b'value="2026-11-25"', oversell.data)
        match = re.search(rb'<script id="initial-lines" type="application/json">(.*?)</script>', oversell.data)
        self.assertIsNotNone(match)
        parsed = json.loads(match.group(1).decode("utf-8"))
        self.assertEqual(parsed, [{"product_id": str(mouse["id"]), "quantity": "9999", "unit_price": "19.50"}])

        mismatch = self.client.post(
            "/transactions/new",
            data={
                "csrf_token": token,
                "type": "sale",
                "party_name": "Bad Payload",
                "txn_date": "2026-11-25",
                "product_id": [str(mouse["id"]), str(mouse["id"])],
                "quantity": ["1"],
                "unit_price": ["18", "18"],
            },
        )
        self.assertIn(b"Invalid transaction lines submitted.", mismatch.data)

    def test_stock_audit_trail_and_cogs_snapshot_and_reversal(self):
        self.login()
        conn = database.get_connection(self.db_path)
        mouse = database.list_products(conn, "MSE-100")[0]
        start_qty = mouse["quantity"]
        conn.close()

        # Sell 3 mice at $20 (cost is $8 -> profit $12 * 3 = $36)
        token = self.get_csrf("/transactions/new?type=sale")
        res = self.client.post(
            "/transactions/new",
            data={
                "csrf_token": token,
                "type": "sale",
                "party_name": "Margin Client",
                "txn_date": "2026-11-27",
                "product_id": str(mouse["id"]),
                "quantity": "3",
                "unit_price": "20",
            },
            follow_redirects=True,
        )
        self.assertIn(b"$36.00", res.data)

        # Change product cost_price later; historical sale profit must stay $36.00
        token = self.get_csrf(f"/products/{mouse['id']}/edit")
        self.client.post(
            f"/products/{mouse['id']}/edit",
            data={
                "csrf_token": token,
                "name": mouse["name"],
                "sku": mouse["sku"],
                "category_id": str(mouse["category_id"] or ""),
                "supplier_id": str(mouse["supplier_id"] or ""),
                "cost_price": "15",
                "sell_price": "22",
                "reorder_level": str(mouse["reorder_level"]),
                "description": mouse["description"] or "",
            },
        )

        conn = database.get_connection(self.db_path)
        txns = database.list_transactions(conn, "sale", "Margin Client")
        self.assertEqual(len(txns), 1)
        sale_id = txns[0]["id"]
        self.assertEqual(txns[0]["profit"], 36.0)
        movements = database.list_movements(conn, search="Margin Client")
        self.assertEqual(len(movements), 1)
        self.assertEqual(movements[0]["movement_type"], "out")
        self.assertEqual(movements[0]["quantity"], 3)
        self.assertEqual(movements[0]["transaction_id"], sale_id)
        conn.close()

        # Delete sale -> stock restored + reversal logged in stock_movements
        token = self.get_csrf(f"/transactions/{sale_id}")
        del_res = self.client.post(f"/transactions/{sale_id}/delete", data={"csrf_token": token}, follow_redirects=True)
        self.assertIn(b"Transaction deleted and stock reversed.", del_res.data)

        conn = database.get_connection(self.db_path)
        self.assertEqual(database.get_product(conn, mouse["id"])["quantity"], start_qty)
        reversals = database.list_movements(conn, search=f"Reversed sale #{sale_id}")
        self.assertEqual(len(reversals), 1)
        self.assertEqual(reversals[0]["movement_type"], "in")
        self.assertEqual(reversals[0]["quantity"], 3)
        conn.close()

    def test_product_archiving_and_csv_exports(self):
        self.login()
        conn = database.get_connection(self.db_path)
        cable = database.list_products(conn, "CBL-210")[0]
        conn.close()

        # Referenced product cannot be deleted
        token = self.get_csrf("/products")
        del_blocked = self.client.post(
            f"/products/{cable['id']}/delete",
            data={"csrf_token": token},
            follow_redirects=True,
        )
        self.assertIn(b"Archive it instead.", del_blocked.data)

        # Archive product
        arch = self.client.post(
            f"/products/{cable['id']}/archive",
            data={"csrf_token": token},
            follow_redirects=True,
        )
        self.assertIn(b"Product archived.", arch.data)

        # Archived excluded from active products list and new transaction dropdown
        active_page = self.client.get("/products")
        self.assertNotIn(b"CBL-210", active_page.data)
        archived_page = self.client.get("/products?status=archived")
        self.assertIn(b"CBL-210", archived_page.data)
        txn_page = self.client.get("/transactions/new?type=sale")
        self.assertNotIn(b"CBL-210", txn_page.data)

        # Create product with formula-like name and export CSVs
        token = self.get_csrf("/products/new")
        self.client.post(
            "/products/new",
            data={
                "csrf_token": token,
                "name": "=CMD()",
                "sku": "FRM-1",
                "category_id": "",
                "supplier_id": "",
                "cost_price": "1",
                "sell_price": "2",
                "quantity": "4",
                "reorder_level": "1",
                "description": "",
            },
        )
        prod_csv = self.client.get("/products/export")
        self.assertEqual(prod_csv.status_code, 200)
        self.assertIn("text/csv", prod_csv.headers["Content-Type"])
        self.assertIn(b"'=CMD()", prod_csv.data)

        txn_csv = self.client.get("/transactions/export")
        self.assertEqual(txn_csv.status_code, 200)
        self.assertIn(b"Profit", txn_csv.data)

        stock_csv = self.client.get("/stock/export")
        self.assertEqual(stock_csv.status_code, 200)
        self.assertIn(b"Transaction ID", stock_csv.data)

    def test_legacy_schema_migration(self):
        legacy_path = os.path.join(self.tmpdir.name, "legacy.db")
        conn = sqlite3.connect(legacy_path)
        conn.executescript(
            """
            CREATE TABLE users (id INTEGER PRIMARY KEY, username TEXT UNIQUE, password_hash TEXT, role TEXT, created_at TEXT);
            CREATE TABLE categories (id INTEGER PRIMARY KEY, name TEXT UNIQUE, created_at TEXT);
            CREATE TABLE suppliers (id INTEGER PRIMARY KEY, name TEXT, phone TEXT, email TEXT, created_at TEXT);
            CREATE TABLE products (
                id INTEGER PRIMARY KEY, name TEXT, sku TEXT UNIQUE, category_id INTEGER, supplier_id INTEGER,
                cost_price REAL, sell_price REAL, quantity INTEGER, reorder_level INTEGER, description TEXT, created_at TEXT
            );
            CREATE TABLE stock_movements (id INTEGER PRIMARY KEY, product_id INTEGER, movement_type TEXT, quantity INTEGER, note TEXT, created_at TEXT);
            CREATE TABLE transactions (id INTEGER PRIMARY KEY, txn_type TEXT, party_name TEXT, txn_date TEXT, total REAL, created_at TEXT);
            CREATE TABLE transaction_items (id INTEGER PRIMARY KEY, transaction_id INTEGER, product_id INTEGER, quantity INTEGER, unit_price REAL, line_total REAL);
            INSERT INTO users VALUES (1, 'admin', 'hash', 'admin', '2026-01-01 00:00:00');
            INSERT INTO products VALUES (1, 'Bolt', 'BLT-1', NULL, NULL, 2.0, 5.0, 10, 2, '', '2026-01-01 00:00:00');
            INSERT INTO transactions VALUES (1, 'sale', 'Old Buyer', '2026-01-02', 10.0, '2026-01-02 00:00:00');
            INSERT INTO transaction_items VALUES (1, 1, 1, 2, 5.0, 10.0);
            """
        )
        conn.close()

        database.init_db(legacy_path)
        migrated = database.get_connection(legacy_path)
        prod = database.get_product(migrated, 1)
        self.assertEqual(prod["is_active"], 1)
        items = database.transaction_items(migrated, 1)
        self.assertEqual(items[0]["unit_cost"], 2.0)
        self.assertEqual(items[0]["line_profit"], 6.0)
        migrated.close()


    def test_safe_next_and_login_query_preservation(self):
        token = self.get_csrf("/login")
        unsafe = self.client.post(
            "/login",
            data={
                "csrf_token": token,
                "username": "admin",
                "password": "admin123",
                "next": "/\\evil.com",
            },
        )
        self.assertEqual(unsafe.status_code, 302)
        self.assertNotIn("evil.com", unsafe.headers["Location"])
        self.assertTrue(unsafe.headers["Location"].endswith("/"))

        self.client.post("/logout", data={"csrf_token": self.get_csrf("/account")})
        redirect = self.client.get("/products?q=Mouse&status=all")
        self.assertEqual(redirect.status_code, 302)
        self.assertIn("next=/products?q=Mouse&status=all", unquote(redirect.headers["Location"]))

    def test_transaction_type_precedence_and_edit_updates_stock_and_audit(self):
        self.login()
        conn = database.get_connection(self.db_path)
        lamp = database.list_products(conn, "LMP-033")[0]
        start_qty = lamp["quantity"]
        conn.close()

        token = self.get_csrf("/transactions/new?type=sale")
        created = self.client.post(
            "/transactions/new?type=sale",
            data={
                "csrf_token": token,
                "type": "purchase",
                "party_name": "Edit Supplier",
                "txn_date": "2026-11-28",
                "product_id": str(lamp["id"]),
                "quantity": "2",
                "unit_price": "12",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Transaction recorded.", created.data)
        self.assertIn(b"Purchase #", created.data)

        conn = database.get_connection(self.db_path)
        txn = database.list_transactions(conn, "purchase", "Edit Supplier")[0]
        self.assertEqual(database.get_product(conn, lamp["id"])["quantity"], start_qty + 2)
        conn.close()

        edit_page = self.client.get(f"/transactions/{txn['id']}/edit")
        self.assertIn(b"Edit purchase", edit_page.data)
        token = self.get_csrf(f"/transactions/{txn['id']}/edit")
        updated = self.client.post(
            f"/transactions/{txn['id']}/edit",
            data={
                "csrf_token": token,
                "type": "purchase",
                "party_name": "Updated Supplier",
                "txn_date": "2026-11-28",
                "product_id": str(lamp["id"]),
                "quantity": "1",
                "unit_price": "15",
            },
            follow_redirects=True,
        )
        self.assertIn(b"Transaction updated.", updated.data)
        self.assertIn(b"$15.00", updated.data)
        self.assertIn(b"Updated Supplier", updated.data)

        conn = database.get_connection(self.db_path)
        self.assertEqual(database.get_product(conn, lamp["id"])["quantity"], start_qty + 1)
        self.assertEqual(len(database.list_movements(conn, search=f"Edited purchase #{txn['id']}")), 1)
        self.assertEqual(len(database.list_movements(conn, search=f"Reversed purchase #{txn['id']}")), 1)
        conn.close()

    def test_purchase_delete_reversal_keeps_audit_link(self):
        self.login()
        conn = database.get_connection(self.db_path)
        lamp = database.list_products(conn, "LMP-033")[0]
        start_qty = lamp["quantity"]
        conn.close()

        token = self.get_csrf("/transactions/new?type=purchase")
        self.client.post(
            "/transactions/new",
            data={
                "csrf_token": token,
                "type": "purchase",
                "party_name": "Delete Supplier",
                "txn_date": "2026-11-28",
                "product_id": str(lamp["id"]),
                "quantity": "1",
                "unit_price": "5",
            },
            follow_redirects=True,
        )

        conn = database.get_connection(self.db_path)
        txn_id = database.list_transactions(conn, "purchase", "Delete Supplier")[0]["id"]
        conn.close()

        token = self.get_csrf(f"/transactions/{txn_id}")
        deleted = self.client.post(
            f"/transactions/{txn_id}/delete", data={"csrf_token": token}, follow_redirects=True
        )
        self.assertIn(b"Transaction deleted and stock reversed.", deleted.data)

        conn = database.get_connection(self.db_path)
        self.assertEqual(database.get_product(conn, lamp["id"])["quantity"], start_qty)
        reversal = database.list_movements(conn, search=f"Reversed purchase #{txn_id}")[0]
        self.assertEqual(reversal["reversed_transaction_id"], txn_id)
        self.assertIsNone(reversal["transaction_id"])
        conn.close()

    def test_product_delete_preserves_manual_stock_history(self):
        self.login()
        token = self.get_csrf("/products/new")
        self.client.post(
            "/products/new",
            data={
                "csrf_token": token,
                "name": "Manual Item",
                "sku": "MAN-1",
                "category_id": "",
                "supplier_id": "",
                "cost_price": "1",
                "sell_price": "2",
                "quantity": "5",
                "reorder_level": "1",
                "description": "",
            },
            follow_redirects=True,
        )

        conn = database.get_connection(self.db_path)
        product = database.list_products(conn, "MAN-1")[0]
        self.assertEqual(len(database.list_movements(conn, search="MAN-1")), 1)
        conn.close()

        token = self.get_csrf("/products")
        blocked = self.client.post(
            f"/products/{product['id']}/delete", data={"csrf_token": token}, follow_redirects=True
        )
        self.assertIn(b"Archive it instead.", blocked.data)

        conn = database.get_connection(self.db_path)
        self.assertEqual(len(database.list_movements(conn, search="MAN-1")), 1)
        conn.close()

    def test_offline_dashboard_csv_guarding_and_secret_key(self):
        self.assertNotEqual(app.config["SECRET_KEY"], "dev-inventory-secret-change-me")
        self.assertGreaterEqual(len(app.config["SECRET_KEY"]), 32)
        self.assertEqual(csv_cell(" =CMD()"), "' =CMD()")

        self.login()
        dashboard = self.client.get("/")
        self.assertNotIn(b"cdn.jsdelivr.net", dashboard.data)
        self.assertNotIn(b"fonts.googleapis.com", dashboard.data)
        self.assertIn(b'id="chart-data"', dashboard.data)


if __name__ == "__main__":
    unittest.main()
