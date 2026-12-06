"""
Project tests. Run:  python tests/test_api.py

Checks that every part of the project works and gives the same answers:
  1. Flask API: /api/health, /api/predict (CO2 + emission group), /api/estimate
     (distance and fuel-bill modes), /api/history (save, list, delete), and that
     bad input is rejected
  1b. Accounts: create, sign in, wrong password, sign out, settings, each user's own
     history, the limit on wrong passwords, and upgrading an older history database
  2. Python estimator: the demo car (newest BMW X5 xDrive40i, 1000 km a month, 55% city)
  3. Website JavaScript: every script parses, and the estimator, recommendations and both in-browser models
     match Python and scikit-learn (needs Node.js; skipped if Node is not installed)
  4. Java console app: same demo estimate as Python (needs a JDK; skipped if not installed)

The history and account checks use a temporary database, so your own data is not touched.
"""
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "python"))
os.environ["HISTORY_DB"] = str(Path(tempfile.mkdtemp()) / "history_test.db")
results = []


def check(name, ok, detail=""):
    results.append(bool(ok))
    print(f"  [{'PASS' if ok else 'FAIL'}] {name}" + (f" - {detail}" if detail else ""))


def main():
    print("\n1. Flask API")
    import pandas as pd
    import app as server   # trains the models first if they are missing
    from footprint import default_car_id, estimate
    client = server.app.test_client()
    demo_id = default_car_id(server.models)
    expected_kg = estimate({"car_id": demo_id}, server.factors, server.models)["total_kg"]

    r = client.get("/api/health")
    check("GET /api/health", r.status_code == 200 and r.get_json()["status"] == "ok", str(r.get_json()))

    car = {"make": "BMW", "vehicle_class": "COMPACT", "transmission": "AS8", "fuel_type": "Z",
           "engine_l": 2.0, "cylinders": 4, "performance": "no", "awd": "yes"}
    r = client.post("/api/predict", json=car)
    body = r.get_json()
    expected = round(float(server.spec_model.predict(pd.DataFrame([car]))[0]), 1)
    group = str(server.tier_model.predict(pd.DataFrame([car]))[0])
    check("POST /api/predict (CO2 rating)", r.status_code == 200 and body["co2_g_km"] == expected, f"{body['co2_g_km']} g/km")
    check("POST /api/predict (emission group)", body.get("group") == group and
          abs(sum(body["group_probabilities"].values()) - 1) < 0.01, f"{body.get('group')} {body.get('group_probabilities')}")
    r = client.post("/api/predict", json={"make": "BMW"})
    check("POST /api/predict rejects missing fields", r.status_code == 400)

    r = client.post("/api/estimate", json={"car_id": demo_id, "km_month": 1000, "city_share": 55, "fuel_price": 100})
    est = r.get_json() if r.status_code == 200 else {}
    total = est.get("estimate", {}).get("total_kg")
    check("POST /api/estimate", total is not None and abs(total - expected_kg) < 0.1, f"{total} kg CO2 a year")
    kinds = [t["kind"] for t in est.get("recommendations", [])]
    check("Recommendations include an electric car", "ev" in kinds, ", ".join(kinds))
    check("Everyday comparisons", "trees_to_absorb" in est.get("estimate", {}).get("comparisons", {}))

    spend = 8000
    r = client.post("/api/estimate", json={"car_id": demo_id, "mode": "fuel", "fuel_spend_month": spend, "fuel_price": 100})
    e = r.get_json()["estimate"]
    check("Fuel-bill mode spends exactly the bill", abs(e["fuel_cost"] - spend * 12) < 2,
          f"{e['km_month']:.0f} km a month, Rs {e['fuel_cost']:,} a year")
    r = client.post("/api/estimate", json={"car_id": 99999})
    check("POST /api/estimate rejects an unknown car", r.status_code == 400)
    check("GET / serves the website", all(client.get(p).status_code == 200
                                          for p in ("/", "/details.html", "/report.html")))

    r1 = client.post("/api/history", json={"car_id": demo_id, "km_month": 1000, "note": "first"})
    r2 = client.post("/api/history", json={"car_id": demo_id, "km_month": 800})
    listed = client.get("/api/history").get_json()
    check("POST + GET /api/history", r1.status_code == 201 and r2.status_code == 201 and len(listed) == 2
          and abs(listed[0]["total_kg"] - expected_kg) < 0.1, f"{len(listed)} saved")
    d = client.delete(f"/api/history/{r1.get_json()['id']}")
    check("DELETE /api/history/<id>", d.status_code == 200 and len(client.get("/api/history").get_json()) == 1)
    check("DELETE an unknown entry gives 404", client.delete("/api/history/99999").status_code == 404)
    client.delete("/api/history")
    check("DELETE /api/history clears all", client.get("/api/history").get_json() == [])

    print("\n1b. Accounts")
    import sqlite3
    guest = server.app.test_client()          # a second browser, never signed in
    guest.post("/api/history", json={"car_id": demo_id, "note": "guest"})
    r = client.post("/api/auth/register", json={"name": "Asha Rao", "email": "Asha@Example.com", "password": "short"})
    check("Register rejects a short password", r.status_code == 400, r.get_json().get("error", ""))
    r = client.post("/api/auth/register", json={"name": "Asha Rao", "email": "not-an-email", "password": "long enough"})
    check("Register rejects a bad email", r.status_code == 400)
    r = client.post("/api/auth/register", json={"name": "Asha Rao", "email": "Asha@Example.com", "password": "green-cars-2026"})
    user = (r.get_json() or {}).get("user") or {}
    check("Register creates the account and signs in", r.status_code == 201 and user.get("email") == "asha@example.com",
          str(user.get("email")))
    with sqlite3.connect(os.environ["HISTORY_DB"]) as con:
        stored = con.execute("SELECT password_hash FROM users WHERE email = ?", ("asha@example.com",)).fetchone()[0]
    check("The password is stored only as a hash", "green-cars-2026" not in stored and stored.split(":")[0] in ("scrypt", "pbkdf2"),
          stored.split("$")[0])
    r = client.post("/api/auth/register", json={"name": "Someone", "email": "asha@example.com", "password": "another-pass"})
    check("Register refuses an email that is taken", r.status_code == 409)
    check("GET /api/auth/me shows who is signed in", client.get("/api/auth/me").get_json()["user"]["name"] == "Asha Rao")

    client.post("/api/history", json={"car_id": demo_id, "km_month": 900, "note": "mine"})
    mine = client.get("/api/history").get_json()
    theirs = guest.get("/api/history").get_json()
    check("Each user sees only their own history", [x["note"] for x in mine] == ["mine"] and
          [x["note"] for x in theirs] == ["guest"], f"{len(mine)} mine, {len(theirs)} guest")
    other = guest.delete(f"/api/history/{mine[0]['id']}")
    check("Nobody else can delete your saved estimates", other.status_code == 404 and len(client.get("/api/history").get_json()) == 1)

    r = client.put("/api/auth/settings", json={"car_id": demo_id, "km_month": 1500, "fuel_price": 105, "mode": "distance"})
    me = client.get("/api/auth/me").get_json()["user"]
    check("Settings are kept in the account", r.status_code == 200 and me["settings"]["fuel_price"] == 105
          and me["settings"]["km_month"] == 1500)
    check("Settings refuse a wrong value", client.put("/api/auth/settings", json={"mode": "flying"}).status_code == 400)
    check("Settings need a signed-in user", guest.put("/api/auth/settings", json={"km_month": 900}).status_code == 401)

    client.post("/api/auth/logout")
    check("Sign out", client.get("/api/auth/me").get_json()["user"] is None and
          [x["note"] for x in client.get("/api/history").get_json()] == ["guest"])
    r = client.post("/api/auth/login", json={"email": "asha@example.com", "password": "wrong-password"})
    check("Sign in refuses a wrong password", r.status_code == 401)
    r = client.post("/api/auth/login", json={"email": "ASHA@example.com ", "password": "green-cars-2026"})
    check("Sign in works (email in any case)", r.status_code == 200 and
          [x["note"] for x in client.get("/api/history").get_json()] == ["mine"])
    codes = [guest.post("/api/auth/login", json={"email": "nobody@example.com", "password": "guess-%d" % i}).status_code
             for i in range(6)]
    check("Too many wrong passwords are blocked for a while", codes[:5] == [401] * 5 and codes[5] == 429, str(codes))
    client.post("/api/auth/logout")
    guest.delete("/api/history")

    old_db = Path(tempfile.mkdtemp()) / "old_history.db"
    with sqlite3.connect(old_db) as con:   # a history database from the previous version (no accounts)
        con.execute("CREATE TABLE estimates (id INTEGER PRIMARY KEY AUTOINCREMENT, saved_at TEXT, car_id INTEGER NOT NULL,"
                    " car TEXT NOT NULL, mode TEXT NOT NULL, km_month REAL NOT NULL, city_share REAL NOT NULL,"
                    " fuel_price REAL NOT NULL, total_kg REAL NOT NULL, fuel_cost REAL NOT NULL, note TEXT)")
        con.execute("INSERT INTO estimates (car_id, car, mode, km_month, city_share, fuel_price, total_kg, fuel_cost)"
                    " VALUES (1, 'old car', 'distance', 1000, 55, 100, 2000, 90000)")
    new_db, server.HISTORY_DB = server.HISTORY_DB, old_db
    server.init_history()
    with sqlite3.connect(old_db) as con:
        cols = [row[1] for row in con.execute("PRAGMA table_info(estimates)")]
        kept = con.execute("SELECT COUNT(*) FROM estimates").fetchone()[0]
    server.HISTORY_DB = new_db
    check("An older history database is upgraded and kept", "user_id" in cols and kept == 1)

    print("\n2. Python estimator")
    car_row = server.models.loc[server.models["id"] == demo_id].iloc[0]
    check("Demo estimate", 1000 < expected_kg < 5000,
          f"{car_row['make']} {car_row['model']} ({car_row['years']}): {expected_kg} kg CO2 a year")

    print("\n3. Website JavaScript")
    if shutil.which("node"):
        bad = [f for f in sorted((ROOT / "web").glob("*.js")) if f.name not in ("data.js", "model.js")
               and subprocess.run(["node", "--check", str(f)], capture_output=True).returncode != 0]
        check("Website scripts have no syntax errors", not bad, ", ".join(f.name for f in bad) or "all scripts")
        r = subprocess.run(["node", str(ROOT / "tests" / "check_consistency.js")], capture_output=True, text=True)
        check("Estimator and in-browser models match Python", r.returncode == 0,
              r.stdout.strip().splitlines()[-1] if r.stdout.strip() else r.stderr.strip())
    else:
        print("  [SKIP] Node.js is not installed")

    print("\n4. Java console app")
    if shutil.which("javac") and shutil.which("java"):
        out_dir = ROOT / "java" / "out"
        c = subprocess.run(["javac", "-d", str(out_dir), str(ROOT / "java" / "CarbonFootprintApp.java")],
                           capture_output=True, text=True)
        if c.returncode != 0:
            check("Java compiles", False, c.stderr.strip()[:300])
        else:
            r = subprocess.run(["java", "-cp", str(out_dir), "CarbonFootprintApp", "--demo"],
                               capture_output=True, text=True, cwd=ROOT)
            m = re.search(r"TOTAL\s+([\d.]+) kg", r.stdout)
            java_total = float(m.group(1)) if m else None
            check("Java demo estimate equals Python", java_total is not None and abs(java_total - expected_kg) < 0.1,
                  f"{java_total} kg CO2 a year")
    else:
        print("  [SKIP] Java (JDK) is not installed")

    passed = sum(results)
    print(f"\n{passed} of {len(results)} checks passed.")
    sys.exit(0 if passed == len(results) else 1)


if __name__ == "__main__":
    main()
