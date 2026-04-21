from __future__ import annotations

import hashlib
import os
import secrets
from datetime import datetime, timedelta, timezone
from typing import Any

from flask import Flask, abort, flash, redirect, render_template, request, session, url_for

from blockchain import BlockInput, compute_block_hash, utc_now_iso
from db import db, ensure_candidate, init_db, seed_demo_data
from emailer import send_otp_email, smtp_configured
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from smser import send_otp_sms, sms_configured


def _hash_otp(code: str) -> str:
    return hashlib.sha256(code.encode("utf-8")).hexdigest()


def _utc_parse(s: str) -> datetime:
    # Stored as ISO with trailing Z.
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s)


def create_app() -> Flask:
    app = Flask(__name__)
    app.secret_key = os.environ.get("EVOTE_SECRET_KEY") or secrets.token_hex(32)
    app.config["DEV_SHOW_OTP"] = os.environ.get("EVOTE_DEV_SHOW_OTP", "1") == "1"
    app.config["OTP_EMAIL_ENABLED"] = smtp_configured()
    app.config["OTP_SMS_ENABLED"] = sms_configured()
    # Voting links: one-time use, short TTL (default 60s).
    app.config["LINK_TOKEN_MAX_AGE_SECONDS"] = int(os.environ.get("EVOTE_LINK_MAX_AGE_SECONDS", "60"))

    init_db()
    seed_demo_data()
    ensure_candidate(name="Vivek", symbol="Thumb up")

    serializer = URLSafeTimedSerializer(app.secret_key, salt="evote-vote-link")

    @app.get("/")
    def index():
        if session.get("user_id"):
            return redirect(url_for("dashboard"))
        return redirect(url_for("login"))

    @app.get("/login")
    def login():
        return render_template("login.html")

    @app.post("/login")
    def login_post():
        username = (request.form.get("username") or "").strip()
        email = (request.form.get("email") or "").strip().lower()
        phone = (request.form.get("phone") or "").strip()
        next_url = (request.args.get("next") or "").strip()
        if next_url:
            session["next_after_login"] = next_url

        if not username:
            flash("Enter username.", "error")
            return redirect(url_for("login", next=next_url) if next_url else url_for("login"))
        if not email:
            flash("Enter email.", "error")
            return redirect(url_for("login", next=next_url) if next_url else url_for("login"))
        if not phone:
            flash("Enter phone number.", "error")
            return redirect(url_for("login", next=next_url) if next_url else url_for("login"))

        code = f"{secrets.randbelow(1_000_000):06d}"
        expires_at = datetime.now(timezone.utc) + timedelta(minutes=5)

        with db() as con:
            # Upsert user by email (email + phone are both required).
            user = con.execute("SELECT * FROM users WHERE email = ?", (email,)).fetchone()
            if user:
                # Prevent reusing same phone for different email.
                phone_owner = con.execute("SELECT id,email FROM users WHERE phone = ?", (phone,)).fetchone()
                if phone_owner and int(phone_owner["id"]) != int(user["id"]):
                    flash("This phone number is already used by another account.", "error")
                    return redirect(url_for("login", next=next_url) if next_url else url_for("login"))
                con.execute(
                    "UPDATE users SET username = ?, phone = ? WHERE id = ?",
                    (username, phone, int(user["id"])),
                )
                user_id = int(user["id"])
            else:
                # Prevent phone collision.
                phone_owner = con.execute("SELECT id FROM users WHERE phone = ?", (phone,)).fetchone()
                if phone_owner:
                    flash("This phone number is already used by another account.", "error")
                    return redirect(url_for("login", next=next_url) if next_url else url_for("login"))
                con.execute(
                    "INSERT INTO users(email,phone,username) VALUES (?,?,?)",
                    (email, phone, username),
                )
                user_id = int(con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])

            if not user_id:
                abort(500)

            con.execute(
                "INSERT INTO otps(email,phone,code_hash,expires_at) VALUES (?,?,?,?)",
                (
                    email,
                    phone,
                    _hash_otp(code),
                    expires_at.isoformat(timespec="seconds").replace("+00:00", "Z"),
                ),
            )

        # Send OTP if providers are configured, otherwise show in dev mode.
        if email and app.config["OTP_EMAIL_ENABLED"]:
            try:
                send_otp_email(to_email=email, otp=code)
            except Exception:
                # Fall back to showing OTP if SMTP fails.
                app.config["DEV_SHOW_OTP"] = True
        if phone and app.config["OTP_SMS_ENABLED"]:
            try:
                send_otp_sms(to_phone=phone, otp=code)
            except Exception:
                # Fall back to showing OTP if SMS fails.
                app.config["DEV_SHOW_OTP"] = True

        session["pending_login"] = {"email": email, "phone": phone}
        session["dev_last_otp"] = code if app.config["DEV_SHOW_OTP"] else None
        return redirect(url_for("otp"))

    @app.get("/otp")
    def otp():
        pending = session.get("pending_login")
        if not pending:
            return redirect(url_for("login"))
        return render_template("otp.html", pending=pending, dev_otp=session.get("dev_last_otp"))

    @app.post("/otp")
    def otp_post():
        pending = session.get("pending_login")
        if not pending:
            return redirect(url_for("login"))

        code = (request.form.get("code") or "").strip()
        if len(code) != 6 or not code.isdigit():
            flash("Enter the 6-digit OTP.", "error")
            return redirect(url_for("otp"))

        email = (pending.get("email") or "").strip().lower()
        phone = (pending.get("phone") or "").strip()

        with db() as con:
            otp_row = con.execute(
                """
                SELECT *
                FROM otps
                WHERE consumed_at IS NULL
                  AND code_hash = ?
                  AND COALESCE(email,'') = ?
                  AND COALESCE(phone,'') = ?
                ORDER BY id DESC
                LIMIT 1
                """,
                (_hash_otp(code), email, phone),
            ).fetchone()

            if not otp_row:
                flash("Invalid OTP.", "error")
                return redirect(url_for("otp"))

            if _utc_parse(str(otp_row["expires_at"])) < datetime.now(timezone.utc):
                flash("OTP expired. Please request a new one.", "error")
                return redirect(url_for("login"))

            con.execute(
                "UPDATE otps SET consumed_at = ? WHERE id = ?",
                (utc_now_iso(), int(otp_row["id"])),
            )

            if email:
                user = con.execute("SELECT id,email,phone FROM users WHERE email = ?", (email,)).fetchone()
            else:
                user = con.execute("SELECT id,email,phone FROM users WHERE phone = ?", (phone,)).fetchone()

            if not user:
                abort(500)

        session.pop("pending_login", None)
        session.pop("dev_last_otp", None)
        session["user_id"] = int(user["id"])
        next_url = session.pop("next_after_login", None)
        return redirect(next_url or url_for("dashboard"))

    @app.post("/logout")
    def logout():
        session.clear()
        return redirect(url_for("login"))

    def require_user() -> int:
        user_id = session.get("user_id")
        if not user_id:
            abort(401)
        return int(user_id)

    @app.get("/dashboard")
    def dashboard():
        user_id = require_user()
        with db() as con:
            election = con.execute(
                "SELECT * FROM elections WHERE is_active = 1 ORDER BY id DESC LIMIT 1"
            ).fetchone()
            if not election:
                abort(500)

            vote = con.execute(
                """
                SELECT v.*, c.name AS candidate_name, c.symbol AS candidate_symbol
                FROM votes v
                JOIN candidates c ON c.id = v.candidate_id
                WHERE v.election_id = ? AND v.user_id = ?
                """,
                (int(election["id"]), user_id),
            ).fetchone()

            universities = con.execute(
                "SELECT * FROM universities WHERE election_id = ? ORDER BY name",
                (int(election["id"]),),
            ).fetchall()

        return render_template(
            "dashboard.html",
            election=election,
            vote=vote,
            universities=universities,
        )

    @app.get("/college/<int:college_id>/link")
    def college_link(college_id: int):
        user_id = require_user()
        with db() as con:
            college = con.execute("SELECT * FROM colleges WHERE id = ?", (college_id,)).fetchone()
            if not college:
                abort(404)
            uni = con.execute("SELECT * FROM universities WHERE id = ?", (int(college["university_id"]),)).fetchone()
            if not uni:
                abort(404)
            election = con.execute("SELECT * FROM elections WHERE id = ?", (int(uni["election_id"]),)).fetchone()
            if not election or int(election["is_active"]) != 1:
                abort(404)
            user = con.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
            if not user or not str(user["username"] or "").strip():
                abort(400)

            username = str(user["username"]).strip()
            token = serializer.dumps({"u": username, "c": int(college_id), "uid": int(user_id)})
            con.execute(
                """
                INSERT OR IGNORE INTO vote_links(user_id,college_id,username,token)
                VALUES (?,?,?,?)
                """,
                (user_id, int(college_id), username, token),
            )

        link_url = url_for("vote_link_open", username=username, college_id=int(college_id), token=token, _external=True)
        return render_template("link.html", election=election, university=uni, college=college, username=username, link_url=link_url)

    @app.get("/l/<username>/<int:college_id>")
    def vote_link_open(username: str, college_id: int):
        token = (request.args.get("token") or "").strip()
        if not token:
            abort(400)

        try:
            data = serializer.loads(token, max_age=app.config["LINK_TOKEN_MAX_AGE_SECONDS"])
        except SignatureExpired:
            flash("Voting link expired (valid only 1 minute). Generate a new link.", "error")
            return redirect(url_for("login"))
        except BadSignature:
            abort(400)

        if str(data.get("u")) != username or int(data.get("c")) != int(college_id):
            abort(400)

        with db() as con:
            link = con.execute("SELECT * FROM vote_links WHERE token = ?", (token,)).fetchone()
            if not link:
                abort(400)
            # Mark link as opened once (optional).
            con.execute(
                "UPDATE vote_links SET first_opened_at = COALESCE(first_opened_at, ?) WHERE token = ?",
                (utc_now_iso(), token),
            )
            if link["consumed_at"] is not None:
                flash("Voting link already used. Generate a new link.", "error")
                return redirect(url_for("dashboard") if session.get("user_id") else url_for("login"))

        # If not logged in, force login then bounce back here.
        if not session.get("user_id"):
            return redirect(url_for("login", next=request.full_path))

        # Consume link atomically right before opening voting page.
        with db() as con:
            con.execute(
                "UPDATE vote_links SET consumed_at = ? WHERE token = ? AND consumed_at IS NULL",
                (utc_now_iso(), token),
            )
            changed = con.execute("SELECT changes() AS n").fetchone()
            if not changed or int(changed["n"]) != 1:
                flash("Voting link already used. Generate a new link.", "error")
                return redirect(url_for("dashboard"))

        return redirect(url_for("vote", college_id=int(college_id)))

    @app.get("/university/<int:university_id>")
    def university(university_id: int):
        require_user()
        with db() as con:
            uni = con.execute("SELECT * FROM universities WHERE id = ?", (university_id,)).fetchone()
            if not uni:
                abort(404)
            election = con.execute("SELECT * FROM elections WHERE id = ?", (int(uni["election_id"]),)).fetchone()
            if not election or int(election["is_active"]) != 1:
                abort(404)

            colleges = con.execute(
                "SELECT * FROM colleges WHERE university_id = ? ORDER BY name",
                (university_id,),
            ).fetchall()
        return render_template("university.html", election=election, university=uni, colleges=colleges)

    @app.get("/vote/<int:college_id>")
    def vote(college_id: int):
        user_id = require_user()
        with db() as con:
            college = con.execute("SELECT * FROM colleges WHERE id = ?", (college_id,)).fetchone()
            if not college:
                abort(404)
            uni = con.execute(
                "SELECT * FROM universities WHERE id = ?", (int(college["university_id"]),)
            ).fetchone()
            if not uni:
                abort(404)
            election = con.execute("SELECT * FROM elections WHERE id = ?", (int(uni["election_id"]),)).fetchone()
            if not election or int(election["is_active"]) != 1:
                abort(404)

            already = con.execute(
                "SELECT 1 FROM votes WHERE election_id = ? AND user_id = ?",
                (int(election["id"]), user_id),
            ).fetchone()
            candidates = con.execute(
                "SELECT * FROM candidates WHERE election_id = ? ORDER BY id",
                (int(election["id"]),),
            ).fetchall()

        return render_template(
            "vote.html",
            election=election,
            university=uni,
            college=college,
            candidates=candidates,
            already_voted=bool(already),
        )

    def _append_block(con, payload: dict[str, Any]) -> dict[str, Any]:
        last = con.execute("SELECT * FROM blocks ORDER BY idx DESC LIMIT 1").fetchone()
        if last:
            idx = int(last["idx"]) + 1
            prev_hash = str(last["hash"])
        else:
            idx = 0
            prev_hash = "0" * 64

        created_at = utc_now_iso()
        block_hash = compute_block_hash(
            BlockInput(idx=idx, prev_hash=prev_hash, payload=payload, created_at=created_at)
        )
        con.execute(
            "INSERT INTO blocks(idx,prev_hash,hash,payload_json,created_at) VALUES (?,?,?,?,?)",
            (idx, prev_hash, block_hash, __import__("json").dumps(payload, separators=(",", ":"), sort_keys=True), created_at),
        )
        return {"idx": idx, "prev_hash": prev_hash, "hash": block_hash, "created_at": created_at, "payload": payload}

    @app.post("/vote/<int:college_id>")
    def vote_post(college_id: int):
        user_id = require_user()
        candidate_id = request.form.get("candidate_id")
        if not candidate_id or not str(candidate_id).isdigit():
            flash("Please select a candidate.", "error")
            return redirect(url_for("vote", college_id=college_id))

        with db() as con:
            college = con.execute("SELECT * FROM colleges WHERE id = ?", (college_id,)).fetchone()
            if not college:
                abort(404)
            uni = con.execute(
                "SELECT * FROM universities WHERE id = ?", (int(college["university_id"]),)
            ).fetchone()
            if not uni:
                abort(404)
            election = con.execute("SELECT * FROM elections WHERE id = ?", (int(uni["election_id"]),)).fetchone()
            if not election or int(election["is_active"]) != 1:
                abort(404)

            already = con.execute(
                "SELECT 1 FROM votes WHERE election_id = ? AND user_id = ?",
                (int(election["id"]), user_id),
            ).fetchone()
            if already:
                flash("You already voted in this election.", "error")
                return redirect(url_for("dashboard"))

            candidate = con.execute(
                "SELECT * FROM candidates WHERE id = ? AND election_id = ?",
                (int(candidate_id), int(election["id"])),
            ).fetchone()
            if not candidate:
                flash("Invalid candidate.", "error")
                return redirect(url_for("vote", college_id=college_id))

            con.execute(
                """
                INSERT INTO votes(election_id,university_id,college_id,user_id,candidate_id)
                VALUES (?,?,?,?,?)
                """,
                (int(election["id"]), int(uni["id"]), int(college["id"]), user_id, int(candidate["id"])),
            )
            vote_id = int(con.execute("SELECT last_insert_rowid() AS id").fetchone()["id"])

            payload = {
                "type": "vote",
                "vote_id": vote_id,
                "election_id": int(election["id"]),
                "university_id": int(uni["id"]),
                "college_id": int(college["id"]),
                "user_id": user_id,
                "candidate_id": int(candidate["id"]),
                "candidate_name": str(candidate["name"]),
                "candidate_symbol": str(candidate["symbol"]),
            }
            _append_block(con, payload)

        flash("Vote submitted and recorded on the blockchain ledger.", "success")
        return redirect(url_for("dashboard"))

    @app.get("/chain")
    def chain():
        require_user()
        with db() as con:
            blocks = con.execute("SELECT * FROM blocks ORDER BY idx ASC").fetchall()

        # Verify chain integrity on read.
        verified: list[dict[str, Any]] = []
        prev_hash = "0" * 64
        ok = True
        for b in blocks:
            payload_json = str(b["payload_json"])
            payload = __import__("json").loads(payload_json)
            expected = compute_block_hash(
                BlockInput(
                    idx=int(b["idx"]),
                    prev_hash=str(b["prev_hash"]),
                    payload=payload,
                    created_at=str(b["created_at"]),
                )
            )
            this_ok = (str(b["prev_hash"]) == prev_hash) and (str(b["hash"]) == expected)
            ok = ok and this_ok
            verified.append(
                {
                    "idx": int(b["idx"]),
                    "prev_hash": str(b["prev_hash"]),
                    "hash": str(b["hash"]),
                    "created_at": str(b["created_at"]),
                    "payload": payload,
                    "ok": this_ok,
                }
            )
            prev_hash = str(b["hash"])

        return render_template("chain.html", blocks=verified, chain_ok=ok)

    return app


if __name__ == "__main__":
    app = create_app()
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "5000")), debug=True)
