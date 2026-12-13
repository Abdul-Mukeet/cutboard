"""
Cutboard — a video editor that runs in the browser.
CS50x Final Project by Abdul Mukeet.

Flask serves the pages and a small JSON API. The editor itself is JavaScript
(static/js). Exports are rendered by ffmpeg in a background thread (render.py).
"""

import json
import os
import re
import secrets
import shutil
import sqlite3
import threading
import uuid

from flask import (Flask, abort, flash, g, jsonify, redirect, render_template,
                   request, send_file, send_from_directory, session, url_for)
from werkzeug.security import check_password_hash, generate_password_hash
from werkzeug.utils import secure_filename

import media
import render
from helpers import apology, format_time, login_required

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.environ.get("CUTBOARD_DATA", os.path.join(BASE_DIR, "data"))
DATABASE = os.path.join(DATA_DIR, "cutboard.db")
MEDIA_DIR = os.path.join(DATA_DIR, "media")
THUMB_DIR = os.path.join(DATA_DIR, "thumbs")
EXPORT_DIR = os.path.join(DATA_DIR, "exports")
JOBS_DIR = os.path.join(DATA_DIR, "jobs")
SCHEMA = os.path.join(BASE_DIR, "schema.sql")

USERNAME_RE = re.compile(r"^[A-Za-z0-9_.-]{3,30}$")
MAX_PROJECT_NAME = 60

# Only one ffmpeg export runs at a time, so a normal PC isn't overloaded
EXPORT_SLOT = threading.Semaphore(1)


def setup_storage():
    """Create folders, the database tables and a secret key on first run."""
    for folder in (DATA_DIR, MEDIA_DIR, THUMB_DIR, EXPORT_DIR, JOBS_DIR):
        os.makedirs(folder, exist_ok=True)
    conn = sqlite3.connect(DATABASE)
    with open(SCHEMA, encoding="utf-8") as fh:
        conn.executescript(fh.read())
    conn.execute("PRAGMA journal_mode = WAL")   # lets the export thread write while pages read
    # Exports that were running when the server stopped will never finish
    conn.execute("UPDATE exports SET status = 'failed', error = 'The server restarted during this export.' "
                 "WHERE status IN ('queued', 'running')")
    conn.commit()
    conn.close()
    for leftover in os.listdir(JOBS_DIR):
        shutil.rmtree(os.path.join(JOBS_DIR, leftover), ignore_errors=True)

    key_file = os.path.join(DATA_DIR, "secret_key")
    if not os.path.exists(key_file):
        with open(key_file, "w") as fh:
            fh.write(secrets.token_hex(32))
    with open(key_file) as fh:
        return fh.read().strip()


app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY") or setup_storage()
app.config["MAX_CONTENT_LENGTH"] = 1024 * 1024 * 1024   # 1 GB uploads
# Own cookie name, so other Flask apps on localhost don't log you out
app.config["SESSION_COOKIE_NAME"] = "cutboard_session"
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.jinja_env.filters["time"] = format_time
if os.environ.get("SECRET_KEY"):
    setup_storage()


# ---------------------------------------------------------------- database

