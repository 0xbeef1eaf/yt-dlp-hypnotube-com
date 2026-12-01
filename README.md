<img src="assets/icon.svg" width="64" height="64" alt="">

# yt-dlp-hypnotube-com

A [`yt-dlp`](https://github.com/yt-dlp/yt-dlp) extractor plugin for [hypnotube.com](https://hypnotube.com) with username/password authentication, session caching, and support for videos, playlists, user uploads, channels, and search results.

## Supported URLs

| Type | Extractor | Example URL |
| --- | --- | --- |
| Video | `HypnotubeIE` | `https://hypnotube.com/video/<slug>-<id>.html` |
| Playlist | `HypnotubePlaylistIE` | `https://hypnotube.com/playlist/<id>/<slug>/` |
| User / Uploads | `HypnotubeUserIE` | `https://hypnotube.com/user/<name>-<id>/`, `https://hypnotube.com/uploads-by-user/<id>/` |
| Channel / Category | `HypnotubeChannelIE` | `https://hypnotube.com/channels/<id>/<slug>/` (including `/longest/`, `/rating/`, `/views/`) |
| Search | `HypnotubeSearchIE` | `https://hypnotube.com/search/videos/<query>/` (including `/newest/`, `/longest/`, `/rating/`, `/views/`) |

## Installation

### Into an existing `yt-dlp` Python environment

```bash
pip install -e .
```

Or with `uv`:

```bash
uv venv .venv
uv pip install --python .venv/bin/python yt-dlp pytest hatchling
uv pip install --python .venv/bin/python -e .
```

### Standalone `yt-dlp` plugin directory

Copy `yt_dlp_plugins/extractor/hypnotube.py` into `~/.config/yt-dlp/plugins/hypnotube/yt_dlp_plugins/extractor/hypnotube.py` (do **not** add any `__init__.py` files inside `yt_dlp_plugins/`).

## Usage

```bash
# List available formats for a video
yt-dlp -F "https://hypnotube.com/video/julias-secret-151079.html"

# Download a video
yt-dlp "https://hypnotube.com/video/julias-secret-151079.html"

# List entries in a playlist, user profile, channel, or search
yt-dlp --flat-playlist --playlist-end 5 --print "%(id)s | %(title)s" "https://hypnotube.com/playlist/344/sissy-brainwash-hypno/"
yt-dlp --flat-playlist --playlist-end 5 --print "%(id)s | %(title)s" "https://hypnotube.com/user/Hypnotube-75152/"
yt-dlp --flat-playlist --playlist-end 5 --print "%(id)s | %(title)s" "https://hypnotube.com/channels/11/hypnosis/"
yt-dlp --flat-playlist --playlist-end 5 --print "%(id)s | %(title)s" "https://hypnotube.com/search/videos/hypno/"
```

## Authentication

Hypnotube supports username/password login (used for VIP/member-only videos or HD variants):

```bash
# Via command-line flags
yt-dlp -u YOUR_USERNAME -p YOUR_PASSWORD "https://hypnotube.com/video/..."

# Via ~/.netrc (machine hypnotube)
yt-dlp --netrc "https://hypnotube.com/video/..."

# Or reuse an authenticated browser session
yt-dlp --cookies-from-browser firefox "https://hypnotube.com/video/..."
```

Authenticated and access-check `PHPSESSID` sessions are cached via `yt-dlp`'s built-in cache (`self.cache` under the `hypnotube` section with `0600` permissions), so repeated runs reuse the session automatically without re-posting credentials or repeating the `/age-gate` check. Standard `yt-dlp` flags (`--cache-dir`, `--no-cache-dir`, `--rm-cache-dir`) work as expected.

## Development & Testing

```bash
.venv/bin/pytest -v
```
