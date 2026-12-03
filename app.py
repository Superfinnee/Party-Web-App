import hashlib, hmac, json, os, re, secrets, sqlite3, subprocess, threading, urllib.error, urllib.request
from datetime import timedelta
from functools import wraps
from flask import Flask, render_template, request, redirect, session, url_for, flash, current_app, abort, jsonify
from werkzeug.exceptions import HTTPException
from werkzeug.middleware.proxy_fix import ProxyFix
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_wtf.csrf import CSRFProtect, CSRFError
from config import Config
from extensions import initDB, dbConnection, getSetting, saveSetting
import playlist

# The folders are capitalised, so tell Flask where they are. macOS doesn't
# care about case but Linux servers do.
app = Flask(__name__, template_folder="Templates", static_folder="Static")
app.config.from_object(Config)

# PythonAnywhere passes requests on through its own server, so without this
# every guest would look like they had that server's address (and share one
# rate limit), and the app wouldn't know the page was loaded over https.
# The real address and scheme are in the X-Forwarded-For/-Proto headers.
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1)

# Generous limits, because a whole family on the same home Wi-Fi shares one address
limiter = Limiter(get_remote_address, app=app, default_limits=["60 per minute"])

# Remember a guest's name and their own requests for a month
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=30)
# Forms stay valid for as long as the session does, so songs typed into a
# page that was left open for a while still go through
app.config['WTF_CSRF_TIME_LIMIT'] = None
csrf = CSRFProtect(app)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SECURE=True,
    # 'Lax' rather than 'Strict' so the host stays logged in when coming back
    # from Spotify. Forms are still protected by their CSRF tokens.
    SESSION_COOKIE_SAMESITE='Lax'
)

# Guests can ask for as many songs as they like, but one form can't send more
# than this, so nobody can flood the list in one go
MAX_SONGS_PER_FORM = 30
# What a Spotify track id looks like, e.g. spotify:track:4iV5W9uYEdYUVa79Axb7Rh
SPOTIFY_URI_PATTERN = re.compile(r'spotify:track:[A-Za-z0-9]{22}')


def admin_required(f):
    @wraps(f)
    def wrapper(*args, **kwargs):
        if session.get('status') != "admin":
            flash("Please log in as the host to see that page", "error")
            return redirect(url_for("hostLogin"))
        return f(*args, **kwargs)
    return wrapper


def landingPage():
    """Where to send someone after an error."""
    return url_for('host') if session.get('status') == 'admin' else url_for('home')


def spotifyReady():
    config = current_app.config
    return bool(config['SPOTIFY_CLIENT_ID'] and config['SPOTIFY_CLIENT_SECRET'])


def publicURL(endpoint):
    """The full address of a page, for sharing. Always https on the live site,
    even if the app was reached over http, but left alone when running locally."""
    local = request.host.split(':')[0] in ('localhost', '127.0.0.1')
    return url_for(endpoint, _external=True, _scheme=request.scheme if local else 'https')


with app.app_context():
    try:
        initDB()
    except sqlite3.Error:
        # Nothing works without the database, so stop here with a clear reason
        app.logger.critical("Couldn't set up the database at %r. Check DATABASE in .env "
        "and that the folder can be written to.", app.config['DATABASE'])
        raise


# ---------------------------------------------------------------- Error pages
#
# These catch anything the routes don't handle themselves, so a guest sees a
# friendly page or message instead of a crash. Each problem is written to the
# log with its full details for the host to look into.

def showError(title, message, status):
    """Render the friendly error page, or plain text if even that fails."""
    try:
        return render_template("error.html", title=title, message=message, backURL=landingPage()), status
    except Exception:
        current_app.logger.exception("Couldn't show the error page")
        return f"{title}. {message}", status, {'Content-Type': 'text/plain; charset=utf-8'}


@app.errorhandler(404)
@app.errorhandler(405)
def pageNotFound(error):
    return showError("Page not found", "That page doesn't exist. Check the link, or head back to the song requests.", error.code)


@app.errorhandler(429)
def tooManyRequests(error):
    # Shown as a page rather than a redirect, because redirecting would count
    # as another request and hit the limit again
    if request.path == url_for('searchSongs'):
        return jsonify(results=[]), 429
    return showError("Slow down a little",
                     "There have been too many attempts in a short time. "
                     "Please wait a minute, then try again.", 429)


@app.errorhandler(CSRFError)
def formExpired(error):
    """The form's security token was missing or out of date, usually because
    the page was left open for hours."""
    current_app.logger.warning("Rejected form on %s: %s", request.path, error.description)
    flash("That page had been open for a while, so it didn't go through. Please try again.", "error")
    return redirect(landingPage())


