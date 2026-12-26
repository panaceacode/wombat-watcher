# Database Migrations

Migrations in this directory run automatically in ascending numeric order whenever `SQLiteStore` initializes.

## Adding a Migration

1. Pick the next unused 4-digit version number: `NNNN_short_description.sql` (for example, `0005_add_watchlist_notes.sql`).
2. Write plain SQLite DDL/DML statements terminated by semicolons. Each migration executes inside an explicit transaction and is recorded in `schema_migrations`.
3. For complex data backfills that cannot be expressed cleanly in SQL, create a Python migration `NNNN_short_description.py` exposing:
   ```python
   import sqlite3

   def upgrade(conn: sqlite3.Connection) -> None:
       ...
   ```
4. **Never edit a migration that has already been merged.** Always add a new numbered migration instead.
