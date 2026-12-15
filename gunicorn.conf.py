"""Gunicorn settings for the container image.

SQLite is single-writer, so use one worker with threads. The long timeout
covers Claude extraction requests; the UI's own background jobs still poll.
"""

bind = "0.0.0.0:5050"
workers = 1
threads = 8
worker_class = "gthread"
timeout = 600
graceful_timeout = 30
keepalive = 5
accesslog = "-"
errorlog = "-"