def connect():
    conn = sqlite3.connect(DATABASE, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def get_db():
    if "db" not in g:
        g.db = connect()
    return g.db


@app.teardown_appcontext
def close_db(exception):
    db = g.pop("db", None)
    if db is not None:
        db.close()


# ---------------------------------------------------------------- security

def csrf_token():
    """A random token per session; every form and API call must send it back."""
    if "csrf" not in session:
        session["csrf"] = secrets.token_hex(16)
    return session["csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def check_csrf():
    """Block requests from other websites that try to act as the logged-in user."""
    if request.method in ("POST", "PUT", "DELETE"):
        sent = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
        if not sent or not secrets.compare_digest(sent, session.get("csrf", "")):
            if request.path.startswith("/api/"):
                return jsonify(error="Your session expired. Reload the page."), 400
            return apology("your session expired, please try again", 400)


@app.before_request
def load_user():
    """Log out sessions whose user no longer exists and keep the username current."""
    user_id = session.get("user_id")
    if user_id is None:
        return
    user = get_db().execute("SELECT username FROM users WHERE id = ?", (user_id,)).fetchone()
    if user is None:
        session.pop("user_id", None)
        session.pop("username", None)
    else:
        session["username"] = user["username"]


@app.errorhandler(404)
def not_found(error):
    if request.path.startswith("/api/"):
        return jsonify(error="Not found."), 404
    return apology("page not found", 404)


@app.errorhandler(413)
def too_large(error):
    if request.path.startswith("/api/"):
        return jsonify(error="That file is too large (max 1 GB)."), 413
    return apology("that file is too large", 413)


# ---------------------------------------------------------------- helpers

def owned_project(project_id):
    project = get_db().execute(
        "SELECT * FROM projects WHERE id = ? AND user_id = ?", (project_id, session["user_id"])
    ).fetchone()
    if project is None:
        abort(404)
    return project


def user_assets(user_id):
    """{asset id: row} for one user."""
    rows = get_db().execute("SELECT * FROM assets WHERE user_id = ? ORDER BY created_at DESC, id DESC",
                            (user_id,)).fetchall()
    return {row["id"]: row for row in rows}


def asset_json(asset):
    """The information the editor needs about one media file."""
    return {
        "id": asset["id"],
        "kind": asset["kind"],
        "name": asset["original_name"],
        "url": url_for("media_file", filename=asset["filename"]),
        "thumb": url_for("thumb_file", filename=asset["thumb"]) if asset["thumb"] else None,
        "waveform": url_for("thumb_file", filename=asset["waveform"]) if asset["waveform"] else None,
        "duration": asset["duration"],
        "width": asset["width"],
        "height": asset["height"],
        "hasAudio": bool(asset["has_audio"]),
    }


def export_json(row):
    return {
        "id": row["id"],
        "status": row["status"],
        "progress": row["progress"],
        "duration": row["duration"],
        "error": row["error"],
        "createdAt": row["created_at"],
        "download": url_for("download_export", export_id=row["id"]) if row["status"] == "done" else None,
    }


def remove_file(folder, name):
    if name:
        path = os.path.join(folder, name)
        if os.path.exists(path):
            os.remove(path)


def project_summary(project, assets):
    """Clip count, length and a cover picture for the projects page."""
    try:
        clips = json.loads(project["timeline"]).get("clips", [])
    except (ValueError, AttributeError):
        clips = []
    duration = max((c.get("start", 0) + c.get("dur", 0) for c in clips), default=0)
    cover = None
    for clip in sorted(clips, key=lambda c: (c.get("track") != "V1", c.get("start", 0))):
        asset = assets.get(clip.get("assetId"))
        if asset is not None and asset["thumb"]:
            cover = url_for("thumb_file", filename=asset["thumb"])
            break
    return {"clips": len(clips), "duration": duration, "cover": cover}


# ---------------------------------------------------------------- accounts

@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "GET":
        return render_template("register.html")

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    confirmation = request.form.get("confirmation", "")
    error = None
    if not USERNAME_RE.match(username):
        error = "Usernames are 3–30 characters: letters, numbers, dot, dash or underscore."
    elif len(password) < 8:
        error = "Passwords must be at least 8 characters."
    elif password != confirmation:
        error = "Passwords do not match."
    else:
        db = get_db()
        try:
            cursor = db.execute("INSERT INTO users (username, hash) VALUES (?, ?)",
                                (username, generate_password_hash(password)))
            db.commit()
        except sqlite3.IntegrityError:
            error = "That username is already taken."
    if error:
        flash(error, "danger")
        return render_template("register.html", username=username), 400

    session.clear()
    session["user_id"] = cursor.lastrowid
    session["username"] = username
    flash("Welcome to Cutboard! Create your first project.", "success")
    return redirect(url_for("projects"))


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "GET":
        session.pop("user_id", None)
        return render_template("login.html")

    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    user = get_db().execute("SELECT * FROM users WHERE username = ?", (username,)).fetchone()
    if user is None or not check_password_hash(user["hash"], password):
        flash("Invalid username or password.", "danger")
        return render_template("login.html", username=username), 403
    session.clear()
    session["user_id"] = user["id"]
    session["username"] = user["username"]
    return redirect(url_for("projects"))


@app.route("/logout")
def logout():
    session.clear()
    flash("You have been logged out.", "info")
    return redirect(url_for("login"))


# ---------------------------------------------------------------- projects

@app.route("/")
@login_required
def projects():
    db = get_db()
    assets = user_assets(session["user_id"])
    rows = db.execute("SELECT * FROM projects WHERE user_id = ? ORDER BY updated_at DESC, id DESC",
                      (session["user_id"],)).fetchall()
    items = [{"project": row, **project_summary(row, assets)} for row in rows]
    return render_template("projects.html", items=items, asset_count=len(assets),
                           tools_ok=media.tools_available())


@app.route("/projects", methods=["POST"])
@login_required
def create_project():
    name = request.form.get("name", "").strip() or "Untitled project"
    if len(name) > MAX_PROJECT_NAME:
        flash(f"Project names can be at most {MAX_PROJECT_NAME} characters.", "danger")
        return redirect(url_for("projects"))
    db = get_db()
    cursor = db.execute("INSERT INTO projects (user_id, name) VALUES (?, ?)", (session["user_id"], name))
    db.commit()
    return redirect(url_for("editor", project_id=cursor.lastrowid))


@app.route("/project/<int:project_id>/rename", methods=["POST"])
@login_required
def rename_project(project_id):
    owned_project(project_id)
    name = request.form.get("name", "").strip()
    if not name or len(name) > MAX_PROJECT_NAME:
        flash(f"Project names must be 1–{MAX_PROJECT_NAME} characters.", "danger")
    else:
        db = get_db()
        db.execute("UPDATE projects SET name = ? WHERE id = ?", (name, project_id))
        db.commit()
        flash("Project renamed.", "success")
    return redirect(request.form.get("next") == "editor" and url_for("editor", project_id=project_id)
                    or url_for("projects"))


@app.route("/project/<int:project_id>/delete", methods=["POST"])
@login_required
def delete_project(project_id):
    project = owned_project(project_id)
    db = get_db()
    running = db.execute("SELECT 1 FROM exports WHERE project_id = ? AND status IN ('queued', 'running')",
                         (project_id,)).fetchone()
    if running:
        flash("Wait for the export to finish before deleting this project.", "warning")
        return redirect(url_for("projects"))
    files = [row["filename"] for row in db.execute(
        "SELECT filename FROM exports WHERE project_id = ?", (project_id,))]
    db.execute("DELETE FROM projects WHERE id = ?", (project_id,))
    db.commit()
    for name in files:
        remove_file(EXPORT_DIR, name)
    flash(f"Deleted “{project['name']}”. Your media library was kept.", "success")
    return redirect(url_for("projects"))


@app.route("/project/<int:project_id>")
@login_required
def editor(project_id):
    project = owned_project(project_id)
    assets = user_assets(session["user_id"])
    data = {
        "project": {"id": project["id"], "name": project["name"], "timeline": json.loads(project["timeline"])},
        "assets": [asset_json(a) for a in assets.values()],
        "fontUrl": url_for("font_file") if media.find_font() else None,
        "urls": {
            "save": url_for("save_project", project_id=project_id),
            "export": url_for("start_export", project_id=project_id),
            "exports": url_for("list_exports", project_id=project_id),
            "upload": url_for("upload_asset"),
        },
        "toolsOk": media.tools_available(),
    }
    return render_template("editor.html", project=project, data=data)


@app.route("/api/project/<int:project_id>", methods=["PUT"])
@login_required
def save_project(project_id):
    """Autosave: the editor sends the whole timeline as JSON."""
    owned_project(project_id)
    payload = request.get_json(silent=True) or {}
    try:
        timeline = render.normalize_timeline(payload.get("timeline"), user_assets(session["user_id"]))
    except ValueError as error:
        return jsonify(error=str(error)), 400
    db = get_db()
    db.execute("UPDATE projects SET timeline = ?, updated_at = CURRENT_TIMESTAMP WHERE id = ?",
               (json.dumps(timeline), project_id))
    db.commit()
    return jsonify(ok=True, timeline=timeline)


# ---------------------------------------------------------------- media library

@app.route("/api/assets", methods=["POST"])
@login_required
def upload_asset():
    """Upload a video, audio or image file, check it with ffprobe and make previews."""
    if not media.tools_available():
        return jsonify(error="ffmpeg is not installed on the server."), 503
    file = request.files.get("file")
    if file is None or not file.filename:
        return jsonify(error="Choose a file to upload."), 400

    original_name = os.path.basename(file.filename)[:120]
    safe = secure_filename(file.filename)
    extension = safe.rsplit(".", 1)[-1].lower() if "." in safe else ""
    kind = media.kind_for_extension(extension)
    if kind is None:
        return jsonify(error="Use a video (mp4, mov, webm, m4v), audio (mp3, wav, m4a, aac, ogg) "
                             "or image (jpg, png, webp) file."), 400

    stem = uuid.uuid4().hex
    filename = f"{stem}.{extension}"
    path = os.path.join(MEDIA_DIR, filename)
    file.save(path)
    thumb = waveform = None
    try:
        info = media.probe(path)
        media.check_kind(info, kind)
        if kind == "video" and not media.browser_playable(info):
            # e.g. HEVC from a phone: convert once so the browser can preview it
            converted = f"{stem}.mp4" if extension != "mp4" else f"{stem}_h264.mp4"
            media.transcode_for_browser(path, os.path.join(MEDIA_DIR, converted))
            os.remove(path)
            filename, path = converted, os.path.join(MEDIA_DIR, converted)
            info = media.probe(path)
        try:
            if kind in ("video", "image"):
                thumb = f"{stem}.jpg"
                media.make_thumbnail(path, kind, info, os.path.join(THUMB_DIR, thumb))
            else:
                waveform = f"{stem}.png"
                media.make_waveform(path, os.path.join(THUMB_DIR, waveform))
        except media.MediaError:
            thumb = waveform = None      # previews are nice to have, not required
    except media.MediaError as error:
        remove_file(MEDIA_DIR, filename)
        return jsonify(error=str(error)), 400

    db = get_db()
    cursor = db.execute(
        """INSERT INTO assets (user_id, kind, original_name, filename, thumb, waveform,
                               duration, width, height, has_audio, size_bytes)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (session["user_id"], kind, original_name, filename, thumb, waveform,
         None if kind == "image" else round(info["duration"], 3),
         info["width"], info["height"], int(kind != "image" and info["has_audio"]),
         os.path.getsize(path)),
    )
    db.commit()
    asset = db.execute("SELECT * FROM assets WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return jsonify(asset=asset_json(asset)), 201


@app.route("/api/assets/<int:asset_id>", methods=["DELETE"])
@login_required
def delete_asset(asset_id):
    db = get_db()
    asset = db.execute("SELECT * FROM assets WHERE id = ? AND user_id = ?",
                       (asset_id, session["user_id"])).fetchone()
    if asset is None:
        abort(404)
    used_in = []
    for project in db.execute("SELECT name, timeline FROM projects WHERE user_id = ?", (session["user_id"],)):
        clips = json.loads(project["timeline"]).get("clips", [])
        if any(c.get("assetId") == asset_id for c in clips):
            used_in.append(project["name"])
    if used_in:
        return jsonify(error="It is still used in: " + ", ".join(used_in) + ". Remove those clips first."), 409
    db.execute("DELETE FROM assets WHERE id = ?", (asset_id,))
    db.commit()
    for folder, name in ((MEDIA_DIR, asset["filename"]), (THUMB_DIR, asset["thumb"]), (THUMB_DIR, asset["waveform"])):
        remove_file(folder, name)
    return jsonify(ok=True)


@app.route("/media/<path:filename>")
@login_required
def media_file(filename):
    """Serve media only to its owner. send_from_directory supports seeking (range requests)."""
    owns = get_db().execute("SELECT 1 FROM assets WHERE filename = ? AND user_id = ?",
                            (filename, session["user_id"])).fetchone()
    if owns is None:
        abort(404)
    return send_from_directory(MEDIA_DIR, filename)


@app.route("/thumbs/<path:filename>")
@login_required
def thumb_file(filename):
    owns = get_db().execute("SELECT 1 FROM assets WHERE (thumb = ? OR waveform = ?) AND user_id = ?",
                            (filename, filename, session["user_id"])).fetchone()
    if owns is None:
        abort(404)
    return send_from_directory(THUMB_DIR, filename, max_age=86400)


@app.route("/font.ttf")
def font_file():
    """The title font, so the preview draws text with the same font as the export."""
    path = media.find_font()
    if path is None:
        abort(404)
    return send_file(path, mimetype="font/ttf", max_age=86400)


# ---------------------------------------------------------------- exports

def export_worker(export_id, args, total, job_dir, output_name):
    """Runs in a background thread: wait for the export slot, run ffmpeg, record the result."""
    conn = connect()
    try:
        with EXPORT_SLOT:
            conn.execute("UPDATE exports SET status = 'running' WHERE id = ?", (export_id,))
            conn.commit()

            def on_progress(fraction):
                conn.execute("UPDATE exports SET progress = ? WHERE id = ?", (round(fraction, 3), export_id))
                conn.commit()

            error = render.run_export(args, total, job_dir, on_progress)
        if error is None:
            conn.execute("UPDATE exports SET status = 'done', progress = 1, filename = ?, "
                         "finished_at = CURRENT_TIMESTAMP WHERE id = ?", (output_name, export_id))
        else:
            remove_file(EXPORT_DIR, output_name)
            conn.execute("UPDATE exports SET status = 'failed', error = ?, finished_at = CURRENT_TIMESTAMP "
                         "WHERE id = ?", (error[:1000], export_id))
        conn.commit()
    except Exception as error:   # never leave an export stuck on "running"
        conn.execute("UPDATE exports SET status = 'failed', error = ? WHERE id = ?", (str(error)[:1000], export_id))
        conn.commit()
    finally:
        conn.close()
        shutil.rmtree(job_dir, ignore_errors=True)


@app.route("/api/project/<int:project_id>/export", methods=["POST"])
@login_required
def start_export(project_id):
    project = owned_project(project_id)
    if not media.tools_available():
        return jsonify(error="ffmpeg is not installed on the server."), 503
    db = get_db()
    busy = db.execute("SELECT 1 FROM exports WHERE project_id = ? AND status IN ('queued', 'running')",
                      (project_id,)).fetchone()
    if busy:
        return jsonify(error="This project is already exporting."), 409

    assets = user_assets(session["user_id"])
    try:
        timeline = render.normalize_timeline(json.loads(project["timeline"]), assets)
        job_dir = os.path.join(JOBS_DIR, uuid.uuid4().hex)
        os.makedirs(job_dir)
        output_name = f"{uuid.uuid4().hex}.mp4"
        try:
            args, total = render.build_export(timeline, assets, MEDIA_DIR, job_dir, media.find_font(),
                                              os.path.join(EXPORT_DIR, output_name))
        except ValueError:
            shutil.rmtree(job_dir, ignore_errors=True)
            raise
    except ValueError as error:
        return jsonify(error=str(error)), 400
    args[0] = media.ffmpeg_path()

    cursor = db.execute("INSERT INTO exports (project_id, user_id, duration) VALUES (?, ?, ?)",
                        (project_id, session["user_id"], round(total, 3)))
    db.commit()
    threading.Thread(target=export_worker, args=(cursor.lastrowid, args, total, job_dir, output_name),
                     daemon=True).start()
    row = db.execute("SELECT * FROM exports WHERE id = ?", (cursor.lastrowid,)).fetchone()
    return jsonify(export=export_json(row)), 202


@app.route("/api/project/<int:project_id>/exports")
@login_required
def list_exports(project_id):
    owned_project(project_id)
    rows = get_db().execute("SELECT * FROM exports WHERE project_id = ? ORDER BY id DESC LIMIT 10",
                            (project_id,)).fetchall()
    return jsonify(exports=[export_json(r) for r in rows])


@app.route("/api/export/<int:export_id>")
@login_required
def export_status(export_id):
    row = get_db().execute("SELECT * FROM exports WHERE id = ? AND user_id = ?",
                           (export_id, session["user_id"])).fetchone()
    if row is None:
        abort(404)
    return jsonify(export=export_json(row))


@app.route("/api/export/<int:export_id>", methods=["DELETE"])
@login_required
def delete_export(export_id):
    db = get_db()
    row = db.execute("SELECT * FROM exports WHERE id = ? AND user_id = ?",
                     (export_id, session["user_id"])).fetchone()
    if row is None:
        abort(404)
    if row["status"] in ("queued", "running"):
        return jsonify(error="Wait for the export to finish."), 409
    db.execute("DELETE FROM exports WHERE id = ?", (export_id,))
    db.commit()
    remove_file(EXPORT_DIR, row["filename"])
    return jsonify(ok=True)


@app.route("/export/<int:export_id>/download")
@login_required
def download_export(export_id):
    row = get_db().execute(
        """SELECT e.*, p.name AS project_name FROM exports e JOIN projects p ON p.id = e.project_id
           WHERE e.id = ? AND e.user_id = ? AND e.status = 'done'""",
        (export_id, session["user_id"])).fetchone()
    if row is None:
        abort(404)
    name = secure_filename(row["project_name"]) or "cutboard-export"
    return send_from_directory(EXPORT_DIR, row["filename"], as_attachment=True, download_name=f"{name}.mp4")


if __name__ == "__main__":
    app.run(debug=True)
