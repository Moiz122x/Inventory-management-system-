import csv
import hmac
import io
import math
import re
import secrets
from datetime import date, datetime, timedelta
from functools import wraps
from threading import Lock
from urllib.parse import urlsplit

from flask import Flask, Response, abort, flash, g, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from config import Config
import database

app = Flask(__name__)
app.config.from_object(Config)

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_DB_INIT_LOCK = Lock()
_INITIALIZED_DB_PATH = None


def ensure_db():
    """Initialize the configured SQLite database on first use (import-safe)."""
    global _INITIALIZED_DB_PATH
    db_path = str(app.config["DATABASE"])
    if _INITIALIZED_DB_PATH == db_path:
        return
    with _DB_INIT_LOCK:
        if _INITIALIZED_DB_PATH != db_path:
            database.init_app(app)
            _INITIALIZED_DB_PATH = db_path


@app.before_request
def initialize_database():
    if request.endpoint != "static":
        ensure_db()


def get_db():
    if "db" not in g:
        g.db = database.get_connection(app.config["DATABASE"])
    return g.db


@app.teardown_appcontext
def close_db(_error):
    connection = g.pop("db", None)
    if connection is not None:
        connection.close()


@app.template_filter("money")
def money_filter(value):
    try:
        number = float(value or 0)
    except (TypeError, ValueError):
        return "$0.00"
    if not math.isfinite(number):
        return "$0.00"
    return f"${number:,.2f}"


def csrf_token():
    token = session.get("_csrf_token")
    if not token:
        token = secrets.token_hex(32)
        session["_csrf_token"] = token
    return token


@app.before_request
def protect_csrf():
    if request.method in ("POST", "PUT", "PATCH", "DELETE") and app.config.get("CSRF_ENABLED", True):
        submitted = request.form.get("csrf_token") or request.headers.get("X-CSRF-Token", "")
        expected = session.get("_csrf_token", "")
        if not expected or not submitted or not hmac.compare_digest(str(submitted), str(expected)):
            abort(400, description="Invalid or missing CSRF token.")


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if not session.get("user_id"):
            return redirect(url_for("login", next=request.full_path.rstrip("?")))
        return view(*args, **kwargs)

    return wrapped


def safe_next(target):
    if not target or any(char in target for char in ("\\", "\r", "\n", "\0")):
        return url_for("dashboard")
    parts = urlsplit(target)
    if parts.scheme or parts.netloc or not parts.path.startswith("/") or parts.path.startswith("//"):
        return url_for("dashboard")
    return target


def flash_result(error, success):
    flash(error or success, "error" if error else "success")


def _plain_int(value):
    text = str(value).strip()
    if not re.fullmatch(r"[+-]?\d+", text):
        raise ValueError("not a plain integer")
    return int(text)


def optional_int(value):
    if value is None or str(value).strip() == "":
        return None, None
    try:
        return _plain_int(value), None
    except (TypeError, ValueError):
        return None, "Choose a valid option."


def check_length(value, label, maximum):
    if len(value or "") > maximum:
        return f"{label} must be {maximum} characters or fewer."
    return None


def parse_money(value, label):
    try:
        raw = float(value)
    except (TypeError, ValueError):
        return None, f"{label} must be a number."
    if not math.isfinite(raw):
        return None, f"{label} must be a finite number."
    number = round(raw, 2)
    if number < 0:
        return None, f"{label} cannot be negative."
    if number > 1_000_000:
        return None, f"{label} is too large."
    return number, None


def parse_whole(value, label, allow_zero=False):
    try:
        number = _plain_int(value)
    except (TypeError, ValueError):
        return None, f"{label} must be a whole number."
    if number < 0 or (number == 0 and not allow_zero):
        message = f"{label} must be zero or greater." if allow_zero else f"{label} must be greater than zero."
        return None, message
    if number > 1_000_000:
        return None, f"{label} is too large."
    return number, None


