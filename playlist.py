"""Turning everyone's song requests into one playlist.

combineSongs merges requests for the same song, and the rest of this file
sends that list to a Spotify playlist through the Spotify Web API.
"""
import base64
import json
import re
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request


# ---------------------------------------------------------------- Combining requests

def songKey(text):
    """Simplify a title or artist so small differences don't count:
    'The Pogues ' and 'pogues', "Rockin' Around" and 'Rockin Around', or
    'José' and 'Jose'."""
    # Split letters from their accents (é -> e + ´), then drop the accents
    text = unicodedata.normalize('NFKD', text or '')
    text = ''.join(c for c in text if not unicodedata.combining(c))
    text = text.casefold().replace('&', ' and ')
    text = re.sub(r"['’`]", '', text)          # rockin' -> rockin
    text = re.sub(r'[^\w\s]', ' ', text)       # other punctuation becomes a space
    text = ' '.join(text.split())
    if text.startswith('the '):
        text = text[4:]
    return text


def combineSongs(rows):
    """Merge requests for the same song into one entry each.

    `rows` are requests with title, artist, requestedBy and spotifyURI, in the
    order they were made. A request with no artist joins the same title with
    an artist, as long as only one artist was given for that title (otherwise
    there's no telling which version they meant).

    The playlist order: most requested first, so the songs the most people
    asked for are the ones that definitely get played. Songs with the same
    number of requests stay in the order they were first asked for.
    """
    songs = {}
    for position, row in enumerate(rows):
        key = (songKey(row['title']), songKey(row['artist']))
        if not key[0]:
            continue
        song = songs.setdefault(key, {'title': row['title'].strip(),
                                      'artist': (row['artist'] or '').strip(),
                                      'count': 0, 'requestedBy': [], 'ids': [],
                                      'uri': None, 'first': position})
        song['count'] += 1
        song['ids'].append(row['id'])
        song['uri'] = song['uri'] or row['spotifyURI']
        name = (row['requestedBy'] or '').strip()
        if name and name not in song['requestedBy']:
            song['requestedBy'].append(name)

    # Fold "no artist" requests into the one version of that title with an artist
    for key in [k for k in songs if not k[1]]:
        versions = [k for k in songs if k[0] == key[0] and k[1]]
        if len(versions) == 1:
            bare, target = songs.pop(key), songs[versions[0]]
            target['count'] += bare['count']
            target['ids'] += bare['ids']
            target['first'] = min(target['first'], bare['first'])
            target['requestedBy'] += [name for name in bare['requestedBy']
                                      if name not in target['requestedBy']]

    return sorted(songs.values(), key=lambda s: (-s['count'], s['first']))


def songLine(song):
    """'Last Christmas - Wham!' (or just the title if no artist was given)."""
    return f"{song['title']} - {song['artist']}" if song['artist'] else song['title']


# ---------------------------------------------------------------- Spotify

AUTHORIZE_URL = 'https://accounts.spotify.com/authorize'
TOKEN_URL = 'https://accounts.spotify.com/api/token'
API = 'https://api.spotify.com/v1'
SCOPES = 'playlist-modify-private playlist-modify-public'
# Spotify takes at most 100 songs per request when filling a playlist
BATCH_SIZE = 100


class SpotifyError(Exception):
    """Something went wrong talking to Spotify. The message is safe to show the host."""


def authorizeURL(clientID, redirectURI, state):
    """Where to send the host to log in to Spotify and allow the app to make playlists."""
    return AUTHORIZE_URL + '?' + urllib.parse.urlencode({
        'client_id': clientID,
        'response_type': 'code',
        'redirect_uri': redirectURI,
        'scope': SCOPES,
        'state': state,
    })


def _send(request):
    """Send a request to Spotify and return the JSON reply. Waits and tries
    again if Spotify says we're going too fast."""
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=20) as response:
                body = response.read()
                return json.loads(body) if body else {}
        except urllib.error.HTTPError as error:
            if error.code == 429 and attempt < 2:
                wait = int(error.headers.get('Retry-After', '2') or 2)
                time.sleep(min(wait, 10))
                continue
            try:
                detail = json.loads(error.read())
                reason = detail.get('error_description') or detail.get('error', {}).get('message', '')
            except Exception:
                reason = ''
            raise SpotifyError(f"Spotify said no (HTTP {error.code}){': ' + reason if reason else ''}") from error
        except (urllib.error.URLError, TimeoutError) as error:
            raise SpotifyError("Couldn't reach Spotify. Check the internet connection and try again.") from error
    raise SpotifyError("Spotify is busy right now. Try again in a minute.")


