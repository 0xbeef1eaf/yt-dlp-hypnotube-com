import json
import os
import stat
import time
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from yt_dlp import YoutubeDL
from yt_dlp.networking.exceptions import HTTPError
from yt_dlp.utils import ExtractorError

from yt_dlp_plugins.extractor.hypnotube import (
    HypnotubeChannelIE,
    HypnotubeIE,
    HypnotubePlaylistIE,
    HypnotubeSearchIE,
    HypnotubeUserIE,
)


def _make_ie(cls, params=None):
    ydl = YoutubeDL({'quiet': True, 'no_warnings': True, 'cachedir': False, **(params or {})})
    ie = cls(ydl)
    return ie, ydl


def _make_http_error(status, body=b''):
    resp = SimpleNamespace(status=status, read=lambda: body)
    err = MagicMock(spec=HTTPError)
    err.status = status
    err.response = resp
    return err


SAMPLE_VIDEO_HTML = """
<!doctype html>
<html>
<head>
    <meta property="og:title" content="Julias Secret">
    <meta property="og:description" content="Fallback OG description">
    <meta property="og:image" content="https://cdn.hypnotube.com/thumbs/6/b/0/b/a/thumb-1.jpg">
    <meta property="og:image:width" content="556">
    <meta property="og:image:height" content="340">
</head>
<body>
    <video id="plyr_player" controls>
        <source src="https://media.hypnotube.com/videos/6/b/0/b/a/video_480.mp4?token=abc&expires=9999999999" type='video/mp4' sizes='480' />
        <track kind="captions" src="https://cdn.hypnotube.com/subs/151079-en.vtt" srclang="en" label="English" />
        <track kind="metadata" src="https://hypnotube.com/webvtt/151079.vtt" />
    </video>
    <script>
        plyr_player.source = {
            type: 'video',
            title: "Julias Secret",
            sources: [
                {"src":"https:\\/\\/media.hypnotube.com\\/videos\\/6\\/b\\/0\\/b\\/a\\/video_720.mp4?token=def&expires=9999999999","type":"video\\/mp4","size":720},
                {"src":"https:\\/\\/media.hypnotube.com\\/videos\\/6\\/b\\/0\\/b\\/a\\/video_480.mp4?token=abc&expires=9999999999","type":"video\\/mp4","size":480}
            ],
            poster: 'https://cdn.hypnotube.com/thumbs/6/b/0/b/a/poster.jpg',
            previewThumbnails: { enabled: true, src: 'https://hypnotube.com/webvtt/151079.vtt' },
        };
        var activeTags = ["hypno", "story", "Hypno"];
    </script>
    <div class="item-tr-col col">
        <div class="item-tr-inner-col inner-col">
            <h1>Julia&#039;s Secret</h1>
            <ul id="rating_options" class="rating-list">
                <li class="li-vote-percent vote-count score">80%</li>
                <li class="li-vote-summary vote-summary-count total">(25)</li>
            </ul>
        </div>
    </div>
    <div class="tab-wrapper" data-mb="tab-content" data-opt-tab-content="about">
        <div class="submitter-container">
            <a class="name_normal" href="https://hypnotube.com/user/leo108-408866/" title="Leo108">
                <span class="user-name"><span class="sub-label">Submitted by</span> Leo108</span>
            </a>
        </div>
        <div class="stats-container">
            <ul class="stats-list">
                <li><span class="icon i-clock"></span><span class="sub-label">01:23</span></li>
                <li><span class="icon i-eye"></span><span class="sub-label">2,418</span></li>
                <li><span class="icon i-calendar"></span><span class="sub-label">2026-11-28 22:45:53</span></li>
            </ul>
        </div>
        <div class="main-description">
            Detailed description text
        </div>
        <div class="tags-block">
            <span class="icon i-tag"></span>
            <span class="sub-label">Tags:</span>
            <a>hypno</a>, <a>story</a>
        </div>
        <div class="tags-block">
            <span class="icon i-folder"></span>
            <span class="sub-label">Categories:</span>
            <a href="https://hypnotube.com/channels/11/hypnosis/">Hypnosis</a>,
            <a href="https://hypnotube.com/channels/31/movies/">Movies</a>
        </div>
    </div>
    <!-- Related VIP video badge should not mark this public video as VIP -->
    <div class="related"><span class="icon i-vip"></span></div>
</body>
</html>
"""

VIP_LOCKED_VIDEO_HTML = """
<!doctype html>
<html>
<body>
    <img id='thisPlayer' src="https://cdn.hypnotube.com/thumbs/vip.jpg" />
    <div id="notice_overl">
        You must be a VIP member to view this video!<br><br>
        <a class='btn btn-default btn-sm' href='/login'>Click here to login!</a>
    </div>
</body>
</html>
"""

