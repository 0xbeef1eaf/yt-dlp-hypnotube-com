import contextlib
import hashlib
import itertools
import json
import locale
import os
import re
import time
import urllib.parse

from yt_dlp.extractor.common import InfoExtractor
from yt_dlp.networking.exceptions import HTTPError
from yt_dlp.utils import (
    ExtractorError,
    clean_html,
    determine_ext,
    extract_attributes,
    float_or_none,
    int_or_none,
    js_to_json,
    mimetype2ext,
    parse_duration,
    parse_iso8601,
    str_or_none,
    url_or_none,
    urlencode_postdata,
)
from yt_dlp.utils.traversal import traverse_obj

__all__ = [
    'HypnotubeIE',
    'HypnotubePlaylistIE',
    'HypnotubeUserIE',
    'HypnotubeChannelIE',
    'HypnotubeSearchIE',
]


def _dedupe_strings(values):
    seen = set()
    result = []
    for item in values:
        if not isinstance(item, str):
            continue
        cleaned = item.strip()
        if not cleaned:
            continue
        key = cleaned.casefold()
        if key not in seen:
            seen.add(key)
            result.append(cleaned)
    return result


def _detect_system_timezone():
    tz_env = (os.environ.get('TZ') or '').strip()
    if tz_env and '/' in tz_env and not tz_env.startswith(':'):
        return tz_env
    if tz_env.startswith(':') and '/' in tz_env:
        tz_env = tz_env[1:]
        if 'zoneinfo/' in tz_env:
            return tz_env.split('zoneinfo/', 1)[1]
        return tz_env

    with contextlib.suppress(OSError):
        with open('/etc/timezone', encoding='utf-8') as f:
            tz_name = f.read().strip()
            if tz_name:
                return tz_name

    with contextlib.suppress(OSError):
        real_localtime = os.path.realpath('/etc/localtime')
        if 'zoneinfo/' in real_localtime:
            return real_localtime.split('zoneinfo/', 1)[1]

    return ''


def _detect_system_languages():
    lang = None
    with contextlib.suppress(Exception):
        lang, _ = locale.getlocale()
    if lang:
        normalized = lang.replace('_', '-')
        primary = normalized.split('-', 1)[0]
        if primary and primary != normalized:
            return [normalized, primary]
        return [normalized]
    return ['en']


