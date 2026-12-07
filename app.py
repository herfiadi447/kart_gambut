"""Local Flask WebGIS entry point for D3TLH Nasional 2025 (BCPI & IKG)."""

from __future__ import annotations

import os
from flask import Flask, render_template

from core.data_routes import data_bp
from core.paths import ensure_project_dirs


def create_app() -> Flask:
    ensure_project_dirs()
    app = Flask(__name__, template_folder="templates", static_folder="static")
    app.config["JSON_AS_ASCII"] = False
    app.config["MAX_CONTENT_LENGTH"] = 512 * 1024 * 1024  # 512 MB local uploads

    app.register_blueprint(data_bp)

    # Module blueprints are registered cleanly when present (anti-collision architecture)
    try:
        from modules.ikg.routes import ikg_bp  # type: ignore

        app.register_blueprint(ikg_bp)
    except ImportError:
        pass

    try:
        from modules.bcpi.routes import bcpi_bp  # type: ignore

        app.register_blueprint(bcpi_bp)
    except ImportError:
        pass

    @app.get("/")
    def index():
        return render_template("index.html")

    return app


# Top-level Flask WSGI instance required by Vercel and WSGI servers (e.g. gunicorn)
app = create_app()


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "5000"))
    app.run(host="127.0.0.1", port=port, debug=False)
