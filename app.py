import csv
import io
import sqlite3
from datetime import date, timedelta
from flask import Flask, render_template, request, redirect, url_for, flash, Response, g

app = Flask(__name__)
app.secret_key = "osha-glove-tracker-secret"

DB_PATH = "gloves.db"

# OSHA 1910.137 Table I-5: all classes require testing every 6 months (180 days)
GLOVE_CLASSES = {
    "00": {"max_ac_v": 500,    "max_dc_v": 750,    "label": "Class 00"},
    "0":  {"max_ac_v": 1000,   "max_dc_v": 1500,   "label": "Class 0"},
    "1":  {"max_ac_v": 7500,   "max_dc_v": 11250,  "label": "Class 1"},
    "2":  {"max_ac_v": 17000,  "max_dc_v": 25500,  "label": "Class 2"},
    "3":  {"max_ac_v": 26500,  "max_dc_v": 39750,  "label": "Class 3"},
    "4":  {"max_ac_v": 36000,  "max_dc_v": 54000,  "label": "Class 4"},
}
TEST_INTERVAL_DAYS = 180
WARNING_DAYS = 30  # flag as "due soon" within 30 days


def get_db():
    if "db" not in g:
        g.db = sqlite3.connect(DB_PATH)
        g.db.row_factory = sqlite3.Row
    return g.db


@app.teardown_appcontext
def close_db(exc):
    db = g.pop("db", None)
    if db is not None:
        db.close()


def init_db():
    with sqlite3.connect(DB_PATH) as db:
        db.executescript("""
            CREATE TABLE IF NOT EXISTS gloves (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                serial_number TEXT NOT NULL UNIQUE,
                glove_class TEXT NOT NULL,
                size TEXT,
                color TEXT,
                purchase_date TEXT,
                status TEXT NOT NULL DEFAULT 'in_service',
                notes TEXT,
                created_at TEXT DEFAULT (date('now'))
            );

            CREATE TABLE IF NOT EXISTS test_records (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                glove_id INTEGER NOT NULL,
                test_date TEXT NOT NULL,
                result TEXT NOT NULL,
                technician TEXT,
                notes TEXT,
                created_at TEXT DEFAULT (date('now')),
                FOREIGN KEY (glove_id) REFERENCES gloves(id)
            );
        """)


def compute_status(last_test_date_str):
    """Returns (due_date, status_tag) where status_tag is 'overdue'|'due_soon'|'current'|'never_tested'."""
    if not last_test_date_str:
        return None, "never_tested"
    last = date.fromisoformat(last_test_date_str)
    due = last + timedelta(days=TEST_INTERVAL_DAYS)
    today = date.today()
    if today > due:
        return due, "overdue"
    elif (due - today).days <= WARNING_DAYS:
        return due, "due_soon"
    return due, "current"


def enrich_glove(row):
    glove = dict(row)
    glove["class_info"] = GLOVE_CLASSES.get(glove["glove_class"], {})
    due_date, tag = compute_status(glove.get("last_test_date"))
    glove["due_date"] = due_date
    glove["test_status"] = tag
    return glove


@app.route("/")
def dashboard():
    db = get_db()
    rows = db.execute("""
        SELECT g.*, t.test_date AS last_test_date, t.result AS last_result
        FROM gloves g
        LEFT JOIN test_records t ON t.id = (
            SELECT id FROM test_records WHERE glove_id = g.id ORDER BY test_date DESC LIMIT 1
        )
        ORDER BY g.serial_number
    """).fetchall()

    gloves = [enrich_glove(r) for r in rows]
    counts = {"overdue": 0, "due_soon": 0, "current": 0, "never_tested": 0}
    for g_ in gloves:
        counts[g_["test_status"]] += 1

    return render_template("dashboard.html", gloves=gloves, counts=counts,
                           today=date.today().isoformat())


@app.route("/gloves/new", methods=["GET", "POST"])
def new_glove():
    if request.method == "POST":
        serial = request.form["serial_number"].strip()
        glove_class = request.form["glove_class"]
        size = request.form.get("size", "").strip()
        color = request.form.get("color", "").strip()
        purchase_date = request.form.get("purchase_date") or None
        notes = request.form.get("notes", "").strip()
        if not serial or glove_class not in GLOVE_CLASSES:
            flash("Serial number and valid glove class are required.", "danger")
            return redirect(url_for("new_glove"))
        try:
            get_db().execute(
                "INSERT INTO gloves (serial_number, glove_class, size, color, purchase_date, notes) VALUES (?,?,?,?,?,?)",
                (serial, glove_class, size or None, color or None, purchase_date, notes or None)
            )
            get_db().commit()
            flash(f"Glove {serial} added.", "success")
            return redirect(url_for("dashboard"))
        except sqlite3.IntegrityError:
            flash("Serial number already exists.", "danger")
    return render_template("glove_form.html", glove_classes=GLOVE_CLASSES, glove=None)


@app.route("/gloves/<int:glove_id>")
def glove_detail(glove_id):
    db = get_db()
    row = db.execute("""
        SELECT g.*, t.test_date AS last_test_date, t.result AS last_result
        FROM gloves g
        LEFT JOIN test_records t ON t.id = (
            SELECT id FROM test_records WHERE glove_id = g.id ORDER BY test_date DESC LIMIT 1
        )
        WHERE g.id = ?
    """, (glove_id,)).fetchone()
    if not row:
        flash("Glove not found.", "danger")
        return redirect(url_for("dashboard"))
    glove = enrich_glove(row)
    records = db.execute(
        "SELECT * FROM test_records WHERE glove_id = ? ORDER BY test_date DESC",
        (glove_id,)
    ).fetchall()
    return render_template("glove_detail.html", glove=glove, records=records,
                           glove_classes=GLOVE_CLASSES)