class _HypnotubeBaseIE(InfoExtractor):
    _NETRC_MACHINE = 'hypnotube'
    _ORIGIN = 'https://hypnotube.com'
    _LOGIN_URL = 'https://hypnotube.com/login'
    _PROFILE_CHECK_URL = 'https://hypnotube.com/my-profile'
    _AGE_GATE_URL = 'https://hypnotube.com/age-gate'
    _LOGIN_STATE_ATTR = '_hypnotube_logged_in_user'
    _CACHE_SECTION = 'hypnotube'
    _ANON_CACHE_KEY = 'session-anon'

    @staticmethod
    def _is_hypnotube_domain(domain):
        normalized = (domain or '').lstrip('.').lower()
        return normalized == 'hypnotube.com' or normalized.endswith('.hypnotube.com')

    @staticmethod
    def _is_session_cookie_name(name):
        return (name or '').upper() == 'PHPSESSID'

    @classmethod
    def _session_cache_key(cls, username):
        digest = hashlib.sha256(username.strip().lower().encode('utf-8')).hexdigest()[:16]
        return f'session-{digest}'

    def _has_session_cookie(self):
        cookies = self._get_cookies(self._ORIGIN)
        return any(self._is_session_cookie_name(name) for name in cookies)

    def _export_session_cookies(self):
        if self._downloader is None or self.cookiejar is None:
            return []
        now = time.time()
        exported = []
        for cookie in self.cookiejar:
            if not self._is_hypnotube_domain(cookie.domain):
                continue
            if cookie.expires is not None and cookie.expires <= now:
                continue
            exported.append({
                'domain': cookie.domain,
                'name': cookie.name,
                'value': cookie.value,
                'path': cookie.path or '/',
                'expires': cookie.expires,
                'secure': bool(cookie.secure),
                'discard': bool(cookie.discard),
            })
        return exported

    def _save_cookies_to_cache(self, key):
        if self._downloader is None or not self.cache.enabled:
            return
        cookies = self._export_session_cookies()
        if not any(self._is_session_cookie_name(c['name']) for c in cookies):
            return
        self.cache.store(self._CACHE_SECTION, key, {
            'cookies': cookies,
            'saved_at': int(time.time()),
        })
        with contextlib.suppress(OSError):
            cache_fn = self.cache._get_cache_fn(self._CACHE_SECTION, key, 'json')
            os.chmod(cache_fn, 0o600)

    def _clear_cache_key(self, key):
        if self._downloader is None or not self.cache.enabled:
            return
        with contextlib.suppress(OSError):
            cache_fn = self.cache._get_cache_fn(self._CACHE_SECTION, key, 'json')
            if os.path.exists(cache_fn):
                os.remove(cache_fn)

    def _load_cookies_from_cache(self, key):
        if self._downloader is None or not self.cache.enabled:
            return []
        cached = self.cache.load(self._CACHE_SECTION, key, default=None)
        raw_cookies = traverse_obj(cached, ('cookies', lambda _, v: isinstance(v, dict)))
        if not raw_cookies:
            return []

        now = time.time()
        valid_cookies = []
        for c in raw_cookies:
            domain = str_or_none(c.get('domain'))
            name = str_or_none(c.get('name'))
            value = c.get('value')
            expires = int_or_none(c.get('expires'))
            if not domain or not name or not isinstance(value, str):
                continue
            if not self._is_hypnotube_domain(domain):
                continue
            if expires is not None and expires <= now:
                continue
            valid_cookies.append({
                'domain': domain,
                'name': name,
                'value': value,
                'path': str_or_none(c.get('path')) or '/',
                'expires': expires,
                'secure': bool(c.get('secure', True)),
                'discard': bool(c.get('discard', False)),
            })

        if not any(self._is_session_cookie_name(c['name']) for c in valid_cookies):
            self._clear_cache_key(key)
            return []

        for c in valid_cookies:
            self._set_cookie(
                c['domain'],
                c['name'],
                c['value'],
                expire_time=c['expires'],
                path=c['path'],
                secure=c['secure'],
                discard=c['discard'],
            )
        return valid_cookies

    def _save_cached_session(self, username):
        self._save_cookies_to_cache(self._session_cache_key(username))

    def _clear_cached_session(self, username):
        self._clear_cache_key(self._session_cache_key(username))

    def _restore_cached_session(self, username):
        valid_cookies = self._load_cookies_from_cache(self._session_cache_key(username))
        if not valid_cookies:
            return False

        if self._is_logged_in():
            self.write_debug('Reusing cached Hypnotube session')
            self._save_cached_session(username)
            return True

        for c in valid_cookies:
            with contextlib.suppress(KeyError):
                self.cookiejar.clear(c['domain'], c['path'], c['name'])
        self._clear_cached_session(username)
        return False

    def _restore_anon_session(self):
        if self._has_session_cookie():
            return False
        restored = self._load_cookies_from_cache(self._ANON_CACHE_KEY)
        if restored:
            self.write_debug('Reusing cached Hypnotube access-check session')
            return True
        return False

    @staticmethod
    def _is_age_gate_response(html, urlh):
        final_url = str_or_none(getattr(urlh, 'url', None)) or ''
        if '/age-gate' in urllib.parse.urlsplit(final_url).path:
            return True
        return bool(
            html
            and 'id="gate-status"' in html
            and ('/age-gate' in html or r'\/age-gate' in html)
        )

    def _complete_age_gate(self, gate_url, requested_url, video_id):
        parsed_gate = urllib.parse.urlsplit(gate_url or '')
        parsed_req = urllib.parse.urlsplit(requested_url or '')
        query_params = urllib.parse.parse_qs(parsed_gate.query)
        return_path = (
            (query_params.get('return') or [None])[0]
            or (parsed_req.path + (f'?{parsed_req.query}' if parsed_req.query else ''))
            or '/index.php'
        )

        post_url = f'{self._AGE_GATE_URL}?{urllib.parse.urlencode({"return": return_path})}'
        payload = json.dumps({
            'timeZone': _detect_system_timezone(),
            'languages': _detect_system_languages(),
        }).encode('utf-8')

        response, urlh = self._download_json_handle(
            post_url,
            video_id,
            note='Completing Hypnotube access check',
            errnote='Unable to complete Hypnotube access check',
            data=payload,
            headers={
                'Content-Type': 'application/json',
                'Accept': 'application/json',
                'Origin': self._ORIGIN,
                'Referer': gate_url or post_url,
            },
            expected_status=(400, 403, 429, 503),
        )
        status = getattr(urlh, 'status', 200)
        if status >= 400 or not isinstance(response, dict) or response.get('error'):
            raise ExtractorError(
                f'Unable to complete Hypnotube access check (HTTP {status})',
                expected=True,
            )
        if response.get('blocked') is True:
            raise ExtractorError(
                'Hypnotube access check blocked this request (age verification or regional restriction applies). '
                'If you have an account or verified browser session, try --cookies-from-browser or --cookies.',
                expected=True,
            )
        if response.get('escalate') == 'geolocation':
            raise ExtractorError(
                'Hypnotube requires browser geolocation verification for this network. '
                'Please open hypnotube.com in a browser and pass --cookies-from-browser or --cookies.',
                expected=True,
            )

    @classmethod
    def _geo_gate_pending_url(cls, body):
        """Return the age-gate URL when ``body`` is a ``geo_gate_pending`` JSON reply, else None.

        Hypnotube answers requests it considers AJAX (e.g. ones carrying an
        ``X-CSRF-Token`` header) with ``403 {"error": "geo_gate_pending", "redirect": ...}``
        instead of a 302 to ``/age-gate`` when the session still has to pass the gate.
        """
        if isinstance(body, bytes):
            body = body.decode('utf-8', 'replace')
        if not isinstance(body, str) or 'geo_gate_pending' not in body:
            return None
        try:
            data = json.loads(body)
        except ValueError:
            return None
        if not isinstance(data, dict) or data.get('error') != 'geo_gate_pending':
            return None
        redirect = url_or_none(data.get('redirect'))
        if redirect and '/age-gate' in urllib.parse.urlsplit(redirect).path:
            return redirect
        return cls._AGE_GATE_URL

    @staticmethod
    def _read_http_error_body(http_err):
        with contextlib.suppress(Exception):
            return http_err.response.read()
        return None

    def _download_hypnotube_webpage_handle(self, url, video_id, *, use_anon_cache=True, **kwargs):
        headers = {'Referer': f'{self._ORIGIN}/', **(kwargs.pop('headers', None) or {})}
        restored_anon = self._restore_anon_session() if use_anon_cache else False
        try:
            html, urlh = self._download_webpage_handle(url, video_id, headers=headers, **kwargs)
        except ExtractorError as err:
            if isinstance(err.cause, HTTPError):
                status = err.cause.status
                gate_url = (
                    self._geo_gate_pending_url(self._read_http_error_body(err.cause))
                    if status == 403 else None
                )
                if gate_url:
                    if restored_anon:
                        self._clear_cache_key(self._ANON_CACHE_KEY)
                    self._complete_age_gate(gate_url, url, video_id)
                    if use_anon_cache and not getattr(self._downloader, self._LOGIN_STATE_ATTR, None):
                        self._save_cookies_to_cache(self._ANON_CACHE_KEY)
                    return self._download_webpage_handle(url, video_id, headers=headers, **kwargs)
                if status in (401, 403):
                    self.raise_login_required(
                        msg='This content requires authentication on Hypnotube',
                        method='any',
                    )
                if status == 404:
                    raise ExtractorError('Content not found on Hypnotube', expected=True) from err
            raise

        if html is not None and self._is_age_gate_response(html, urlh):
            if restored_anon:
                self._clear_cache_key(self._ANON_CACHE_KEY)
            gate_url = str_or_none(getattr(urlh, 'url', None)) or self._AGE_GATE_URL
            self._complete_age_gate(gate_url, url, video_id)
            if use_anon_cache and not getattr(self._downloader, self._LOGIN_STATE_ATTR, None):
                self._save_cookies_to_cache(self._ANON_CACHE_KEY)
            html, urlh = self._download_webpage_handle(url, video_id, headers=headers, **kwargs)
            if html is not None and self._is_age_gate_response(html, urlh):
                raise ExtractorError(
                    'Unable to pass Hypnotube access check. Try using --cookies-from-browser or --cookies.',
                    expected=True,
                )

        return html, urlh

    def _download_hypnotube_webpage(self, url, video_id, **kwargs):
        html, _ = self._download_hypnotube_webpage_handle(url, video_id, **kwargs)
        return html

    @staticmethod
    def _page_has_login_form(html, urlh=None):
        final_url = str_or_none(getattr(urlh, 'url', None)) or ''
        if urllib.parse.urlsplit(final_url).path.rstrip('/') == '/login':
            return True
        if not html:
            return False
        return 'id="login-form"' in html or 'name="ahd_username"' in html

    @staticmethod
    def _page_indicates_logged_in(html, urlh=None):
        if _HypnotubeBaseIE._page_has_login_form(html, urlh):
            return False
        if not html:
            return False
        return bool(
            re.search(r'href=["\'](?:https?://(?:www\.)?hypnotube\.com)?/logout["\']', html, re.I)
            or re.search(r'href=["\'](?:https?://(?:www\.)?hypnotube\.com)?/my-profile["\']', html, re.I)
        )

    @staticmethod
    def _extract_notification_error(html):
        if not html:
            return None
        match = re.search(
            r'<div[^>]+class=["\'][^"\']*notification\s+error[^"\']*["\'][^>]*>(.*?)</div>',
            html,
            re.S | re.I,
        )
        return clean_html(match.group(1)) if match else None

    def _is_logged_in(self):
        try:
            html, urlh = self._download_hypnotube_webpage_handle(
                self._PROFILE_CHECK_URL,
                None,
                use_anon_cache=False,
                note='Checking Hypnotube session',
                errnote='Unable to check Hypnotube session',
                fatal=False,
            )
        except ExtractorError:
            return False
        if not html:
            return False
        if self._page_has_login_form(html, urlh):
            return False
        final_path = urllib.parse.urlsplit(str_or_none(getattr(urlh, 'url', None)) or '').path.rstrip('/')
        return final_path == '/my-profile' or self._page_indicates_logged_in(html, urlh)

    def _perform_login(self, username, password):
        if not username:
            return

        cleaned_user = username.strip()
        user_key = cleaned_user.lower()

        if getattr(self._downloader, self._LOGIN_STATE_ATTR, None) == user_key:
            return

        if self._has_session_cookie() and self._is_logged_in():
            if self._downloader is not None:
                setattr(self._downloader, self._LOGIN_STATE_ATTR, user_key)
            return

        if self._restore_cached_session(user_key):
            if self._downloader is not None:
                setattr(self._downloader, self._LOGIN_STATE_ATTR, user_key)
            return

        if not password:
            raise ExtractorError(
                'Hypnotube login requires a password (--password or .netrc)',
                expected=True,
            )

        self.report_login()

        login_page, _ = self._download_hypnotube_webpage_handle(
            self._LOGIN_URL,
            None,
            use_anon_cache=False,
            note='Downloading Hypnotube login page',
            errnote='Unable to download Hypnotube login page',
        )

        form_html = self._search_regex(
            r'(<form\b[^>]*id=["\']login-form["\'][^>]*>.*?</form>)',
            login_page,
            'login form',
            default='',
            flags=re.S | re.I,
        )
        form_data = self._hidden_inputs(form_html) if form_html else {}
        form_data.update({
            'ahd_username': cleaned_user,
            'ahd_password': password,
            'Submit': '',
        })

        # Send the CSRF token as a form field like the site's own JS does for form posts.
        # An X-CSRF-Token header would be carried over onto the post-login redirect, which
        # makes Hypnotube treat it as AJAX and reply 403 geo_gate_pending instead of
        # redirecting to the age gate.
        csrf_token = self._html_search_meta('csrf-token', login_page, default=None)
        if csrf_token:
            form_data.setdefault('htSiteToken', csrf_token)
        headers = {
            'Content-Type': 'application/x-www-form-urlencoded',
            'Origin': self._ORIGIN,
            'Referer': self._LOGIN_URL,
        }

        response_html, urlh = self._download_webpage_handle(
            self._LOGIN_URL,
            None,
            note='Logging in to Hypnotube',
            errnote='Unable to log in to Hypnotube',
            data=urlencode_postdata(form_data),
            headers=headers,
            expected_status=(400, 401, 403, 429, 503),
        )

        status = getattr(urlh, 'status', 200)
        gate_url = self._geo_gate_pending_url(response_html) if status == 403 else None
        if gate_url:
            # Credentials were accepted; the new session just has to pass the age gate.
            self._complete_age_gate(gate_url, self._PROFILE_CHECK_URL, None)
            response_html, status = None, 200

        notif_error = self._extract_notification_error(response_html)
        if notif_error:
            raise ExtractorError(f'Unable to log in: {notif_error}', expected=True)

        if status == 429:
            raise ExtractorError(
                'Unable to log in: too many login attempts, please wait and try again',
                expected=True,
            )
        if status == 503:
            raise ExtractorError(
                'Unable to log in: Hypnotube service is temporarily unavailable',
                expected=True,
            )
        if status >= 400:
            raise ExtractorError(f'Unable to log in: HTTP {status}', expected=True)

        logged_in = self._page_indicates_logged_in(response_html, urlh) or self._is_logged_in()
        if not logged_in:
            raise ExtractorError(
                'Unable to log in: Hypnotube session was not established (check username and password)',
                expected=True,
            )

        self._save_cached_session(user_key)
        if self._downloader is not None:
            setattr(self._downloader, self._LOGIN_STATE_ATTR, user_key)


