"""SQLite connection, schema setup, migrations, seed data, and queries."""

import logging
import sqlite3
from collections import defaultdict
from datetime import date, datetime, timedelta
from pathlib import Path

from werkzeug.security import generate_password_hash

SCHEMA_PATH = Path(__file__).resolve().parent / "schema.sql"
LOGGER = logging.getLogger(__name__)


def now_stamp():
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def get_connection(db_path):
    connection = sqlite3.connect(db_path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    for pragma in (
        "PRAGMA journal_mode = WAL",
        "PRAGMA synchronous = NORMAL",
        "PRAGMA busy_timeout = 5000",
    ):
        try:
            connection.execute(pragma)
        except sqlite3.Error:
            LOGGER.debug("Could not apply %s", pragma, exc_info=True)
    return connection


def _begin_immediate(connection):
    if not connection.in_transaction:
        connection.execute("BEGIN IMMEDIATE")


def _table_columns(connection, table_name):
    rows = connection.execute(f"PRAGMA table_info({table_name})").fetchall()
    return {row["name"] for row in rows}


def _migrate(connection):
    """Apply additive column migrations for pre-existing SQLite databases."""
    product_cols = _table_columns(connection, "products")
    if "is_active" not in product_cols:
        connection.execute("ALTER TABLE products ADD COLUMN is_active INTEGER NOT NULL DEFAULT 1")

    movement_cols = _table_columns(connection, "stock_movements")
    if "transaction_id" not in movement_cols:
        connection.execute("ALTER TABLE stock_movements ADD COLUMN transaction_id INTEGER")
    if "reversed_transaction_id" not in movement_cols:
        connection.execute("ALTER TABLE stock_movements ADD COLUMN reversed_transaction_id INTEGER")

    txn_cols = _table_columns(connection, "transactions")
    if "supplier_id" not in txn_cols:
        connection.execute("ALTER TABLE transactions ADD COLUMN supplier_id INTEGER")
    if "customer_id" not in txn_cols:
        connection.execute("ALTER TABLE transactions ADD COLUMN customer_id INTEGER")
    if "updated_at" not in txn_cols:
        connection.execute("ALTER TABLE transactions ADD COLUMN updated_at TEXT")

    item_cols = _table_columns(connection, "transaction_items")
    if "unit_cost" not in item_cols:
        connection.execute("ALTER TABLE transaction_items ADD COLUMN unit_cost REAL NOT NULL DEFAULT 0")
        connection.execute(
            """
            UPDATE transaction_items
            SET unit_cost = CASE
                WHEN (SELECT t.txn_type FROM transactions t WHERE t.id = transaction_items.transaction_id) = 'purchase'
                    THEN unit_price
                ELSE COALESCE((SELECT p.cost_price FROM products p WHERE p.id = transaction_items.product_id), 0)
            END
            """
        )

    for statement in (
        "CREATE INDEX IF NOT EXISTS idx_transactions_date ON transactions(txn_date)",
        "CREATE INDEX IF NOT EXISTS idx_transaction_items_txn ON transaction_items(transaction_id)",
        "CREATE INDEX IF NOT EXISTS idx_movements_product_id ON stock_movements(product_id, id)",
        "CREATE INDEX IF NOT EXISTS idx_movements_txn ON stock_movements(transaction_id)",
    ):
        connection.execute(statement)
    connection.commit()


def init_db(db_path):
    path = Path(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = get_connection(path)
    try:
        connection.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
        _migrate(connection)
        user_count = connection.execute("SELECT COUNT(*) AS c FROM users").fetchone()["c"]
        if user_count == 0:
            try:
                _seed(connection)
                connection.commit()
            except Exception:
                connection.rollback()
                LOGGER.exception("Could not seed the fresh inventory database at %s", path)
                raise
    except Exception:
        connection.rollback()
        raise
    finally:
        connection.close()


def _seed(connection):
    timestamp = now_stamp()
    connection.execute(
        "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, 'admin', ?)",
        ("admin", generate_password_hash("admin123"), timestamp),
    )

    categories = {}
    for name in ("Electronics", "Office", "Grocery"):
        cursor = connection.execute(
            "INSERT INTO categories (name, created_at) VALUES (?, ?)",
            (name, timestamp),
        )
        categories[name] = cursor.lastrowid

    suppliers = {}
    for name, phone, email in (
        ("Northwind Supply", "555-0148", "orders@northwind.example"),
        ("Apex Traders", "555-0192", "hello@apex.example"),
    ):
        cursor = connection.execute(
            "INSERT INTO suppliers (name, phone, email, created_at) VALUES (?, ?, ?, ?)",
            (name, phone, email, timestamp),
        )
        suppliers[name] = cursor.lastrowid

    customers = {}
    for name, phone, email in (
        ("Harbor Office", "555-0134", "purchasing@harbor.example"),
        ("Walk-in customer", "", ""),
    ):
        cursor = connection.execute(
            "INSERT INTO customers (name, phone, email, created_at) VALUES (?, ?, ?, ?)",
            (name, phone, email, timestamp),
        )
        customers[name] = cursor.lastrowid

    catalog = [
        ("Wireless Mouse", "MSE-100", "Electronics", "Northwind Supply", 8, 18, 30, 10, "2.4 GHz optical mouse"),
        ("USB-C Cable", "CBL-210", "Electronics", "Apex Traders", 3, 9, 10, 12, "1 m braided charging cable"),
        ("A5 Notebook", "NB-014", "Office", "Northwind Supply", 1.25, 4.5, 100, 20, "Ruled 80-page notebook"),
        ("Coffee Beans", "CFE-500", "Grocery", "Apex Traders", 6.5, 14, 12, 8, "250 g medium roast"),
        ("Desk Lamp", "LMP-033", "Office", "Northwind Supply", 11, 24, 2, 5, "Warm LED desk lamp"),
    ]
    product_ids = {}
    product_costs = {}
    for name, sku, category, supplier, cost, sell, quantity, reorder, description in catalog:
        cursor = connection.execute(
            """
            INSERT INTO products (
                name, sku, category_id, supplier_id, cost_price, sell_price,
                quantity, reorder_level, description, is_active, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                name,
                sku,
                categories[category],
                suppliers[supplier],
                cost,
                sell,
                quantity,
                reorder,
                description,
                timestamp,
            ),
        )
        product_ids[sku] = cursor.lastrowid
        product_costs[sku] = cost
        if quantity:
            connection.execute(
                """
                INSERT INTO stock_movements (product_id, movement_type, quantity, note, created_at)
                VALUES (?, 'in', ?, 'Opening stock', ?)
                """,
                (cursor.lastrowid, quantity, timestamp),
            )

    today = date.today()

    def add_txn(txn_type, party, day_offset, lines):
        txn_date = (today - timedelta(days=day_offset)).isoformat()
        supplier_id = suppliers.get(party) if txn_type == "purchase" else None
        customer_id = customers.get(party) if txn_type == "sale" else None
        total = 0
        cursor = connection.execute(
            """
            INSERT INTO transactions (
                txn_type, party_name, supplier_id, customer_id, txn_date, total, created_at
            ) VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (txn_type, party, supplier_id, customer_id, txn_date, timestamp),
        )
        txn_id = cursor.lastrowid
        movement_type = "in" if txn_type == "purchase" else "out"
        label = "Purchase" if txn_type == "purchase" else "Sale"
        for sku, qty, price in lines:
            line_total = round(qty * price, 2)
            unit_cost = price if txn_type == "purchase" else product_costs[sku]
            total += line_total
            connection.execute(
                """
                INSERT INTO transaction_items (
                    transaction_id, product_id, quantity, unit_price, unit_cost, line_total
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (txn_id, product_ids[sku], qty, price, unit_cost, line_total),
            )
            delta = qty if txn_type == "purchase" else -qty
            connection.execute(
                "UPDATE products SET quantity = quantity + ? WHERE id = ?",
                (delta, product_ids[sku]),
            )
            connection.execute(
                """
                INSERT INTO stock_movements (product_id, movement_type, quantity, note, transaction_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (product_ids[sku], movement_type, qty, f"{label} #{txn_id} — {party}", txn_id, timestamp),
            )
        connection.execute(
            "UPDATE transactions SET total = ? WHERE id = ?",
            (round(total, 2), txn_id),
        )

    add_txn("purchase", "Apex Traders", 6, [("CBL-210", 12, 3), ("CFE-500", 6, 6.5)])
    add_txn("sale", "Harbor Office", 5, [("MSE-100", 2, 18), ("NB-014", 8, 4.5)])
    add_txn("sale", "Walk-in customer", 3, [("CBL-210", 10, 9), ("CFE-500", 8, 14)])
    add_txn(
        "sale",
        "Walk-in customer",
        1,
        [("MSE-100", 4, 18), ("NB-014", 6, 4.5), ("CBL-210", 6, 9), ("CFE-500", 5, 14)],
    )


def get_user_by_username(connection, username):
    return connection.execute(
        "SELECT * FROM users WHERE username = ?",
        (username,),
    ).fetchone()


def get_user(connection, user_id):
    return connection.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()


def update_password(connection, user_id, password_hash):
    try:
        connection.execute(
            "UPDATE users SET password_hash = ? WHERE id = ?",
            (password_hash, user_id),
        )
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        LOGGER.exception("Could not update password for user %s", user_id)
        raise


def list_categories(connection):
    return connection.execute(
        """
        SELECT c.*, COUNT(p.id) AS product_count
        FROM categories c
        LEFT JOIN products p ON p.category_id = c.id
        GROUP BY c.id
        ORDER BY c.name COLLATE NOCASE
        """
    ).fetchall()


def get_category(connection, category_id):
    return connection.execute(
        "SELECT * FROM categories WHERE id = ?",
        (category_id,),
    ).fetchone()


def create_category(connection, name):
    existing = connection.execute(
        "SELECT id FROM categories WHERE LOWER(name) = LOWER(?)",
        (name,),
    ).fetchone()
    if existing is not None:
        return "A category with that name already exists."
    try:
        connection.execute(
            "INSERT INTO categories (name, created_at) VALUES (?, ?)",
            (name, now_stamp()),
        )
        connection.commit()
    except sqlite3.IntegrityError:
        connection.rollback()
        return "A category with that name already exists."
    except sqlite3.Error:
        connection.rollback()
        return "The category could not be saved. Please try again."
    return None


def update_category(connection, category_id, name):
    if get_category(connection, category_id) is None:
        return "Category not found."
    existing = connection.execute(
        "SELECT id FROM categories WHERE LOWER(name) = LOWER(?) AND id != ?",
        (name, category_id),
    ).fetchone()
    if existing is not None:
        return "A category with that name already exists."
    try:
        connection.execute(
            "UPDATE categories SET name = ? WHERE id = ?",
            (name, category_id),
        )
        connection.commit()
    except sqlite3.IntegrityError:
        connection.rollback()
        return "A category with that name already exists."
    except sqlite3.Error:
        connection.rollback()
        return "The category could not be saved. Please try again."
    return None


def delete_category(connection, category_id):
    in_use = connection.execute(
        "SELECT COUNT(*) AS c FROM products WHERE category_id = ?",
        (category_id,),
    ).fetchone()["c"]
    if in_use:
        return "Remove or reassign products in this category before deleting it."
    try:
        cursor = connection.execute("DELETE FROM categories WHERE id = ?", (category_id,))
        if cursor.rowcount == 0:
            connection.rollback()
            return "Category not found."
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        return "The category could not be deleted. Please try again."
    return None


def _list_contacts(connection, table, txn_fk, include_products=False):
    if include_products:
        return connection.execute(
            f"""
            SELECT c.*,
                   (SELECT COUNT(*) FROM products p WHERE p.{txn_fk} = c.id) AS product_count,
                   (SELECT COUNT(*) FROM transactions t WHERE t.{txn_fk} = c.id) AS transaction_count
            FROM {table} c
            ORDER BY c.name COLLATE NOCASE
            """
        ).fetchall()
    return connection.execute(
        f"""
        SELECT c.*,
               (SELECT COUNT(*) FROM transactions t WHERE t.{txn_fk} = c.id) AS transaction_count
        FROM {table} c
        ORDER BY c.name COLLATE NOCASE
        """
    ).fetchall()


def _get_contact(connection, table, contact_id):
    return connection.execute(
        f"SELECT * FROM {table} WHERE id = ?",
        (contact_id,),
    ).fetchone()


def _create_contact(connection, table, label, name, phone, email):
    existing = connection.execute(
        f"SELECT id FROM {table} WHERE LOWER(name) = LOWER(?)",
        (name,),
    ).fetchone()
    if existing is not None:
        return f"A {label} with that name already exists."
    try:
        connection.execute(
            f"INSERT INTO {table} (name, phone, email, created_at) VALUES (?, ?, ?, ?)",
            (name, phone, email, now_stamp()),
        )
        connection.commit()
    except sqlite3.IntegrityError:
        connection.rollback()
        return f"A {label} with that name already exists."
    except sqlite3.Error:
        connection.rollback()
        return f"The {label} could not be saved. Please try again."
    return None


def _update_contact(connection, table, label, contact_id, name, phone, email):
    if _get_contact(connection, table, contact_id) is None:
        return f"{label.title()} not found."
    existing = connection.execute(
        f"SELECT id FROM {table} WHERE LOWER(name) = LOWER(?) AND id != ?",
        (name, contact_id),
    ).fetchone()
    if existing is not None:
        return f"A {label} with that name already exists."
    try:
        connection.execute(
            f"UPDATE {table} SET name = ?, phone = ?, email = ? WHERE id = ?",
            (name, phone, email, contact_id),
        )
        connection.commit()
    except sqlite3.IntegrityError:
        connection.rollback()
        return f"A {label} with that name already exists."
    except sqlite3.Error:
        connection.rollback()
        return f"The {label} could not be saved. Please try again."
    return None


def _delete_contact(connection, table, label, txn_fk, contact_id, check_products=False):
    if check_products:
        in_products = connection.execute(
            f"SELECT COUNT(*) AS c FROM products WHERE {txn_fk} = ?",
            (contact_id,),
        ).fetchone()["c"]
        if in_products:
            return f"Remove or reassign products from this {label} before deleting it."
    in_txns = connection.execute(
        f"SELECT COUNT(*) AS c FROM transactions WHERE {txn_fk} = ?",
        (contact_id,),
    ).fetchone()["c"]
    if in_txns:
        return f"This {label} is linked to recorded transactions and cannot be deleted."
    try:
        cursor = connection.execute(f"DELETE FROM {table} WHERE id = ?", (contact_id,))
        if cursor.rowcount == 0:
            connection.rollback()
            return f"{label.title()} not found."
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        return f"The {label} could not be deleted. Please try again."
    return None


def list_suppliers(connection):
    return _list_contacts(connection, "suppliers", "supplier_id", include_products=True)


def get_supplier(connection, supplier_id):
    return _get_contact(connection, "suppliers", supplier_id)


def create_supplier(connection, name, phone, email):
    return _create_contact(connection, "suppliers", "supplier", name, phone, email)


def update_supplier(connection, supplier_id, name, phone, email):
    return _update_contact(connection, "suppliers", "supplier", supplier_id, name, phone, email)


def delete_supplier(connection, supplier_id):
    return _delete_contact(connection, "suppliers", "supplier", "supplier_id", supplier_id, check_products=True)


def list_customers(connection):
    return _list_contacts(connection, "customers", "customer_id", include_products=False)


def get_customer(connection, customer_id):
    return _get_contact(connection, "customers", customer_id)


def create_customer(connection, name, phone, email):
    return _create_contact(connection, "customers", "customer", name, phone, email)


def update_customer(connection, customer_id, name, phone, email):
    return _update_contact(connection, "customers", "customer", customer_id, name, phone, email)


def delete_customer(connection, customer_id):
    return _delete_contact(connection, "customers", "customer", "customer_id", customer_id, check_products=False)


def list_products(connection, search="", category_id=None, low_stock_only=False, status="active"):
    term = f"%{search.strip()}%"
    active_filter = 1 if status == "active" else (0 if status == "archived" else None)
    return connection.execute(
        """
        SELECT p.*, c.name AS category_name, s.name AS supplier_name
        FROM products p
        LEFT JOIN categories c ON c.id = p.category_id
        LEFT JOIN suppliers s ON s.id = p.supplier_id
        WHERE (? = '' OR p.name LIKE ? OR p.sku LIKE ?)
          AND (? IS NULL OR p.category_id = ?)
          AND (? = 0 OR p.quantity <= p.reorder_level)
          AND (? IS NULL OR p.is_active = ?)
        ORDER BY p.is_active DESC, p.name COLLATE NOCASE
        """,
        (
            search.strip(),
            term,
            term,
            category_id,
            category_id,
            1 if low_stock_only else 0,
            active_filter,
            active_filter,
        ),
    ).fetchall()


def get_product(connection, product_id):
    return connection.execute(
        """
        SELECT p.*, c.name AS category_name, s.name AS supplier_name
        FROM products p
        LEFT JOIN categories c ON c.id = p.category_id
        LEFT JOIN suppliers s ON s.id = p.supplier_id
        WHERE p.id = ?
        """,
        (product_id,),
    ).fetchone()


def _catalog_error(connection, fields):
    if fields["category_id"] is not None and get_category(connection, fields["category_id"]) is None:
        return "Choose a valid category."
    if fields["supplier_id"] is not None and get_supplier(connection, fields["supplier_id"]) is None:
        return "Choose a valid supplier."
    return None


def create_product(connection, fields):
    error = _catalog_error(connection, fields)
    if error:
        return error
    duplicate = connection.execute(
        "SELECT id FROM products WHERE LOWER(sku) = LOWER(?)",
        (fields["sku"],),
    ).fetchone()
    if duplicate is not None:
        return "A product with that SKU already exists."
    try:
        cursor = connection.execute(
            """
            INSERT INTO products (
                name, sku, category_id, supplier_id, cost_price, sell_price,
                quantity, reorder_level, description, is_active, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?)
            """,
            (
                fields["name"],
                fields["sku"],
                fields["category_id"],
                fields["supplier_id"],
                fields["cost_price"],
                fields["sell_price"],
                fields["quantity"],
                fields["reorder_level"],
                fields["description"],
                now_stamp(),
            ),
        )
        if fields["quantity"] > 0:
            connection.execute(
                """
                INSERT INTO stock_movements (product_id, movement_type, quantity, note, created_at)
                VALUES (?, 'in', ?, 'Opening stock', ?)
                """,
                (cursor.lastrowid, fields["quantity"], now_stamp()),
            )
        connection.commit()
    except sqlite3.IntegrityError:
        connection.rollback()
        return "A product with that SKU already exists."
    except sqlite3.Error:
        connection.rollback()
        return "The product could not be saved. Please try again."
    return None


def update_product(connection, product_id, fields):
    if get_product(connection, product_id) is None:
        return "Product not found."
    error = _catalog_error(connection, fields)
    if error:
        return error
    duplicate = connection.execute(
        "SELECT id FROM products WHERE LOWER(sku) = LOWER(?) AND id != ?",
        (fields["sku"], product_id),
    ).fetchone()
    if duplicate is not None:
        return "A product with that SKU already exists."
    try:
        connection.execute(
            """
            UPDATE products
            SET name = ?, sku = ?, category_id = ?, supplier_id = ?,
                cost_price = ?, sell_price = ?, reorder_level = ?, description = ?
            WHERE id = ?
            """,
            (
                fields["name"],
                fields["sku"],
                fields["category_id"],
                fields["supplier_id"],
                fields["cost_price"],
                fields["sell_price"],
                fields["reorder_level"],
                fields["description"],
                product_id,
            ),
        )
        connection.commit()
    except sqlite3.IntegrityError:
        connection.rollback()
        return "A product with that SKU already exists."
    except sqlite3.Error:
        connection.rollback()
        return "The product could not be saved. Please try again."
    return None


def set_product_active(connection, product_id, is_active):
    try:
        cursor = connection.execute(
            "UPDATE products SET is_active = ? WHERE id = ?",
            (1 if is_active else 0, product_id),
        )
        if cursor.rowcount == 0:
            connection.rollback()
            return "Product not found."
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        return "The product status could not be changed. Please try again."
    return None


def delete_product(connection, product_id):
    used = connection.execute(
        "SELECT COUNT(*) AS c FROM transaction_items WHERE product_id = ?",
        (product_id,),
    ).fetchone()["c"]
    movements = connection.execute(
        "SELECT COUNT(*) AS c FROM stock_movements WHERE product_id = ?",
        (product_id,),
    ).fetchone()["c"]
    if used or movements:
        return "This product has recorded stock or transaction history and cannot be deleted. Archive it instead."
    try:
        cursor = connection.execute("DELETE FROM products WHERE id = ?", (product_id,))
        if cursor.rowcount == 0:
            connection.rollback()
            return "Product not found."
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        return "The product could not be deleted. Please try again."
    return None


def list_movements(connection, movement_type=None, search="", limit=150):
    term = f"%{search.strip()}%"
    return connection.execute(
        """
        SELECT m.*, p.name AS product_name, p.sku
        FROM stock_movements m
        JOIN products p ON p.id = m.product_id
        WHERE (? IS NULL OR m.movement_type = ?)
          AND (? = '' OR p.name LIKE ? OR p.sku LIKE ? OR COALESCE(m.note, '') LIKE ?)
        ORDER BY m.id DESC
        LIMIT ?
        """,
        (movement_type, movement_type, search.strip(), term, term, term, limit),
    ).fetchall()


def record_movement(connection, product_id, movement_type, quantity, note):
    if movement_type not in ("in", "out", "adjustment"):
        return "Choose a valid stock movement."
    try:
        _begin_immediate(connection)
        product = get_product(connection, product_id)
        if product is None:
            connection.rollback()
            return "Product not found."
        if not product["is_active"]:
            connection.rollback()
            return "Archived products cannot record manual stock movements. Restore the product first."

        if movement_type == "adjustment":
            if quantity == 0:
                connection.rollback()
                return "Adjustment cannot be zero."
            delta = quantity
            if product["quantity"] + delta < 0:
                connection.rollback()
                return "That adjustment would make stock negative."
        else:
            if quantity <= 0:
                connection.rollback()
                return "Quantity must be greater than zero."
            if movement_type == "out" and quantity > product["quantity"]:
                connection.rollback()
                return f"Not enough stock for {product['name']} (on hand: {product['quantity']})."
            delta = quantity if movement_type == "in" else -quantity

        updated = connection.execute(
            "UPDATE products SET quantity = quantity + ? WHERE id = ? AND quantity + ? >= 0",
            (delta, product_id, delta),
        )
        if updated.rowcount != 1:
            connection.rollback()
            return "Stock could not be updated."
        connection.execute(
            """
            INSERT INTO stock_movements (product_id, movement_type, quantity, note, created_at)
            VALUES (?, ?, ?, ?, ?)
            """,
            (product_id, movement_type, quantity, note, now_stamp()),
        )
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        return "Stock could not be updated."
    return None


def list_transactions(connection, txn_type=None, search=""):
    term = f"%{search.strip()}%"
    return connection.execute(
        """
        SELECT t.*,
               s.name AS supplier_name,
               c.name AS customer_name,
               (SELECT COUNT(*) FROM transaction_items ti WHERE ti.transaction_id = t.id) AS item_count,
               COALESCE((SELECT SUM(ti.quantity * ti.unit_cost) FROM transaction_items ti WHERE ti.transaction_id = t.id), 0) AS cost_total,
               CASE
                   WHEN t.txn_type = 'sale' THEN ROUND(
                       t.total - COALESCE((SELECT SUM(ti.quantity * ti.unit_cost) FROM transaction_items ti WHERE ti.transaction_id = t.id), 0),
                       2
                   )
                   ELSE 0
               END AS profit
        FROM transactions t
        LEFT JOIN suppliers s ON s.id = t.supplier_id
        LEFT JOIN customers c ON c.id = t.customer_id
        WHERE (? IS NULL OR t.txn_type = ?)
          AND (? = '' OR t.party_name LIKE ?)
        ORDER BY t.txn_date DESC, t.id DESC
        """,
        (txn_type, txn_type, search.strip(), term),
    ).fetchall()


def get_transaction(connection, transaction_id):
    return connection.execute(
        """
        SELECT t.*,
               s.name AS supplier_name,
               c.name AS customer_name,
               COALESCE((SELECT SUM(ti.quantity * ti.unit_cost) FROM transaction_items ti WHERE ti.transaction_id = t.id), 0) AS cost_total,
               CASE
                   WHEN t.txn_type = 'sale' THEN ROUND(
                       t.total - COALESCE((SELECT SUM(ti.quantity * ti.unit_cost) FROM transaction_items ti WHERE ti.transaction_id = t.id), 0),
                       2
                   )
                   ELSE 0
               END AS profit
        FROM transactions t
        LEFT JOIN suppliers s ON s.id = t.supplier_id
        LEFT JOIN customers c ON c.id = t.customer_id
        WHERE t.id = ?
        """,
        (transaction_id,),
    ).fetchone()


def transaction_items(connection, transaction_id):
    return connection.execute(
        """
        SELECT ti.*,
               p.name AS product_name,
               p.sku,
               ROUND(ti.quantity * ti.unit_cost, 2) AS line_cost,
               ROUND(ti.line_total - (ti.quantity * ti.unit_cost), 2) AS line_profit
        FROM transaction_items ti
        JOIN products p ON p.id = ti.product_id
        WHERE ti.transaction_id = ?
        ORDER BY ti.id
        """,
        (transaction_id,),
    ).fetchall()


def _normalize_transaction_party(connection, txn_type, party_name, supplier_id, customer_id):
    if txn_type == "purchase":
        customer_id = None
        if supplier_id is not None:
            supplier = get_supplier(connection, supplier_id)
            if supplier is None:
                return "Choose a valid supplier.", party_name, supplier_id, customer_id
            party_name = supplier["name"]
    else:
        supplier_id = None
        if customer_id is not None:
            customer = get_customer(connection, customer_id)
            if customer is None:
                return "Choose a valid customer.", party_name, supplier_id, customer_id
            party_name = customer["name"]

    party_name = (party_name or "").strip()
    if not party_name:
        return "Enter who this transaction is with.", party_name, supplier_id, customer_id
    if len(party_name) > 120:
        return "Party name is too long.", party_name, supplier_id, customer_id
    return None, party_name, supplier_id, customer_id


def _normalize_transaction_lines(connection, txn_type, items, archived_ok_ids=None, check_stock=True):
    if not items:
        return "Add at least one line item.", None, None
    if len(items) > 30:
        return "A transaction can have at most 30 lines.", None, None

    archived_ok_ids = archived_ok_ids or set()
    normalized = []
    needed = defaultdict(int)
    products_by_id = {}
    for item in items:
        product = products_by_id.get(item["product_id"]) or get_product(connection, item["product_id"])
        if product is None:
            return "A selected product no longer exists.", None, None
        if not product["is_active"] and product["id"] not in archived_ok_ids:
            return f"{product['name']} is archived and cannot be added to a new transaction.", None, None
        products_by_id[product["id"]] = product
        quantity = item["quantity"]
        unit_price = item["unit_price"]
        if quantity <= 0:
            return "Each line needs a quantity greater than zero.", None, None
        if unit_price < 0:
            return "Price cannot be negative.", None, None
        needed[product["id"]] += quantity
        unit_cost = product["cost_price"] if txn_type == "sale" else unit_price
        normalized.append(
            {
                "product_id": product["id"],
                "name": product["name"],
                "quantity": quantity,
                "unit_price": unit_price,
                "unit_cost": round(float(unit_cost), 2),
                "line_total": round(quantity * unit_price, 2),
            }
        )

    if check_stock and txn_type == "sale":
        for product_id, quantity in needed.items():
            product = products_by_id[product_id]
            if product["quantity"] < quantity:
                return (
                    f"Not enough stock for {product['name']} (on hand: {product['quantity']}).",
                    None,
                    None,
                )
    return None, normalized, products_by_id


def create_transaction(connection, txn_type, party_name, txn_date, items, supplier_id=None, customer_id=None):
    if txn_type not in ("sale", "purchase"):
        return "Choose a sale or a purchase.", None

    error, party_name, supplier_id, customer_id = _normalize_transaction_party(
        connection, txn_type, party_name, supplier_id, customer_id
    )
    if error:
        return error, None

    try:
        _begin_immediate(connection)
        error, normalized, _products = _normalize_transaction_lines(connection, txn_type, items)
        if error:
            connection.rollback()
            return error, None

        stamp = now_stamp()
        cursor = connection.execute(
            """
            INSERT INTO transactions (
                txn_type, party_name, supplier_id, customer_id, txn_date, total, created_at
            ) VALUES (?, ?, ?, ?, ?, 0, ?)
            """,
            (txn_type, party_name, supplier_id, customer_id, txn_date, stamp),
        )
        transaction_id = cursor.lastrowid
        total = 0
        movement_type = "out" if txn_type == "sale" else "in"
        label = "Sale" if txn_type == "sale" else "Purchase"
        for line in normalized:
            total += line["line_total"]
            connection.execute(
                """
                INSERT INTO transaction_items (
                    transaction_id, product_id, quantity, unit_price, unit_cost, line_total
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    transaction_id,
                    line["product_id"],
                    line["quantity"],
                    line["unit_price"],
                    line["unit_cost"],
                    line["line_total"],
                ),
            )
            delta = -line["quantity"] if txn_type == "sale" else line["quantity"]
            if txn_type == "sale":
                updated = connection.execute(
                    """
                    UPDATE products
                    SET quantity = quantity + ?
                    WHERE id = ? AND quantity + ? >= 0
                    """,
                    (delta, line["product_id"], delta),
                )
                if updated.rowcount != 1:
                    connection.rollback()
                    return f"Not enough stock for {line['name']}.", None
            else:
                connection.execute(
                    "UPDATE products SET quantity = quantity + ? WHERE id = ?",
                    (delta, line["product_id"]),
                )
            connection.execute(
                """
                INSERT INTO stock_movements (product_id, movement_type, quantity, note, transaction_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    line["product_id"],
                    movement_type,
                    line["quantity"],
                    f"{label} #{transaction_id} — {party_name}",
                    transaction_id,
                    stamp,
                ),
            )
        connection.execute(
            "UPDATE transactions SET total = ? WHERE id = ?",
            (round(total, 2), transaction_id),
        )
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        return "The transaction could not be saved.", None
    return None, transaction_id


def update_transaction(connection, transaction_id, txn_type, party_name, txn_date, items,
                       supplier_id=None, customer_id=None):
    if txn_type not in ("sale", "purchase"):
        return "Choose a sale or a purchase."
    if not txn_date:
        return "Choose a date."

    try:
        _begin_immediate(connection)
        txn = get_transaction(connection, transaction_id)
        if txn is None:
            connection.rollback()
            return "Transaction not found."

        old_items = transaction_items(connection, transaction_id)
        archived_ok_ids = {item["product_id"] for item in old_items}
        error, party_name, supplier_id, customer_id = _normalize_transaction_party(
            connection, txn_type, party_name, supplier_id, customer_id
        )
        if error:
            connection.rollback()
            return error

        error, normalized, products_by_id = _normalize_transaction_lines(
            connection, txn_type, items, archived_ok_ids=archived_ok_ids, check_stock=False
        )
        if error:
            connection.rollback()
            return error

        old_by_product = defaultdict(int)
        new_by_product = defaultdict(int)
        for item in old_items:
            old_by_product[item["product_id"]] += item["quantity"]
        for line in normalized:
            new_by_product[line["product_id"]] += line["quantity"]

        stamp = now_stamp()
        reverse_type = "in" if txn["txn_type"] == "sale" else "out"
        reverse_note = f"Reversed {txn['txn_type']} #{transaction_id} — {txn['party_name']}"
        movement_type = "out" if txn_type == "sale" else "in"
        label = "Sale" if txn_type == "sale" else "Purchase"

        for product_id in set(old_by_product) | set(new_by_product):
            product = products_by_id.get(product_id) or get_product(connection, product_id)
            if product is None:
                connection.rollback()
                return "A selected product no longer exists."

            old_delta = old_by_product[product_id] * (1 if txn["txn_type"] == "purchase" else -1)
            new_delta = new_by_product[product_id] * (1 if txn_type == "purchase" else -1)
            net_delta = new_delta - old_delta
            if net_delta:
                updated = connection.execute(
                    """
                    UPDATE products
                    SET quantity = quantity + ?
                    WHERE id = ? AND quantity + ? >= 0
                    """,
                    (net_delta, product_id, net_delta),
                )
                if updated.rowcount != 1:
                    connection.rollback()
                    return f"Not enough stock to save these changes for {product['name']}."

            if old_by_product[product_id]:
                connection.execute(
                    """
                    INSERT INTO stock_movements (
                        product_id, movement_type, quantity, note,
                        transaction_id, reversed_transaction_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        product_id,
                        reverse_type,
                        old_by_product[product_id],
                        reverse_note,
                        transaction_id,
                        transaction_id,
                        stamp,
                    ),
                )
            if new_by_product[product_id]:
                connection.execute(
                    """
                    INSERT INTO stock_movements (
                        product_id, movement_type, quantity, note,
                        transaction_id, reversed_transaction_id, created_at
                    ) VALUES (?, ?, ?, ?, ?, NULL, ?)
                    """,
                    (
                        product_id,
                        movement_type,
                        new_by_product[product_id],
                        f"Edited {txn_type} #{transaction_id} — {party_name}",
                        transaction_id,
                        stamp,
                    ),
                )

        connection.execute("DELETE FROM transaction_items WHERE transaction_id = ?", (transaction_id,))
        total = 0
        for line in normalized:
            total += line["line_total"]
            connection.execute(
                """
                INSERT INTO transaction_items (
                    transaction_id, product_id, quantity, unit_price, unit_cost, line_total
                ) VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    transaction_id,
                    line["product_id"],
                    line["quantity"],
                    line["unit_price"],
                    line["unit_cost"],
                    line["line_total"],
                ),
            )
        connection.execute(
            """
            UPDATE transactions
            SET txn_type = ?, party_name = ?, supplier_id = ?, customer_id = ?,
                txn_date = ?, total = ?, updated_at = ?
            WHERE id = ?
            """,
            (txn_type, party_name, supplier_id, customer_id, txn_date, round(total, 2), stamp, transaction_id),
        )
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        return "The transaction could not be updated."
    return None


def delete_transaction(connection, transaction_id):
    try:
        _begin_immediate(connection)
        txn = get_transaction(connection, transaction_id)
        if txn is None:
            connection.rollback()
            return "Transaction not found."
        items = transaction_items(connection, transaction_id)
        if txn["txn_type"] == "purchase":
            needed = defaultdict(int)
            for item in items:
                needed[item["product_id"]] += item["quantity"]
            for product_id, quantity in needed.items():
                product = get_product(connection, product_id)
                if product is None or product["quantity"] < quantity:
                    name = product["name"] if product else "a product"
                    connection.rollback()
                    return f"Cannot delete this purchase because {name} no longer has enough stock to reverse it."

        stamp = now_stamp()
        reverse_type = "in" if txn["txn_type"] == "sale" else "out"
        reverse_note = f"Reversed {txn['txn_type']} #{transaction_id} — {txn['party_name']}"
        for item in items:
            delta = item["quantity"] if txn["txn_type"] == "sale" else -item["quantity"]
            updated = connection.execute(
                """
                UPDATE products
                SET quantity = quantity + ?
                WHERE id = ? AND quantity + ? >= 0
                """,
                (delta, item["product_id"], delta),
            )
            if updated.rowcount != 1:
                connection.rollback()
                return "Stock could not be reversed, so the transaction was kept."
            connection.execute(
                """
                INSERT INTO stock_movements (
                    product_id, movement_type, quantity, note,
                    transaction_id, reversed_transaction_id, created_at
                ) VALUES (?, ?, ?, ?, NULL, ?, ?)
                """,
                (
                    item["product_id"],
                    reverse_type,
                    item["quantity"],
                    reverse_note,
                    transaction_id,
                    stamp,
                ),
            )
        connection.execute(
            "DELETE FROM transaction_items WHERE transaction_id = ?",
            (transaction_id,),
        )
        connection.execute("DELETE FROM transactions WHERE id = ?", (transaction_id,))
        connection.commit()
    except sqlite3.Error:
        connection.rollback()
        return "The transaction could not be deleted."
    return None


def dashboard_stats(connection):
    products = connection.execute(
        """
        SELECT COUNT(*) AS product_count,
               COALESCE(SUM(quantity * cost_price), 0) AS inventory_value
        FROM products
        WHERE is_active = 1
        """
    ).fetchone()
    low_stock = connection.execute(
        "SELECT COUNT(*) AS c FROM products WHERE is_active = 1 AND quantity <= reorder_level"
    ).fetchone()["c"]
    totals = connection.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN txn_type = 'sale' THEN total END), 0) AS sales_total,
            COALESCE(SUM(CASE WHEN txn_type = 'purchase' THEN total END), 0) AS purchase_total
        FROM transactions
        """
    ).fetchone()
    cogs_total = connection.execute(
        """
        SELECT COALESCE(SUM(ti.quantity * ti.unit_cost), 0) AS cogs
        FROM transaction_items ti
        JOIN transactions t ON t.id = ti.transaction_id
        WHERE t.txn_type = 'sale'
        """
    ).fetchone()["cogs"]
    sales_total = round(float(totals["sales_total"] or 0), 2)
    cogs_total = round(float(cogs_total or 0), 2)
    gross_profit = round(sales_total - cogs_total, 2)
    profit_margin = round((gross_profit / sales_total) * 100, 1) if sales_total > 0 else 0.0
    return {
        "product_count": products["product_count"],
        "inventory_value": products["inventory_value"],
        "low_stock_count": low_stock,
        "sales_total": sales_total,
        "purchase_total": round(float(totals["purchase_total"] or 0), 2),
        "cogs_total": cogs_total,
        "gross_profit": gross_profit,
        "profit_margin": profit_margin,
    }


def low_stock_products(connection, limit=8):
    return connection.execute(
        """
        SELECT p.*, c.name AS category_name
        FROM products p
        LEFT JOIN categories c ON c.id = p.category_id
        WHERE p.is_active = 1 AND p.quantity <= p.reorder_level
        ORDER BY (p.reorder_level - p.quantity) DESC, p.name COLLATE NOCASE
        LIMIT ?
        """,
        (limit,),
    ).fetchall()


def recent_transactions(connection, limit=8):
    return connection.execute(
        """
        SELECT * FROM transactions
        ORDER BY txn_date DESC, id DESC
        LIMIT ?
        """,
        (limit,),
    ).fetchall()


def sales_purchase_series(connection, days=7):
    start = date.today() - timedelta(days=days - 1)
    rows = connection.execute(
        """
        SELECT txn_date AS day,
               COALESCE(SUM(CASE WHEN txn_type = 'sale' THEN total END), 0) AS sales,
               COALESCE(SUM(CASE WHEN txn_type = 'purchase' THEN total END), 0) AS purchases
        FROM transactions
        WHERE txn_date >= ?
        GROUP BY txn_date
        """,
        (start.isoformat(),),
    ).fetchall()
    by_day = {row["day"]: row for row in rows}
    series = []
    for offset in range(days):
        day = start + timedelta(days=offset)
        key = day.isoformat()
        row = by_day.get(key)
        series.append(
            {
                "day": day.strftime("%b %d"),
                "sales": round(row["sales"], 2) if row else 0,
                "purchases": round(row["purchases"], 2) if row else 0,
            }
        )
    return series