AGE_GATE_HTML = """
<!doctype html>
<html>
<head><title>Checking access…</title></head>
<body>
<main id="gate-status" class="gate-status gate-live"></main>
<script>
    var endpoint = "https:\\/\\/hypnotube.com\\/age-gate";
    var returnPath = "\\/video\\/julias-secret-151079.html";
</script>
</body>
</html>
"""


def _make_listing_page(heading, items, has_next=False, next_href='page2.html'):
    cards = []
    for vid_id, slug, title, duration, thumb in items:
        cards.append(f"""
        <!-- item -->
        <div class="item-col col">
            <div class="item-inner-col inner-col">
                <a href="https://hypnotube.com/video/{slug}-{vid_id}.html?p=344" title="{title}">
                    <span class="image">
                        <img src="{thumb}" alt="{title}">
                        <span class="time">{duration}</span>
                    </span>
                    <span class="item-info"><span class="title">{title}</span></span>
                </a>
            </div>
        </div>
        <!-- item END -->
        """)
    next_link = f"<a rel='next' title='Next' href='{next_href}' class='next'>Next</a>" if has_next else ''
    return f"""
    <html><body>
        <header>
            <!-- item -->
            <div class="item-col item--channel col">
                <a href="https://hypnotube.com/channels/37/audio/" title="Audio">Audio</a>
            </div>
            <!-- item END -->
        </header>
        <main>
            <h1>{heading}</h1>
            {''.join(cards)}
            <div class="pagination-inner-col">{next_link}</div>
        </main>
    </body></html>
    """


class TestUrlMatching:
    @pytest.mark.parametrize('url,expected_id', [
        ('https://hypnotube.com/video/julias-secret-151079.html', '151079'),
        ('https://www.hypnotube.com/video/sissy-hypno-addiction-3-224.html', '224'),
        ('https://hypnotube.com/video/-151079.html', '151079'),
        ('https://hypnotube.com/video/thats-not-a-pencil-29.html?p=344', '29'),
        ('https://hypnotube.com/video/melt-for-me-150800.html#comments', '150800'),
    ])
    def test_video_urls_match(self, url, expected_id):
        assert HypnotubeIE.suitable(url)
        assert HypnotubeIE._match_id(url) == expected_id

    @pytest.mark.parametrize('url', [
        'https://hypnotube.com/video/julias-secret-151079.html/edit',
        'https://hypnotube.com/playlist/215243/training/',
        'https://hypnotube.com/user/Hypnotube-75152/',
        'https://hypnotube.com/channels/11/hypnosis/',
        'https://hypnotube.com/galleries/example-150929.html?image=1',
        'https://hypnotube.com/search/videos/hypno/',
    ])
    def test_non_video_urls_do_not_match_video_ie(self, url):
        assert not HypnotubeIE.suitable(url)

    @pytest.mark.parametrize('url,expected_id', [
        ('https://hypnotube.com/playlist/215243/training/', '215243'),
        ('https://www.hypnotube.com/playlist/344/sissy-brainwash-hypno/page2.html', '344'),
        ('https://hypnotube.com/playlist/215247/bambi-365-middot-30-11/', '215247'),
    ])
    def test_playlist_urls_match(self, url, expected_id):
        assert HypnotubePlaylistIE.suitable(url)
        assert HypnotubePlaylistIE._match_id(url) == expected_id

    @pytest.mark.parametrize('url', [
        'https://hypnotube.com/playlists/',
        'https://hypnotube.com/playlist/day/',
        'https://hypnotube.com/playlist/344/sissy/extra/segment',
    ])
    def test_non_playlist_urls_do_not_match(self, url):
        assert not HypnotubePlaylistIE.suitable(url)

    @pytest.mark.parametrize('url,expected_id', [
        ('https://hypnotube.com/user/Hypnotube-75152/', '75152'),
        ('https://hypnotube.com/user/leo108-408866', '408866'),
        ('https://hypnotube.com/uploads-by-user/75152/', '75152'),
        ('https://hypnotube.com/uploads-by-user/75152/page2.html', '75152'),
    ])
    def test_user_urls_match(self, url, expected_id):
        assert HypnotubeUserIE.suitable(url)
        assert HypnotubeUserIE._match_id(url) == expected_id

    @pytest.mark.parametrize('url,expected_id', [
        ('https://hypnotube.com/channels/11/hypnosis/', '11'),
        ('https://hypnotube.com/channels/11/hypnosis-hypnotube/views/', '11'),
        ('https://hypnotube.com/channels/37/audio/longest/page3.html', '37'),
    ])
    def test_channel_urls_match(self, url, expected_id):
        assert HypnotubeChannelIE.suitable(url)
        assert HypnotubeChannelIE._match_id(url) == expected_id

    @pytest.mark.parametrize('url,expected_id', [
        ('https://hypnotube.com/search/videos/hypno/', 'hypno'),
        ('https://hypnotube.com/search/videos/deep-trance/newest/', 'deep-trance'),
        ('https://hypnotube.com/search/videos/hypno/views/page2.html', 'hypno'),
    ])
    def test_search_urls_match(self, url, expected_id):
        assert HypnotubeSearchIE.suitable(url)
        assert HypnotubeSearchIE._match_id(url) == expected_id