class HypnotubeIE(_HypnotubeBaseIE):
    IE_NAME = 'hypnotube'
    IE_DESC = 'Hypnotube'
    _VALID_URL = (
        r'https?://(?:www\.)?hypnotube\.com/'
        r'video/(?:[^/?#]*-)?(?P<id>\d+)\.html/?(?:[?#]|$)'
    )
    _TESTS = [{
        'url': 'https://hypnotube.com/video/julias-secret-151079.html',
        'info_dict': {
            'id': '151079',
            'ext': 'mp4',
            'title': 'Julias Secret',
            'uploader': 'Leo108',
            'uploader_id': '408866',
            'uploader_url': 'https://hypnotube.com/user/leo108-408866/',
            'duration': 49,
            'age_limit': 18,
            'timestamp': int,
            'upload_date': '20261128',
        },
        'params': {'skip_download': True},
    }, {
        'url': 'https://hypnotube.com/video/-151079.html',
        'only_matching': True,
    }, {
        'url': 'https://hypnotube.com/video/thats-not-a-pencil-29.html?p=344',
        'only_matching': True,
    }]

    def _extract_formats_and_subtitles(self, video_id, webpage, player_source):
        formats = []
        subtitles = {}
        seen_urls = set()

        def add_source(src_url, mime_type=None, size=None):
            cleaned_url = url_or_none(src_url)
            if not cleaned_url or cleaned_url in seen_urls:
                return
            seen_urls.add(cleaned_url)

            ext = determine_ext(cleaned_url, mimetype2ext(mime_type) or 'mp4')
            if ext == 'm3u8' or (mime_type and 'mpegurl' in mime_type.lower()):
                formats.extend(self._extract_m3u8_formats(
                    cleaned_url,
                    video_id,
                    'mp4',
                    m3u8_id='hls',
                    headers={'Referer': f'{self._ORIGIN}/'},
                    fatal=False,
                ) or [])
                return
            if ext == 'mpd' or (mime_type and 'dash+xml' in mime_type.lower()):
                formats.extend(self._extract_mpd_formats(
                    cleaned_url,
                    video_id,
                    mpd_id='dash',
                    headers={'Referer': f'{self._ORIGIN}/'},
                    fatal=False,
                ) or [])
                return

            height = int_or_none(size)
            fmt = {
                'format_id': f'{height}p' if height else ext,
                'url': cleaned_url,
                'ext': ext,
                'height': height,
                'http_headers': {'Referer': f'{self._ORIGIN}/'},
            }
            formats.append(fmt)

        for src in traverse_obj(player_source, ('sources', lambda _, v: isinstance(v, dict))):
            add_source(
                src.get('src') or src.get('url'),
                mime_type=str_or_none(src.get('type')),
                size=src.get('size') or src.get('height'),
            )

        video_tag = self._search_regex(
            r'(<video\b[^>]*id=["\']plyr_player["\'][^>]*>.*?</video>)',
            webpage,
            'video element',
            default='',
            flags=re.S | re.I,
        )
        if video_tag:
            for m in re.finditer(r'<source\b[^>]+>', video_tag, re.I):
                attrs = extract_attributes(m.group(0))
                add_source(
                    attrs.get('src'),
                    mime_type=attrs.get('type'),
                    size=attrs.get('sizes') or attrs.get('size'),
                )
            for m in re.finditer(r'<track\b[^>]+>', video_tag, re.I):
                attrs = extract_attributes(m.group(0))
                kind = (attrs.get('kind') or 'subtitles').lower()
                if kind not in ('subtitles', 'captions'):
                    continue
                track_url = url_or_none(attrs.get('src'))
                if not track_url:
                    continue
                lang = str_or_none(attrs.get('srclang')) or 'und'
                subtitles.setdefault(lang, []).append({
                    'url': track_url,
                    'name': str_or_none(attrs.get('label')),
                })

        for track in traverse_obj(player_source, ('tracks', lambda _, v: isinstance(v, dict))):
            kind = (str_or_none(track.get('kind')) or 'subtitles').lower()
            if kind not in ('subtitles', 'captions'):
                continue
            track_url = url_or_none(track.get('src'))
            if not track_url:
                continue
            lang = str_or_none(track.get('srclang') or track.get('srcLang')) or 'und'
            subtitles.setdefault(lang, []).append({
                'url': track_url,
                'name': str_or_none(track.get('label')),
            })

        return formats, subtitles

    def _extract_thumbnails(self, webpage, player_source):
        thumbnails = []
        seen_urls = set()

        def add_thumb(url, width=None, height=None):
            cleaned = url_or_none(url)
            if not cleaned or cleaned in seen_urls:
                return
            seen_urls.add(cleaned)
            thumb = {'url': cleaned}
            if width:
                thumb['width'] = width
            if height:
                thumb['height'] = height
            thumbnails.append(thumb)

        add_thumb(traverse_obj(player_source, ('poster', {str})))

        og_image = self._og_search_thumbnail(webpage, default=None)
        og_width = int_or_none(self._html_search_meta('og:image:width', webpage, default=None))
        og_height = int_or_none(self._html_search_meta('og:image:height', webpage, default=None))
        add_thumb(og_image, width=og_width, height=og_height)

        return thumbnails

    def _real_extract(self, url):
        video_id = self._match_id(url)
        webpage = self._download_hypnotube_webpage(
            url,
            video_id,
            note='Downloading video webpage',
        )

        player_source = self._search_json(
            r'plyr_player\.source\s*=',
            webpage,
            'player source',
            video_id,
            transform_source=js_to_json,
            default=None,
            fatal=False,
        ) or {}

        if not traverse_obj(player_source, ('sources', {list})):
            raw_sources = self._search_json(
                r'sources\s*:',
                webpage,
                'player sources',
                video_id,
                contains_pattern=r'\[.*?\]',
                default=None,
                fatal=False,
            )
            if isinstance(raw_sources, list):
                player_source = {**player_source, 'sources': raw_sources}

        formats, subtitles = self._extract_formats_and_subtitles(video_id, webpage, player_source)

        if not formats:
            notice_html = self._search_regex(
                r'<div[^>]+id=["\']notice_overl["\'][^>]*>(.*?)</div>',
                webpage,
                'access notice',
                default=None,
                flags=re.S | re.I,
            )
            notice_text = (
                clean_html(re.sub(r'<a\b[^>]*>.*?</a>', '', notice_html, flags=re.S | re.I))
                if notice_html
                else None
            ) or (clean_html(notice_html) if notice_html else None)
            if notice_text:
                lower_notice = notice_text.lower()
                if any(k in lower_notice for k in (
                    'vip', 'login', 'log in', 'member', 'friend', 'private', 'account', 'subscrib',
                )):
                    self.raise_login_required(msg=notice_text, method='any')
                raise ExtractorError(notice_text, expected=True)

            notif_error = self._extract_notification_error(webpage)
            if notif_error:
                raise ExtractorError(notif_error, expected=True)

            raise ExtractorError('Unable to find any video sources on Hypnotube page', expected=True)

        title = (
            clean_html(self._search_regex(
                r'<div[^>]+class=["\'][^"\']*item-tr-inner-col[^"\']*["\'][^>]*>.*?<h1[^>]*>(.*?)</h1>',
                webpage,
                'title',
                default=None,
                flags=re.S | re.I,
            ))
            or str_or_none(player_source.get('title'))
            or self._og_search_title(webpage, default=None)
            or video_id
        )

        description = (
            clean_html(self._search_regex(
                r'<div[^>]+class=["\'][^"\']*main-description[^"\']*["\'][^>]*>(.*?)</div>',
                webpage,
                'description',
                default=None,
                flags=re.S | re.I,
            ))
            or self._og_search_description(webpage, default=None)
            or None
        )

        uploader = None
        uploader_id = None
        uploader_url = None
        sub_match = re.search(
            r'<div[^>]+class=["\'][^"\']*submitter-container[^"\']*["\'][^>]*>.*?'
            r'<a\b([^>]+href=["\'](?P<url>https?://(?:www\.)?hypnotube\.com/user/(?P<slug>[^/"?#]+)-(?P<uid>\d+)/?)["\'][^>]*)>(?P<body>.*?)</a>',
            webpage,
            re.S | re.I,
        )
        if sub_match:
            uploader_url = sub_match.group('url')
            uploader_id = sub_match.group('uid')
            attrs = extract_attributes(f'<a {sub_match.group(1)}>')
            uploader = str_or_none(attrs.get('title'))
            if not uploader:
                name_body = clean_html(re.sub(
                    r'<span[^>]+class=["\']sub-label["\'][^>]*>.*?</span>',
                    '',
                    sub_match.group('body'),
                    flags=re.S | re.I,
                ))
                uploader = str_or_none(name_body) or sub_match.group('slug')

        duration = parse_duration(self._search_regex(
            r'<span[^>]+class=["\']icon\s+i-clock["\'][^>]*></span>\s*<span[^>]+class=["\']sub-label["\'][^>]*>\s*([^<]+?)\s*</span>',
            webpage,
            'duration',
            default=None,
            flags=re.I,
        ))

        raw_views = self._search_regex(
            r'<span[^>]+class=["\']icon\s+i-eye["\'][^>]*></span>\s*<span[^>]+class=["\']sub-label["\'][^>]*>\s*([\d,]+)\s*</span>',
            webpage,
            'view count',
            default=None,
            flags=re.I,
        )
        view_count = int_or_none(raw_views.replace(',', '')) if raw_views else None

        raw_date = self._search_regex(
            r'<span[^>]+class=["\']icon\s+i-calendar["\'][^>]*></span>\s*<span[^>]+class=["\']sub-label["\'][^>]*>\s*([^<]+?)\s*</span>',
            webpage,
            'upload date',
            default=None,
            flags=re.I,
        )
        timestamp = parse_iso8601(raw_date.strip(), delimiter=' ') if raw_date else None

        rating_pct = float_or_none(self._search_regex(
            r'<li[^>]+class=["\'][^"\']*li-vote-percent[^"\']*["\'][^>]*>\s*(\d+(?:\.\d+)?)%\s*</li>',
            webpage,
            'rating percentage',
            default=None,
            flags=re.I,
        ))
        average_rating = round(rating_pct / 20.0, 2) if rating_pct is not None else None

        raw_tags = self._search_json(
            r'var\s+activeTags\s*=',
            webpage,
            'active tags',
            video_id,
            contains_pattern=r'\[.*?\]',
            default=None,
            fatal=False,
        )
        if not isinstance(raw_tags, list):
            tags_block = self._search_regex(
                r'(<span[^>]+class=["\']icon\s+i-tag["\'][^>]*></span>.*?</div>)',
                webpage,
                'tags block',
                default='',
                flags=re.S | re.I,
            )
            raw_tags = [clean_html(t) for t in re.findall(r'<a\b[^>]*>(.*?)</a>', tags_block, re.S | re.I)]
        tags = _dedupe_strings(raw_tags) or None

        cat_block = self._search_regex(
            r'(<span[^>]+class=["\']icon\s+i-folder["\'][^>]*></span>.*?</div>)',
            webpage,
            'categories block',
            default='',
            flags=re.S | re.I,
        )
        categories = _dedupe_strings(
            clean_html(c) for c in re.findall(r'<a\b[^>]*>(.*?)</a>', cat_block, re.S | re.I)
        ) or None

        is_vip = bool(tags and any(t.casefold() == 'vip' for t in tags))
        if is_vip:
            availability = self._availability(needs_subscription=True)
        else:
            availability = self._availability(
                is_private=False,
                is_unlisted=False,
                needs_auth=False,
                needs_premium=False,
                needs_subscription=False,
            )

        return {
            'id': video_id,
            'title': title,
            'description': description,
            'formats': formats,
            'subtitles': subtitles or None,
            'thumbnails': self._extract_thumbnails(webpage, player_source),
            'uploader': uploader,
            'uploader_id': uploader_id,
            'uploader_url': uploader_url,
            'duration': duration,
            'timestamp': timestamp,
            'view_count': view_count,
            'average_rating': average_rating,
            'tags': tags,
            'categories': categories,
            'age_limit': 18,
            'availability': availability,
        }


