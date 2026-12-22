from functools import wraps
import os
import re
from datetime import datetime, date
from xml.sax.saxutils import escape
from flask import jsonify

from flask import send_from_directory
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import getSampleStyleSheet, ParagraphStyle
from reportlab.lib.units import mm
from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer, Table, TableStyle

import pymysql
from pymysql.cursors import DictCursor
from flask import (Flask, render_template, request, redirect, url_for,
                   flash, session, abort, g)

app = Flask(__name__)
app.config["SECRET_KEY"] = "change-this-in-production"

MIN_PASSWORD = 6


# =====================================================================
# DATABASE CONNECTION
# =====================================================================
DB_HOST = "localhost"
DB_PORT = 3306
DB_USER = "flask_app"
DB_PASSWORD = "flask123"
DB_NAME = "db_central_elek"


def connect():
    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset="utf8mb4",
        cursorclass=DictCursor,
        autocommit=True,
    )


def get_db():
    """One connection per request."""
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(exception=None):
    db = g.pop("db", None)
    if db is not None:
        db.close()

@app.template_filter("Rp")
def Rp(value, decimals=0):
    try:
        n = float(value)
    except (TypeError, ValueError):
        return value
    text = f"{n:,.{decimals}f}".replace(",", "X").replace(".", ",").replace("X", ".")
    return f"Rp {text}"

def query(sql, args=None, one=False):
    """Run a SELECT. Returns one row (or None) or a list of rows."""
    with get_db().cursor() as cur:
        cur.execute(sql, args)
        return cur.fetchone() if one else cur.fetchall()


def execute(sql, args=None):
    """Run INSERT / UPDATE / DELETE."""
    with get_db().cursor() as cur:
        cur.execute(sql, args)
        return cur.lastrowid

def like_pattern(text):
    text = text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{text}%"

PAGE_SIZES = (25, 50, 100)
DEFAULT_PAGE_SIZE = 50


def get_paging():
    """Page number and page size from the URL (size must be 25, 50 or 100)."""
    size = request.args.get("size", type=int)
    if size not in PAGE_SIZES:
        size = DEFAULT_PAGE_SIZE
    page = max(request.args.get("page", 1, type=int), 1)
    return page, size