class TestAgeGate:
    def test_completes_age_gate_and_retries_target_url(self):
        ie, _ = _make_ie(HypnotubeIE)
        gate_urlh = SimpleNamespace(url='https://hypnotube.com/age-gate?return=%2Fvideo%2Fjulias-secret-151079.html', status=200)
        ok_urlh = SimpleNamespace(url='https://hypnotube.com/video/julias-secret-151079.html', status=200)

        with (
            patch.object(
                ie,
                '_download_webpage_handle',
                side_effect=[(AGE_GATE_HTML, gate_urlh), (SAMPLE_VIDEO_HTML, ok_urlh)],
            ) as mock_get,
            patch.object(
                ie,
                '_download_json_handle',
                return_value=({'blocked': False, 'redirect': 'https://hypnotube.com/video/julias-secret-151079.html'}, SimpleNamespace(status=200)),
            ) as mock_post,
        ):
            html = ie._download_hypnotube_webpage('https://hypnotube.com/video/julias-secret-151079.html', '151079')

        assert html == SAMPLE_VIDEO_HTML
        assert mock_get.call_count == 2
        mock_post.assert_called_once()
        post_url = mock_post.call_args[0][0]
        assert post_url == 'https://hypnotube.com/age-gate?return=%2Fvideo%2Fjulias-secret-151079.html'
        body = json.loads(mock_post.call_args[1]['data'].decode('utf-8'))
        assert 'timeZone' in body and 'languages' in body
        assert mock_post.call_args[1]['headers']['Origin'] == 'https://hypnotube.com'

    def test_geo_gate_pending_403_completes_age_gate_and_retries(self):
        ie, _ = _make_ie(HypnotubeIE)
        body = b'{"ok":false,"error":"geo_gate_pending","redirect":"https:\\/\\/hypnotube.com\\/age-gate?return=%2Fmy-profile"}'
        err = ExtractorError('HTTP Error 403', cause=_make_http_error(403, body))
        ok_urlh = SimpleNamespace(url='https://hypnotube.com/my-profile', status=200)

        with (
            patch.object(ie, '_download_webpage_handle', side_effect=[err, ('<html>profile</html>', ok_urlh)]) as mock_get,
            patch.object(ie, '_complete_age_gate') as mock_gate,
        ):
            html, urlh = ie._download_hypnotube_webpage_handle('https://hypnotube.com/my-profile', None)

        assert html == '<html>profile</html>'
        assert mock_get.call_count == 2
        mock_gate.assert_called_once()
        assert mock_gate.call_args[0][0] == 'https://hypnotube.com/age-gate?return=%2Fmy-profile'

    def test_age_gate_blocked_raises_expected_error(self):
        ie, _ = _make_ie(HypnotubeIE)
        gate_urlh = SimpleNamespace(url='https://hypnotube.com/age-gate?return=%2Findex.php', status=200)

        with (
            patch.object(ie, '_download_webpage_handle', return_value=(AGE_GATE_HTML, gate_urlh)),
            patch.object(ie, '_download_json_handle', return_value=({'blocked': True}, SimpleNamespace(status=200))),
        ):
            with pytest.raises(ExtractorError, match='blocked'):
                ie._download_hypnotube_webpage('https://hypnotube.com/video/test-1.html', '1')

    def test_age_gate_geolocation_escalation_raises_expected_error(self):
        ie, _ = _make_ie(HypnotubeIE)
        gate_urlh = SimpleNamespace(url='https://hypnotube.com/age-gate?return=%2Findex.php', status=200)

        with (
            patch.object(ie, '_download_webpage_handle', return_value=(AGE_GATE_HTML, gate_urlh)),
            patch.object(
                ie,
                '_download_json_handle',
                return_value=({'escalate': 'geolocation', 'challenge': 'tok'}, SimpleNamespace(status=200)),
            ),
        ):
            with pytest.raises(ExtractorError, match='geolocation'):
                ie._download_hypnotube_webpage('https://hypnotube.com/video/test-1.html', '1')


