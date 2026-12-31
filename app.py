import hashlib
import hmac
import os
import secrets
import zlib
from contextlib import contextmanager
from datetime import datetime
from functools import wraps
from urllib.parse import urlencode

import psycopg2
from flask import (Flask, abort, flash, redirect, render_template, request,
                   session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash

LOAN_DAYS = 7
FINE_PER_DAY = 1
MAX_LOANS = 5
PER_PAGE = 30
GUEST_PREFIX = "guest-"
# 600k rounds with a 12 character salt gives 98 characters, which fits the
# existing VARCHAR(100) password columns without a migration.
HASH_METHOD = "pbkdf2:sha256:600000"
OLD_PUBLIC_KEY = "supersecretkey123"


def load_secret_key():
    """Use SECRET_KEY, or derive a private one from the database URL."""
    key = os.getenv("SECRET_KEY")
    if key and key != OLD_PUBLIC_KEY:
        return key
    url = os.getenv("DATABASE_URL")
    if url:
        return hmac.new(url.encode(), b"shelfwise-session", hashlib.sha256).hexdigest()
    return "local-development-only"


app = Flask(__name__)
app.secret_key = load_secret_key()
app.config.update(
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=bool(os.getenv("RENDER")),
    MAX_CONTENT_LENGTH=64 * 1024,
)


# ---------- Database ----------

def get_connection():
    url = os.getenv("DATABASE_URL")
    if url:
        return psycopg2.connect(url, sslmode=os.getenv("DB_SSLMODE", "require"))
    return psycopg2.connect(
        dbname=os.getenv("DB_NAME", "shelfwise_db"),
        user=os.getenv("DB_USER", "postgres"),
        password=os.getenv("DB_PASSWORD", ""),
        host=os.getenv("DB_HOST", "localhost"),
        port=os.getenv("DB_PORT", "5432"),
    )


@contextmanager
def db():
    """Yield a cursor. Commits on success, rolls back on any error."""
    conn = get_connection()
    try:
        with conn, conn.cursor() as cur:
            yield cur
    finally:
        conn.close()


# ---------- Passwords ----------

def hash_password(password):
    return generate_password_hash(password, method=HASH_METHOD, salt_length=12)


def is_hashed(stored):
    return stored.startswith("pbkdf2:sha256:") and stored.count("$") == 2


def verify_login(table, username, password):
    """Check a login. Accounts from before hashing are upgraded as they sign in."""
    with db() as cur:
        cur.execute(f"SELECT Password FROM {table} WHERE Username = %s", (username,))
        row = cur.fetchone()
    if not row:
        return False
    stored = row[0]
    if is_hashed(stored):
        return check_password_hash(stored, password)
    if not hmac.compare_digest(stored.encode(), password.encode()):
        return False
    with db() as cur:
        cur.execute(f"UPDATE {table} SET Password = %s WHERE Username = %s",
                    (hash_password(password), username))
    return True


@app.cli.command("hash-passwords")
def hash_passwords():
    """Hash every password that is still stored as plain text."""
    changed = 0
    with db() as cur:
        for table in ("LibraryMembers", "Librarians"):
            cur.execute(f"SELECT Username, Password FROM {table}")
            for username, stored in cur.fetchall():
                if not is_hashed(stored):
                    cur.execute(f"UPDATE {table} SET Password = %s WHERE Username = %s",
                                (hash_password(stored), username))
                    changed += 1
    print(f"Hashed {changed} password(s).")


# ---------- How each book looks ----------

# cover colour, text colour, accent colour
GENRE_COLOURS = {
    "Romance": ("#f07c9b", "#3a0a1e", "#c8203f"),
    "Fantasy": ("#0e635e", "#fff3cf", "#f4a3b6"),
    "Drama": ("#c92f1b", "#fff3e6", "#ffc9b8"),
    "Thriller": ("#1d1a4d", "#ffe9e0", "#f0553a"),
    "Mystery": ("#54205f", "#ffe6f3", "#f07c9b"),
    "Self-help": ("#fff9ea", "#3a0a1e", "#2747c4"),
    "Biography": ("#2747c4", "#ffffff", "#ffb8a3"),
    "Historical Fiction": ("#6e3b1c", "#ffeccf", "#f3a65a"),
    "Science Fiction": ("#74c5e0", "#14204d", "#c92f1b"),
    "Horror": ("#2b0713", "#ffd9cf", "#e2452b"),
    "History": ("#a9bd5b", "#24300a", "#6e3b1c"),
    "Science": ("#b9a5e8", "#24114f", "#2747c4"),
    "Adventure": ("#2f7d3b", "#fff8df", "#f7dfa0"),
}
SPARE_COLOURS = [("#a9bd5b", "#24300a", "#6e3b1c"), ("#b9a5e8", "#24114f", "#2747c4"),
                 ("#2f7d3b", "#fff8df", "#f7dfa0"), ("#54205f", "#ffe6f3", "#f07c9b")]


def genre_colours(genre):
    genre = genre or "Other"
    return GENRE_COLOURS.get(genre) or SPARE_COLOURS[zlib.crc32(genre.encode()) % len(SPARE_COLOURS)]


def make_book(row):
    """Turn a Books row into a dict with a stable, generated look."""
    book_id, title, author, isbn, genre, copies = row
    seed = zlib.crc32(f"{title}{author}".encode())
    length = len(title)
    two_lines = length > 26
    height = min(214, 148 + (seed % 44) + (22 if length > 18 else 0))
    width = (40 if two_lines else 27) + (seed >> 8) % 13
    chars = length / 2 + 3 if two_lines else length
    size = max(9.5, min(17, (height - 44) / (max(chars, 5) * 0.56)))
    bg, fg, accent = genre_colours(genre)
    return {
        "id": book_id, "title": title, "author": author, "isbn": isbn,
        "genre": genre or "Other", "copies": max(copies or 0, 0),
        "bg": bg, "fg": fg, "accent": accent,
        "h": height, "w": width, "size": round(size, 1),
        "band": (seed >> 16) % 5, "art": (seed >> 20) % 6,
        "long": length > 24 or max(map(len, title.split()), default=0) > 9,
    }


# ---------- Sessions and access ----------

def csrf_token():
    if "csrf" not in session:
        session["csrf"] = secrets.token_urlsafe(24)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def check_csrf():
    if request.method == "POST":
        sent = request.form.get("csrf", "")
        if not hmac.compare_digest(sent.encode(), session.get("csrf", "").encode()) or not sent:
            flash("That page had expired. Please try again.", "error")
            return redirect(safe_next(request.path if request.path in PAGES_WITH_FORMS else "/"))


PAGES_WITH_FORMS = {"/login_member", "/login_librarian", "/signup_member",
                    "/signup_librarian", "/add_book"}


@app.context_processor
def inject_globals():
    return {
        "current_year": datetime.now().year,
        "user": session.get("username"),
        "role": session.get("role"),
        "is_guest": session.get("username", "").startswith(GUEST_PREFIX),
        "genre_colours": genre_colours,
        "loan_days": LOAN_DAYS,
        "fine_per_day": FINE_PER_DAY,
    }


def safe_next(target):
    """Only allow redirects to paths on this site."""
    if target and target.startswith("/") and not target.startswith("//") \
            and "\\" not in target and target.isprintable():
        return target
    return "/"


def sign_in(username, role):
    session.clear()
    session["username"] = username
    session["role"] = role


def role_required(role):
    def wrap(view):
        @wraps(view)
        def inner(*args, **kwargs):
            if session.get("role") != role:
                page = "login_librarian" if role == "librarian" else "login_member"
                back = request.path if request.method == "GET" else request.form.get("next", "/")
                flash("Log in first to do that.", "error")
                return redirect(url_for(page, next=safe_next(back)))
            return view(*args, **kwargs)
        return inner
    return wrap


# ---------- Browsing ----------

@app.route("/")
def index():
    with db() as cur:
        cur.execute("""SELECT BookID, Title, Author, ISBN, Genre, AvailableCopies
                       FROM Books ORDER BY Genre, Author, Title LIMIT 400""")
        books = [make_book(r) for r in cur.fetchall()]
        cur.execute("SELECT COUNT(*) FROM Books")
        total = cur.fetchone()[0]
    return render_template("index.html", books=books, total=total)


@app.route("/books")
def books():
    q = request.args.get("q", "").strip()[:100]
    genre = request.args.get("genre", "").strip()[:50]
    available = request.args.get("available") == "1"
    page = max(request.args.get("page", 1, type=int) or 1, 1)
    page = min(page, 10000)

    where, params = [], []
    if q:
        like = "%" + q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        where.append("(Title ILIKE %s OR Author ILIKE %s OR Genre ILIKE %s OR ISBN ILIKE %s)")
        params += [like] * 4
    if genre:
        where.append("Genre = %s")
        params.append(genre)
    if available:
        where.append("AvailableCopies > 0")
    clause = "WHERE " + " AND ".join(where) if where else ""

    with db() as cur:
        cur.execute(f"SELECT COUNT(*) FROM Books {clause}", params)
        total = cur.fetchone()[0]
        cur.execute(f"""SELECT BookID, Title, Author, ISBN, Genre, AvailableCopies
                        FROM Books {clause} ORDER BY Title, BookID LIMIT %s OFFSET %s""",
                    params + [PER_PAGE, (page - 1) * PER_PAGE])
        found = [make_book(r) for r in cur.fetchall()]
        cur.execute("""SELECT Genre, COUNT(*) FROM Books WHERE Genre IS NOT NULL
                       GROUP BY Genre ORDER BY COUNT(*) DESC, Genre""")
        genres = cur.fetchall()

    def link(**changes):
        args = {"q": q, "genre": genre, "available": "1" if available else ""}
        args.update(changes)
        args = {k: v for k, v in args.items() if v}
        return "/books" + ("?" + urlencode(args) if args else "")

    return render_template("books.html", books=found, total=total, genres=genres, q=q,
                           genre=genre, available=available, page=page,
                           pages=max((total + PER_PAGE - 1) // PER_PAGE, 1), link=link)


@app.route("/view_books")
def view_books():
    return redirect("/books", 301)


@app.route("/books/<int:book_id>")
def book_detail(book_id):
    with db() as cur:
        cur.execute("""SELECT BookID, Title, Author, ISBN, Genre, AvailableCopies
                       FROM Books WHERE BookID = %s""", (book_id,))
        row = cur.fetchone()
        if not row:
            abort(404)
        cur.execute("""SELECT BookID, Title, Author, ISBN, Genre, AvailableCopies FROM Books
                       WHERE BookID <> %s AND (Author = %s OR Genre = %s)
                       ORDER BY (Author = %s) DESC, md5(BookID::text || %s) LIMIT 14""",
                    (book_id, row[2], row[4], row[2], str(book_id)))
        neighbours = [make_book(r) for r in cur.fetchall()]
        has_it = False
        if session.get("role") == "member":
            cur.execute("""SELECT 1 FROM Transactions WHERE BookID = %s AND Username = %s
                           AND ReturnDate IS NULL""", (book_id, session["username"]))
            has_it = cur.fetchone() is not None
    return render_template("book.html", book=make_book(row), neighbours=neighbours, has_it=has_it)


# ---------- Accounts ----------

ACCOUNTS = {
    "member": ("LibraryMembers", "/my_transactions"),
    "librarian": ("Librarians", "/all_transactions"),
}


def login_page(role):
    table, home = ACCOUNTS[role]
    target = request.values.get("next", "")
    error, username = None, ""
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        if verify_login(table, username, request.form.get("password", "")):
            sign_in(username, role)
            return redirect(safe_next(target) if target else home)
        error = "That username and password don't match. Check both and try again."
    return render_template("account.html", mode="login", kind=role, error=error,
                           username=username, next=target)


def signup_page(role):
    table, _ = ACCOUNTS[role]
    invite = os.getenv("LIBRARIAN_INVITE_CODE", "")
    closed = role == "librarian" and not invite
    error, username = None, ""
    if request.method == "POST" and not closed:
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if role == "librarian" and not hmac.compare_digest(
                request.form.get("invite", "").strip().encode(), invite.encode()):
            error = "That invite code isn't right. Ask the library owner for the current one."
        elif not 3 <= len(username) <= 50:
            error = "Choose a username between 3 and 50 characters."
        elif username.lower().startswith(GUEST_PREFIX):
            error = f"Usernames can't start with “{GUEST_PREFIX}”. Try another one."
        elif not 8 <= len(password) <= 200:
            error = "Choose a password with at least 8 characters."
        else:
            try:
                with db() as cur:
                    cur.execute(f"INSERT INTO {table} (Username, Password) VALUES (%s, %s)",
                                (username, hash_password(password)))
            except psycopg2.errors.UniqueViolation:
                error = "That username is taken. Try another one."
            else:
                target = request.form.get("next", "")
                sign_in(username, role)
                flash(f"Your account is ready, {username}.", "ok")
                return redirect(safe_next(target) if target else "/")
    return render_template("account.html", mode="signup", kind=role, error=error, closed=closed,
                           username=username, next=request.values.get("next", ""))


@app.route("/login_member", methods=["GET", "POST"])
def login_member():
    return login_page("member")


@app.route("/login_librarian", methods=["GET", "POST"])
def login_librarian():
    return login_page("librarian")


@app.route("/signup_member", methods=["GET", "POST"])
def signup_member():
    return signup_page("member")


@app.route("/signup_librarian", methods=["GET", "POST"])
def signup_librarian():
    return signup_page("librarian")


@app.route("/demo", methods=["POST"])
def demo():
    """Sign a visitor in as their own temporary guest member."""
    with db() as cur:
        # Put back books that earlier guests left out for more than a day.
        cur.execute("""
            WITH returned AS (
                UPDATE Transactions SET ReturnDate = CURRENT_TIMESTAMP, FineAmount = 0
                WHERE Username LIKE %s AND ReturnDate IS NULL
                  AND BorrowDate < CURRENT_TIMESTAMP - INTERVAL '1 day'
                RETURNING BookID)
            UPDATE Books b SET AvailableCopies = AvailableCopies + r.n
            FROM (SELECT BookID, COUNT(*) AS n FROM returned GROUP BY BookID) r
            WHERE b.BookID = r.BookID
        """, (GUEST_PREFIX + "%",))
    sign_in(GUEST_PREFIX + secrets.token_hex(4), "member")
    flash("You're in as a guest. Borrow anything you like.", "ok")
    return redirect(safe_next(request.form.get("next", "/")))


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect("/")


@app.route("/dashboard")
def dashboard():
    return redirect({"librarian": "/all_transactions", "member": "/my_transactions"}
                    .get(session.get("role"), "/"))


# ---------- Borrowing ----------

@app.route("/borrow_book/<int:book_id>", methods=["POST"])
@role_required("member")
def borrow_book(book_id):
    username = session["username"]
    problem = None
    conn = get_connection()
    try:
        with conn.cursor() as cur:
            # One borrow at a time per member, so the checks below can't race.
            cur.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (username,))
            cur.execute("""SELECT COUNT(*), COALESCE(BOOL_OR(BookID = %s), FALSE) FROM Transactions
                           WHERE Username = %s AND ReturnDate IS NULL""", (book_id, username))
            open_loans, has_it = cur.fetchone()
            if has_it:
                problem = "You already have this book out."
            elif open_loans >= MAX_LOANS:
                problem = f"You have {open_loans} books out, and the limit is {MAX_LOANS}. Return one to borrow another."
            else:
                cur.execute("""UPDATE Books SET AvailableCopies = AvailableCopies - 1
                               WHERE BookID = %s AND AvailableCopies > 0 RETURNING Title""", (book_id,))
                row = cur.fetchone()
                if row:
                    cur.execute("INSERT INTO Transactions (Username, BookID) VALUES (%s, %s)",
                                (username, book_id))
                else:
                    problem = "Every copy of that book is out right now."
        conn.commit()
    finally:
        conn.close()
    if problem:
        flash(problem, "error")
        return redirect(safe_next(request.form.get("next", "/books")))
    flash(f"Borrowed “{row[0]}”. It's due back in {LOAN_DAYS} days.", "ok")
    return redirect("/my_transactions")


@app.route("/return_book/<int:book_id>", methods=["POST"])
@role_required("member")
def return_book(book_id):
    with db() as cur:
        cur.execute("""
            UPDATE Transactions
            SET ReturnDate = CURRENT_TIMESTAMP,
                FineAmount = GREATEST(EXTRACT(DAY FROM CURRENT_TIMESTAMP::timestamp - BorrowDate) - %s, 0) * %s
            WHERE BookID = %s AND Username = %s AND ReturnDate IS NULL
            RETURNING FineAmount
        """, (LOAN_DAYS, FINE_PER_DAY, book_id, session["username"]))
        closed = cur.fetchall()
        if closed:
            cur.execute("""UPDATE Books SET AvailableCopies = AvailableCopies + %s
                           WHERE BookID = %s RETURNING Title""", (len(closed), book_id))
            title = cur.fetchone()[0]
    if closed:
        fine = sum(r[0] for r in closed)
        flash(f"Returned “{title}”." + (f" The late fine is ${fine:.2f}." if fine else ""), "ok")
    return redirect("/my_transactions")


LOAN_COLUMNS = """
    b.BookID, b.Title, b.Author, b.ISBN, b.Genre, b.AvailableCopies,
    t.Username, t.BorrowDate, t.ReturnDate, t.FineAmount,
    %s - EXTRACT(DAY FROM CURRENT_TIMESTAMP::timestamp - t.BorrowDate)::int AS days_left
"""


def make_loan(row):
    days_left = row[10]
    return {"book": make_book(row[:6]), "username": row[6], "borrowed": row[7],
            "returned": row[8], "fine": row[9] or 0, "days_left": days_left,
            "owed": max(-days_left, 0) * FINE_PER_DAY}


@app.route("/my_transactions")
@role_required("member")
def my_transactions():
    with db() as cur:
        cur.execute(f"""SELECT {LOAN_COLUMNS} FROM Transactions t JOIN Books b ON t.BookID = b.BookID
                        WHERE t.Username = %s ORDER BY t.BorrowDate DESC""",
                    (LOAN_DAYS, session["username"]))
        loans = [make_loan(r) for r in cur.fetchall()]
    return render_template("my_transactions.html",
                           current=sorted((l for l in loans if not l["returned"]), key=lambda l: l["days_left"]),
                           past=[l for l in loans if l["returned"]])


# ---------- Librarian ----------

@app.route("/all_transactions")
@role_required("librarian")
def all_transactions():
    with db() as cur:
        cur.execute(f"""SELECT {LOAN_COLUMNS} FROM Transactions t JOIN Books b ON t.BookID = b.BookID
                        ORDER BY (t.ReturnDate IS NOT NULL), t.BorrowDate DESC LIMIT 500""", (LOAN_DAYS,))
        loans = [make_loan(r) for r in cur.fetchall()]
        cur.execute("""SELECT COUNT(*), COUNT(*) FILTER
                         (WHERE EXTRACT(DAY FROM CURRENT_TIMESTAMP::timestamp - BorrowDate) > %s)
                       FROM Transactions WHERE ReturnDate IS NULL""", (LOAN_DAYS,))
        out, late = cur.fetchone()
        cur.execute("SELECT COUNT(*) FROM Books WHERE AvailableCopies <= 0")
        empty = cur.fetchone()[0]
    return render_template("all_transactions.html", loans=loans, out=out, late=late, empty=empty)


def read_book_form():
    """Return (values, error) from the add/edit form."""
    f = {k: request.form.get(k, "").strip() for k in ("title", "author", "isbn", "genre", "copies")}
    limits = {"title": 255, "author": 255, "isbn": 20, "genre": 50}
    for name, limit in limits.items():
        if not f[name]:
            return f, f"Fill in the {'ISBN' if name == 'isbn' else name}."
        if len(f[name]) > limit:
            return f, f"Shorten the {'ISBN' if name == 'isbn' else name} to {limit} characters or fewer."
    if not (f["copies"].isascii() and f["copies"].isdigit() and int(f["copies"]) <= 9999):
        return f, "Copies must be a whole number from 0 to 9999."
    return f, None


def book_form(book_id=None):
    if request.method == "POST":
        f, error = read_book_form()
        if not error:
            values = (f["title"], f["author"], f["isbn"], f["genre"], int(f["copies"]))
            try:
                with db() as cur:
                    if book_id is None:
                        cur.execute("""INSERT INTO Books (Title, Author, ISBN, Genre, AvailableCopies)
                                       VALUES (%s, %s, %s, %s, %s) RETURNING BookID""", values)
                    else:
                        cur.execute("""UPDATE Books SET Title = %s, Author = %s, ISBN = %s, Genre = %s,
                                       AvailableCopies = %s WHERE BookID = %s RETURNING BookID""",
                                    values + (book_id,))
                    saved = cur.fetchone()
            except psycopg2.errors.UniqueViolation:
                error = "Another book already uses that ISBN."
            else:
                if not saved:
                    abort(404)
                flash(f"{'Added' if book_id is None else 'Saved'} “{f['title']}”.", "ok")
                return redirect(f"/books/{saved[0]}")
        return render_template("book_form.html", f=f, error=error, book_id=book_id)

    f = {}
    if book_id is not None:
        with db() as cur:
            cur.execute("SELECT Title, Author, ISBN, Genre, AvailableCopies FROM Books WHERE BookID = %s",
                        (book_id,))
            row = cur.fetchone()
        if not row:
            abort(404)
        f = dict(zip(("title", "author", "isbn", "genre", "copies"), row))
        f["copies"] = max(f["copies"] or 0, 0)
    return render_template("book_form.html", f=f, error=None, book_id=book_id)


@app.route("/add_book", methods=["GET", "POST"])
@role_required("librarian")
def add_book():
    return book_form()


@app.route("/edit_book/<int:book_id>", methods=["GET", "POST"])
@role_required("librarian")
def edit_book(book_id):
    return book_form(book_id)


@app.route("/delete_book/<int:book_id>", methods=["POST"])
@role_required("librarian")
def delete_book(book_id):
    try:
        with db() as cur:
            cur.execute("DELETE FROM Books WHERE BookID = %s RETURNING Title", (book_id,))
            row = cur.fetchone()
    except psycopg2.errors.ForeignKeyViolation:
        flash("This book has loan history, so it can't be deleted. "
              "Set its copies to 0 to take it out of circulation.", "error")
        return redirect(f"/books/{book_id}")
    if row:
        flash(f"Deleted “{row[0]}”.", "ok")
    return redirect("/books")


# ---------- Errors ----------

@app.errorhandler(404)
def page_not_found(e):
    return render_template("404.html", title="That page isn't on the shelf",
                           text="The link may be old, or the book may have been removed."), 404


@app.errorhandler(500)
def server_error(e):
    return render_template("404.html", title="The library didn't answer",
                           text="The database may be waking up. Wait a few seconds, then reload this page."), 500