def build_pager(total, page, size):
    pages = max((total + size - 1) // size, 1)
    page = min(page, pages)
    offset = (page - 1) * size
    return {"page": page, "pages": pages, "size": size, "default": DEFAULT_PAGE_SIZE,
            "total": total, "offset": offset,
            "first": offset + 1 if total else 0, "last": min(offset + size, total)}


def sort_headers(endpoint, columns, sort, direction, args, default_key=None):
    """Column headings that are links, for tables sorted by the database.
    Normal column: ascending, descending, then back to the default order.
    The default column just flips between the two directions."""
    heads = []
    for key, label, cls in columns:
        if key == sort:
            state = "ascending" if direction == "asc" else "descending"
            if key == default_key:
                next_sort, next_dir = key, ("desc" if direction == "asc" else "asc")
            elif direction == "asc":
                next_sort, next_dir = key, "desc"
            else:
                next_sort, next_dir = None, None      # third click: back to the default
        else:
            state = "none"
            next_sort, next_dir = key, "asc"
        heads.append({"label": label, "cls": cls, "state": state,
                      "url": url_for(endpoint, **dict(args, sort=next_sort, dir=next_dir, page=None))})
    return heads

# =====================================================================
# DATA FUNCTIONS
# =====================================================================

# ---------- Users (plain-text passwords) ----------

ROLES = ("owner", "admin")


def find_user(username):
    return query("SELECT * FROM users WHERE username = %s AND status_del = 0",
                 (username,), one=True)


def get_users(search=None):
    sql = "SELECT id, username, role, password FROM users WHERE status_del = 0"
    args = []
    if search:
        sql += " AND (username LIKE %s OR role LIKE %s)"
        args = [like_pattern(search)] * 2
    sql += " ORDER BY role DESC, username"      # owners first
    return query(sql, args)


def get_user(user_id):
    return query("SELECT * FROM users WHERE id = %s AND status_del = 0", (user_id,), one=True)


def count_owners():
    return query("SELECT COUNT(*) AS n FROM users WHERE role = 'owner' AND status_del = 0",
                 one=True)["n"]


def username_taken(username, exclude_id=None):
    row = query("SELECT 1 AS found FROM users WHERE username = %s AND id <> %s AND status_del = 0",
                (username, exclude_id or 0), one=True)
    return row is not None


def insert_user(username, password, role):
    execute("INSERT INTO users (username, role, password) VALUES (%s, %s, %s)",
            (username, role, password))


def update_user_row(user_id, username, password, role):
    if password:  # blank password = keep the old one
        execute("""UPDATE users SET username = %s, role = %s, password = %s
                   WHERE id = %s AND status_del = 0""",
                (username, role, password, user_id))
    else:
        execute("UPDATE users SET username = %s, role = %s WHERE id = %s AND status_del = 0",
                (username, role, user_id))


def delete_user_row(user_id):
    execute("UPDATE users SET status_del = 1 WHERE id = %s", (user_id,))


def add_named_row(table, name):
    """Insert into a (id, name, status_del) table.
    If a deleted row has the same name, it is brought back instead of duplicated.
    Returns False if an active row already has that name."""
    exists = query(f"SELECT 1 AS found FROM {table} WHERE name = %s AND status_del = 0",
                   (name,), one=True)
    if exists:
        return False
    with get_db().cursor() as cur:
        cur.execute(f"UPDATE {table} SET status_del = 0 WHERE name = %s", (name,))
        if cur.rowcount == 0:
            cur.execute(f"INSERT INTO {table} (name) VALUES (%s)", (name,))
    return True


# ---------- Asset categories ----------
def get_categories():
    return query("SELECT * FROM categories WHERE status_del = 0 ORDER BY name")


def category_exists(name):
    return query("SELECT 1 AS found FROM categories WHERE name = %s AND status_del = 0",
                 (name,), one=True) is not None


def insert_category(name):
    return add_named_row("categories", name)


# ---------- Assets ----------
# def get_assets(search=None):
#     sql = """
#         SELECT id, name, category AS category_name, qty AS quantity,
#                location, price, DATE(added_at) AS added_at
#         FROM assets
#         WHERE status_del = 0
#     """
#     args = []
#     if search:
#         sql += " AND (name LIKE %s OR category LIKE %s OR location LIKE %s)"
#         args = [like_pattern(search)] * 3
#     sql += " ORDER BY id DESC"
#     return query(sql, args)


# def get_asset(asset_id):
#     return query("SELECT *, qty AS quantity FROM assets WHERE id = %s AND status_del = 0",
#                  (asset_id,), one=True)

ASSET_SORTS = {"name": "name", "category": "category", "qty": "qty",
               "location": "location", "price": "price", "added_at": "added_at"}
ASSET_COLUMNS = [("name", "Name", ""), ("category", "Category", ""), ("qty", "Qty", "num"),
                 ("location", "Location", ""), ("price", "Price (Rp)", "num"),
                 ("added_at", "Date added", "")]


def asset_where(search):
    sql = "WHERE status_del = 0"
    args = []
    if search:
        sql += " AND (name LIKE %s OR category LIKE %s OR location LIKE %s)"
        args = [like_pattern(search)] * 3
    return sql, args


def count_assets(search=None):
    where, args = asset_where(search)
    return query(f"SELECT COUNT(*) AS n FROM assets {where}", args, one=True)["n"]


def get_assets_page(search=None, sort="", direction="asc", limit=50, offset=0):
    where, args = asset_where(search)
    if sort in ASSET_SORTS:
        d = "DESC" if direction == "desc" else "ASC"
        order = f"{ASSET_SORTS[sort]} {d}, id {d}"
    else:
        order = "qty DESC, name ASC, id ASC"
    return query(f"""
        SELECT id, name, category AS category_name, qty AS quantity,
               location, price, DATE(added_at) AS added_at
        FROM assets {where}
        ORDER BY {order}
        LIMIT %s OFFSET %s""", args + [limit, offset])

def get_asset(asset_id):
    return query("SELECT *, qty AS quantity FROM assets WHERE id = %s AND status_del = 0",
                 (asset_id,), one=True)

def insert_asset(data):
    execute(
        "INSERT INTO assets (name, category, qty, location, price) VALUES (%s, %s, %s, %s, %s)",
        (data["name"], data["category"], data["quantity"], data["location"], data["price"]),
    )


def update_asset_row(asset_id, data):
    execute(
        """UPDATE assets SET name = %s, category = %s, qty = %s, location = %s, price = %s
           WHERE id = %s AND status_del = 0""",
        (data["name"], data["category"], data["quantity"], data["location"],
         data["price"], asset_id),
    )


def delete_asset_row(asset_id):
    execute("UPDATE assets SET status_del = 1 WHERE id = %s", (asset_id,))

# ---------- Expense categories ----------
def get_expense_categories():
    return query("SELECT * FROM expense_categories WHERE status_del = 0 ORDER BY name")


def get_expense_category(category_id):
    return query("SELECT * FROM expense_categories WHERE id = %s AND status_del = 0",
                 (category_id,), one=True)


def expense_category_exists(name):
    return query("SELECT 1 AS found FROM expense_categories WHERE name = %s AND status_del = 0",
                 (name,), one=True) is not None


def insert_expense_category(name):
    return add_named_row("expense_categories", name)

# ---------- Suppliers ----------
def get_suppliers():
    """For the Suppliers page, with purchase totals."""
    return query("""
        SELECT sp.id, sp.name, sp.person, sp.phone, sp.notes,
               COUNT(e.id) AS purchases,
               COALESCE(SUM(e.qty * e.price), 0) AS total,
               MAX(DATE(e.added_at)) AS last_date
        FROM suppliers sp
        LEFT JOIN expenditure e ON e.supplier_id = sp.id AND e.status_del = 0
        WHERE sp.status_del = 0
        GROUP BY sp.id, sp.name, sp.person, sp.phone, sp.notes
        ORDER BY sp.name""")


def get_supplier_options():
    """For the dropdown in the expenditure form."""
    return query("""SELECT id, name, person, phone FROM suppliers
                    WHERE status_del = 0 ORDER BY name""")


def get_supplier(supplier_id):
    return query("SELECT * FROM suppliers WHERE id = %s AND status_del = 0",
                 (supplier_id,), one=True)


def supplier_name_taken(name, exclude_id=None):
    row = query("SELECT 1 AS found FROM suppliers WHERE name = %s AND id <> %s AND status_del = 0",
                (name, exclude_id or 0), one=True)
    return row is not None


def insert_supplier(name, person, phone, notes):
    return execute("INSERT INTO suppliers (name, person, phone, notes) VALUES (%s, %s, %s, %s)",
                   (name, person, phone, notes))


def update_supplier_row(supplier_id, name, person, phone, notes):
    execute("""UPDATE suppliers SET name = %s, person = %s, phone = %s, notes = %s
               WHERE id = %s AND status_del = 0""",
            (name, person, phone, notes, supplier_id))


def delete_supplier_row(supplier_id):
    execute("UPDATE suppliers SET status_del = 1 WHERE id = %s", (supplier_id,))


def read_supplier_form(exclude_id=None):
    """Returns (data, error). data has the keys name, person, phone, notes."""
    data = {
        "name": request.form.get("name", "").strip(),
        "person": request.form.get("person", "").strip(),
        "phone": request.form.get("phone", "").strip(),
        "notes": request.form.get("notes", "").strip(),
    }
    if not data["name"]:
        return data, "Supplier name is required."
    if len(data["name"]) > 100:
        return data, "Supplier name is too long (max 100 characters)."
    if len(data["person"]) > 100:
        return data, "Contact person is too long (max 100 characters)."
    if len(data["phone"]) > 30:
        return data, "Phone is too long (max 30 characters)."
    if len(data["notes"]) > 255:
        return data, "Notes are too long (max 255 characters)."
    if supplier_name_taken(data["name"], exclude_id):
        return data, "A supplier with that name already exists."
    return data, None

# ---------- Expenses (table: expenditure) ----------
TOKO = "toko"   # expenses in this category restock the assets table


def is_toko(category):
    return category.strip().lower() == TOKO


# def get_expenses(month=None, year=None, search=None, kind=None):
#     sql = """
#         SELECT e.id, e.name, e.category AS category_name, e.qty AS amount,
#                e.price, e.asset_id, e.supplier_id, sp.name AS supplier_name,
#                DATE(e.added_at) AS added_at
#         FROM expenditure e
#         LEFT JOIN suppliers sp ON sp.id = e.supplier_id
#     """
#     where, args = ["e.status_del = 0"], []
#     if year:
#         where.append("YEAR(e.added_at) = %s")
#         args.append(year)
#     if month:
#         where.append("MONTH(e.added_at) = %s")
#         args.append(month)
#     if kind in ("toko", "pribadi"):
#         where.append("LOWER(e.category) = %s")
#         args.append(kind)
#     if search:
#         where.append("(e.name LIKE %s OR e.category LIKE %s OR sp.name LIKE %s)")
#         args += [like_pattern(search)] * 3
#     sql += " WHERE " + " AND ".join(where)
#     sql += " ORDER BY e.added_at DESC, e.id DESC"
#     return query(sql, args)

# def get_last_purchases(exclude_id=0):
#     """The most recent Toko purchase of each asset: price, supplier, date."""
#     rows = query("""
#         SELECT e.asset_id, e.price, DATE(e.added_at) AS d, sp.name AS supplier
#         FROM expenditure e
#         LEFT JOIN suppliers sp ON sp.id = e.supplier_id
#         WHERE e.status_del = 0 AND e.asset_id IS NOT NULL AND e.id <> %s
#           AND e.id = (SELECT MAX(e2.id) FROM expenditure e2
#                       WHERE e2.asset_id = e.asset_id AND e2.status_del = 0 AND e2.id <> %s)
#     """, (exclude_id, exclude_id))
#     return {r["asset_id"]: r for r in rows}

def get_last_purchases(asset_ids, exclude_id=0):
    """The most recent Toko purchase of each given asset: price, supplier, date."""
    if not asset_ids:
        return {}
    marks = ", ".join(["%s"] * len(asset_ids))
    rows = query(f"""
        SELECT e.asset_id, e.price, DATE(e.added_at) AS d, sp.name AS supplier
        FROM expenditure e
        LEFT JOIN suppliers sp ON sp.id = e.supplier_id
        WHERE e.status_del = 0 AND e.asset_id IN ({marks}) AND e.id <> %s
          AND e.id = (SELECT MAX(e2.id) FROM expenditure e2
                      WHERE e2.asset_id = e.asset_id AND e2.status_del = 0 AND e2.id <> %s)
    """, list(asset_ids) + [exclude_id, exclude_id])
    return {r["asset_id"]: r for r in rows}


def expense_where(month, year, search, kind):
    where, args = ["e.status_del = 0"], []
    if year:
        where.append("YEAR(e.added_at) = %s")
        args.append(year)
    if month:
        where.append("MONTH(e.added_at) = %s")
        args.append(month)
    if kind in ("toko", "pribadi"):
        where.append("LOWER(e.category) = %s")
        args.append(kind)
    if search:
        where.append("(e.name LIKE %s OR e.category LIKE %s OR sp.name LIKE %s)")
        args += [like_pattern(search)] * 3
    return " WHERE " + " AND ".join(where), args


def count_expenses(month=None, year=None, search=None, kind=None):
    where, args = expense_where(month, year, search, kind)
    return query(f"""SELECT COUNT(*) AS n FROM expenditure e
                     LEFT JOIN suppliers sp ON sp.id = e.supplier_id {where}""",
                 args, one=True)["n"]


def get_expenses(month=None, year=None, search=None, kind=None, limit=50, offset=0):
    where, args = expense_where(month, year, search, kind)
    return query(f"""
        SELECT e.id, e.name, e.category AS category_name, e.qty AS amount,
               e.price, e.asset_id, e.supplier_id, sp.name AS supplier_name,
               DATE(e.added_at) AS added_at
        FROM expenditure e
        LEFT JOIN suppliers sp ON sp.id = e.supplier_id
        {where}
        ORDER BY e.added_at DESC, e.id DESC
        LIMIT %s OFFSET %s""", args + [limit, offset])


def get_expense_years():
    rows = query("""SELECT DISTINCT YEAR(added_at) AS y FROM expenditure
                    WHERE status_del = 0 ORDER BY y DESC""")
    return [r["y"] for r in rows]


def get_expense(expense_id):
    return query("SELECT *, qty AS amount FROM expenditure WHERE id = %s AND status_del = 0",
                 (expense_id,), one=True)


def save_expense(expense_id, data):
    """Create (expense_id=None) or update an expense and move the stock for Toko items.
    All or nothing. Returns None on success, or an error message."""
    db = get_db()
    db.begin()
    try:
        with db.cursor() as cur:
            if expense_id is not None:
                cur.execute("SELECT asset_id, qty FROM expenditure WHERE id = %s AND status_del = 0",
                            (expense_id,))
                old = cur.fetchone()
                if old is None:
                    db.rollback()
                    return "Expense not found."

                # Undo the stock the old version added
                if old["asset_id"] and old["qty"] > 0:
                    cur.execute("UPDATE assets SET qty = qty - %s WHERE id = %s AND qty >= %s",
                                (old["qty"], old["asset_id"], old["qty"]))
                    if cur.rowcount != 1:
                        db.rollback()
                        return ("Can't change this expense: the stock it added has already been "
                                "used, so it can't be taken back out of assets.")

                cur.execute(
                    """UPDATE expenditure
                       SET name = %s, category = %s, qty = %s, price = %s,
                           asset_id = %s, supplier_id = %s
                       WHERE id = %s""",
                    (data["name"], data["category"], data["amount"], data["price"],
                     data["asset_id"], data["supplier_id"], expense_id))
            else:
                cur.execute(
                    """INSERT INTO expenditure (name, category, qty, price, asset_id, supplier_id)
                       VALUES (%s, %s, %s, %s, %s, %s)""",
                    (data["name"], data["category"], data["amount"], data["price"],
                     data["asset_id"], data["supplier_id"]))

            # Add the new quantity to the asset
            if data["asset_id"]:
                cur.execute("UPDATE assets SET qty = qty + %s WHERE id = %s",
                            (data["amount"], data["asset_id"]))
        db.commit()
        return None
    except Exception:
        db.rollback()
        raise

def delete_expense_row(expense_id):
    """Soft-delete an expense and take its stock back out. Returns None or an error message."""
    db = get_db()
    db.begin()
    try:
        with db.cursor() as cur:
            cur.execute("SELECT asset_id, qty FROM expenditure WHERE id = %s AND status_del = 0",
                        (expense_id,))
            old = cur.fetchone()
            if old is None:
                db.rollback()
                return "Expense not found."

            if old["asset_id"] and old["qty"] > 0:
                cur.execute("UPDATE assets SET qty = qty - %s WHERE id = %s AND qty >= %s",
                            (old["qty"], old["asset_id"], old["qty"]))
                if cur.rowcount != 1:
                    db.rollback()
                    return ("Can't delete this expense: the stock it added has already been "
                            "used, so it can't be taken back out of assets.")

            cur.execute("UPDATE expenditure SET status_del = 1 WHERE id = %s", (expense_id,))
        db.commit()
        return None
    except Exception:
        db.rollback()
        raise

# ---------- Orders ----------
# The order being built lives in the session until Submit is pressed.
def get_draft():
    return session.get("order", [])


def save_draft(lines):
    session["order"] = lines


def process_order(lines, mode, order_discount, payment, served_by, shift_id, ppn):
    """Take the stock out of assets, then record the sale and its lines.
    All or nothing. Returns (name_of_asset_that_ran_short, None) or (None, invoice_number)."""
    db = get_db()
    db.begin()
    try:
        with db.cursor() as cur:
            for l in lines:
                cur.execute(
                    "UPDATE assets SET qty = qty - %s WHERE id = %s AND qty >= %s AND status_del = 0",
                    (l["qty"], l["asset_id"], l["qty"]),
                )
                if cur.rowcount != 1:
                    db.rollback()
                    return l["name"], None

            cur.execute(
                """INSERT INTO sales (invoice, payment, served_by, shift_id, ppn)
                   VALUES ('', %s, %s, %s, %s)""",
                (payment, served_by, shift_id, ppn))
            sale_id = cur.lastrowid
            invoice = f"INV-{datetime.now():%Y%m%d}-{sale_id:04d}"
            cur.execute("UPDATE sales SET invoice = %s WHERE id = %s", (invoice, sale_id))

            for l in lines:
                discount = l.get("discount", 0) if mode == "item" else order_discount
                cur.execute(
                    """INSERT INTO orders (sale_id, asset_id, qty, price, discount)
                       VALUES (%s, %s, %s, %s, %s)""",
                    (sale_id, l["asset_id"], l["qty"], l["price"], discount),
                )
        db.commit()
        return None, invoice
    except Exception:
        db.rollback()
        raise


# ---------- Dashboard ----------
LOW_STOCK = 10   # assets with this many units or fewer count as "low stock"
PALETTE = ["#22b86a", "#2457c5", "#f59e0b", "#e5484d", "#8b5cf6", "#06b6d4", "#ec4899", "#84cc16"]


def build_pie(rows):
    """rows: list of {"label", "value"}. Returns what the CSS pie chart needs."""
    total = sum(float(r["value"]) for r in rows)
    items, stops, start = [], [], 0.0
    for i, r in enumerate(rows):
        value = float(r["value"])
        pct = value / total * 100 if total else 0
        color = PALETTE[i % len(PALETTE)]
        stops.append(f"{color} {start:.2f}% {start + pct:.2f}%")
        items.append({"label": r["label"], "value": value, "pct": pct, "color": color})
        start += pct
    return {"gradient": ", ".join(stops), "slices": items, "total": total}


def last_months(n=6):
    today = date.today()
    y, m = today.year, today.month
    out = []
    for _ in range(n):
        out.append((y, m))
        m -= 1
        if m == 0:
            m, y = 12, y - 1
    return list(reversed(out))


def get_dashboard():
    d = {}

    # ----- Assets -----
    s = query("""SELECT COUNT(*) AS items, COALESCE(SUM(qty), 0) AS units,
                        COALESCE(SUM(qty * price), 0) AS value
                 FROM assets WHERE status_del = 0""", one=True)
    d["asset_types"] = int(s["items"])
    d["units"] = int(s["units"])
    d["stock_value"] = float(s["value"])

    d["low_count"] = query("""SELECT COUNT(*) AS n FROM assets
                              WHERE qty <= %s AND status_del = 0""", (LOW_STOCK,), one=True)["n"]
    d["low_stock"] = query("""SELECT name, category, qty, location FROM assets
                              WHERE qty <= %s AND status_del = 0
                              ORDER BY qty, name LIMIT 8""", (LOW_STOCK,))
    d["low_threshold"] = LOW_STOCK

    d["pie_assets"] = build_pie(query("""
        SELECT category AS label, SUM(qty) AS value FROM assets
        WHERE status_del = 0
        GROUP BY category HAVING SUM(qty) > 0 ORDER BY value DESC"""))

    # ----- Orders -----
    o = query("""SELECT COALESCE(SUM(qty * price * (1 - discount / 100)), 0) AS total
                 FROM orders WHERE status_del = 0""", one=True)
    om = query("""SELECT COALESCE(SUM(qty * price * (1 - discount / 100)), 0) AS total FROM orders
                  WHERE status_del = 0
                    AND YEAR(added_at) = YEAR(CURDATE()) AND MONTH(added_at) = MONTH(CURDATE())""",
               one=True)
    d["orders_total"] = float(o["total"])
    d["orders_month"] = float(om["total"])

    d["recent_orders"] = query("""
        SELECT a.name, o.qty, o.price, o.qty * o.price * (1 - o.discount / 100) AS total,
               DATE(o.added_at) AS added_at
        FROM orders o JOIN assets a ON a.id = o.asset_id
        WHERE o.status_del = 0
        ORDER BY o.id DESC LIMIT 5""")

    top = query("""
        SELECT a.name AS label, SUM(o.qty) AS value
        FROM orders o JOIN assets a ON a.id = o.asset_id
        WHERE o.status_del = 0
        GROUP BY a.id, a.name ORDER BY value DESC LIMIT 5""")
    top_max = max([float(t["value"]) for t in top], default=0)
    d["top_assets"] = [{"label": t["label"], "value": int(t["value"]),
                        "pct": float(t["value"]) / top_max * 100 if top_max else 0} for t in top]

    # ----- Expenditure -----
    e = query("""SELECT COALESCE(SUM(qty * price), 0) AS total
                 FROM expenditure WHERE status_del = 0""", one=True)
    em = query("""SELECT COALESCE(SUM(qty * price), 0) AS total FROM expenditure
                  WHERE status_del = 0
                    AND YEAR(added_at) = YEAR(CURDATE()) AND MONTH(added_at) = MONTH(CURDATE())""",
               one=True)
    d["spend_total"] = float(e["total"])
    d["spend_month"] = float(em["total"])

    d["pie_spend"] = build_pie(query("""
        SELECT category AS label, SUM(qty * price) AS value FROM expenditure
        WHERE status_del = 0
        GROUP BY category HAVING SUM(qty * price) > 0 ORDER BY value DESC"""))

    # ----- Last 6 months: orders vs expenditure -----
    order_by_month = {r["ym"]: float(r["total"]) for r in query("""
        SELECT DATE_FORMAT(added_at, '%Y-%m') AS ym,
                SUM(qty * price * (1 - discount / 100)) AS total
        FROM orders WHERE status_del = 0 GROUP BY ym""")}
    spend_by_month = {r["ym"]: float(r["total"]) for r in query("""
        SELECT DATE_FORMAT(added_at, '%Y-%m') AS ym, SUM(qty * price) AS total
        FROM expenditure WHERE status_del = 0 GROUP BY ym""")}

    months = []
    for y, m in last_months(6):
        key = f"{y}-{m:02d}"
        months.append({"label": date(y, m, 1).strftime("%b %y"),
                       "orders": order_by_month.get(key, 0.0),
                       "spend": spend_by_month.get(key, 0.0)})
    peak = max([max(m["orders"], m["spend"]) for m in months], default=0)
    for m in months:
        m["orders_pct"] = max(m["orders"] / peak * 100, 2) if peak and m["orders"] else 0
        m["spend_pct"] = max(m["spend"] / peak * 100, 2) if peak and m["spend"] else 0
    d["months"] = months

    return d

# =====================================================================
# LOGIN / ACCESS CONTROL
# =====================================================================
PUBLIC_ENDPOINTS = {"login", "static"}
ADMIN_ALLOWED = {"assets", "logout", "orders", "add_order", "remove_order",
                 "submit_order", "set_discount", "set_discount_mode",
                 "set_item_discounts", "invoice_file",
                 "drawer", "open_drawer", "close_drawer", "asset_lookup"}

@app.before_request
def require_login():
    """Login is required everywhere except the login page. Admins are limited to ADMIN_ALLOWED."""
    if request.endpoint in PUBLIC_ENDPOINTS or request.endpoint is None:
        return
    if "user" not in session:
        return redirect(url_for("login"))

    # if the account was deleted (status_del = 1), log them out
    if get_user(session["user"]["id"]) is None:
        session.clear()
        return redirect(url_for("login"))

    if session["user"]["role"] == "admin":
        if request.endpoint == "index":
            return redirect(url_for("assets"))   # admins start on Assets
        if request.endpoint not in ADMIN_ALLOWED:
            abort(403)


@app.context_processor
def inject_user():
    return {"current_user": session.get("user")}


def roles_required(*roles):
    """Limit a page to certain roles."""
    def decorator(view):
        @wraps(view)
        def wrapped(*args, **kwargs):
            if session["user"]["role"] not in roles:
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


# TODO: limited admin access - decide here what the "admin" role may and may not do.
#       Use @roles_required("owner") on pages only the owner should open.


@app.route("/login", methods=["GET", "POST"])
def login():
    if "user" in session:
        return redirect(url_for("index"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = find_user(username)
        if user and user["password"] == password:
            session.clear()
            session["user"] = {"id": user["id"], "username": user["username"], "role": user["role"]}
            return redirect(url_for("index"))
        flash("Wrong username or password.", "error")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    flash("You have been logged out.", "success")
    return redirect(url_for("login"))


@app.errorhandler(403)
def forbidden(e):
    return render_template("403.html"), 403


# =====================================================================
# PAGES
# =====================================================================
@app.route("/")
@roles_required("owner")
def index():
    return render_template("index.html", d=get_dashboard())


# ---------------------------------------------------------------------
# ADMIN (owner only)
# ---------------------------------------------------------------------
@app.route("/admin")
@roles_required("owner")
def admin():
    edit_id = request.args.get("edit", type=int)
    editing = get_user(edit_id) if edit_id else None
    q = request.args.get("q", "").strip()
    return render_template("admin.html", users=get_users(q), editing=editing,
                           q=q, roles=ROLES)


@app.route("/admin/add", methods=["POST"])
@roles_required("owner")
def add_admin():
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    role = request.form.get("role", "").strip().lower()

    if not username:
        flash("Username is required.", "error")
    elif len(username) > 100:
        flash("Username is too long (max 100 characters).", "error")
    elif role not in ROLES:
        flash("Please choose a role.", "error")
    elif username_taken(username):
        flash("That username is already taken.", "error")
    elif len(password) < MIN_PASSWORD:
        flash(f"Password must be at least {MIN_PASSWORD} characters.", "error")
    else:
        insert_user(username, password, role)
        flash("User added.", "success")
    return redirect(url_for("admin"))


@app.route("/admin/<int:admin_id>/update", methods=["POST"])
@roles_required("owner")
def update_admin(admin_id):
    user = get_user(admin_id)
    if user is None:
        abort(404)

    current_role = user["role"].strip().lower()
    is_self = admin_id == session["user"]["id"]
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    # You can't change your own role, so you can't lock yourself out
    role = current_role if is_self else request.form.get("role", "").strip().lower()

    if not username:
        flash("Username is required.", "error")
    elif len(username) > 100:
        flash("Username is too long (max 100 characters).", "error")
    elif role not in ROLES:
        flash("Please choose a role.", "error")
    elif username_taken(username, exclude_id=admin_id):
        flash("That username is already taken.", "error")
    elif password and len(password) < MIN_PASSWORD:
        flash(f"Password must be at least {MIN_PASSWORD} characters.", "error")
    elif current_role == "owner" and role != "owner" and count_owners() <= 1:
        flash("There must be at least one owner.", "error")
    else:
        update_user_row(admin_id, username, password, role)
        if is_self:                                   # keep the sidebar name current
            session["user"]["username"] = username
            session.modified = True
        flash("User updated.", "success")
        return redirect(url_for("admin"))
    return redirect(url_for("admin", edit=admin_id))


@app.route("/admin/<int:admin_id>/delete", methods=["POST"])
@roles_required("owner")
def delete_admin(admin_id):
    user = get_user(admin_id)
    if user is None:
        abort(404)
    if admin_id == session["user"]["id"]:
        flash("You can't delete your own account.", "error")
    elif user["role"].strip().lower() == "owner" and count_owners() <= 1:
        flash("There must be at least one owner.", "error")
    else:
        delete_user_row(admin_id)
        flash("User deleted.", "success")
    return redirect(url_for("admin"))


# ---------------------------------------------------------------------
# ASSETS
# ---------------------------------------------------------------------
@app.route("/assets/lookup")
@roles_required("owner", "admin")
def asset_lookup():
    """Search-as-you-type for the pickers in Orders and Expenditure. At most 30 assets."""
    q = request.args.get("q", "").strip()
    where, args = asset_where(q)
    rows = query(f"""
        SELECT id, name, category AS category_name, qty AS quantity, price
        FROM assets {where}
        ORDER BY name LIMIT 30""", args)

    in_order = {l["asset_id"]: l["qty"] for l in get_draft()}
    last = {}
    if request.args.get("last"):
        last = get_last_purchases([r["id"] for r in rows], request.args.get("exclude", 0, type=int))

    out = []
    for r in rows:
        b = last.get(r["id"])
        out.append({
            "id": r["id"], "name": r["name"], "category": r["category_name"],
            "stock": r["quantity"], "price": float(r["price"]),
            "available": r["quantity"] - in_order.get(r["id"], 0),
            "last": {"price": float(b["price"]), "date": str(b["d"]),
                     "supplier": b["supplier"] or ""} if b else None,
        })
    return jsonify(out)

def read_asset_form():
    name = request.form.get("name", "").strip()
    category = request.form.get("category", "").strip()
    location = request.form.get("location", "").strip()
    try:
        price = float(request.form.get("price") or 0)
    except ValueError:
        return None, "Price must be a number."
    quantity = request.form.get("quantity", type=int)
    if quantity is None:
        return None, "Quantity must be a whole number."
    if not name:
        return None, "Name is required."
    if len(name) > 100:
        return None, "Name is too long (max 100 characters)."
    if not category_exists(category):
        return None, "Please choose a category."
    if not location:
        return None, "Location is required."
    if len(location) > 10:
        return None, "Location is too long (max 10 characters)."
    if quantity < 0:
        return None, "Quantity cannot be negative."
    if price < 0:
        return None, "Price cannot be negative."
    return {"name": name, "category": category, "quantity": quantity,
            "location": location, "price": price}, None


@app.route("/assets")
def assets():
    is_owner = session["user"]["role"] == "owner"
    edit_id = request.args.get("edit", type=int)
    editing = get_asset(edit_id) if (edit_id and is_owner) else None

    q_raw = request.args.get("q", "")      # exactly what was typed, trailing space included
    q = q_raw.strip()                      # used for searching and for the links
    sort = request.args.get("sort", "")
    if sort not in ASSET_SORTS:
        sort = ""
    direction = "desc" if request.args.get("dir") == "desc" else "asc"

    page, size = get_paging()
    pager = build_pager(count_assets(q), page, size)
    rows = get_assets_page(q, sort, direction, size, pager["offset"])

    args = {"q": q or None,
            "sort": sort or None,
            "dir": direction if sort else None,
            "size": size if size != DEFAULT_PAGE_SIZE else None}
    heads = sort_headers("assets", ASSET_COLUMNS, sort or "qty",
                        direction if sort else "desc", args, default_key="qty")

    return render_template("assets.html", assets=rows, categories=get_categories(),
                           editing=editing, q=q, q_raw=q_raw, pager=pager, args=args, heads=heads)



@app.route("/assets/add", methods=["POST"])
@roles_required("owner")
def add_asset():
    data, error = read_asset_form()
    if error:
        flash(error, "error")
    else:
        insert_asset(data)
        flash("Asset added.", "success")
    return redirect(url_for("assets"))


@app.route("/assets/<int:asset_id>/update", methods=["POST"])
@roles_required("owner")
def update_asset(asset_id):
    data, error = read_asset_form()
    if error:
        flash(error, "error")
        return redirect(url_for("assets", edit=asset_id))
    update_asset_row(asset_id, data)
    flash("Asset updated.", "success")
    return redirect(url_for("assets"))


@app.route("/assets/<int:asset_id>/delete", methods=["POST"])
@roles_required("owner")
def delete_asset(asset_id):
    delete_asset_row(asset_id)
    flash("Asset deleted.", "success")
    return redirect(url_for("assets"))


@app.route("/categories/add", methods=["POST"])
@roles_required("owner")
def add_category():
    name = request.form.get("name", "").strip()
    edit_id = request.form.get("edit_id", type=int)
    back = url_for("assets", edit=edit_id) if edit_id else url_for("assets")
    if not name:
        flash("Category name is required.", "error")
    elif len(name) > 50:
        flash("Category name is too long (max 50 characters).", "error")
    elif insert_category(name):
        flash(f'Category "{name}" added.', "success")
    else:
        flash("That category already exists.", "error")
    return redirect(back)

PAYMENTS = {"cash": "Cash", "qris": "QRIS / Transfer"}

@app.template_filter("payment")
def payment_label(code):
    return PAYMENTS.get(code, code)

# ---------- PPN (tax) ----------
DEFAULT_PPN = 11   # only used if the setting is missing from the database


def get_ppn():
    row = query("""SELECT setting_value FROM settings
                   WHERE setting_key = 'ppn' AND status_del = 0""", one=True)
    try:
        return float(row["setting_value"]) if row else DEFAULT_PPN
    except ValueError:
        return DEFAULT_PPN


def save_ppn(value):
    execute("""INSERT INTO settings (setting_key, setting_value) VALUES ('ppn', %s)
               ON DUPLICATE KEY UPDATE setting_value = VALUES(setting_value), status_del = 0""",
            (str(value),))

# ---------- Invoice PDF ----------
COMPANY_NAME = "Central Elektronik"          # <- change to your shop name
INVOICE_DIR = os.path.join(app.root_path, "invoices")
os.makedirs(INVOICE_DIR, exist_ok=True)


def calc_order(lines, mode, order_discount, ppn):
    """Returns (lines with totals, subtotal, discount amount, PPN amount, grand total)."""
    shown = []
    for l in lines:
        gross = round(l["qty"] * l["price"], 2)
        line_discount = l.get("discount", 0) if mode == "item" else 0
        net = round(gross * (1 - line_discount / 100), 2)
        shown.append({**l, "discount": line_discount, "gross": gross, "total": net})

    subtotal = round(sum(l["gross"] for l in shown), 2)
    if mode == "item":
        discount_amount = round(subtotal - sum(l["total"] for l in shown), 2)
    else:
        discount_amount = round(subtotal * order_discount / 100, 2)

    taxable = round(subtotal - discount_amount, 2)          # PPN is charged after the discount
    ppn_amount = round(taxable * ppn / 100, 2)
    return shown, subtotal, discount_amount, ppn_amount, round(taxable + ppn_amount, 2)


def make_invoice(lines, mode, order_discount, served_by, number, payment, ppn):
    """Create the PDF in the invoices folder. Returns the file name."""
    shown, subtotal, discount_amount, ppn_amount, grand_total = calc_order(
        lines, mode, order_discount, ppn)
    now = datetime.now()
    filename = number + ".pdf"

    doc = SimpleDocTemplate(os.path.join(INVOICE_DIR, filename), pagesize=A4,
                            leftMargin=20 * mm, rightMargin=20 * mm,
                            topMargin=20 * mm, bottomMargin=20 * mm,
                            title=f"Invoice {number}")
    styles = getSampleStyleSheet()
    cell = ParagraphStyle("cell", parent=styles["Normal"], fontSize=9.5, leading=12)
    note = ParagraphStyle("note", parent=styles["Normal"], fontSize=9,
                          textColor=colors.HexColor("#6b7280"))

    story = [
        Paragraph(escape(COMPANY_NAME), styles["Title"]),
        Paragraph("INVOICE", styles["Heading2"]),
        Spacer(1, 3 * mm),
    ]

    info = Table([["Invoice no.", number],
                  ["Date", now.strftime("%d %B %Y, %H:%M")],
                  ["Payment", payment_label(payment)],
                  ["Served by", served_by]],
                 colWidths=[30 * mm, 70 * mm], hAlign="LEFT")
    info.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (0, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
    ]))
    story += [info, Spacer(1, 8 * mm)]

    # ----- Items -----
    per_item = mode == "item"
    header = ["No", "Item", "Qty", "Price"] + (["Disc %"] if per_item else []) + ["Total"]
    data = [header]
    for i, l in enumerate(shown, 1):
        row = [str(i), Paragraph(escape(l["name"]), cell), str(l["qty"]), Rp(l["price"])]
        if per_item:
            row.append(f"{l['discount']:g}%")
        row.append(Rp(l["total"]))
        data.append(row)

    widths = [10, 56, 14, 32, 18, 40] if per_item else [10, 70, 15, 37, 38]
    items = Table(data, colWidths=[w * mm for w in widths], repeatRows=1)
    items.setStyle(TableStyle([
        ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#22b86a")),
        ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9.5),
        ("ALIGN", (2, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
        ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#f4f7f5")]),
        ("LINEBELOW", (0, 0), (-1, -1), 0.4, colors.HexColor("#dcdfe4")),
        ("TOPPADDING", (0, 0), (-1, -1), 5),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 5),
    ]))
    story += [items, Spacer(1, 6 * mm)]

    # ----- Totals -----
    rows = [["Subtotal", Rp(subtotal)]]
    if discount_amount > 0:
        label = f"Discount ({order_discount:g}%)" if mode == "total" else "Discounts"
        rows.append([label, "- " + Rp(discount_amount)])
    if ppn > 0:
        rows.append([f"PPN ({ppn:g}%)", Rp(ppn_amount)])
    rows.append(["Grand total", Rp(grand_total)])

    summary = Table(rows, colWidths=[45 * mm, 50 * mm], hAlign="RIGHT")
    summary.setStyle(TableStyle([
        ("ALIGN", (1, 0), (-1, -1), "RIGHT"),
        ("FONTSIZE", (0, 0), (-1, -1), 10),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, -1), (-1, -1), 12),
        ("LINEABOVE", (0, -1), (-1, -1), 1, colors.black),
        ("TOPPADDING", (0, 0), (-1, -1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))
    story += [summary, Spacer(1, 14 * mm), Paragraph("Thank you for your purchase.", note)]

    doc.build(story)
    return filename


@app.route("/invoices/<name>")
@roles_required("owner", "admin")
def invoice_file(name):
    if not re.fullmatch(r"INV-\d{8}-\d{4,}\.pdf", name):
        abort(404)
    return send_from_directory(INVOICE_DIR, name, as_attachment=True)

# ---------------------------------------------------------------------
# ORDERS
# ---------------------------------------------------------------------
MAX_ADMIN_DISCOUNT = 10   # percent. Only the owner can give more.

def max_discount():
    return 100 if session["user"]["role"] == "owner" else MAX_ADMIN_DISCOUNT

@app.route("/orders")
@roles_required("owner", "admin")
def orders():
    lines = get_draft()
    mode = session.get("order_discount_mode", "total")     # "item" or "total"
    order_discount = session.get("order_discount", 0)
    ppn = get_ppn()

    shown, subtotal, discount_amount, ppn_amount, grand_total = calc_order(
        lines, mode, order_discount, ppn)

    return render_template("orders.html", lines=shown, mode=mode,
                           subtotal=subtotal, discount=order_discount,
                           discount_amount=discount_amount,
                           ppn=ppn, ppn_amount=ppn_amount, grand_total=grand_total,
                           invoice=session.pop("last_invoice", None),
                           max_discount=max_discount(), shift=get_open_shift())


@app.route("/orders/ppn", methods=["POST"])
@roles_required("owner")
def set_ppn():
    try:
        value = float(request.form.get("ppn", ""))
    except ValueError:
        flash("PPN must be a number.", "error")
        return redirect(url_for("orders"))

    if not 0 <= value <= 100:
        flash("PPN must be between 0 and 100.", "error")
    else:
        save_ppn(round(value, 2))
        flash(f"PPN is now {value:g}%.", "success")
    return redirect(url_for("orders"))

@app.route("/orders/add", methods=["POST"])
@roles_required("owner", "admin")
def add_order():
    asset_id = request.form.get("asset_id", type=int)
    qty = request.form.get("quantity", type=int)
    asset = get_asset(asset_id) if asset_id else None

    lines = get_draft()
    line = next((l for l in lines if l["asset_id"] == asset_id), None)
    available = (asset["quantity"] if asset else 0) - (line["qty"] if line else 0)

    if asset is None:
        flash("Asset not found.", "error")
    elif qty is None or qty < 1:
        flash("Quantity must be at least 1.", "error")
    elif qty > available:
        flash(f"Only {available} left in stock for {asset['name']}.", "error")
    else:
        if line:
            line["qty"] += qty
        else:
            lines.append({"asset_id": asset_id, "name": asset["name"],
                          "qty": qty, "price": float(asset["price"]), "discount": 0})
        save_draft(lines)
    return redirect(url_for("orders"))


@app.route("/orders/<int:asset_id>/remove", methods=["POST"])
@roles_required("owner", "admin")
def remove_order(asset_id):
    save_draft([l for l in get_draft() if l["asset_id"] != asset_id])
    return redirect(url_for("orders"))


@app.route("/orders/discount-mode", methods=["POST"])
@roles_required("owner", "admin")
def set_discount_mode():
    mode = request.form.get("mode")
    if mode in ("item", "total"):
        session["order_discount_mode"] = mode
    return redirect(url_for("orders"))

@app.route("/orders/discount", methods=["POST"])
@roles_required("owner", "admin")
def set_discount():
    try:
        value = float(request.form.get("discount") or 0)
    except ValueError:
        flash("Discount must be a number.", "error")
        return redirect(url_for("orders"))

    limit = max_discount()
    if not 0 <= value <= limit:
        flash(f"You can give a discount of 0 to {limit:g}%.", "error")
    else:
        session["order_discount"] = round(value, 2)
    return redirect(url_for("orders"))

@app.route("/orders/item-discounts", methods=["POST"])
@roles_required("owner", "admin")
def set_item_discounts():
    lines = get_draft()
    limit = max_discount()
    new = {}
    for l in lines:                                  # check everything first
        raw = request.form.get(f"discount_{l['asset_id']}") or "0"
        try:
            value = float(raw)
        except ValueError:
            flash(f"Discount for {l['name']} must be a number.", "error")
            return redirect(url_for("orders"))
        if not 0 <= value <= limit:
            flash(f"Discount for {l['name']} must be between 0 and {limit:g}%.", "error")
            return redirect(url_for("orders"))
        new[l["asset_id"]] = round(value, 2)

    for l in lines:
        l["discount"] = new[l["asset_id"]]
    save_draft(lines)
    return redirect(url_for("orders"))


@app.route("/orders/submit", methods=["POST"])
@roles_required("owner", "admin")
def submit_order():
    lines = get_draft()
    if not lines:
        flash("The order is empty.", "error")
        return redirect(url_for("orders"))

    payment = request.form.get("payment", "")
    if payment not in PAYMENTS:
        flash("Please choose a payment method.", "error")
        return redirect(url_for("orders"))

    mode = session.get("order_discount_mode", "total")
    order_discount = session.get("order_discount", 0)

    # The discount must be within this user's limit (checked again here on purpose)
    limit = max_discount()
    worst = max((l.get("discount", 0) for l in lines), default=0) if mode == "item" else order_discount
    if worst > limit:
        flash(f"The discount is above your limit of {limit:g}%.", "error")
        return redirect(url_for("orders"))

    shift = get_open_shift()
    if shift is None:
        flash("Open the cash drawer first.", "error")
        return redirect(url_for("drawer"))

    # The rate on screen must still be the current one
    ppn = get_ppn()
    try:
        shown_ppn = float(request.form.get("ppn", ""))
    except ValueError:
        shown_ppn = None
    if shown_ppn is None or abs(shown_ppn - ppn) > 0.001:
        flash("The PPN rate changed or the page is out of date. Check the total and submit again.", "error")
        return redirect(url_for("orders"))

    served_by = session["user"]["username"]
    short, invoice = process_order(lines, mode, order_discount, payment, served_by,
                                   shift["id"], ppn)
    if short:
        flash(f"{short} is out of stock or no longer available. Remove it and add it again with a lower quantity.", "error")
        return redirect(url_for("orders"))

    # The sale is saved. Now make the invoice.
    try:
        make_invoice(lines, mode, order_discount, served_by, invoice, payment, ppn)
        session["last_invoice"] = invoice + ".pdf"
    except Exception as e:
        app.logger.exception("Could not create the invoice PDF")
        flash(f"The order was submitted, but the invoice PDF could not be created. ({type(e).__name__}: {e})", "error")

    save_draft([])
    session["order_discount"] = 0          # back to 0% for the next order
    flash("Order submitted. Stock updated.", "success")
    return redirect(url_for("orders"))

# ---------------------------------------------------------------------
# HISTORY (owner only)
# ---------------------------------------------------------------------

LINE_TOTAL = "o.qty * o.price * (1 - o.discount / 100)"
SALE_TOTAL = LINE_TOTAL + " * (1 + s.ppn / 100)"      # what the customer pays, with PPN

def drawer_difference(counted, expected):
    if counted is None:
        return None
    diff = round(counted - expected, 2)
    return 0 if abs(diff) < 1 else diff        # less than Rp 1 is just rounding

@app.route("/history")
@roles_required("owner")
def history():
    try:
        picked = datetime.strptime(request.args.get("date", ""), "%Y-%m-%d").date()
    except ValueError:
        picked = date.today()

    # ----- Sales on the chosen day -----
    sales = query(f"""
        SELECT s.id, s.invoice, s.payment, s.served_by,
               DATE_FORMAT(s.added_at, '%%H:%%i') AS time,
               COUNT(o.id) AS items,
               COALESCE(SUM({SALE_TOTAL}), 0) AS total
        FROM sales s
        LEFT JOIN orders o ON o.sale_id = s.id AND o.status_del = 0
        WHERE s.status_del = 0 AND DATE(s.added_at) = %s
        GROUP BY s.id, s.invoice, s.payment, s.served_by, s.added_at
        ORDER BY s.id DESC""", (picked,))

    for s in sales:
        s["total"] = float(s["total"])
        s["has_pdf"] = os.path.exists(os.path.join(INVOICE_DIR, s["invoice"] + ".pdf"))

    day = {"cash": 0.0, "qris": 0.0}
    for s in sales:
        day[s["payment"]] = day.get(s["payment"], 0.0) + s["total"]
    day["total"] = round(sum(s["total"] for s in sales), 2)
    day["count"] = len(sales)

    ppn_row = query(f"""
        SELECT COALESCE(SUM({LINE_TOTAL} * s.ppn / 100), 0) AS total
        FROM sales s
        JOIN orders o ON o.sale_id = s.id AND o.status_del = 0
        WHERE s.status_del = 0 AND DATE(s.added_at) = %s""", (picked,), one=True)
    day["ppn"] = float(ppn_row["total"])

        # ----- Cash drawer shifts opened on the chosen day -----
    shift_rows = query(f"""
        SELECT sh.id, sh.opened_by, sh.opening_cash, sh.counted_cash, sh.closed_by,
               DATE_FORMAT(sh.opened_at, '%%H:%%i') AS opened_time,
               DATE_FORMAT(sh.closed_at, '%%H:%%i') AS closed_time,
               COALESCE(SUM(CASE WHEN s.payment = 'cash' THEN {SALE_TOTAL} END), 0) AS cash_sales
        FROM shifts sh
        LEFT JOIN sales s  ON s.shift_id = sh.id AND s.status_del = 0
        LEFT JOIN orders o ON o.sale_id = s.id AND o.status_del = 0
        WHERE sh.status_del = 0 AND DATE(sh.opened_at) = %s
        GROUP BY sh.id, sh.opened_by, sh.opening_cash, sh.counted_cash,
                 sh.closed_by, sh.opened_at, sh.closed_at
        ORDER BY sh.id""", (picked,))

    shifts = []
    for r in shift_rows:
        opening = float(r["opening_cash"])
        cash_sales = float(r["cash_sales"])
        expected = round(opening + cash_sales, 2)
        counted = float(r["counted_cash"]) if r["counted_cash"] is not None else None
        shifts.append({**r, "opening": opening, "cash_sales": cash_sales,
                       "expected": expected, "counted": counted,
                       "difference": drawer_difference(counted, expected)})

    for s in shifts:
        # cash earned in the shift = what was counted minus the float that stays
        s["cash_income"] = round(s["counted"] - s["opening"], 2) if s["counted"] is not None else None

    closed = [s for s in shifts if s["difference"] is not None]
    day["drawer_diff"] = round(sum(s["difference"] for s in closed), 2)
    day["shifts_closed"] = len(closed)
    day["final_cash"] = round(sum(s["cash_income"] for s in closed), 2)
    day["final"] = round(day["final_cash"] + day["qris"], 2)

    # ----- Every day of the chosen month -----
    rows = query(f"""
        SELECT DATE(s.added_at) AS day, s.payment, SUM({SALE_TOTAL}) AS total
        FROM sales s
        JOIN orders o ON o.sale_id = s.id AND o.status_del = 0
        WHERE s.status_del = 0 AND YEAR(s.added_at) = %s AND MONTH(s.added_at) = %s
        GROUP BY DATE(s.added_at), s.payment""", (picked.year, picked.month))

    days = {}
    for r in rows:
        d = days.setdefault(r["day"], {"day": r["day"], "cash": 0.0, "qris": 0.0})
        d[r["payment"]] = d.get(r["payment"], 0.0) + float(r["total"])
    month_rows = sorted(days.values(), key=lambda x: x["day"], reverse=True)
    for m in month_rows:
        m["total"] = round(m["cash"] + m["qris"], 2)
    month = {"cash": sum(m["cash"] for m in month_rows),
             "qris": sum(m["qris"] for m in month_rows),
             "total": round(sum(m["total"] for m in month_rows), 2)}

    return render_template("history.html", picked=picked, is_today=picked == date.today(),
                           sales=sales, day=day, month_rows=month_rows, month=month)

# ---------------------------------------------------------------------
# CASH DRAWER
# ---------------------------------------------------------------------
DRAWER_FLOAT = 500000   # cash that always stays in the drawer

def read_money(field):
    """A number of 0 or more from the form, or None if it is not valid."""
    try:
        value = round(float(request.form.get(field, "")), 2)
    except ValueError:
        return None
    return value if 0 <= value < 1e10 else None


def get_open_shift():
    return query("""SELECT * FROM shifts
                    WHERE closed_at IS NULL AND status_del = 0
                    ORDER BY id DESC LIMIT 1""", one=True)


def get_cash_sales(shift_id):
    row = query(f"""
        SELECT COALESCE(SUM({SALE_TOTAL}), 0) AS total
        FROM sales s
        JOIN orders o ON o.sale_id = s.id AND o.status_del = 0
        WHERE s.shift_id = %s AND s.payment = 'cash' AND s.status_del = 0""",
        (shift_id,), one=True)
    return float(row["total"])


@app.route("/drawer")
@roles_required("owner", "admin")
def drawer():
    shift = get_open_shift()
    info = None
    if shift and session["user"]["role"] == "owner":      # only the owner sees the expected cash
        cash_sales = get_cash_sales(shift["id"])
        info = {"cash_sales": cash_sales,
                "expected": round(float(shift["opening_cash"]) + cash_sales, 2)}

    last = query("""SELECT closed_by, closed_at FROM shifts
                    WHERE closed_at IS NOT NULL AND status_del = 0
                    ORDER BY id DESC LIMIT 1""", one=True)

    return render_template("drawer.html", shift=shift, info=info, last=last,
                           float_cash=DRAWER_FLOAT)


@app.route("/drawer/open", methods=["POST"])
@roles_required("owner", "admin")
def open_drawer():
    if get_open_shift():
        flash("The drawer is already open.", "error")
        return redirect(url_for("drawer"))
    execute("INSERT INTO shifts (opened_by, opening_cash) VALUES (%s, %s)",
            (session["user"]["username"], DRAWER_FLOAT))
    flash("Drawer opened. You can submit orders now.", "success")
    return redirect(url_for("orders"))


@app.route("/drawer/close", methods=["POST"])
@roles_required("owner", "admin")
def close_drawer():
    shift = get_open_shift()
    if shift is None:
        flash("There is no open drawer.", "error")
        return redirect(url_for("drawer"))
    amount = read_money("counted_cash")
    if amount is None:
        flash("Enter the cash you counted (0 or more).", "error")
        return redirect(url_for("drawer"))
    execute("""UPDATE shifts SET counted_cash = %s, closed_by = %s, closed_at = NOW()
               WHERE id = %s AND closed_at IS NULL""",
            (amount, session["user"]["username"], shift["id"]))

    keep = float(shift["opening_cash"])
    take_out = round(amount - keep, 2)
    if take_out >= 0:
        flash(f"Drawer closed. Take out {Rp(take_out, 0)} and leave {Rp(keep, 0)} in the drawer.", "success")
    else:
        flash(f"Drawer closed. It is {Rp(-take_out, 0)} below the {Rp(keep, 0)} it must keep. Refill it before the next shift.", "error")
    return redirect(url_for("drawer"))

# ---------------------------------------------------------------------
# SUPPLIERS (owner only)
# ---------------------------------------------------------------------
@app.route("/suppliers")
@roles_required("owner")
def suppliers():
    edit_id = request.args.get("edit", type=int)
    editing = get_supplier(edit_id) if edit_id else None
    return render_template("suppliers.html", suppliers=get_suppliers(), editing=editing)


@app.route("/suppliers/add", methods=["POST"])
@roles_required("owner")
def add_supplier():
    data, error = read_supplier_form()
    if error:
        flash(error, "error")
    else:
        insert_supplier(**data)
        flash("Supplier added.", "success")
    return redirect(url_for("suppliers"))


@app.route("/suppliers/<int:supplier_id>/update", methods=["POST"])
@roles_required("owner")
def update_supplier(supplier_id):
    if get_supplier(supplier_id) is None:
        abort(404)
    data, error = read_supplier_form(exclude_id=supplier_id)
    if error:
        flash(error, "error")
        return redirect(url_for("suppliers", edit=supplier_id))
    update_supplier_row(supplier_id, **data)
    flash("Supplier updated.", "success")
    return redirect(url_for("suppliers"))


@app.route("/suppliers/<int:supplier_id>/delete", methods=["POST"])
@roles_required("owner")
def delete_supplier(supplier_id):
    delete_supplier_row(supplier_id)
    flash("Supplier deleted.", "success")
    return redirect(url_for("suppliers"))


# Used by the "+ Add" popup in the expenditure form (no page reload)
@app.route("/suppliers/quick-add", methods=["POST"])
@roles_required("owner")
def quick_add_supplier():
    data, error = read_supplier_form()
    if error:
        return jsonify(ok=False, error=error), 400
    new_id = insert_supplier(**data)
    return jsonify(ok=True, id=new_id, **data)

# ---------------------------------------------------------------------
# EXPENDITURE
# ---------------------------------------------------------------------
def read_expense_form():
    category = request.form.get("category", "").strip()
    amount = request.form.get("amount", type=int)
    try:
        price = float(request.form.get("price") or 0)
    except ValueError:
        return None, "Price must be a number."

    if not expense_category_exists(category):
        return None, "Please choose a category."

    asset_id = None
    supplier_id = None
    if is_toko(category):
        # Toko: the item must be an existing asset, picked from the dropdown
        asset_id = request.form.get("asset_id", type=int)
        asset = get_asset(asset_id) if asset_id else None
        if asset is None:
            return None, "Please choose which asset this restocks."
        name = asset["name"]

        # The supplier is optional
        supplier_id = request.form.get("supplier_id", type=int)
        if supplier_id is not None and get_supplier(supplier_id) is None:
            return None, "That supplier no longer exists."
    else:
        name = request.form.get("name", "").strip()
        if not name:
            return None, "Name is required."
        if len(name) > 100:
            return None, "Name is too long (max 100 characters)."

    if amount is None:
        return None, "Amount must be a whole number."
    if amount < 0:
        return None, "Amount cannot be negative."
    if asset_id and amount < 1:
        return None, "Amount must be at least 1 for a Toko item."
    if price < 0:
        return None, "Price cannot be negative."
    return {"name": name, "category": category, "asset_id": asset_id,
            "supplier_id": supplier_id, "amount": amount, "price": price}, None


@app.route("/expenditure")
def expenditure():
    edit_id = request.args.get("edit", type=int)
    editing = get_expense(edit_id) if edit_id else None

    month = request.args.get("month", type=int)
    year = request.args.get("year", type=int)
    if month is not None and not 1 <= month <= 12:
        month = None
    q = request.args.get("q", "").strip()
    kind = request.args.get("kind", "all")
    if kind not in ("all", "toko", "pribadi"):
        kind = "all"

    page, size = get_paging()
    pager = build_pager(count_expenses(month, year, q, kind), page, size)
    expenses = get_expenses(month, year, q, kind, size, pager["offset"])

    args = {"month": month, "year": year, "q": q or None,
            "kind": kind if kind != "all" else None,
            "size": size if size != DEFAULT_PAGE_SIZE else None}

    editing_asset = get_asset(editing["asset_id"]) if editing and editing.get("asset_id") else None
    editing_last = (get_last_purchases([editing["asset_id"]], editing["id"]).get(editing["asset_id"])
                    if editing_asset else None)
    editing_supplier = (get_supplier(editing["supplier_id"])
                        if editing and editing.get("supplier_id") else None)

    return render_template("expenditure.html", expenses=expenses,
                           categories=get_expense_categories(),
                           editing=editing, editing_asset=editing_asset,
                           editing_last=editing_last, editing_supplier=editing_supplier,
                           suppliers=get_supplier_options(),
                           month=month, year=year, q=q, kind=kind,
                           years=get_expense_years(),
                           pager=pager, args=args)


@app.route("/expenditure/add", methods=["POST"])
def add_expense():
    data, error = read_expense_form()
    if not error:
        error = save_expense(None, data)
    if error:
        flash(error, "error")
    else:
        flash("Expense added. Stock updated." if data["asset_id"] else "Expense added.", "success")
    return redirect(url_for("expenditure"))


@app.route("/expenditure/<int:expense_id>/update", methods=["POST"])
def update_expense(expense_id):
    data, error = read_expense_form()
    if not error:
        error = save_expense(expense_id, data)
    if error:
        flash(error, "error")
        return redirect(url_for("expenditure", edit=expense_id))
    flash("Expense updated.", "success")
    return redirect(url_for("expenditure"))


@app.route("/expenditure/<int:expense_id>/delete", methods=["POST"])
def delete_expense(expense_id):
    error = delete_expense_row(expense_id)
    flash(error or "Expense deleted.", "error" if error else "success")
    return redirect(url_for("expenditure"))


@app.route("/expense-categories/add", methods=["POST"])
def add_expense_category():
    name = request.form.get("name", "").strip()
    edit_id = request.form.get("edit_id", type=int)
    back = url_for("expenditure", edit=edit_id) if edit_id else url_for("expenditure")
    if not name:
        flash("Category name is required.", "error")
    elif len(name) > 100:
        flash("Category name is too long (max 100 characters).", "error")
    elif insert_expense_category(name):
        flash(f'Category "{name}" added.', "success")
    else:
        flash("That category already exists.", "error")
    return redirect(back)


if __name__ == "__main__":
    try:
        connect().close()   # just checks that the connection works
    except pymysql.err.OperationalError as err:
        print("\nCould not connect to MySQL:", err)
        raise SystemExit(1)
    app.run(debug=True)