def getAccessToken(clientID, clientSecret, code, redirectURI):
    """Swap the one-time code Spotify gave us for an access token."""
    login = base64.b64encode(f"{clientID}:{clientSecret}".encode()).decode()
    data = urllib.parse.urlencode({'grant_type': 'authorization_code', 'code': code,
                                   'redirect_uri': redirectURI}).encode()
    request = urllib.request.Request(TOKEN_URL, data=data, method='POST', headers={
        'Authorization': f'Basic {login}',
        'Content-Type': 'application/x-www-form-urlencoded'})
    return _send(request)['access_token']


# The app's own Spotify login, for searching while guests type. It lasts an
# hour, so it's kept here and reused until it's nearly run out.
_appToken = {'token': None, 'expires': 0.0}


def getAppToken(clientID, clientSecret):
    """A token for searching Spotify as the app itself (no one has to log in)."""
    if _appToken['token'] and time.time() < _appToken['expires']:
        return _appToken['token']
    login = base64.b64encode(f"{clientID}:{clientSecret}".encode()).decode()
    request = urllib.request.Request(TOKEN_URL, data=b'grant_type=client_credentials', method='POST', headers={
        'Authorization': f'Basic {login}',
        'Content-Type': 'application/x-www-form-urlencoded'})
    reply = _send(request)
    _appToken.update(token=reply['access_token'], expires=time.time() + reply.get('expires_in', 3600) - 60)
    return _appToken['token']


class Spotify:
    """The Spotify Web API, as the host who just logged in."""

    def __init__(self, token):
        self.token = token

    def call(self, method, path, params=None, body=None):
        url = API + path + ('?' + urllib.parse.urlencode(params) if params else '')
        headers = {'Authorization': f'Bearer {self.token}'}
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            headers['Content-Type'] = 'application/json'
        return _send(urllib.request.Request(url, data=data, method=method, headers=headers))

    def userID(self):
        return self.call('GET', '/me')['id']

    def findTrack(self, title, artist):
        """The Spotify URI of the best match for a song, or None if there isn't one."""
        queries = [f'{title} {artist}'.strip()]
        if artist:
            # Try the exact fields first, then a looser search
            queries.insert(0, f'track:{title} artist:{artist}')
        for query in queries:
            found = self.call('GET', '/search', {'q': query, 'type': 'track', 'limit': 1})
            items = found.get('tracks', {}).get('items', [])
            if items:
                return items[0]['uri']
        return None

    def searchTracks(self, query, limit=5):
        """Songs matching what a guest has typed so far, for the suggestions list."""
        found = self.call('GET', '/search', {'q': query, 'type': 'track', 'limit': limit})
        results = []
        for track in found.get('tracks', {}).get('items', []):
            images = track.get('album', {}).get('images', [])
            results.append({
                'title': track['name'],
                'artist': ', '.join(a['name'] for a in track.get('artists', [])),
                'uri': track['uri'],
                # The smallest album cover, as a thumbnail
                'image': images[-1]['url'] if images else None,
            })
        return results

    def createPlaylist(self, name, description):
        playlist = self.call('POST', '/me/playlists',
                             body={'name': name, 'description': description, 'public': False})
        return playlist['id']

    def replaceTracks(self, playlistID, uris):
        """Make the playlist hold exactly these tracks, in this order."""
        self.call('PUT', f'/playlists/{playlistID}/items', body={'uris': uris[:BATCH_SIZE]})
        for start in range(BATCH_SIZE, len(uris), BATCH_SIZE):
            self.call('POST', f'/playlists/{playlistID}/items', body={'uris': uris[start:start + BATCH_SIZE]})


def syncPlaylist(spotify, songs, name, savedPlaylist=None):
    """Put the combined song list on the host's Spotify playlist.

    `savedPlaylist` is {'id', 'owner'} for the playlist made last time, if
    any. It's reused when the same Spotify account is logged in, so pressing
    the button again updates one playlist instead of making a new one each time.

    Returns (playlist info to save for next time, songs Spotify couldn't find).
    """
    uris, notFound = [], []
    for song in songs:
        # Songs picked from the suggestions already know their exact track
        uri = song.get('uri') or spotify.findTrack(song['title'], song['artist'])
        if uri and uri not in uris:
            uris.append(uri)
        elif not uri:
            notFound.append(song)

    owner = spotify.userID()
    playlistID = None
    if savedPlaylist and savedPlaylist.get('owner') == owner:
        playlistID = savedPlaylist['id']
        try:
            spotify.replaceTracks(playlistID, uris)
        except SpotifyError:
            playlistID = None  # Probably deleted. Make a new one below.

    if playlistID is None:
        playlistID = spotify.createPlaylist(name, "Song requests from our guests")
        spotify.replaceTracks(playlistID, uris)

    return {'id': playlistID, 'owner': owner}, notFound


def playlistURL(playlistID):
    return f"https://open.spotify.com/playlist/{playlistID}"