@app.errorhandler(sqlite3.Error)
def databaseError(error):
    """The database couldn't be read or written. dbConnection has already
    undone any half-finished changes."""
    current_app.logger.exception("Database error on %s %s", request.method, request.path)
    if request.method == 'POST':
        flash("Something went wrong and your change wasn't saved. Please try again.", "error")
        return redirect(landingPage())
    return showError("Something went wrong",
                     "We couldn't load this page just now. Please try again in a moment.", 500)


@app.errorhandler(500)
def serverError(error):
    # Flask has already logged the details of what went wrong
    return showError("Something went wrong",
                     "Sorry, something broke on our end. Please try again, "
                     "and let the host know if it keeps happening.", 500)


@app.errorhandler(HTTPException)
def otherHTTPError(error):
    """Any other HTTP error (e.g. 400 Bad Request) gets the same friendly page."""
    return showError(error.name, "That request couldn't be completed. Please go back and try again.",
                     error.code or 500)


# ---------------------------------------------------------------- Auto deploy
#
# When code is pushed to GitHub, GitHub sends a webhook here. The server then
# pulls the new code and asks PythonAnywhere to reload the site, so there's no
# need to log in and pull by hand. Settings come from .env (see config.py).

# The folder this file is in, which is the git repository on the server
REPO_PATH = os.path.dirname(os.path.abspath(__file__))


def deploy(branch, reloadURL, apiToken):
    """Pull the latest code, then reload the web app. Runs on its own thread
    because the reload restarts the worker that's running this code."""
    try:
        for command in (['git', '-C', REPO_PATH, 'fetch', 'origin', branch],
                        ['git', '-C', REPO_PATH, 'reset', '--hard', f'origin/{branch}']):
            result = subprocess.run(command, capture_output=True, text=True, timeout=120)
            if result.returncode != 0:
                app.logger.error("Deploy stopped, '%s' failed: %s", ' '.join(command[3:]), result.stderr.strip())
                return
        app.logger.info("Deploy pulled the latest %s", branch)

        if not apiToken:
            app.logger.warning("Code updated but PA_API_TOKEN isn't set, so reload the web app by hand")
            return
        reloadRequest = urllib.request.Request(reloadURL, method='POST',
                                               headers={'Authorization': f'Token {apiToken}'})
        with urllib.request.urlopen(reloadRequest, timeout=30):
            pass
    except urllib.error.HTTPError as error:
        app.logger.error("PythonAnywhere wouldn't reload the web app (HTTP %s). "
                         "Check PA_USERNAME, PA_DOMAIN and PA_API_TOKEN in .env", error.code)
    except Exception:
        app.logger.exception("Deploy failed")