class TestAuthentication:
    def test_supports_login_and_netrc_machine(self):
        for cls in (HypnotubeIE, HypnotubePlaylistIE, HypnotubeUserIE, HypnotubeChannelIE, HypnotubeSearchIE):
            assert cls.supports_login()
            assert cls._NETRC_MACHINE == 'hypnotube'

    def test_rejects_missing_password(self):
        ie, _ = _make_ie(HypnotubeIE)
        with pytest.raises(ExtractorError, match='requires a password'):
            ie._perform_login('myuser', '')

    def test_successful_login_posts_form_and_deduplicates(self):
        ie, ydl = _make_ie(HypnotubeIE)
        login_page = """
        <html>
        <head><meta name="csrf-token" content="csrf_abc123"></head>
        <body>
            <form id="login-form" method="post" action="">
                <input type="hidden" name="form_key" value="hid_val">
                <input name="ahd_username" type="text">
                <input name="ahd_password" type="password">
                <button type="submit" name="Submit">Login</button>
            </form>
        </body>
        </html>
        """
        logged_in_page = '<html><body><a href="https://hypnotube.com/logout">Logout</a></body></html>'

        with (
            patch.object(ie, '_has_session_cookie', return_value=False),
            patch.object(
                ie,
                '_download_hypnotube_webpage_handle',
                return_value=(login_page, SimpleNamespace(url='https://hypnotube.com/login', status=200)),
            ) as mock_get_login,
            patch.object(
                ie,
                '_download_webpage_handle',
                return_value=(logged_in_page, SimpleNamespace(url='https://hypnotube.com/index.php', status=200)),
            ) as mock_post,
        ):
            ie._perform_login('HypnoFan', 'secretpass')
            # Second call in same session should be a no-op
            ie._perform_login('hypnofan', 'secretpass')

        assert mock_get_login.call_count == 1
        assert mock_post.call_count == 1
        call_args, call_kwargs = mock_post.call_args
        assert call_args[0] == 'https://hypnotube.com/login'
        body_text = call_kwargs['data'].decode('utf-8')
        assert 'ahd_username=HypnoFan' in body_text
        assert 'ahd_password=secretpass' in body_text
        assert 'form_key=hid_val' in body_text
        assert call_kwargs['headers']['Origin'] == 'https://hypnotube.com'
        assert call_kwargs['headers']['Referer'] == 'https://hypnotube.com/login'
        assert 'htSiteToken=csrf_abc123' in body_text
        # A CSRF header would leak onto the post-login redirect and trigger a 403 geo_gate_pending
        assert 'X-CSRF-Token' not in call_kwargs['headers']
        assert getattr(ydl, '_hypnotube_logged_in_user') == 'hypnofan'

    def test_login_geo_gate_pending_completes_age_gate(self):
        ie, ydl = _make_ie(HypnotubeIE)
        login_page = '<head><meta name="csrf-token" content="tok"></head><form id="login-form"></form>'
        pending = json.dumps({
            'ok': False,
            'error': 'geo_gate_pending',
            'redirect': 'https://hypnotube.com/age-gate?return=%2Fmy-profile',
        })

        with (
            patch.object(ie, '_has_session_cookie', return_value=False),
            patch.object(
                ie,
                '_download_hypnotube_webpage_handle',
                return_value=(login_page, SimpleNamespace(url='https://hypnotube.com/login', status=200)),
            ),
            patch.object(
                ie,
                '_download_webpage_handle',
                return_value=(pending, SimpleNamespace(url='https://hypnotube.com/my-profile', status=403)),
            ),
            patch.object(ie, '_complete_age_gate') as mock_gate,
            patch.object(ie, '_is_logged_in', return_value=True),
        ):
            ie._perform_login('HypnoFan', 'secretpass')

        mock_gate.assert_called_once()
        assert mock_gate.call_args[0][0] == 'https://hypnotube.com/age-gate?return=%2Fmy-profile'
        assert getattr(ydl, '_hypnotube_logged_in_user') == 'hypnofan'

    def test_reuses_valid_existing_cookie_session(self):
        ie, ydl = _make_ie(HypnotubeIE)
        with (
            patch.object(ie, '_has_session_cookie', return_value=True),
            patch.object(ie, '_is_logged_in', return_value=True) as mock_check,
            patch.object(ie, '_download_webpage_handle') as mock_post,
        ):
            ie._perform_login('HypnoFan', 'secretpass')

        mock_check.assert_called_once()
        mock_post.assert_not_called()
        assert getattr(ydl, '_hypnotube_logged_in_user') == 'hypnofan'

    def test_login_invalid_credentials_notification(self):
        ie, _ = _make_ie(HypnotubeIE)
        login_page = '<form id="login-form"><input name="ahd_username"><input name="ahd_password"></form>'
        err_page = '<div class="notification error">The login information you have provided was incorrect. Please try again.</div>'

        with (
            patch.object(ie, '_has_session_cookie', return_value=False),
            patch.object(
                ie,
                '_download_hypnotube_webpage_handle',
                return_value=(login_page, SimpleNamespace(url='https://hypnotube.com/login', status=200)),
            ),
            patch.object(
                ie,
                '_download_webpage_handle',
                return_value=(err_page, SimpleNamespace(url='https://hypnotube.com/login', status=200)),
            ),
        ):
            with pytest.raises(ExtractorError, match='incorrect'):
                ie._perform_login('HypnoFan', 'wrongpass')

    @pytest.mark.parametrize('status,expected_substr', [
        (429, 'too many login attempts'),
        (503, 'temporarily unavailable'),
        (403, 'http 403'),
    ])
    def test_login_http_error_statuses(self, status, expected_substr):
        ie, _ = _make_ie(HypnotubeIE)
        login_page = '<form id="login-form"></form>'
        with (
            patch.object(ie, '_has_session_cookie', return_value=False),
            patch.object(
                ie,
                '_download_hypnotube_webpage_handle',
                return_value=(login_page, SimpleNamespace(url='https://hypnotube.com/login', status=200)),
            ),
            patch.object(
                ie,
                '_download_webpage_handle',
                return_value=('', SimpleNamespace(url='https://hypnotube.com/login', status=status)),
            ),
        ):
            with pytest.raises(ExtractorError) as exc_info:
                ie._perform_login('HypnoFan', 'pass')
            assert expected_substr in str(exc_info.value).lower()

    def test_persists_and_reuses_cached_session_across_runs(self, tmp_path):
        cache_dir = str(tmp_path)
        future_exp = int(time.time()) + 86400

        # Run 1: fresh login saves PHPSESSID cookie to disk with 0600 permissions
        ie1, _ = _make_ie(HypnotubeIE, {'cachedir': cache_dir})
        login_page = '<form id="login-form"></form>'
        logged_in_page = '<a href="/logout">Logout</a>'

        def fake_post(*args, **kwargs):
            ie1._set_cookie(
                'hypnotube.com',
                'PHPSESSID',
                'sess-secret-token',
                expire_time=future_exp,
                secure=True,
            )
            return logged_in_page, SimpleNamespace(url='https://hypnotube.com/index.php', status=200)

        with (
            patch.object(
                ie1,
                '_download_hypnotube_webpage_handle',
                return_value=(login_page, SimpleNamespace(url='https://hypnotube.com/login', status=200)),
            ),
            patch.object(ie1, '_download_webpage_handle', side_effect=fake_post) as mock_post1,
        ):
            ie1._perform_login('HypnoFan', 'supersecret')

        assert mock_post1.call_count == 1
        cache_file = tmp_path / 'hypnotube' / f'{HypnotubeIE._session_cache_key("hypnofan")}.json'
        assert cache_file.exists()
        assert stat.S_IMODE(os.stat(cache_file).st_mode) == 0o600
        assert 'supersecret' not in cache_file.read_text()

        # Run 2: new YoutubeDL instance restores cached cookie without posting credentials
        ie2, ydl2 = _make_ie(HypnotubeIE, {'cachedir': cache_dir})
        with (
            patch.object(ie2, '_is_logged_in', return_value=True) as mock_check2,
            patch.object(ie2, '_download_webpage_handle') as mock_post2,
        ):
            ie2._perform_login('hypnofan', 'supersecret')

        mock_check2.assert_called_once()
        mock_post2.assert_not_called()
        assert ie2._get_cookies('https://hypnotube.com').get('PHPSESSID').value == 'sess-secret-token'
        assert getattr(ydl2, '_hypnotube_logged_in_user') == 'hypnofan'

    def test_expired_cached_session_falls_back_to_fresh_login(self, tmp_path):
        cache_dir = str(tmp_path)
        future_exp = int(time.time()) + 3600

        # Seed cache with a server-revoked session cookie
        ie_seed, _ = _make_ie(HypnotubeIE, {'cachedir': cache_dir})
        ie_seed._set_cookie('hypnotube.com', 'PHPSESSID', 'revoked-token', expire_time=future_exp, secure=True)
        ie_seed._save_cached_session('hypnofan')

        ie, _ = _make_ie(HypnotubeIE, {'cachedir': cache_dir})
        login_page = '<form id="login-form"></form>'
        logged_in_page = '<a href="/logout">Logout</a>'

        def fake_post(*args, **kwargs):
            ie._set_cookie('hypnotube.com', 'PHPSESSID', 'fresh-token', expire_time=future_exp, secure=True)
            return logged_in_page, SimpleNamespace(url='https://hypnotube.com/index.php', status=200)

        with (
            patch.object(ie, '_is_logged_in', return_value=False),
            patch.object(
                ie,
                '_download_hypnotube_webpage_handle',
                return_value=(login_page, SimpleNamespace(url='https://hypnotube.com/login', status=200)),
            ),
            patch.object(ie, '_download_webpage_handle', side_effect=fake_post) as mock_post,
        ):
            ie._perform_login('hypnofan', 'supersecret')

        mock_post.assert_called_once()
        assert ie._get_cookies('https://hypnotube.com').get('PHPSESSID').value == 'fresh-token'

    def test_no_cache_dir_skips_session_cache(self):
        ie, _ = _make_ie(HypnotubeIE, {'cachedir': False})
        assert not ie._restore_cached_session('hypnofan')
        assert not ie._restore_anon_session()

    def test_anonymous_age_gate_session_cached_and_reused_across_runs(self, tmp_path):
        cache_dir = str(tmp_path)
        future_exp = int(time.time()) + 86400
        url = 'https://hypnotube.com/video/julias-secret-151079.html'
        gate_urlh = SimpleNamespace(url='https://hypnotube.com/age-gate?return=%2Fvideo%2Fjulias-secret-151079.html', status=200)
        ok_urlh = SimpleNamespace(url=url, status=200)

        # Run 1: completes age-gate and stores PHPSESSID in yt-dlp cache
        ie1, _ = _make_ie(HypnotubeIE, {'cachedir': cache_dir})

        def fake_age_gate_post(*args, **kwargs):
            ie1._set_cookie('hypnotube.com', 'PHPSESSID', 'anon-sess-123', expire_time=future_exp, secure=True)
            return {'blocked': False, 'redirect': url}, SimpleNamespace(status=200)

        with (
            patch.object(ie1, '_download_webpage_handle', side_effect=[(AGE_GATE_HTML, gate_urlh), (SAMPLE_VIDEO_HTML, ok_urlh)]),
            patch.object(ie1, '_download_json_handle', side_effect=fake_age_gate_post) as mock_gate1,
        ):
            html1 = ie1._download_hypnotube_webpage(url, '151079')

        assert html1 == SAMPLE_VIDEO_HTML
        mock_gate1.assert_called_once()
        anon_cache_file = tmp_path / 'hypnotube' / 'session-anon.json'
        assert anon_cache_file.exists()
        assert stat.S_IMODE(os.stat(anon_cache_file).st_mode) == 0o600

        # Run 2: new YoutubeDL instance restores PHPSESSID from cache and skips /age-gate
        ie2, _ = _make_ie(HypnotubeIE, {'cachedir': cache_dir})
        with (
            patch.object(ie2, '_download_webpage_handle', return_value=(SAMPLE_VIDEO_HTML, ok_urlh)) as mock_get2,
            patch.object(ie2, '_download_json_handle') as mock_gate2,
        ):
            html2 = ie2._download_hypnotube_webpage(url, '151079')

        assert html2 == SAMPLE_VIDEO_HTML
        mock_get2.assert_called_once()
        mock_gate2.assert_not_called()
        assert ie2._get_cookies('https://hypnotube.com').get('PHPSESSID').value == 'anon-sess-123'