@app.route("/gloves/<int:glove_id>/edit", methods=["GET", "POST"])
def edit_glove(glove_id):
    db = get_db()
    row = db.execute("SELECT * FROM gloves WHERE id = ?", (glove_id,)).fetchone()
    if not row:
        flash("Glove not found.", "danger")
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        serial = request.form["serial_number"].strip()
        glove_class = request.form["glove_class"]
        size = request.form.get("size", "").strip()
        color = request.form.get("color", "").strip()
        purchase_date = request.form.get("purchase_date") or None
        status = request.form["status"]
        notes = request.form.get("notes", "").strip()
        if not serial or glove_class not in GLOVE_CLASSES:
            flash("Serial number and valid glove class are required.", "danger")
            return redirect(url_for("edit_glove", glove_id=glove_id))
        try:
            db.execute(
                "UPDATE gloves SET serial_number=?, glove_class=?, size=?, color=?, purchase_date=?, status=?, notes=? WHERE id=?",
                (serial, glove_class, size or None, color or None, purchase_date, status, notes or None, glove_id)
            )
            db.commit()
            flash("Glove updated.", "success")
            return redirect(url_for("glove_detail", glove_id=glove_id))
        except sqlite3.IntegrityError:
            flash("Serial number already in use.", "danger")
    return render_template("glove_form.html", glove_classes=GLOVE_CLASSES, glove=dict(row))


@app.route("/gloves/<int:glove_id>/delete", methods=["POST"])
def delete_glove(glove_id):
    db = get_db()
    db.execute("DELETE FROM test_records WHERE glove_id = ?", (glove_id,))
    db.execute("DELETE FROM gloves WHERE id = ?", (glove_id,))
    db.commit()
    flash("Glove and all test records deleted.", "success")
    return redirect(url_for("dashboard"))


@app.route("/gloves/<int:glove_id>/test", methods=["GET", "POST"])
def log_test(glove_id):
    db = get_db()
    glove = db.execute("SELECT * FROM gloves WHERE id = ?", (glove_id,)).fetchone()
    if not glove:
        flash("Glove not found.", "danger")
        return redirect(url_for("dashboard"))
    if request.method == "POST":
        test_date = request.form["test_date"]
        result = request.form["result"]
        technician = request.form.get("technician", "").strip()
        notes = request.form.get("notes", "").strip()
        if not test_date or result not in ("pass", "fail"):
            flash("Test date and result are required.", "danger")
            return redirect(url_for("log_test", glove_id=glove_id))
        db.execute(
            "INSERT INTO test_records (glove_id, test_date, result, technician, notes) VALUES (?,?,?,?,?)",
            (glove_id, test_date, result, technician or None, notes or None)
        )
        if result == "fail":
            db.execute("UPDATE gloves SET status='out_of_service' WHERE id=?", (glove_id,))
        db.commit()
        flash(f"Test result recorded: {result.upper()}.", "success" if result == "pass" else "warning")
        return redirect(url_for("glove_detail", glove_id=glove_id))
    return render_template("test_form.html", glove=dict(glove), today=date.today().isoformat())


@app.route("/export/gloves.csv")
def export_gloves():
    db = get_db()
    rows = db.execute("""
        SELECT g.serial_number, g.glove_class, g.size, g.color, g.purchase_date, g.status,
               t.test_date AS last_test_date, t.result AS last_result, t.technician AS last_technician
        FROM gloves g
        LEFT JOIN test_records t ON t.id = (
            SELECT id FROM test_records WHERE glove_id = g.id ORDER BY test_date DESC LIMIT 1
        )
        ORDER BY g.serial_number
    """).fetchall()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Serial Number", "Class", "Max AC Voltage", "Max DC Voltage", "Size", "Color",
                     "Purchase Date", "Status", "Last Test Date", "Last Result", "Last Technician",
                     "Next Due Date", "Test Status"])
    today = date.today()
    for r in rows:
        info = GLOVE_CLASSES.get(r["glove_class"], {})
        due_date, tag = compute_status(r["last_test_date"])
        writer.writerow([
            r["serial_number"], f"Class {r['glove_class']}",
            info.get("max_ac_v", ""), info.get("max_dc_v", ""),
            r["size"] or "", r["color"] or "",
            r["purchase_date"] or "", r["status"],
            r["last_test_date"] or "", r["last_result"] or "", r["last_technician"] or "",
            due_date.isoformat() if due_date else "",
            tag.replace("_", " ").title()
        ])

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=gloves_compliance.csv"}
    )


@app.route("/export/tests.csv")
def export_tests():
    db = get_db()
    rows = db.execute("""
        SELECT g.serial_number, g.glove_class, t.test_date, t.result, t.technician, t.notes
        FROM test_records t
        JOIN gloves g ON g.id = t.glove_id
        ORDER BY t.test_date DESC, g.serial_number
    """).fetchall()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["Serial Number", "Class", "Test Date", "Result", "Technician", "Notes"])
    for r in rows:
        writer.writerow([r["serial_number"], f"Class {r['glove_class']}",
                         r["test_date"], r["result"].upper(),
                         r["technician"] or "", r["notes"] or ""])

    return Response(
        output.getvalue(),
        mimetype="text/csv",
        headers={"Content-Disposition": "attachment; filename=test_history.csv"}
    )


if __name__ == "__main__":
    init_db()
    app.run(debug=True)