class _HypnotubeListingBaseIE(_HypnotubeBaseIE):
    _PAGE_SIZE = 20

    @staticmethod
    def _extract_main_html(webpage):
        match = re.search(r'<main\b[^>]*>(.*?)</main>', webpage, re.S | re.I)
        return match.group(1) if match else webpage

    @staticmethod
    def _has_next_page(main_html):
        return bool(re.search(r'<a\b[^>]+rel=["\']next["\']', main_html, re.I))

    def _extract_listing_title(self, main_html, fallback):
        heading = self._search_regex(
            r'<h1[^>]*>(.*?)</h1>',
            main_html,
            'listing title',
            default=None,
            flags=re.S | re.I,
        )
        cleaned = clean_html(heading) if heading else None
        return cleaned or fallback

    def _entries_from_html(self, main_html):
        cards = re.findall(r'<!--\s*item\s*-->(.*?)<!--\s*item END\s*-->', main_html, re.S | re.I)
        seen_ids = set()

        for card in cards:
            link_match = re.search(
                r'<a\b([^>]+href=["\'](?P<url>https?://(?:www\.)?hypnotube\.com/video/(?P<slug>[^/"?#]*)-(?P<id>\d+)\.html)(?:\?[^"\']*)?["\'][^>]*)>',
                card,
                re.I,
            )
            if not link_match:
                continue
            vid_id = link_match.group('id')
            if vid_id in seen_ids:
                continue
            seen_ids.add(vid_id)

            canonical_url = link_match.group('url')
            attrs = extract_attributes(f'<a {link_match.group(1)}>')
            title = str_or_none(attrs.get('title'))
            if not title:
                title = clean_html(self._search_regex(
                    r'<span[^>]+class=["\']title["\'][^>]*>(.*?)</span>',
                    card,
                    'entry title',
                    default=None,
                    flags=re.S | re.I,
                ))

            duration = parse_duration(self._search_regex(
                r'<span[^>]+class=["\']time["\'][^>]*>\s*([^<]+?)\s*</span>',
                card,
                'entry duration',
                default=None,
                flags=re.I,
            ))

            thumb_match = re.search(r'<img\b[^>]+>', card, re.I)
            thumbnail = None
            if thumb_match:
                img_attrs = extract_attributes(thumb_match.group(0))
                thumbnail = url_or_none(img_attrs.get('src') or img_attrs.get('data-src'))

            yield self.url_result(
                canonical_url,
                HypnotubeIE,
                id=vid_id,
                title=title,
                duration=duration,
                thumbnail=thumbnail,
            )

        if cards:
            return

        # Fallback if template comments are absent
        for match in re.finditer(
            r'href=["\'](https?://(?:www\.)?hypnotube\.com/video/[^/"?#]*-(\d+)\.html)(?:\?[^"\']*)?["\']',
            main_html,
            re.I,
        ):
            canonical_url, vid_id = match.group(1), match.group(2)
            if vid_id in seen_ids:
                continue
            seen_ids.add(vid_id)
            yield self.url_result(canonical_url, HypnotubeIE, id=vid_id)

    def _build_page_url(self, base_url, page_num):
        normalized = base_url.rstrip('/') + '/'
        if page_num <= 1:
            return normalized
        return f'{normalized}page{page_num}.html'

    def _iter_listing_pages(self, base_url, item_id, start_page, first_main_html):
        for page_num in itertools.count(start_page):
            if page_num == start_page and first_main_html is not None:
                main_html = first_main_html
            else:
                page_url = self._build_page_url(base_url, page_num)
                webpage = self._download_listing_page(page_url, item_id, page_num, base_url)
                main_html = self._extract_main_html(webpage)

            entries = list(self._entries_from_html(main_html))
            if not entries:
                break
            yield from entries
            if not self._has_next_page(main_html):
                break

    def _download_listing_page(self, page_url, item_id, page_num, base_url):
        return self._download_hypnotube_webpage(
            page_url,
            item_id,
            note=f'Downloading page {page_num}',
            headers={'Referer': base_url},
        )


