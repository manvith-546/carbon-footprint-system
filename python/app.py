"""
Step 5 - Run the website with its Python backend (Flask).

  python python/app.py        then the browser opens http://127.0.0.1:8000

On the first run it trains the models automatically (about a minute).

Routes
  GET    /                    the estimator (web/index.html)
  GET    /details.html        data, models and method
  GET    /api/health          is the server running, which models are loaded
  POST   /api/predict         predict the CO2 rating (g/km) and emission group of a car from its specifications
                              body: {"make": "BMW", "vehicle_class": "COMPACT", "transmission": "AS8",
                                     "fuel_type": "Z", "engine_l": 2.0, "cylinders": 4,
                                     "performance": "no", "awd": "yes"}     (the last two are optional)
  POST   /api/estimate        yearly CO2, fuel, cost and everyday comparisons of a car + recommendations
                              body: {"car_id": 425, "km_month": 1000, "city_share": 55, "fuel_price": 100}
                              or, from the monthly fuel bill:
                                    {"car_id": 425, "mode": "fuel", "fuel_spend_month": 8000, "fuel_price": 100}
  GET    /api/history         saved estimates, oldest first (your own when signed in)
  POST   /api/history         save an estimate   body: a profile as for /api/estimate, plus an optional "note"
  DELETE /api/history/<id>    delete one saved estimate
  DELETE /api/history         delete all saved estimates

Accounts (a signed cookie keeps you signed in for 30 days)
  POST   /api/auth/register   create an account and sign in   body: {"name", "email", "password"}
  POST   /api/auth/login      sign in                          body: {"email", "password"}
  POST   /api/auth/logout     sign out
  GET    /api/auth/me         who is signed in: {"user": {...}} or {"user": null}
  PUT    /api/auth/settings   remember your car, driving and prices for your account

Options (environment variables)
  PORT=8001                 use another port
  NO_BROWSER=1              do not open the browser
  HISTORY_DB=path/to.db     where accounts and saved estimates are kept (default data/history.db)
  SECRET_KEY=...            key that signs the sign-in cookie (default: a random key saved in
                            data/secret_key.txt on the first run; never put it on GitHub)
"""
import json
import os
import re
import secrets
import sqlite3
import subprocess
import sys
import threading
import time
import webbrowser
from datetime import timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WEB = ROOT / "web"
REQUIRED = [ROOT / "models" / "co2_spec_model.joblib",
            ROOT / "models" / "tier_classifier.joblib",
            ROOT / "data" / "processed" / "bmw_mercedes_models_clustered.csv",
            ROOT / "data" / "processed" / "bmw_mercedes_evs.csv"]
HISTORY_DB = Path(os.environ.get("HISTORY_DB", ROOT / "data" / "history.db"))

try:
    import joblib
    import pandas as pd
    from flask import Flask, jsonify, request, send_from_directory, session
    from werkzeug.security import check_password_hash, generate_password_hash
except ImportError as err:
    sys.exit(f"Missing package: {err.name}. Install the packages first:\n"
             f"    {Path(sys.executable).name} -m pip install -r requirements.txt")

from footprint import DEFAULT_PROFILE, estimate, load_evs, load_factors, load_models, recommend


def ensure_models():
    """Trains the models the first time (they are not stored on GitHub)."""
    if all(p.exists() for p in REQUIRED):
        return
    if "python" not in Path(sys.executable).name.lower():
        # inside a web server (for example PythonAnywhere): training needs a console
        sys.exit("The models are missing. Run  python run_all.py  in a console once, then reload the web app.")
    print("First run: preparing the data and training the models (about a minute)...\n", flush=True)
    result = subprocess.run([sys.executable, str(ROOT / "run_all.py")], cwd=ROOT)
    if result.returncode != 0 or not all(p.exists() for p in REQUIRED):
        sys.exit("Training failed. Run  python run_all.py  to see the error.")


def db():
    con = sqlite3.connect(HISTORY_DB)
    con.row_factory = sqlite3.Row
    return con


def init_history():
    HISTORY_DB.parent.mkdir(parents=True, exist_ok=True)
    with db() as con:
        con.executescript((ROOT / "sql" / "history.sql").read_text(encoding="utf-8"))
        columns = {row["name"] for row in con.execute("PRAGMA table_info(estimates)")}
        if "user_id" not in columns:   # database from an older version of the project
            con.execute("ALTER TABLE estimates ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE CASCADE")


def secret_key():
    """Key that signs the sign-in cookie: SECRET_KEY, or a random one kept in data/secret_key.txt."""
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    path = ROOT / "data" / "secret_key.txt"
    if not path.exists():
        path.write_text(secrets.token_hex(32), encoding="utf-8")
    return path.read_text(encoding="utf-8").strip()


ensure_models()
init_history()

