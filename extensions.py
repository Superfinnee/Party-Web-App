import sqlite3
from contextlib import contextmanager
from flask import current_app


def getDB():
    """Open a connection to the party database. Rows behave like dicts.

    Prefer `with dbConnection() as conn:`, which also commits, rolls back and
    closes for you.
    """
    conn = sqlite3.connect(current_app.config['DATABASE'])
    try:
        conn.row_factory = sqlite3.Row
        conn.execute('PRAGMA foreign_keys = ON')
    except sqlite3.Error:
        conn.close()
        raise
    return conn


@contextmanager
def dbConnection():
    """Use the database for one piece of work:

        with dbConnection() as conn:
            conn.execute(...)

    Saves (commits) when the block finishes. If anything inside goes wrong,
    every change from the block is undone (rolled back) so nothing is left
    half-saved, and the error is passed on for the app's error handlers to
    show a friendly message. The connection is always closed.
    """
    conn = getDB()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def initDB():
    with dbConnection() as conn:
        createTables(conn)


def createTables(conn):
    cursor = conn.cursor()

    # One row per song asked for. requestedBy is the name the guest typed, if
    # any. spotifyURI is set when they picked the song from Spotify's
    # suggestions, so it goes on the playlist exactly as chosen.
    cursor.execute('''CREATE TABLE IF NOT EXISTS requests (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    artist TEXT,
                    spotifyURI TEXT,
                    requestedBy TEXT,
                    createdAt TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now', 'localtime'))
                    )''')

    # Small things the app needs to remember, like which Spotify playlist it made
    cursor.execute('''CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT
                    )''')

    copyOldSongRequests(cursor)


def copyOldSongRequests(cursor):
    """The earlier Christmas version kept songs in a 'songs' table, linked to
    invited groups. If there are any, copy them across once so none are lost."""
    tables = {row['name'] for row in cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
    if not {'songs', 'groups'} <= tables:
        return
    songColumns = {row['name'] for row in cursor.execute('PRAGMA table_info(songs)')}
    alreadyCopied = cursor.execute('SELECT 1 FROM requests LIMIT 1').fetchone()
    if 'groupID' not in songColumns or alreadyCopied:
        return
    cursor.execute('''
        INSERT INTO requests (title, artist, requestedBy, createdAt)
        SELECT s.title, s.artist, g.familyName, s.createdAt
        FROM songs s LEFT JOIN groups g ON g.id = s.groupID
        ORDER BY s.id''')


def getSetting(conn, key):
    row = conn.execute('SELECT value FROM settings WHERE key = ?', (key,)).fetchone()
    return row['value'] if row else None


def saveSetting(conn, key, value):
    conn.execute('INSERT INTO settings (key, value) VALUES (?, ?) '
                 'ON CONFLICT(key) DO UPDATE SET value = excluded.value', (key, value))
