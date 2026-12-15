"""Main entry point.

    pip install -r requirements.txt
    python app.py                       # dev server on http://127.0.0.1:5000
    flask --app app run --debug         # equivalent
    gunicorn "app:app"                  # production (set SECRET_KEY + DATABASE_URL)
"""
import os

from skillswap import create_app

app = create_app()

if __name__ == "__main__":
    app.run(host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", 5000)),
            debug=os.environ.get("FLASK_DEBUG") == "1")