class HypnotubePlaylistIE(_HypnotubeListingBaseIE):
    IE_NAME = 'hypnotube:playlist'
    IE_DESC = 'Hypnotube playlists'
    _VALID_URL = (
        r'https?://(?:www\.)?hypnotube\.com/'
        r'playlist/(?P<id>\d+)/(?P<slug>[^/?#]+)'
        r'(?:/(?:page(?P<page>\d+)\.html)?)?/?(?:[?#]|$)'
    )
    _TESTS = [{
        'url': 'https://hypnotube.com/playlist/215243/training/',
        'info_dict': {
            'id': '215243',
            'title': 'Training',
        },
        'playlist_mincount': 1,
    }, {
        'url': 'https://hypnotube.com/playlist/344/sissy-brainwash-hypno/page2.html',
        'only_matching': True,
    }]

    def _real_extract(self, url):
        mobj = self._match_valid_url(url)
        playlist_id = mobj.group('id')
        slug = mobj.group('slug')
        start_page = int_or_none(mobj.group('page')) or 1
        base_url = f'{self._ORIGIN}/playlist/{playlist_id}/{slug}/'

        first_url = self._build_page_url(base_url, start_page)
        webpage = self._download_hypnotube_webpage(
            first_url,
            playlist_id,
            note='Downloading playlist webpage',
        )
        main_html = self._extract_main_html(webpage)
        title = self._extract_listing_title(main_html, slug)

        return self.playlist_result(
            self._iter_listing_pages(base_url, playlist_id, start_page, main_html),
            playlist_id=playlist_id,
            playlist_title=title,
        )