class TestVideoExtraction:
    def test_extracts_formats_subtitles_and_metadata(self):
        ie, _ = _make_ie(HypnotubeIE)
        with patch.object(ie, '_download_hypnotube_webpage', return_value=SAMPLE_VIDEO_HTML):
            info = ie._real_extract('https://hypnotube.com/video/julias-secret-151079.html')

        assert info['id'] == '151079'
        assert info['title'] == "Julia's Secret"
        assert info['description'] == 'Detailed description text'
        assert info['uploader'] == 'Leo108'
        assert info['uploader_id'] == '408866'
        assert info['uploader_url'] == 'https://hypnotube.com/user/leo108-408866/'
        assert info['duration'] == 83
        assert info['view_count'] == 2418
        assert info['timestamp'] is not None
        assert info['average_rating'] == 4.0
        assert info['tags'] == ['hypno', 'story']
        assert info['categories'] == ['Hypnosis', 'Movies']
        assert info['age_limit'] == 18
        assert info['availability'] == 'public'

        # Deduplicated 720p + 480p formats
        assert len(info['formats']) == 2
        assert {f['format_id'] for f in info['formats']} == {'720p', '480p'}
        for fmt in info['formats']:
            assert fmt['ext'] == 'mp4'
            assert fmt['http_headers'] == {'Referer': 'https://hypnotube.com/'}

        # Subtitles extracted (ignoring metadata webvtt)
        assert list(info['subtitles'].keys()) == ['en']
        assert info['subtitles']['en'][0]['url'] == 'https://cdn.hypnotube.com/subs/151079-en.vtt'

        # Thumbnails include poster and og:image
        assert len(info['thumbnails']) == 2
        assert info['thumbnails'][0]['url'] == 'https://cdn.hypnotube.com/thumbs/6/b/0/b/a/poster.jpg'
        assert info['thumbnails'][1]['width'] == 556
        assert info['thumbnails'][1]['height'] == 340

    def test_falls_back_to_video_source_tag_when_js_missing(self):
        ie, _ = _make_ie(HypnotubeIE)
        minimal_html = """
        <html><body>
            <video id="plyr_player" controls>
                <source src="https://media.hypnotube.com/videos/a/b/c.mp4?token=xyz" type="video/mp4" sizes="480" />
            </video>
            <div class="item-tr-inner-col"><h1>Fallback Video</h1></div>
        </body></html>
        """
        with patch.object(ie, '_download_hypnotube_webpage', return_value=minimal_html):
            info = ie._real_extract('https://hypnotube.com/video/fallback-42.html')

        assert info['id'] == '42'
        assert info['title'] == 'Fallback Video'
        assert len(info['formats']) == 1
        assert info['formats'][0]['format_id'] == '480p'
        assert info['formats'][0]['height'] == 480

    def test_vip_notice_raises_login_required(self):
        ie, _ = _make_ie(HypnotubeIE)
        with patch.object(ie, '_download_hypnotube_webpage', return_value=VIP_LOCKED_VIDEO_HTML):
            with pytest.raises(ExtractorError) as exc_info:
                ie._real_extract('https://hypnotube.com/video/hypno-trance-127460.html')
        msg = str(exc_info.value)
        assert 'VIP member' in msg
        assert '--username' in msg or '--cookies' in msg

    def test_http_401_raises_login_required(self):
        ie, _ = _make_ie(HypnotubeIE)
        err = ExtractorError('HTTP Error 401', cause=_make_http_error(401))
        with patch.object(ie, '_download_webpage_handle', side_effect=err):
            with pytest.raises(ExtractorError) as exc_info:
                ie._real_extract('https://hypnotube.com/video/private-99.html')
        assert '--username' in str(exc_info.value) or '--cookies' in str(exc_info.value)

    def test_http_404_raises_expected_not_found(self):
        ie, _ = _make_ie(HypnotubeIE)
        err = ExtractorError('HTTP Error 404', cause=_make_http_error(404))
        with patch.object(ie, '_download_webpage_handle', side_effect=err):
            with pytest.raises(ExtractorError, match='not found'):
                ie._real_extract('https://hypnotube.com/video/missing-999999.html')


