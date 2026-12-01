# MongoDB placeholder

This folder is reserved for a later MongoDB connection. Nothing here is imported by the Flask app.

The application runs on its own with SQLite. The database file is created at `instance/inventory.db` the first time you start the app.

The swap boundary is `database/__init__.py`: routes call that facade, which currently delegates every operation to `database/db.py`. To move to MongoDB later:

1. Copy `config.example.json` to `config.json` and fill in your connection details.
2. Install `requirements-mongo.txt`.
3. Implement the repository functions in `adapter.py` (or a new module here) using the same function names as `database/db.py`.
4. Change the facade in `database/__init__.py` to delegate to the Mongo adapter when `DATA_BACKEND=mongo`.

`DATA_BACKEND`, `MONGO_URI`, and `MONGO_DB` are already reserved in `config.py`, but the running app ignores them.