class HypnotubeUserIE(_HypnotubeListingBaseIE):
    IE_NAME = 'hypnotube:user'
    IE_DESC = 'Hypnotube user uploads'
    _VALID_URL = (
        r'https?://(?:www\.)?hypnotube\.com/'
        r'(?:user/(?P<username>[^/?#]+)-|uploads-by-user/)(?P<id>\d+)'
        r'(?:/(?:page(?P<page>\d+)\.html)?)?/?(?:[?#]|$)'
    )
    _TESTS = [{
        'url': 'https://hypnotube.com/user/Hypnotube-75152/',
        'info_dict': {
            'id': '75152',
            'title': 'Hypnotube',
        },
        'playlist_mincount': 1,
    }, {
        'url': 'https://hypnotube.com/uploads-by-user/75152/',
        'only_matching': True,
    }, {
        'url': 'https://hypnotube.com/uploads-by-user/75152/page2.html',
        'only_matching': True,
    }]

    def _real_extract(self, url):
        mobj = self._match_valid_url(url)
        user_id = mobj.group('id')
        url_username = mobj.group('username')
        start_page = int_or_none(mobj.group('page')) or 1
        base_url = f'{self._ORIGIN}/uploads-by-user/{user_id}/'

        first_url = self._build_page_url(base_url, start_page)
        webpage = self._download_hypnotube_webpage(
            first_url,
            user_id,
            note='Downloading user uploads webpage',
        )
        main_html = self._extract_main_html(webpage)

        raw_heading = self._extract_listing_title(main_html, '')
        display_name = re.sub(r'^Uploads\s+by\s+', '', raw_heading, flags=re.I).strip() or url_username or user_id

        return self.playlist_result(
            self._iter_listing_pages(base_url, user_id, start_page, main_html),
            playlist_id=user_id,
            playlist_title=display_name,
            uploader=display_name,
            uploader_id=user_id,
        )