def parse_signed(value, label):
    try:
        number = _plain_int(value)
    except (TypeError, ValueError):
        return None, f"{label} must be a whole number."
    if number == 0:
        return None, "Adjustment cannot be zero."
    if abs(number) > 1_000_000:
        return None, f"{label} is too large."
    return number, None


def parse_txn_date(value):
    raw = (value or "").strip()
    if not raw:
        return None, "Choose a date."
    try:
        parsed = datetime.strptime(raw, "%Y-%m-%d").date()
    except ValueError:
        return None, "Choose a valid date."
    if parsed < date(2000, 1, 1) or parsed > date.today() + timedelta(days=365):
        return None, "Choose a date between 2000 and one year from today."
    return parsed.isoformat(), None


def product_form_snapshot(include_quantity):
    snapshot = {
        "name": request.form.get("name", ""),
        "sku": request.form.get("sku", ""),
        "category_id": request.form.get("category_id", ""),
        "supplier_id": request.form.get("supplier_id", ""),
        "cost_price": request.form.get("cost_price", "0"),
        "sell_price": request.form.get("sell_price", "0"),
        "reorder_level": request.form.get("reorder_level", "0"),
        "description": request.form.get("description", ""),
    }
    if include_quantity:
        snapshot["quantity"] = request.form.get("quantity", "0")
    return snapshot


def product_fields_from_form(include_quantity):
    name = request.form.get("name", "").strip()
    sku = request.form.get("sku", "").strip()
    description = request.form.get("description", "").strip()
    if not name:
        return None, "Product name is required."
    if not sku:
        return None, "SKU is required."
    for label, value, maximum in (
        ("Product name", name, 120),
        ("SKU", sku, 64),
        ("Description", description, 1000),
    ):
        length_error = check_length(value, label, maximum)
        if length_error:
            return None, length_error

    category_id, error = optional_int(request.form.get("category_id"))
    if error:
        return None, "Choose a valid category."
    supplier_id, error = optional_int(request.form.get("supplier_id"))
    if error:
        return None, "Choose a valid supplier."
    cost_price, error = parse_money(request.form.get("cost_price"), "Cost price")
    if error:
        return None, error
    sell_price, error = parse_money(request.form.get("sell_price"), "Sell price")
    if error:
        return None, error
    reorder_level, error = parse_whole(request.form.get("reorder_level"), "Reorder level", allow_zero=True)
    if error:
        return None, error

    fields = {
        "name": name,
        "sku": sku,
        "category_id": category_id,
        "supplier_id": supplier_id,
        "cost_price": cost_price,
        "sell_price": sell_price,
        "reorder_level": reorder_level,
        "description": description,
    }
    if include_quantity:
        quantity, error = parse_whole(request.form.get("quantity"), "Opening quantity", allow_zero=True)
        if error:
            return None, error
        fields["quantity"] = quantity
    return fields, None


def clean_contact(label):
    name = request.form.get("name", "").strip()
    phone = request.form.get("phone", "").strip()
    email = request.form.get("email", "").strip()
    if not name:
        return None, f"{label} name is required."
    if email and not EMAIL_RE.match(email):
        return None, "Enter a valid email or leave it blank."
    for field_label, value, maximum in (
        (f"{label} name", name, 120),
        ("Phone", phone, 60),
        ("Email", email, 120),
    ):
        length_error = check_length(value, field_label, maximum)
        if length_error:
            return None, length_error
    return {"name": name, "phone": phone, "email": email}, None


def raw_transaction_items_from_form():
    product_ids = request.form.getlist("product_id")
    quantities = request.form.getlist("quantity")
    prices = request.form.getlist("unit_price")
    rows = []
    for index in range(max((len(product_ids), len(quantities), len(prices)), default=0)):
        product_id = product_ids[index] if index < len(product_ids) else ""
        quantity = quantities[index] if index < len(quantities) else ""
        price = prices[index] if index < len(prices) else ""
        if str(product_id).strip() == "" and str(quantity).strip() == "" and str(price).strip() == "":
            continue
        rows.append({"product_id": product_id, "quantity": quantity, "unit_price": price})
    return rows


