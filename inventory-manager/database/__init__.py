"""Data-access facade.

Routes import from this package, not directly from :mod:`database.db`.
Today the facade delegates to SQLite; a future MongoDB adapter can be added
under ``database/mongodb/`` and selected here without touching route code.
"""

from . import db

get_connection = db.get_connection
init_db = db.init_db

get_user = db.get_user
get_user_by_username = db.get_user_by_username
update_password = db.update_password

list_categories = db.list_categories
get_category = db.get_category
create_category = db.create_category
update_category = db.update_category
delete_category = db.delete_category

list_suppliers = db.list_suppliers
get_supplier = db.get_supplier
create_supplier = db.create_supplier
update_supplier = db.update_supplier
delete_supplier = db.delete_supplier

list_customers = db.list_customers
get_customer = db.get_customer
create_customer = db.create_customer
update_customer = db.update_customer
delete_customer = db.delete_customer

list_products = db.list_products
get_product = db.get_product
create_product = db.create_product
update_product = db.update_product
set_product_active = db.set_product_active
delete_product = db.delete_product

list_movements = db.list_movements
record_movement = db.record_movement

list_transactions = db.list_transactions
get_transaction = db.get_transaction
transaction_items = db.transaction_items
create_transaction = db.create_transaction
update_transaction = db.update_transaction
delete_transaction = db.delete_transaction

dashboard_stats = db.dashboard_stats
low_stock_products = db.low_stock_products
recent_transactions = db.recent_transactions
sales_purchase_series = db.sales_purchase_series


def init_app(app):
    """Initialize the configured backend for a Flask application."""
    init_db(app.config["DATABASE"])


__all__ = [
    "get_connection",
    "init_db",
    "init_app",
    "get_user",
    "get_user_by_username",
    "update_password",
    "list_categories",
    "get_category",
    "create_category",
    "update_category",
    "delete_category",
    "list_suppliers",
    "get_supplier",
    "create_supplier",
    "update_supplier",
    "delete_supplier",
    "list_customers",
    "get_customer",
    "create_customer",
    "update_customer",
    "delete_customer",
    "list_products",
    "get_product",
    "create_product",
    "update_product",
    "set_product_active",
    "delete_product",
    "list_movements",
    "record_movement",
    "list_transactions",
    "get_transaction",
    "transaction_items",
    "create_transaction",
    "update_transaction",
    "delete_transaction",
    "dashboard_stats",
    "low_stock_products",
    "recent_transactions",
    "sales_purchase_series",
]