class HypnotubeChannelIE(_HypnotubeListingBaseIE):
    IE_NAME = 'hypnotube:channel'
    IE_DESC = 'Hypnotube channels / categories'
    _VALID_URL = (
        r'https?://(?:www\.)?hypnotube\.com/'
        r'channels/(?P<id>\d+)/(?P<slug>[^/?#]+)'
        r'(?:/(?P<sort>longest|rating|views))?'
        r'(?:/(?:page(?P<page>\d+)\.html)?)?/?(?:[?#]|$)'
    )
    _TESTS = [{
        'url': 'https://hypnotube.com/channels/11/hypnosis/',
        'info_dict': {
            'id': '11',
            'title': 'Hypnosis',
        },
        'playlist_mincount': 1,
    }, {
        'url': 'https://hypnotube.com/channels/11/hypnosis-hypnotube/views/page2.html',
        'only_matching': True,
    }]

    def _real_extract(self, url):
        mobj = self._match_valid_url(url)
        channel_id = mobj.group('id')
        slug = mobj.group('slug')
        sort = mobj.group('sort')
        start_page = int_or_none(mobj.group('page')) or 1

        base_url = f'{self._ORIGIN}/channels/{channel_id}/{slug}/'
        if sort:
            base_url = f'{base_url}{sort}/'

        first_url = self._build_page_url(base_url, start_page)
        webpage = self._download_hypnotube_webpage(
            first_url,
            channel_id,
            note='Downloading channel webpage',
        )
        main_html = self._extract_main_html(webpage)
        title = self._extract_listing_title(main_html, slug)

        return self.playlist_result(
            self._iter_listing_pages(base_url, channel_id, start_page, main_html),
            playlist_id=channel_id,
            playlist_title=title,
        )


