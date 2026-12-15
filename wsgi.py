"""WSGI entry point for Gunicorn.

`python -m defecttool serve` initialises the database, warms OCR counts and
starts the adjacency scheduler before running Flask's development server.
Gunicorn imports an app object directly, so those steps live here instead.
"""

from __future__ import annotations

import threading

from defecttool import db, ocr
from defecttool.vocab import Vocab
from defecttool.web import app, start_adjacent_scheduler

_con = db.connect()
db.init(_con, Vocab.load())
_slugs = [row[0] for row in _con.execute("SELECT slug FROM papers")]
_con.close()

threading.Thread(target=ocr.warm, args=(_slugs,), daemon=True).start()
start_adjacent_scheduler()

application = app