class TestListingExtractors:
    def test_playlist_pagination_and_termination(self):
        ie, _ = _make_ie(HypnotubePlaylistIE)
        page1 = _make_listing_page(
            'Sissy Brainwash &middot; Mix ',
            [
                ('101', 'first-vid', 'First Vid', '05:10', 'https://cdn.hypnotube.com/t1.jpg'),
                ('102', 'second-vid', 'Second Vid', '1:02:03', 'https://cdn.hypnotube.com/t2.jpg'),
            ],
            has_next=True,
            next_href='page2.html',
        )
        page2 = _make_listing_page(
            'Sissy Brainwash &middot; Mix ',
            [
                ('103', 'third-vid', 'Third Vid', '00:45', 'https://cdn.hypnotube.com/t3.jpg'),
            ],
            has_next=False,
        )

        with patch.object(ie, '_download_hypnotube_webpage', side_effect=[page1, page2]) as mock_dl:
            res = ie._real_extract('https://hypnotube.com/playlist/344/sissy-brainwash/')
            entries = list(res['entries'])

        assert res['id'] == '344'
        assert res['title'] == 'Sissy Brainwash · Mix'
        assert len(entries) == 3
        assert [e['id'] for e in entries] == ['101', '102', '103']
        # ?p=344 should be stripped from canonical entry URLs
        assert entries[0]['url'] == 'https://hypnotube.com/video/first-vid-101.html'
        assert entries[0]['duration'] == 310
        assert entries[1]['duration'] == 3723
        assert entries[0]['thumbnail'] == 'https://cdn.hypnotube.com/t1.jpg'
        # Exactly 2 pages fetched; stopped when rel='next' was absent
        assert mock_dl.call_count == 2
        assert mock_dl.call_args_list[0][0][0] == 'https://hypnotube.com/playlist/344/sissy-brainwash/'
        assert mock_dl.call_args_list[1][0][0] == 'https://hypnotube.com/playlist/344/sissy-brainwash/page2.html'

    def test_user_profile_fetches_uploads_by_user(self):
        ie, _ = _make_ie(HypnotubeUserIE)
        page1 = _make_listing_page(
            'Uploads by Hypnotube ',
            [('500', 'sample-upload', 'Sample Upload', '03:20', 'https://cdn.hypnotube.com/t500.jpg')],
            has_next=False,
        )

        with patch.object(ie, '_download_hypnotube_webpage', return_value=page1) as mock_dl:
            res = ie._real_extract('https://hypnotube.com/user/Hypnotube-75152/')
            entries = list(res['entries'])

        assert res['id'] == '75152'
        assert res['title'] == 'Hypnotube'
        assert res['uploader'] == 'Hypnotube'
        assert res['uploader_id'] == '75152'
        assert [e['id'] for e in entries] == ['500']
        assert mock_dl.call_args[0][0] == 'https://hypnotube.com/uploads-by-user/75152/'

    def test_channel_preserves_sort_across_pages(self):
        ie, _ = _make_ie(HypnotubeChannelIE)
        page1 = _make_listing_page(
            'Hypnosis ',
            [('10', 'vid-a', 'Vid A', '02:00', 'https://cdn.hypnotube.com/a.jpg')],
            has_next=True,
        )
        page2 = _make_listing_page(
            'Hypnosis ',
            [('11', 'vid-b', 'Vid B', '04:00', 'https://cdn.hypnotube.com/b.jpg')],
            has_next=False,
        )

        with patch.object(ie, '_download_hypnotube_webpage', side_effect=[page1, page2]) as mock_dl:
            res = ie._real_extract('https://hypnotube.com/channels/11/hypnosis-hypnotube/views/')
            entries = list(res['entries'])

        assert res['id'] == '11'
        assert res['title'] == 'Hypnosis'
        assert [e['id'] for e in entries] == ['10', '11']
        assert mock_dl.call_args_list[0][0][0] == 'https://hypnotube.com/channels/11/hypnosis-hypnotube/views/'
        assert mock_dl.call_args_list[1][0][0] == 'https://hypnotube.com/channels/11/hypnosis-hypnotube/views/page2.html'

    def test_search_retries_on_rate_limit_notice(self):
        ie, _ = _make_ie(HypnotubeSearchIE)
        page1 = _make_listing_page(
            'Search results for: hypno ',
            [('201', 'res-1', 'Res 1', '01:00', 'https://cdn.hypnotube.com/r1.jpg')],
            has_next=True,
        )
        throttled = '<main><div class="notification error">Please wait 1 seconds between search pages.</div></main>'
        page2 = _make_listing_page(
            'Search results for: hypno ',
            [('202', 'res-2', 'Res 2', '02:00', 'https://cdn.hypnotube.com/r2.jpg')],
            has_next=False,
        )

        with (
            patch.object(ie, '_sleep') as mock_sleep,
            patch.object(ie, '_download_hypnotube_webpage', side_effect=[page1, throttled, page2]),
        ):
            res = ie._real_extract('https://hypnotube.com/search/videos/hypno/')
            entries = list(res['entries'])

        assert res['id'] == 'hypno'
        assert res['title'] == 'Search results for: hypno'
        assert [e['id'] for e in entries] == ['201', '202']
        assert mock_sleep.call_count == 2

    def test_search_initializes_session_via_searchgate_when_prompted(self):
        ie, _ = _make_ie(HypnotubeSearchIE)
        need_box = '<main><div class="notification error">Search error, please use the search box at the top of the page.</div></main>'
        results = _make_listing_page(
            'Search results for: deep trance ',
            [('301', 'trance-1', 'Trance 1', '05:00', 'https://cdn.hypnotube.com/t301.jpg')],
            has_next=False,
        )

        with patch.object(ie, '_download_hypnotube_webpage', side_effect=[need_box, results]) as mock_dl:
            res = ie._real_extract('https://hypnotube.com/search/videos/deep-trance/')
            entries = list(res['entries'])

        assert [e['id'] for e in entries] == ['301']
        assert mock_dl.call_count == 2
        assert mock_dl.call_args_list[1][0][0] == 'https://hypnotube.com/searchgate.php'
        assert b'q=deep+trance' in mock_dl.call_args_list[1][1]['data']
        assert b'type=videos' in mock_dl.call_args_list[1][1]['data']