class HypnotubeSearchIE(_HypnotubeListingBaseIE):
    IE_NAME = 'hypnotube:search'
    IE_DESC = 'Hypnotube search results'
    _VALID_URL = (
        r'https?://(?:www\.)?hypnotube\.com/'
        r'search/videos/(?P<id>[^/?#]+)'
        r'(?:/(?P<sort>newest|longest|rating|views))?'
        r'(?:/(?:page(?P<page>\d+)\.html)?)?/?(?:[?#]|$)'
    )
    _SEARCH_PAGE_DELAY = 1.1
    _TESTS = [{
        'url': 'https://hypnotube.com/search/videos/hypno/',
        'info_dict': {
            'id': 'hypno',
            'title': 'Search results for: hypno',
        },
        'playlist_mincount': 1,
    }, {
        'url': 'https://hypnotube.com/search/videos/hypno/newest/page2.html',
        'only_matching': True,
    }]

    def _download_listing_page(self, page_url, item_id, page_num, base_url):
        self._sleep(self._SEARCH_PAGE_DELAY, item_id, msg_template='Waiting %(timeout)s seconds between Hypnotube search pages')
        webpage = self._download_hypnotube_webpage(
            page_url,
            item_id,
            note=f'Downloading search results page {page_num}',
            headers={'Referer': base_url},
        )
        notif = self._extract_notification_error(webpage)
        if notif and 'please wait' in notif.lower():
            self._sleep(self._SEARCH_PAGE_DELAY, item_id, msg_template='Retrying search page after %(timeout)s seconds')
            webpage = self._download_hypnotube_webpage(
                page_url,
                item_id,
                note=f'Retrying search results page {page_num}',
                headers={'Referer': base_url},
            )
        return webpage

    def _real_extract(self, url):
        mobj = self._match_valid_url(url)
        raw_query = mobj.group('id')
        sort = mobj.group('sort')
        start_page = int_or_none(mobj.group('page')) or 1

        base_url = f'{self._ORIGIN}/search/videos/{raw_query}/'
        if sort:
            base_url = f'{base_url}{sort}/'

        first_url = self._build_page_url(base_url, start_page)
        decoded_query = urllib.parse.unquote_plus(raw_query)
        webpage = self._download_hypnotube_webpage(
            first_url,
            raw_query,
            note='Downloading search results webpage',
            headers={'Referer': f'{self._ORIGIN}/'},
        )
        notif = self._extract_notification_error(webpage)
        if notif and 'search box' in notif.lower():
            search_term = decoded_query.replace('-', ' ')
            webpage = self._download_hypnotube_webpage(
                f'{self._ORIGIN}/searchgate.php',
                raw_query,
                note='Initializing Hypnotube search session',
                data=urlencode_postdata({'q': search_term, 'type': 'videos'}),
                headers={
                    'Content-Type': 'application/x-www-form-urlencoded',
                    'Origin': self._ORIGIN,
                    'Referer': f'{self._ORIGIN}/',
                },
            )
            if sort or start_page > 1:
                webpage = self._download_listing_page(first_url, raw_query, start_page, base_url)
        main_html = self._extract_main_html(webpage)
        title = self._extract_listing_title(main_html, f'Search results for: {decoded_query}')

        return self.playlist_result(
            self._iter_listing_pages(base_url, raw_query, start_page, main_html),
            playlist_id=decoded_query,
            playlist_title=title,
        )
