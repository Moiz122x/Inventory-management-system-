"""One-off checks for login, CSRF, stock rules, and dashboard data."""

import atexit
import os
import re
import shutil
import tempfile

_temp_dir = tempfile.mkdtemp(prefix="inventory_smoke_")
atexit.register(shutil.rmtree, _temp_dir, True)
os.environ.setdefault("DATABASE_PATH", os.path.join(_temp_dir, "smoke.db"))

from app import app
from database.db import get_connection, get_product, list_products

client = app.test_client()


def must(condition, message):
    if not condition:
        raise SystemExit(message)


def get_csrf(path="/login"):
    res = client.get(path)
    match = re.search(rb'name="csrf_token" value="([^"]+)"', res.data)
    must(match is not None, f"CSRF token missing on {path}")
    return match.group(1).decode("utf-8")


response = client.get("/")
must(response.status_code == 302 and "/login" in response.headers["Location"], "dashboard should require login")

token = get_csrf("/login")
response = client.post(
    "/login",
    data={"csrf_token": token, "username": "admin", "password": "wrong"},
    follow_redirects=True,
)
must(b"not recognized" in response.data, "bad password should be rejected")

token = get_csrf("/login")
response = client.post(
    "/login",
    data={"csrf_token": token, "username": "admin", "password": "admin123", "next": "/products"},
    follow_redirects=True,
)
must(b"Products" in response.data and b"Wireless Mouse" in response.data, "login should open products")

response = client.get("/")
must(b"Inventory pulse" in response.data and b"activity-chart" in response.data, "dashboard missing")
must(b"Gross profit" in response.data, "gross profit stat missing")
must(b"USB-C Cable" in response.data, "low stock sample missing")

token = get_csrf("/categories")
response = client.post("/categories", data={"csrf_token": token, "name": "Hardware"}, follow_redirects=True)
must(b"Hardware" in response.data, "category create failed")
response = client.post("/categories", data={"csrf_token": token, "name": "hardware"}, follow_redirects=True)
must(b"already exists" in response.data, "duplicate category should be blocked")

token = get_csrf("/products/new")
response = client.post(
    "/products/new",
    data={
        "csrf_token": token,
        "name": "Hex Key",
        "sku": "HEX-1",
        "category_id": "",
        "supplier_id": "",
        "cost_price": "2.50",
        "sell_price": "6",
        "quantity": "10",
        "reorder_level": "2",
        "description": "Smoke product",
    },
    follow_redirects=True,
)
must(b"Hex Key" in response.data, "product create failed")

with app.app_context():
    connection = get_connection(app.config["DATABASE"])
    created = list_products(connection, "HEX-1")[0]
    mouse = list_products(connection, "MSE-100")[0]
    product_id = created["id"]
    mouse_id = mouse["id"]
    mouse_qty = mouse["quantity"]
    connection.close()

token = get_csrf(f"/products/{product_id}/edit")
response = client.post(
    f"/products/{product_id}/edit",
    data={
        "csrf_token": token,
        "name": "Hex Key Set",
        "sku": "HEX-1",
        "category_id": "",
        "supplier_id": "",
        "cost_price": "2.50",
        "sell_price": "7",
        "reorder_level": "2",
        "description": "Updated",
    },
    follow_redirects=True,
)
must(b"Hex Key Set" in response.data, "product edit failed")

token = get_csrf("/transactions/new?type=sale")
response = client.post(
    "/transactions/new",
    data={
        "csrf_token": token,
        "type": "sale",
        "party_name": "Test Buyer",
        "txn_date": "2026-11-17",
        "product_id": str(mouse_id),
        "quantity": str(mouse_qty + 5),
        "unit_price": "18",
    },
    follow_redirects=True,
)
must(b"Not enough stock" in response.data, "oversell should be blocked")

response = client.post(
    "/transactions/new",
    data={
        "csrf_token": token,
        "type": "sale",
        "party_name": "Test Buyer",
        "txn_date": "2026-11-17",
        "product_id": str(mouse_id),
        "quantity": "1",
        "unit_price": "18",
    },
    follow_redirects=True,
)
must(b"Transaction recorded" in response.data, "sale was not saved")

with app.app_context():
    connection = get_connection(app.config["DATABASE"])
    must(get_product(connection, mouse_id)["quantity"] == mouse_qty - 1, "sale did not reduce stock")
    connection.close()

token = get_csrf("/transactions/new?type=purchase")
response = client.post(
    "/transactions/new",
    data={
        "csrf_token": token,
        "type": "purchase",
        "party_name": "Test Supplier",
        "txn_date": "2026-11-17",
        "product_id": str(product_id),
        "quantity": "3",
        "unit_price": "2.50",
    },
    follow_redirects=True,
)
must(b"Transaction recorded" in response.data, "purchase was not saved")

with app.app_context():
    connection = get_connection(app.config["DATABASE"])
    must(get_product(connection, product_id)["quantity"] == 13, "purchase did not increase stock")
    connection.close()

token = get_csrf("/stock")
response = client.post(
    "/stock",
    data={"csrf_token": token, "product_id": product_id, "movement_type": "out", "quantity": "1000", "note": "too many"},
    follow_redirects=True,
)
must(b"Not enough stock" in response.data, "stock out below zero should be blocked")

response = client.post(
    "/stock",
    data={"csrf_token": token, "product_id": product_id, "movement_type": "in", "quantity": "2", "note": "recount"},
    follow_redirects=True,
)
must(b"Stock updated" in response.data, "stock in failed")

response = client.post("/logout", data={"csrf_token": token}, follow_redirects=True)
must(b"Sign in" in response.data, "logout failed")
response = client.get("/products")
must(response.status_code == 302, "pages should lock after logout")

print("SMOKE OK")
