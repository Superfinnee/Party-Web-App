import os
from dotenv import load_dotenv

# Load .env before the Config class is built, otherwise every os.environ.get
# below runs before the variables exist and falls back to its default.
load_dotenv()


class Config:
    SECRET_KEY = os.environ.get('SECRET_KEY', 'dev-secret-key')
    DATABASE = os.environ.get('DATABASE', 'christmas.db')

    PARTY_NAME = os.environ.get('PARTY_NAME', 'Piccoli Christmas Party')

    # The password for the host page, where the song list and Spotify button are.
    # HOST_LOGIN is the old name for it.
    HOST_PASSWORD = os.environ.get('HOST_PASSWORD') or os.environ.get('HOST_LOGIN')

    # Spotify (optional, but needed for the search suggestions and the
    # "Add all to Spotify" button). Make an app at developer.spotify.com and add
    # the redirect URI shown on the host page.
    SPOTIFY_CLIENT_ID = os.environ.get('SPOTIFY_CLIENT_ID', '')
    SPOTIFY_CLIENT_SECRET = os.environ.get('SPOTIFY_CLIENT_SECRET', '')
    # Only needed if the address the app works out for itself is wrong
    SPOTIFY_REDIRECT_URI = os.environ.get('SPOTIFY_REDIRECT_URI', '')

    # Auto deploy from GitHub (the /git_pull route). Only needed on PythonAnywhere;
    # leave WEBHOOK_SECRET out of your local .env and the route stays switched off.
    WEBHOOK_SECRET = os.environ.get('WEBHOOK_SECRET', '')
    DEPLOY_BRANCH = os.environ.get('DEPLOY_BRANCH', 'Development')
    PA_USERNAME = os.environ.get('PA_USERNAME', '')
    PA_API_TOKEN = os.environ.get('PA_API_TOKEN', '')
    # The web app's address, e.g. yourname.pythonanywhere.com
    PA_DOMAIN = os.environ.get('PA_DOMAIN') or f"{PA_USERNAME}.pythonanywhere.com"
    # Use eu.pythonanywhere.com if your account is on the EU servers
    PA_API_HOST = os.environ.get('PA_API_HOST', 'www.pythonanywhere.com')
