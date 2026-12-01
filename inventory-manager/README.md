# Inventory Manager

A self-contained inventory and business app for products, stock, sales, purchases, and profit tracking. Runs locally with Flask and SQLite—no separate database server required.

## Run

From this folder in PowerShell:

```powershell
.\run.ps1
```

Or manually:

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe app.py
```

Open http://127.0.0.1:5000

Default admin login:

- Username: `admin`
- Password: `admin123`

The hint disappears from the login page after you change the password from the Account page. The SQLite file is created at `instance/inventory.db` on first launch, with sample categories, suppliers, customers, products, and transactions. A local signing key is also created at `instance/secret.key` when `SECRET_KEY` is not set.

## What you can do

- **Dashboard**: active products, inventory value, low-stock count, sales, purchases, gross profit & margin (COGS), and an offline 7-day chart
- **Catalog**: categories, suppliers, customers, and products (create, edit, archive/restore, delete)
- **Product filters**: search by name/SKU, filter by category, status (active/archived/all), and low stock
- **Stock ledger**: stock in, stock out, and adjustments (stock cannot go below zero), unified with sales, purchases, transaction edits, and reversals
- **Transactions**: full CRUD for multi-line sales and purchases linked to saved customers or suppliers (overselling is blocked; edits and deletions reverse stock and log the movement)
- **Exports**: CSV export for products, transactions, and stock movements
- **Security**: session-based CSRF protection on all forms, hashed passwords, safe redirect validation, and bounded input parsing

## Configuration

Environment variables are read from the shell directly; `.env` files are not loaded.

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_PATH` | `instance/inventory.db` | SQLite file location |
| `SECRET_KEY` | generated in `instance/secret.key` | Session cookie signing key |
| `FLASK_DEBUG` | `0` | Set to `1` only for local debugging |
| `DATA_BACKEND` | `sqlite` | Reserved for a future Mongo swap |
| `MONGO_URI` | empty | Reserved |
| `MONGO_DB` | `inventory_manager` | Reserved |

The dashboard chart is drawn locally with the Canvas API. There are no CDN or Google Fonts requests, so the page works offline.

## Tests

```powershell
.\.venv\Scripts\python.exe smoke_test.py
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

## MongoDB later

The app uses SQLite today. Routes import the facade in `database/__init__.py`, so a future adapter can live in `database/mongodb/` without rewriting route logic. See `database/mongodb/README.md` for the swap checklist.