app = Flask(__name__, static_folder=None)
app.secret_key = secret_key()
app.config.update(SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  PERMANENT_SESSION_LIFETIME=timedelta(days=30))
spec_model = joblib.load(ROOT / "models" / "co2_spec_model.joblib")
tier_model = joblib.load(ROOT / "models" / "tier_classifier.joblib")
factors = load_factors()
models = load_models(ROOT / "data" / "processed" / "bmw_mercedes_models_clustered.csv")
evs = load_evs()
SPEC_FIELDS = {"make": str, "vehicle_class": str, "transmission": str, "fuel_type": str,
               "engine_l": float, "cylinders": int}
OPTIONAL_FIELDS = {"performance": "no", "awd": "no"}   # yes / no


def read_profile(body):
    """Validates a profile sent by the website; returns (profile, error message)."""
    try:
        car_id = int(body.get("car_id", 0))
    except (TypeError, ValueError):
        return None, "car_id must be a whole number"
    if car_id not in set(models["id"]):
        return None, f"Unknown car_id {car_id}. Use an id from the database (1 to {int(models['id'].max())})."
    profile = {**DEFAULT_PROFILE, "car_id": car_id}
    for key in ("km_month", "fuel_spend_month", "city_share", "fuel_price", "elec_price"):
        if key in body:
            try:
                profile[key] = float(body[key])
            except (TypeError, ValueError):
                return None, f"{key} must be a number"
    profile["mode"] = "fuel" if body.get("mode") == "fuel" else "distance"
    if profile["fuel_price"] <= 0:
        return None, "fuel_price must be more than 0"
    return profile, None


# ------------------------------------------------------------------ accounts
EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
SETTING_KEYS = {"car_id": int, "mode": str, "km_month": float, "fuel_spend_month": float, "city_share": float,
                "fuel_price": float, "elec_price": float}
failed_logins = {}   # email -> times of recent failed attempts (slows down password guessing)


def current_user():
    """The signed-in user as a dict, or None."""
    user_id = session.get("user_id")
    if user_id is None:
        return None
    with db() as con:
        row = con.execute("SELECT id, name, email, settings, created_at FROM users WHERE id = ?", (user_id,)).fetchone()
    if row is None:   # account deleted
        session.clear()
        return None
    user = dict(row)
    user["settings"] = json.loads(user["settings"]) if user["settings"] else None
    return user


def hash_password(password):
    try:
        return generate_password_hash(password)                     # scrypt
    except (ValueError, AttributeError):
        return generate_password_hash(password, "pbkdf2:sha256")     # Python built without scrypt


def sign_in(user_id):
    session.clear()
    session["user_id"] = user_id
    session.permanent = True


@app.post("/api/auth/register")
def register():
    body = request.get_json(force=True, silent=True) or {}
    name = str(body.get("name", "")).strip()
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    if not 1 <= len(name) <= 60:
        return jsonify({"error": "Enter your name (up to 60 characters)."}), 400
    if len(email) > 120 or not EMAIL.match(email):
        return jsonify({"error": "Enter a valid email address."}), 400
    if not 8 <= len(password) <= 200:
        return jsonify({"error": "Use a password of at least 8 characters."}), 400
    try:
        with db() as con:
            cur = con.execute("INSERT INTO users (name, email, password_hash) VALUES (?, ?, ?)",
                              (name, email, hash_password(password)))
    except sqlite3.IntegrityError:
        return jsonify({"error": "An account with this email already exists. Sign in instead."}), 409
    sign_in(cur.lastrowid)
    return jsonify({"user": current_user()}), 201


@app.post("/api/auth/login")
def login():
    body = request.get_json(force=True, silent=True) or {}
    email = str(body.get("email", "")).strip().lower()
    password = str(body.get("password", ""))
    now = time.time()
    recent = [t for t in failed_logins.get(email, []) if now - t < 600]
    if len(recent) >= 5:
        return jsonify({"error": "Too many wrong passwords. Wait 10 minutes and try again."}), 429
    with db() as con:
        row = con.execute("SELECT id, password_hash FROM users WHERE email = ?", (email,)).fetchone()
    if row is None or not check_password_hash(row["password_hash"], password):
        failed_logins[email] = recent + [now]
        return jsonify({"error": "The email or password is not correct."}), 401
    failed_logins.pop(email, None)
    sign_in(row["id"])
    return jsonify({"user": current_user()})


@app.post("/api/auth/logout")
def logout():
    session.clear()
    return jsonify({"user": None})


@app.get("/api/auth/me")
def me():
    return jsonify({"user": current_user()})


