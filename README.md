# ShelfWise

A small lending library built with Flask and Postgres. Visitors browse a shelf of books, members borrow and return them, and librarians manage the catalogue.

## Run it locally

```
pip install -r requirements.txt
createdb shelfwise_db
psql shelfwise_db -f databaseDump.sql   # deletes and recreates the tables
flask --app app run
```

## Settings

| Variable | What it does |
|---|---|
| `DATABASE_URL` | Postgres connection string. Without it, the app uses `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST` and `DB_PORT`. |
| `DB_SSLMODE` | SSL mode used with `DATABASE_URL`. Defaults to `require`; use `disable` for a local database. |
| `SECRET_KEY` | Long random string that signs login sessions. |
| `LIBRARIAN_INVITE_CODE` | Code needed to sign up as a librarian. Librarian sign up is closed until this is set. |

## Deploy

Start command: `gunicorn -w 2 -k gthread -b 0.0.0.0:$PORT app:app`

Passwords are hashed. Accounts created before hashing are upgraded when their owner next logs in, or all at once with `flask --app app hash-passwords`.

Cover images come from [Open Library](https://openlibrary.org).
