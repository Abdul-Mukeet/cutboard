"""
Small helpers shared by the routes.

login_required and apology follow the pattern from CS50's Finance problem set.
"""

from functools import wraps

from flask import jsonify, redirect, render_template, request, session, url_for


def apology(message, code=400):
    """Render an error page."""
    return render_template("apology.html", message=message, code=code), code


def login_required(f):
    """Send logged-out users to the login page (or a 401 JSON error for the API)."""
    @wraps(f)
    def decorated(*args, **kwargs):
        if session.get("user_id") is None:
            if request.path.startswith("/api/"):
                return jsonify(error="Please log in again."), 401
            return redirect(url_for("login"))
        return f(*args, **kwargs)
    return decorated


def format_time(seconds):
    """Seconds -> 'm:ss' or 'h:mm:ss'."""
    if seconds is None:
        return "—"
    seconds = int(round(seconds))
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"