@app.put("/api/auth/settings")
def save_settings():
    user = current_user()
    if user is None:
        return jsonify({"error": "Sign in first."}), 401
    body = request.get_json(force=True, silent=True) or {}
    settings = {}
    for key, cast in SETTING_KEYS.items():
        if key in body:
            try:
                settings[key] = cast(body[key])
            except (TypeError, ValueError):
                return jsonify({"error": f"{key} has the wrong type"}), 400
    if settings.get("mode") not in (None, "distance", "fuel"):
        return jsonify({"error": "mode must be distance or fuel"}), 400
    with db() as con:
        con.execute("UPDATE users SET settings = ? WHERE id = ?", (json.dumps(settings), user["id"]))
    return jsonify({"settings": settings})


@app.get("/")
def index():
    return send_from_directory(WEB, "index.html")


@app.get("/<path:name>")
def static_files(name):
    return send_from_directory(WEB, name)


@app.get("/api/health")
def health():
    return jsonify({"status": "ok", "model": type(spec_model.named_steps["model"]).__name__,
                    "classifier": type(tier_model.named_steps["model"]).__name__,
                    "cars": int(len(models)), "electric_cars": int(len(evs)), "history": True, "accounts": True})


@app.post("/api/predict")
def predict():
    body = request.get_json(force=True, silent=True) or {}
    try:
        values = {k: cast(body[k]) for k, cast in SPEC_FIELDS.items()}
    except (KeyError, ValueError, TypeError) as err:
        return jsonify({"error": f"Missing or invalid field: {err}",
                        "expected": list(SPEC_FIELDS) + list(OPTIONAL_FIELDS)}), 400
    for k, default in OPTIONAL_FIELDS.items():
        values[k] = "yes" if str(body.get(k, default)).lower() in ("yes", "true", "1") else "no"
    row = pd.DataFrame([values])
    co2 = float(spec_model.predict(row)[0])
    probs = tier_model.predict_proba(row)[0]
    classes = [str(c) for c in tier_model.classes_]
    return jsonify({"co2_g_km": round(co2, 1), "model": type(spec_model.named_steps["model"]).__name__,
                    "group": classes[int(probs.argmax())],
                    "group_probabilities": {c: round(float(p), 4) for c, p in zip(classes, probs)},
                    "classifier": type(tier_model.named_steps["model"]).__name__})


@app.post("/api/estimate")
def api_estimate():
    profile, error = read_profile(request.get_json(force=True, silent=True) or {})
    if error:
        return jsonify({"error": error}), 400
    return jsonify({"profile": profile, "estimate": estimate(profile, factors, models),
                    "recommendations": recommend(profile, factors, models, evs)})


def user_id():
    """Whose history: the signed-in user, or None for estimates saved without signing in."""
    user = current_user()
    return user["id"] if user else None


@app.get("/api/history")
def history_list():
    with db() as con:
        rows = con.execute("SELECT * FROM estimates WHERE user_id IS ? ORDER BY saved_at, id", (user_id(),)).fetchall()
    return jsonify([dict(r) for r in rows])


@app.post("/api/history")
def history_add():
    body = request.get_json(force=True, silent=True) or {}
    profile, error = read_profile(body)
    if error:
        return jsonify({"error": error}), 400
    e = estimate(profile, factors, models)
    note = str(body.get("note", ""))[:200] or None
    with db() as con:
        cur = con.execute(
            "INSERT INTO estimates (user_id, car_id, car, mode, km_month, city_share, fuel_price, total_kg, fuel_cost, note)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (user_id(), profile["car_id"], e["car"], profile["mode"], round(e["km_month"], 1), profile["city_share"],
             profile["fuel_price"], e["total_kg"], e["fuel_cost"], note))
        row = con.execute("SELECT * FROM estimates WHERE id = ?", (cur.lastrowid,)).fetchone()
    return jsonify(dict(row)), 201


@app.delete("/api/history/<int:entry_id>")
def history_delete(entry_id):
    with db() as con:
        deleted = con.execute("DELETE FROM estimates WHERE id = ? AND user_id IS ?", (entry_id, user_id())).rowcount
    return (jsonify({"deleted": entry_id}), 200) if deleted else (jsonify({"error": "No such entry"}), 404)


@app.delete("/api/history")
def history_clear():
    with db() as con:
        n = con.execute("DELETE FROM estimates WHERE user_id IS ?", (user_id(),)).rowcount
    return jsonify({"deleted": n})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 8000))
    url = f"http://127.0.0.1:{port}"
    print("\n  Carbon Footprint Estimation and Recommendation System")
    print(f"  Website running at {url}")
    print(f"  Accounts and saved estimates are kept in {HISTORY_DB}")
    print("  Press Ctrl+C to stop.\n", flush=True)
    if not os.environ.get("NO_BROWSER"):
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    try:
        app.run(host="127.0.0.1", port=port, debug=False)
    except OSError as err:
        sys.exit(f"Port {port} is busy ({err}). Close the other program or run with another port, "
                 f"for example:  PORT=8001 python python/app.py   (Windows PowerShell: $env:PORT=8001; python python/app.py)")