def transaction_items_from_form():
    product_ids = request.form.getlist("product_id")
    quantities = request.form.getlist("quantity")
    prices = request.form.getlist("unit_price")
    if not (len(product_ids) == len(quantities) == len(prices)):
        return None, "Invalid transaction lines submitted."
    items = []
    for product_id, quantity, price in zip(product_ids, quantities, prices):
        if str(product_id).strip() == "" and str(quantity).strip() == "" and str(price).strip() == "":
            continue
        parsed_id, error = optional_int(product_id)
        if error or parsed_id is None:
            return None, "Each line needs a product."
        parsed_qty, error = parse_whole(quantity, "Quantity")
        if error:
            return None, error
        parsed_price, error = parse_money(price, "Unit price")
        if error:
            return None, error
        items.append(
            {"product_id": parsed_id, "quantity": parsed_qty, "unit_price": parsed_price}
        )
    if len(items) > 30:
        return None, "A transaction can have at most 30 lines."
    return items, None


def csv_cell(value):
    if value is None:
        return ""
    if isinstance(value, str):
        stripped = value.lstrip()
        if stripped and stripped[0] in ("=", "+", "-", "@", "\t", "\r"):
            return f"'{value}"
    return value


def csv_response(filename, headers, rows):
    buffer = io.StringIO()
    buffer.write("\ufeff")
    writer = csv.writer(buffer)
    writer.writerow(headers)
    for row in rows:
        writer.writerow([csv_cell(col) for col in row])
    return Response(
        buffer.getvalue(),
        mimetype="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@app.context_processor
def inject_globals():
    return {
        "current_user": session.get("username"),
        "csrf_token": csrf_token,
    }


def using_default_admin_password():
    admin = database.get_user_by_username(get_db(), "admin")
    return bool(admin and check_password_hash(admin["password_hash"], "admin123"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if session.get("user_id"):
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = database.get_user_by_username(get_db(), username)
        if user is None or not check_password_hash(user["password_hash"], password):
            flash("Those credentials were not recognized.", "error")
            return render_template(
                "login.html",
                next_url=request.form.get("next") or request.args.get("next", ""),
                username=username,
                show_default_hint=using_default_admin_password(),
            )
        session.clear()
        session["user_id"] = user["id"]
        session["username"] = user["username"]
        return redirect(safe_next(request.args.get("next") or request.form.get("next")))
    return render_template(
        "login.html",
        next_url=request.args.get("next", ""),
        username="",
        show_default_hint=using_default_admin_password(),
    )


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/")
@login_required
def dashboard():
    connection = get_db()
    return render_template(
        "dashboard.html",
        stats=database.dashboard_stats(connection),
        low_stock=database.low_stock_products(connection),
        recent=database.recent_transactions(connection),
        series=database.sales_purchase_series(connection),
    )


@app.route("/account", methods=["GET", "POST"])
@login_required
def account():
    if request.method == "POST":
        current = request.form.get("current_password", "")
        new_password = request.form.get("new_password", "")
        confirm = request.form.get("confirm_password", "")
        user = database.get_user(get_db(), session["user_id"])
        if user is None or not check_password_hash(user["password_hash"], current):
            flash("Current password is incorrect.", "error")
        elif len(new_password) < 6:
            flash("New password must be at least 6 characters.", "error")
        elif new_password != confirm:
            flash("New password and confirmation do not match.", "error")
        else:
            database.update_password(get_db(), user["id"], generate_password_hash(new_password))
            flash("Password updated.", "success")
            return redirect(url_for("account"))
    return render_template("account.html")


@app.route("/categories", methods=["GET", "POST"])
@login_required
def categories():
    connection = get_db()
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        action = request.form.get("action", "create")
        if not name:
            flash("Category name is required.", "error")
        elif action == "update":
            category_id, error = optional_int(request.form.get("id"))
            if error or category_id is None:
                flash("Category not found.", "error")
            else:
                flash_result(database.update_category(connection, category_id, name), "Category updated.")
        else:
            flash_result(database.create_category(connection, name), "Category created.")
        return redirect(url_for("categories"))

    edit_id = request.args.get("edit", type=int)
    editing = database.get_category(connection, edit_id) if edit_id else None
    return render_template(
        "categories.html",
        categories=database.list_categories(connection),
        editing=editing,
    )


@app.post("/categories/<int:category_id>/delete")
@login_required
def delete_category(category_id):
    flash_result(database.delete_category(get_db(), category_id), "Category deleted.")
    return redirect(url_for("categories"))


def _handle_contact_page(
    *,
    label,
    endpoint,
    template,
    list_fn,
    get_fn,
    create_fn,
    update_fn,
    list_key,
):
    connection = get_db()
    if request.method == "POST":
        fields, error = clean_contact(label)
        action = request.form.get("action", "create")
        if error:
            flash(error, "error")
        elif action == "update":
            contact_id, id_error = optional_int(request.form.get("id"))
            if id_error or contact_id is None:
                flash(f"{label} not found.", "error")
            else:
                flash_result(
                    update_fn(connection, contact_id, fields["name"], fields["phone"], fields["email"]),
                    f"{label} updated.",
                )
        else:
            flash_result(
                create_fn(connection, fields["name"], fields["phone"], fields["email"]),
                f"{label} created.",
            )
        return redirect(url_for(endpoint))

    edit_id = request.args.get("edit", type=int)
    editing = get_fn(connection, edit_id) if edit_id else None
    return render_template(template, **{list_key: list_fn(connection), "editing": editing})


@app.route("/suppliers", methods=["GET", "POST"])
@login_required
def suppliers():
    return _handle_contact_page(
        label="Supplier",
        endpoint="suppliers",
        template="suppliers.html",
        list_fn=database.list_suppliers,
        get_fn=database.get_supplier,
        create_fn=database.create_supplier,
        update_fn=database.update_supplier,
        list_key="suppliers",
    )


@app.post("/suppliers/<int:supplier_id>/delete")
@login_required
def delete_supplier(supplier_id):
    flash_result(database.delete_supplier(get_db(), supplier_id), "Supplier deleted.")
    return redirect(url_for("suppliers"))


@app.route("/customers", methods=["GET", "POST"])
@login_required
def customers():
    return _handle_contact_page(
        label="Customer",
        endpoint="customers",
        template="customers.html",
        list_fn=database.list_customers,
        get_fn=database.get_customer,
        create_fn=database.create_customer,
        update_fn=database.update_customer,
        list_key="customers",
    )


@app.post("/customers/<int:customer_id>/delete")
@login_required
def delete_customer(customer_id):
    flash_result(database.delete_customer(get_db(), customer_id), "Customer deleted.")
    return redirect(url_for("customers"))


def _product_filter_params():
    search = request.args.get("q", "").strip()
    category_id = request.args.get("category", type=int)
    low_stock_only = request.args.get("low") == "1"
    status = request.args.get("status", "active")
    if status not in ("active", "archived", "all"):
        status = "active"
    return search, category_id, low_stock_only, status


@app.route("/products")
@login_required
def products():
    connection = get_db()
    search, category_id, low_stock_only, status = _product_filter_params()
    return render_template(
        "products.html",
        products=database.list_products(connection, search, category_id, low_stock_only, status),
        categories=database.list_categories(connection),
        search=search,
        category_id=category_id,
        low_stock_only=low_stock_only,
        status=status,
    )


@app.route("/products/export")
@login_required
def products_export():
    search, category_id, low_stock_only, status = _product_filter_params()
    rows = database.list_products(get_db(), search, category_id, low_stock_only, status)
    headers = [
        "SKU",
        "Name",
        "Category",
        "Supplier",
        "Cost Price",
        "Sell Price",
        "Quantity",
        "Reorder Level",
        "Inventory Value",
        "Status",
    ]
    data = [
        [
            p["sku"],
            p["name"],
            p["category_name"] or "",
            p["supplier_name"] or "",
            f"{p['cost_price']:.2f}",
            f"{p['sell_price']:.2f}",
            p["quantity"],
            p["reorder_level"],
            f"{p['quantity'] * p['cost_price']:.2f}",
            "Active" if p["is_active"] else "Archived",
        ]
        for p in rows
    ]
    return csv_response("products.csv", headers, data)


@app.route("/products/new", methods=["GET", "POST"])
@login_required
def product_new():
    connection = get_db()
    form_data = None
    if request.method == "POST":
        form_data = product_form_snapshot(include_quantity=True)
        fields, error = product_fields_from_form(include_quantity=True)
        if error:
            flash(error, "error")
        else:
            error = database.create_product(connection, fields)
            if error:
                flash(error, "error")
            else:
                flash("Product created.", "success")
                return redirect(url_for("products"))
    return render_template(
        "product_form.html",
        product=None,
        form_data=form_data,
        categories=database.list_categories(connection),
        suppliers=database.list_suppliers(connection),
    )


@app.route("/products/<int:product_id>/edit", methods=["GET", "POST"])
@login_required
def product_edit(product_id):
    connection = get_db()
    product = database.get_product(connection, product_id)
    if product is None:
        flash("Product not found.", "error")
        return redirect(url_for("products"))
    form_data = None
    if request.method == "POST":
        form_data = product_form_snapshot(include_quantity=False)
        fields, error = product_fields_from_form(include_quantity=False)
        if error:
            flash(error, "error")
        else:
            error = database.update_product(connection, product_id, fields)
            if error:
                flash(error, "error")
            else:
                flash("Product updated.", "success")
                return redirect(url_for("products"))
        product = database.get_product(connection, product_id)
    return render_template(
        "product_form.html",
        product=product,
        form_data=form_data,
        categories=database.list_categories(connection),
        suppliers=database.list_suppliers(connection),
    )


@app.post("/products/<int:product_id>/archive")
@login_required
def product_archive(product_id):
    connection = get_db()
    product = database.get_product(connection, product_id)
    if product is None:
        flash("Product not found.", "error")
        return redirect(url_for("products"))
    new_active = not bool(product["is_active"])
    error = database.set_product_active(connection, product_id, new_active)
    flash_result(error, "Product restored." if new_active else "Product archived.")
    return redirect(safe_next(request.form.get("next")) if request.form.get("next") else url_for("products"))


@app.post("/products/<int:product_id>/delete")
@login_required
def product_delete(product_id):
    flash_result(database.delete_product(get_db(), product_id), "Product deleted.")
    return redirect(url_for("products"))


def _stock_filter_params():
    movement_type = request.args.get("type")
    if movement_type not in ("in", "out", "adjustment"):
        movement_type = None
    search = request.args.get("q", "").strip()
    return movement_type, search


@app.route("/stock", methods=["GET", "POST"])
@login_required
def stock():
    connection = get_db()
    if request.method == "POST":
        product_id, error = optional_int(request.form.get("product_id"))
        movement_type = request.form.get("movement_type", "")
        note = request.form.get("note", "").strip()
        if error or product_id is None:
            flash("Choose a product.", "error")
        else:
            if movement_type == "adjustment":
                quantity, error = parse_signed(request.form.get("quantity"), "Quantity")
            else:
                quantity, error = parse_whole(request.form.get("quantity"), "Quantity")
            if error:
                flash(error, "error")
            else:
                flash_result(
                    database.record_movement(connection, product_id, movement_type, quantity, note),
                    "Stock updated.",
                )
        return redirect(url_for("stock"))
    movement_type, search = _stock_filter_params()
    return render_template(
        "stock.html",
        products=database.list_products(connection, status="active"),
        movements=database.list_movements(connection, movement_type=movement_type, search=search),
        movement_type=movement_type or "",
        search=search,
    )


@app.route("/stock/export")
@login_required
def stock_export():
    movement_type, search = _stock_filter_params()
    movements = database.list_movements(get_db(), movement_type=movement_type, search=search, limit=5000)
    headers = ["Timestamp", "SKU", "Product", "Type", "Quantity", "Note", "Transaction ID", "Reverses Transaction ID"]
    rows = []
    for m in movements:
        qty_display = f"-{m['quantity']}" if m["movement_type"] == "out" else (
            f"{m['quantity']:+d}" if m["movement_type"] == "adjustment" else f"+{m['quantity']}"
        )
        rows.append(
            [
                m["created_at"],
                m["sku"],
                m["product_name"],
                m["movement_type"],
                qty_display,
                m["note"] or "",
                m["transaction_id"] or "",
                m["reversed_transaction_id"] or "",
            ]
        )
    return csv_response("stock_movements.csv", headers, rows)


def _txn_filter_params():
    txn_type = request.args.get("type")
    if txn_type not in ("sale", "purchase"):
        txn_type = None
    search = request.args.get("q", "").strip()
    return txn_type, search


def _transaction_form_state_from_request(txn_type):
    party_name = request.form.get("party_name", "").strip()
    raw_txn_date = request.form.get("txn_date", "").strip()
    raw_supplier_id = request.form.get("supplier_id", "")
    raw_customer_id = request.form.get("customer_id", "")

    supplier_id = None
    supplier_error = None
    customer_id = None
    customer_error = None
    if txn_type == "purchase":
        supplier_id, error = optional_int(raw_supplier_id)
        if error:
            supplier_error = "Choose a valid supplier."
    else:
        customer_id, error = optional_int(raw_customer_id)
        if error:
            customer_error = "Choose a valid customer."

    items, item_error = transaction_items_from_form()
    txn_date, date_error = parse_txn_date(raw_txn_date)
    length_error = check_length(party_name, "Party name", 120)

    return {
        "party_name": party_name,
        "txn_date": raw_txn_date or date.today().isoformat(),
        "supplier_id": raw_supplier_id,
        "customer_id": raw_customer_id,
        "items": raw_transaction_items_from_form(),
        "supplier_id_value": supplier_id,
        "customer_id_value": customer_id,
        "items_value": items or [],
        "txn_date_value": txn_date,
        "error": supplier_error or customer_error or item_error or date_error or length_error,
    }


def _transaction_form_state_from_txn(txn, items):
    return {
        "party_name": txn["party_name"],
        "txn_date": txn["txn_date"],
        "supplier_id": str(txn["supplier_id"] or ""),
        "customer_id": str(txn["customer_id"] or ""),
        "items": [
            {
                "product_id": str(item["product_id"]),
                "quantity": str(item["quantity"]),
                "unit_price": str(item["unit_price"]),
            }
            for item in items
        ],
    }


def _transaction_form_products(connection, form_state):
    products = list(database.list_products(connection, status="active"))
    known_ids = {product["id"] for product in products}
    for line in form_state.get("items", []):
        product_id, error = optional_int(line.get("product_id"))
        if error or product_id is None or product_id in known_ids:
            continue
        product = database.get_product(connection, product_id)
        if product is not None:
            products.append(product)
            known_ids.add(product_id)
    return products


@app.route("/transactions")
@login_required
def transactions():
    txn_type, search = _txn_filter_params()
    return render_template(
        "transactions.html",
        transactions=database.list_transactions(get_db(), txn_type, search),
        txn_type=txn_type or "",
        search=search,
    )


@app.route("/transactions/export")
@login_required
def transactions_export():
    txn_type, search = _txn_filter_params()
    rows = database.list_transactions(get_db(), txn_type, search)
    headers = ["ID", "Date", "Type", "Party", "Lines", "Total", "Cost", "Profit"]
    data = [
        [
            t["id"],
            t["txn_date"],
            t["txn_type"],
            t["party_name"],
            t["item_count"],
            f"{t['total']:.2f}",
            f"{t['cost_total']:.2f}" if t["txn_type"] == "sale" else "",
            f"{t['profit']:.2f}" if t["txn_type"] == "sale" else "",
        ]
        for t in rows
    ]
    return csv_response("transactions.csv", headers, data)


@app.route("/transactions/new", methods=["GET", "POST"])
@login_required
def transaction_new():
    connection = get_db()
    txn_type = request.form.get("type") or request.args.get("type", "sale")
    if txn_type not in ("sale", "purchase"):
        txn_type = "sale"
    form_state = None
    if request.method == "POST":
        form_state = _transaction_form_state_from_request(txn_type)
        if form_state["error"]:
            flash(form_state["error"], "error")
        else:
            error, transaction_id = database.create_transaction(
                connection,
                txn_type,
                form_state["party_name"],
                form_state["txn_date_value"],
                form_state["items_value"],
                supplier_id=form_state["supplier_id_value"],
                customer_id=form_state["customer_id_value"],
            )
            if error:
                flash(error, "error")
            else:
                flash("Transaction recorded.", "success")
                return redirect(url_for("transaction_detail", transaction_id=transaction_id))

    return render_template(
        "transaction_form.html",
        txn_type=txn_type,
        products=database.list_products(connection, status="active"),
        suppliers=database.list_suppliers(connection),
        customers=database.list_customers(connection),
        today=date.today().isoformat(),
        form_state=form_state,
        editing=False,
        action_url=url_for("transaction_new"),
    )


@app.route("/transactions/<int:transaction_id>")
@login_required
def transaction_detail(transaction_id):
    connection = get_db()
    txn = database.get_transaction(connection, transaction_id)
    if txn is None:
        flash("Transaction not found.", "error")
        return redirect(url_for("transactions"))
    return render_template(
        "transaction_detail.html",
        txn=txn,
        items=database.transaction_items(connection, transaction_id),
    )


@app.route("/transactions/<int:transaction_id>/edit", methods=["GET", "POST"])
@login_required
def transaction_edit(transaction_id):
    connection = get_db()
    txn = database.get_transaction(connection, transaction_id)
    if txn is None:
        flash("Transaction not found.", "error")
        return redirect(url_for("transactions"))

    current_items = database.transaction_items(connection, transaction_id)
    if request.method == "POST":
        txn_type = request.form.get("type") or txn["txn_type"]
        if txn_type not in ("sale", "purchase"):
            txn_type = txn["txn_type"]
        form_state = _transaction_form_state_from_request(txn_type)
        if form_state["error"]:
            flash(form_state["error"], "error")
        else:
            error = database.update_transaction(
                connection,
                transaction_id,
                txn_type,
                form_state["party_name"],
                form_state["txn_date_value"],
                form_state["items_value"],
                supplier_id=form_state["supplier_id_value"],
                customer_id=form_state["customer_id_value"],
            )
            if error:
                flash(error, "error")
            else:
                flash("Transaction updated.", "success")
                return redirect(url_for("transaction_detail", transaction_id=transaction_id))
        current_items = database.transaction_items(connection, transaction_id)
    else:
        txn_type = txn["txn_type"]
        form_state = _transaction_form_state_from_txn(txn, current_items)

    return render_template(
        "transaction_form.html",
        txn_type=txn_type,
        products=_transaction_form_products(connection, form_state),
        suppliers=database.list_suppliers(connection),
        customers=database.list_customers(connection),
        today=date.today().isoformat(),
        form_state=form_state,
        editing=True,
        action_url=url_for("transaction_edit", transaction_id=transaction_id),
    )


@app.post("/transactions/<int:transaction_id>/delete")
@login_required
def transaction_delete(transaction_id):
    error = database.delete_transaction(get_db(), transaction_id)
    if error:
        flash(error, "error")
        return redirect(url_for("transaction_detail", transaction_id=transaction_id))
    flash("Transaction deleted and stock reversed.", "success")
    return redirect(url_for("transactions"))


@app.errorhandler(404)
def not_found(_error):
    if not session.get("user_id") and not request.path.startswith("/static/") and request.accept_mimetypes.accept_html:
        return redirect(url_for("login"))
    return render_template("not_found.html"), 404


if __name__ == "__main__":
    ensure_db()
    app.run(host="127.0.0.1", port=5000, debug=app.config["DEBUG"])