@app.route("/git_pull", methods=["POST"])
@csrf.exempt  # GitHub can't send a CSRF token; the signature check below does that job instead
def gitPull():
    secret = current_app.config['WEBHOOK_SECRET']
    if not secret:
        # Not set up on this machine (e.g. running locally), so act like the page isn't here
        abort(404)

    # GitHub signs each webhook with the shared secret. Only someone who knows
    # the secret can make a matching signature, so this proves it came from GitHub.
    signature = request.headers.get('X-Hub-Signature-256', '')
    expected = 'sha256=' + hmac.new(secret.encode(), request.get_data(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.encode(), expected.encode()):
        current_app.logger.warning("Rejected a deploy webhook with a bad signature")
        abort(403)

    event = request.headers.get('X-GitHub-Event', '')
    if event == 'ping':
        # GitHub sends this once when the webhook is first added
        return "pong", 200
    if event != 'push':
        return f"Ignored {event} event", 200

    # Only deploy pushes to the live branch, not every branch
    branch = current_app.config['DEPLOY_BRANCH']
    payload = request.get_json(silent=True) or {}
    if payload.get('ref') != f'refs/heads/{branch}':
        return f"Ignored, not a push to {branch}", 200

    apiHost = current_app.config['PA_API_HOST']
    username = current_app.config['PA_USERNAME']
    domain = current_app.config['PA_DOMAIN']
    reloadURL = f"https://{apiHost}/api/v0/user/{username}/webapps/{domain}/reload/"

    # The reply has to go back to GitHub before the reload restarts this worker
    threading.Thread(target=deploy, args=(branch, reloadURL, current_app.config['PA_API_TOKEN'])).start()
    return "Deploying", 202


# ---------------------------------------------------------------- Song requests (guests)
#
# Anyone with the link can ask for songs. No login: the browser just remembers
# their name and which requests are theirs, so they can take one back.

def allRequests(conn):
    """Every song request, oldest first."""
    return conn.execute('SELECT * FROM requests ORDER BY createdAt, id').fetchall()


def parseSongs():
    """Read the song rows on the submitted form. Returns (songs, errors)."""
    form = request.form
    titles = form.getlist('title')[:MAX_SONGS_PER_FORM]
    artists = form.getlist('artist')[:MAX_SONGS_PER_FORM]
    uris = form.getlist('uri')[:MAX_SONGS_PER_FORM]
    uris += [''] * (len(titles) - len(uris))

    songs, errors = [], []
    for title, artist, uri in zip(titles, artists, uris):
        title, artist = title.strip()[:150], artist.strip()[:150]
        if title:
            songs.append({'title': title, 'artist': artist,
                          'uri': uri if SPOTIFY_URI_PATTERN.fullmatch(uri) else None})
        elif artist:
            errors.append(f"Add the song title for the song by {artist}.")
    return songs, errors


def renderRequestPage(status=200):
    """The song request page. Forms that fail validation call this too, so
    the page comes back with what they typed still filled in."""
    with dbConnection() as conn:
        everything = allRequests(conn)
    mine = set(session.get('mySongs', []))

    songRows = [('', '', '')]
    if request.method == 'POST':
        form = request.form
        songRows = list(zip(form.getlist('title'), form.getlist('artist'), form.getlist('uri'))) or songRows

    return render_template("requests.html",
        songs=playlist.combineSongs(everything),
        mySongs=[r for r in everything if r['id'] in mine],
        songRows=songRows, spotifySearch=spotifyReady(),
        name=request.form.get('name', session.get('name', ''))), status


@app.route("/", methods=["GET", "POST"])
@limiter.limit("20 per minute", methods=["POST"])
def home():
    if request.method == "GET":
        return renderRequestPage()

    name = request.form.get('name', '').strip()[:60]
    songs, errors = parseSongs()
    if not songs and not errors:
        errors.append("Type a song title first.")
    if errors:
        for error in errors:
            flash(error, "error")
        return renderRequestPage(400)

    try:
        # All of the songs are saved together, or none are
        with dbConnection() as conn:
            newIDs = [conn.execute('INSERT INTO requests (title, artist, spotifyURI, requestedBy) VALUES (?, ?, ?, ?)',
                                   (song['title'], song['artist'] or None, song['uri'], name or None)).lastrowid
                      for song in songs]
    except sqlite3.Error:
        current_app.logger.exception("Couldn't save song requests")
        flash("Your songs couldn't be sent just now. They're still below, so please try again.", "error")
        return renderRequestPage(500)

    session.permanent = True
    session['name'] = name
    session['mySongs'] = (session.get('mySongs', []) + newIDs)[-200:]
    flash(f"Thanks{' ' + name if name else ''}! {len(songs)} {'song' if len(songs) == 1 else 'songs'} "
          "added to the requests. 🎶", "success")
    return redirect(url_for('home'))


@app.route("/songs/<int:requestID>/remove", methods=["POST"])
def removeMySong(requestID):
    """Guests can take back their own requests (the ones this browser sent)."""
    mine = session.get('mySongs', [])
    if requestID in mine:
        with dbConnection() as conn:
            conn.execute('DELETE FROM requests WHERE id = ?', (requestID,))
        session['mySongs'] = [i for i in mine if i != requestID]
    return redirect(url_for('home', _anchor='mine'))


@app.route("/songs/search")
@limiter.limit("150 per minute")
def searchSongs():
    """Spotify's matches for what a guest is typing, for the suggestions list."""
    query = request.args.get('q', '').strip()[:100]
    if not spotifyReady():
        abort(404)
    if len(query) < 2:
        return jsonify(results=[])

    config = current_app.config
    try:
        token = playlist.getAppToken(config['SPOTIFY_CLIENT_ID'], config['SPOTIFY_CLIENT_SECRET'])
        results = playlist.Spotify(token).searchTracks(query)
    except playlist.SpotifyError:
        # Guests can still type the song in themselves, so just log it
        current_app.logger.exception("Spotify search failed")
        results = []
    return jsonify(results=results)


# ---------------------------------------------------------------- Host

@app.route("/host/login", methods=["GET", "POST"])
@limiter.limit("5 per minute", methods=["POST"])
def hostLogin():
    if session.get('status') == 'admin':
        return redirect(url_for('host'))

    if request.method == "POST":
        hostPassword = current_app.config.get('HOST_PASSWORD')
        password = request.form.get('password', '')
        if hostPassword and hmac.compare_digest(password.encode(), hostPassword.encode()):
            session.permanent = True
            session['status'] = 'admin'
            return redirect(url_for('host'))
        flash("That's not the host password", "error")

    return render_template("login.html")


@app.route("/logout", methods=["POST"])
def logout():
    session.pop('status', None)
    flash("You've been logged out", "success")
    return redirect(url_for('home'))


def spotifyRedirectURI():
    return current_app.config['SPOTIFY_REDIRECT_URI'] or publicURL('spotifyCallback')


@app.route("/host")
@admin_required
def host():
    with dbConnection() as conn:
        songs = playlist.combineSongs(allRequests(conn))
        savedPlaylist = getSetting(conn, 'spotifyPlaylist')

    return render_template("host.html", songs=songs,
        songText='\n'.join(playlist.songLine(s) for s in songs),
        guestLink=publicURL('home'),
        spotifyReady=spotifyReady(), spotifyRedirectURI=spotifyRedirectURI(),
        playlistLink=playlist.playlistURL(json.loads(savedPlaylist)['id']) if savedPlaylist else None)


@app.route("/host/songs/remove", methods=["POST"])
@admin_required
def hostRemoveSong():
    """Take a song off the list, with every request for it."""
    ids = [int(i) for i in request.form.getlist('id') if i.isdigit()]
    if ids:
        with dbConnection() as conn:
            conn.executemany('DELETE FROM requests WHERE id = ?', [(i,) for i in ids])
        flash("Song removed from the list.", "success")
    return redirect(url_for('host', _anchor='songs'))


# ---------------------------------------------------------------- Host: Spotify
#
# Pressing the button sends the host to Spotify to log in. Spotify then sends
# them back to spotifyCallback with a one-time code, which is swapped for a
# token and used straight away to fill the playlist. Nothing is stored except
# the playlist's id, so the next press updates the same playlist.

@app.route("/host/spotify", methods=["POST"])
@admin_required
def spotifyStart():
    if not spotifyReady():
        flash("Spotify isn't set up yet. Add SPOTIFY_CLIENT_ID and SPOTIFY_CLIENT_SECRET to .env.", "error")
        return redirect(url_for('host', _anchor='songs'))

    # A random value Spotify hands back, proving the reply is for this request
    session['spotifyState'] = secrets.token_urlsafe(24)
    session['spotifyFresh'] = bool(request.form.get('fresh'))
    return redirect(playlist.authorizeURL(current_app.config['SPOTIFY_CLIENT_ID'], spotifyRedirectURI(),
                                          session['spotifyState']))


@app.route("/host/spotify/callback")
@limiter.limit("5 per minute")
@admin_required
def spotifyCallback():
    back = redirect(url_for('host', _anchor='songs'))
    expectedState = session.pop('spotifyState', None)
    fresh = session.pop('spotifyFresh', False)

    if request.args.get('error'):
        flash("Spotify wasn't connected, so the playlist wasn't changed.", "error")
        return back
    if not expectedState or not hmac.compare_digest(request.args.get('state', ''), expectedState):
        flash("That Spotify login had expired. Please press the button again.", "error")
        return back

    config = current_app.config
    with dbConnection() as conn:
        songs = playlist.combineSongs(allRequests(conn))
        saved = None if fresh else getSetting(conn, 'spotifyPlaylist')

    try:
        token = playlist.getAccessToken(config['SPOTIFY_CLIENT_ID'], config['SPOTIFY_CLIENT_SECRET'],
                                        request.args.get('code', ''), spotifyRedirectURI())
        savedInfo, notFound = playlist.syncPlaylist(playlist.Spotify(token), songs, config['PARTY_NAME'],
                                                    json.loads(saved) if saved else None)
    except playlist.SpotifyError as error:
        current_app.logger.exception("Spotify sync failed")
        flash(f"The playlist couldn't be updated. {error}", "error")
        return back

    with dbConnection() as conn:
        saveSetting(conn, 'spotifyPlaylist', json.dumps(savedInfo))

    added = len(songs) - len(notFound)
    flash(f"Your Spotify playlist now has {added} {'song' if added == 1 else 'songs'}.", "success")
    if notFound:
        flash("Spotify couldn't find: " + '; '.join(playlist.songLine(s) for s in notFound)
              + ". Add those by hand.", "error")
    return back


if __name__ == "__main__":
    app.run(debug=True)
