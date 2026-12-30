"""Bridge guards: allowlisted reads only, writes stay on the owner's PC, secrets never leave, UI build intact."""
import asyncio
from datetime import datetime, timedelta, timezone
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

from starlette.requests import Request
from starlette.routing import Match, Router

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import zero_proxy  # noqa: E402
import zero_headlines  # noqa: E402

SECRET = 'SECRET-TOKEN-XYZ-31415'


def call(handler, method, path, query=b''):
    scope = {'type': 'http', 'method': method, 'path': '/zero/' + path, 'query_string': query, 'headers': [],
             'path_params': {'path': path.removeprefix('api/')}}
    return asyncio.run(handler(Request(scope)))


class BridgeTests(unittest.TestCase):
    def routed(self, method, path, prefix=''):
        async def dispatch():
            messages = []

            async def receive():
                return {'type': 'http.request', 'body': b'', 'more_body': False}

            async def send(message):
                messages.append(message)

            scope = {'type': 'http', 'method': method, 'path': path, 'root_path': prefix,
                     'query_string': b'', 'headers': [], 'scheme': 'https', 'server': ('zero.example', 443)}
            await Router(zero_proxy.routes)(scope, receive, send)
            start = next(message for message in messages if message['type'] == 'http.response.start')
            body = b''.join(message.get('body', b'') for message in messages if message['type'] == 'http.response.body')
            return start['status'], dict(start['headers']), body
        return asyncio.run(dispatch())

    def test_app_root_stays_with_streamlit(self):
        # Community Cloud keeps the app frame hidden until the Streamlit page inside it reports ready.
        # Redirecting '/' to the static UI left every visitor on an endless spinner (2026-11-12 to 11-13).
        for route in zero_proxy.routes:
            for path, prefix in (('/', ''), ('/~/+/', '/~/+')):
                with self.subTest(route=getattr(route, 'path', route), path=path):
                    match, _ = route.matches({'type': 'http', 'method': 'GET', 'path': path, 'root_path': prefix})
                    self.assertEqual(match, Match.NONE)

    def test_zero_without_slash_redirects_to_the_ui(self):
        status, headers, body = self.routed('GET', '/zero')
        self.assertEqual((status, headers.get(b'location'), body), (307, b'zero/', b''))

    def test_staff_dialogue_url_survives_the_hosted_path_rewrite(self):
        import build_ui
        script=(ROOT / 'ui/assets/zero-more.js').read_text(encoding='utf-8')
        rebuilt=build_ui.relative(script)
        self.assertIn('fetch(`${base}/api/lobby/dialogue`,',rebuilt)
        self.assertNotIn("base + 'api/lobby/dialogue'",rebuilt)

    def test_invalid_build_input_preserves_existing_ui_and_modules(self):
        from tempfile import TemporaryDirectory
        import build_ui
        for invalid in ('javascript', 'collector'):
            with self.subTest(invalid=invalid), TemporaryDirectory() as tmp:
                root = Path(tmp)
                source = root / 'source'
                assets = source / 'assets'
                assets.mkdir(parents=True)
                (assets / 'app.js').write_bytes(b'\xff' if invalid == 'javascript' else b'const value = 1;')
                (assets / 'manifest.webmanifest').write_text('{"id":"/"}', encoding='utf-8')
                (source / 'index.html').write_text('<html data-zero-hosted="true"><body></body></html>', encoding='utf-8')
                output = root / 'ui'
                output.mkdir()
                names = ('ui/index.html', 'zero_trend_filter.py', 'zero_streamlit_chart.py', 'chart_licenses.txt',
                         'zero_statistics.py', 'zero_macro.py', 'zero_gauges.py', 'zero_reports.py', 'briefing_sources.json')
                for name in names:
                    (root / name).write_bytes(b'previous build')
                before = {name: (root / name).read_bytes() for name in names}
                def committed(command, **kwargs):
                    code = 'def broken(\n' if command[-1] == 'HEAD:zero/research_desk.py' else '# synthetic committed input\n'
                    return build_ui.subprocess.CompletedProcess(command, 0, stdout=code)
                with mock.patch.object(build_ui, 'OUT', output), mock.patch.object(build_ui, '__file__', str(root / 'build_ui.py')), \
                        mock.patch.object(build_ui, 'EXTRAS', root / 'extras'), mock.patch.object(build_ui.subprocess, 'run', side_effect=committed), \
                        mock.patch.dict('os.environ', {'ZERO_LOBBY_API': ''}):
                    with self.assertRaises((UnicodeDecodeError, SyntaxError)):
                        build_ui.build(source, root / 'checkout' if invalid == 'collector' else None)
                after = {name: (root / name).read_bytes() if (root / name).exists() else None for name in names}
                self.assertEqual(after, before)

    def test_pinned_vendor_sources_and_licenses_keep_exact_bytes(self):
        from tempfile import TemporaryDirectory
        import build_ui
        with TemporaryDirectory() as tmp:
            source = Path(tmp) / 'source'
            assets = source / 'assets'
            assets.mkdir(parents=True)
            vendor = b'const endpoint = "/api/leave-vendor-alone";\r\n'
            license_text = b'License bytes stay unchanged.\r\n'
            (assets / 'vendor-example.js').write_bytes(vendor)
            (assets / 'vendor-example-LICENSE.txt').write_bytes(license_text)
            (assets / 'app.js').write_text('const endpoint = "/api/quotes";', encoding='utf-8')
            (assets / 'manifest.webmanifest').write_text('{"id":"/","start_url":"/","scope":"/"}', encoding='utf-8')
            (source / 'index.html').write_text('<html data-zero-hosted="true"><head><meta http-equiv="Content-Security-Policy" content="connect-src \'self\'"></head><body><span>본인 전용</span></body></html>', encoding='utf-8')
            output = Path(tmp) / 'ui'
            with mock.patch.object(build_ui, 'OUT', output), mock.patch.object(build_ui, 'EXTRAS', Path(tmp) / 'empty'), mock.patch.dict('os.environ', {'ZERO_LOBBY_API': 'https://lobby.example'}):
                build_ui.build(source)
            self.assertEqual((output / 'assets/vendor-example.js').read_bytes(), vendor)
            self.assertEqual((output / 'assets/vendor-example-LICENSE.txt').read_bytes(), license_text)
            self.assertIn('"api/quotes"', (output / 'assets/app.js').read_text(encoding='utf-8'))
            self.assertIn('공개 참고 화면',(output/'index.html').read_text(encoding='utf-8'))
            self.assertIn('connect-src \'self\' https://lobby.example"', (output/'index.html').read_text(encoding='utf-8'), 'Streamlit may strip HTTP CSP, so the document names the account server itself')
            self.assertNotIn('lobby.example', (source/'index.html').read_text(encoding='utf-8'))
            self.assertIn('본인 전용',(source/'index.html').read_text(encoding='utf-8'),'public wording must not change the owner-private source')

    def setUp(self):
        zero_proxy._cache.clear(); zero_proxy._failed.clear()

    def test_reads_and_quote_refresh_are_forwarded(self):
        allowed = [('/api/portfolio', {}), ('/api/live-quotes', {}), ('/api/research', {}),
                   ('/api/chart', {'identity': 'US:AAPL', 'range': '1Y'}), ('/api/company-news', {'identity': 'KR:005930'}),
                   ('/api/desk', {}), ('/api/tqqq', {})]
        for path, query in allowed:
            self.assertTrue(zero_proxy._upstream(path, query)[0].startswith(path))

    def test_calendar_keeps_only_release_dates_from_the_desk(self):
        desk = {'macro': [{'id': 'CPI', 'name': '소비자물가', 'country': 'KR', 'next_release_kst': '2026-12-02T08:00:00+09:00', 'series': [1] * 500},
                          {'id': 'VIX', 'name': 'VIX', 'country': 'US', 'next_release_kst': None}, 'broken'],
                'charts': [{'bars': [1] * 1000}]}
        with mock.patch.object(zero_proxy, 'get_public', return_value=json.dumps(desk).encode()) as read:
            response = call(zero_proxy.api, 'GET', 'api/calendar')
        read.assert_called_once_with('/api/desk', {})
        self.assertEqual(json.loads(response.body)['items'],
                         [{'id': 'CPI', 'name': '소비자물가', 'country': 'KR', 'next_release_kst': '2026-12-02T08:00:00+09:00'}])
        self.assertEqual(call(zero_proxy.api, 'GET', 'api/calendar', b'x=1').status_code, 404)

    def test_governance_and_premarket_routes_use_their_builders(self):
        from zero import governance_radar, premarket
        with mock.patch.object(governance_radar, 'get_governance_radar', return_value=(200, {'scope': 'GOVERNANCE_RADAR'})),              mock.patch.object(premarket, 'get_premarket', return_value=(503, {'scope': 'PREMARKET_CHECKLIST', 'state': 'UNAVAILABLE'})):
            self.assertEqual(json.loads(call(zero_proxy.api, 'GET', 'api/governance').body)['scope'], 'GOVERNANCE_RADAR')
            self.assertEqual(call(zero_proxy.api, 'GET', 'api/premarket').status_code, 503)
        self.assertEqual(call(zero_proxy.api, 'GET', 'api/governance', b'x=1').status_code, 404)

    def test_exchange_rate_route_passes_the_reference_or_its_failure(self):
        from zero import realtime_market_pulse
        for status, cache in ((200, 'public, max-age=600'), (503, 'no-store')):
            with mock.patch.object(realtime_market_pulse, 'get_fx_reference', return_value=(status, {'scope': 'FX_REFERENCE'}), create=True):
                response = call(zero_proxy.api, 'GET', 'api/fx')
            self.assertEqual((response.status_code, response.headers['cache-control']), (status, cache))
        self.assertEqual(call(zero_proxy.api, 'GET', 'api/fx', b'x=1').status_code, 404)

    def test_unlisted_or_malformed_reads_are_refused(self):
        refused = [('/api/refresh', {}), ('/api/office/jobs', {}), ('/internal/objects/x', {}), ('/api/portfolio', {'x': '1'}),
                   ('/api/chart', {'identity': '../x', 'range': '1Y'}), ('/api/chart', {'identity': 'US:AAPL', 'range': '10Y'}),
                   ('/api/team', {}), ('/api/team', {'event': 'ONBOARDING'}), ('/api/office', {}), ('/api/funds', {}), ('/api/institutions', {})]
        for path, query in refused:
            with self.assertRaises(zero_proxy.Unavailable):
                zero_proxy._upstream(path, query)

    def test_routes_no_screen_reads_are_closed(self):
        with mock.patch.object(zero_proxy, 'fetch', side_effect=AssertionError('NO_UPSTREAM_READ')):
            for path in ('api/market/chief-verdict', 'api/market/debate', 'api/market/recommendations', 'api/research/consult-asset', 'api/team', 'api/office'):
                self.assertEqual(call(zero_proxy.api, 'GET', path).status_code, 404, path)
            self.assertEqual(call(zero_proxy.api, 'POST', 'api/research/consult-asset').status_code, 403)

    def test_a_failed_refresh_serves_the_last_answer_and_waits_before_the_next_try(self):
        with mock.patch.object(zero_proxy.time, 'monotonic', return_value=1000) as clock, mock.patch.object(zero_proxy, 'fetch', return_value={'v': 1}) as fetch:
            good = zero_proxy.get_public('/api/portfolio', {})
            clock.return_value, fetch.side_effect = 1100, zero_proxy.Unavailable('SITE_UNREACHABLE')
            self.assertEqual([zero_proxy.get_public('/api/portfolio', {}) for _ in range(3)], [good] * 3)
            self.assertEqual(fetch.call_count, 2, 'the failure is remembered for a moment')
            clock.return_value = 1100 + zero_proxy.RETRY_SECONDS + 1
            zero_proxy.get_public('/api/portfolio', {})
            self.assertEqual(fetch.call_count, 3)
            clock.return_value = 1060 + zero_proxy.STALE_SECONDS + 1
            for _ in range(2):
                with self.assertRaisesRegex(zero_proxy.Unavailable, 'SITE_UNREACHABLE'):
                    zero_proxy.get_public('/api/portfolio', {})
            self.assertEqual(fetch.call_count, 4)

    def test_a_stalled_site_leaves_the_local_answers_alone(self):
        with mock.patch.object(zero_proxy, '_upstream_slots') as site, mock.patch.object(zero_headlines, 'collect', return_value={'items': [1], 'failed': []}):
            site.acquire.return_value = False
            self.assertEqual(call(zero_proxy.api, 'GET', 'api/headlines').status_code, 200)
            for _ in range(2):  # a full queue is not a failure of the site, so the next request may try again
                self.assertEqual(json.loads(call(zero_proxy.api, 'GET', 'api/research').body), {'error': 'BRIDGE_BUSY'})
            self.assertEqual(site.acquire.call_count, 2)

    def test_a_full_cache_drops_the_per_stock_answers_first(self):
        zero_proxy._cache.update({f'stock-info:{number:06d}': (0, b'') for number in range(401)}, **{'/api/desk': (9e9, b'kept')})
        with mock.patch.object(zero_proxy, 'fetch', return_value={}):
            zero_proxy.get_public('/api/portfolio', {})
        self.assertEqual(set(zero_proxy._cache), {'/api/desk', '/api/portfolio'})

    def test_stored_tables_the_screens_do_not_read_stay_inside(self):
        desk = {'macro': [], 'news': [], 'companies': [{'sources': ['https://wts-info-api.tossinvest.com/x']}], 'charts': [1]}
        self.assertEqual(zero_proxy._public_view('/api/desk', desk), {'macro': [], 'news': []})
        research = {'companies': [], 'universes': [{'id': 'KOSPI', 'rows': []}]}
        with mock.patch.object(zero_proxy.zero_rankings, 'fresh_universes', side_effect=OSError):
            self.assertEqual(zero_proxy._public_view('/api/research', research), research, 'the stored list stands in')

    def test_account_refresh_and_office_requests_stay_on_the_owner_pc(self):
        for path in ('api/refresh', 'api/office/jobs', 'api/office/jobs/claim'):
            response = call(zero_proxy.api, 'POST', path)
            self.assertEqual((response.status_code, json.loads(response.body)), (403, {'error': 'OWNER_PC_ONLY'}))
        self.assertEqual(call(zero_proxy.api, 'GET', 'api/nope').status_code, 404)
        self.assertEqual(call(zero_proxy.api, 'GET', 'api/portfolio', b'a=1&a=2').status_code, 404)

    def test_parallel_cache_misses_share_one_upstream_request(self):
        from concurrent.futures import ThreadPoolExecutor
        import threading
        gate, started = threading.Event(), threading.Event()
        def fetch(path):
            started.set(); gate.wait(timeout=5); return {'state':'AVAILABLE'}
        with mock.patch.object(zero_proxy, 'fetch', side_effect=fetch) as upstream, ThreadPoolExecutor(max_workers=8) as pool:
            futures=[pool.submit(zero_proxy.get_public,'/api/portfolio',{}) for _ in range(8)]
            self.assertTrue(started.wait(timeout=2)); gate.set()
            values=[future.result(timeout=5) for future in futures]
        upstream.assert_called_once(); self.assertEqual(len(set(values)),1)
        self.assertFalse(zero_proxy._pending)

    def test_ui_enforces_script_origin_and_private_referrer_headers(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp:
            Path(tmp,'index.html').write_text('<html>synthetic</html>',encoding='utf-8')
            response=asyncio.run(zero_proxy._UI(directory=tmp,html=True).get_response('index.html', {'type':'http','method':'GET','headers':[]}))
        self.assertEqual(response.headers['referrer-policy'],'no-referrer')
        self.assertEqual(response.headers['x-content-type-options'],'nosniff')
        self.assertIn("script-src 'self'",response.headers['content-security-policy'])
        self.assertIn("object-src 'none'",response.headers['content-security-policy'])

    def test_ui_pins_zero_auth_when_optional_setting_is_absent(self):
        from tempfile import TemporaryDirectory
        with TemporaryDirectory() as tmp, mock.patch.dict('os.environ', {}, clear=True):
            Path(tmp, 'index.html').write_text('<html>synthetic</html>', encoding='utf-8')
            response=asyncio.run(zero_proxy._UI(directory=tmp,html=True).get_response('index.html', {'type':'http','method':'GET','headers':[]}))
        connect=next(rule.strip().split()[1:] for rule in response.headers['content-security-policy'].split(';') if rule.strip().startswith('connect-src '))
        self.assertEqual([value for value in connect if 'supabase' in value], ['https://txhozsfszjryasemyecx.supabase.co'])
        self.assertNotIn('*', connect)

    def test_auth_connect_allows_only_one_configured_official_project(self):
        from tempfile import TemporaryDirectory
        origin='https://abcdefghijklmnopqrst.supabase.co'
        for configured,expected in [(origin,origin),('',None),('https://*.supabase.co',None),('https://evil.example',None),('http://abcdefghijklmnopqrst.supabase.co',None),(origin+'; connect-src *',None),(origin+'.evil.example',None)]:
            with self.subTest(configured=configured), TemporaryDirectory() as tmp, mock.patch.dict('os.environ',{'ZERO_AUTH_SUPABASE_ORIGIN':configured}):
                Path(tmp,'index.html').write_text('<html>synthetic</html>',encoding='utf-8')
                response=asyncio.run(zero_proxy._UI(directory=tmp,html=True).get_response('index.html', {'type':'http','method':'GET','headers':[]}))
                connect=next(rule.strip().split()[1:] for rule in response.headers['content-security-policy'].split(';') if rule.strip().startswith('connect-src '))
                self.assertEqual([value for value in connect if 'supabase' in value], [expected] if expected else [])
                self.assertNotIn('https:',connect)
                self.assertNotIn('*',connect)

    def test_status_probe_uses_the_same_short_cache(self):
        with mock.patch.object(zero_proxy,'_secret',return_value='synthetic'), mock.patch.object(zero_proxy,'fetch',return_value={'state':'AVAILABLE'}) as fetch:
            self.assertEqual(zero_proxy._status()['site'],'OK'); self.assertEqual(zero_proxy._status()['site'],'OK')
        fetch.assert_called_once()

    def test_portfolio_is_forwarded_and_cached(self):
        with mock.patch.object(zero_proxy, 'fetch', return_value={'summary': {'total_value_krw': 1}}) as fetch:
            first, second = call(zero_proxy.api, 'GET', 'api/portfolio'), call(zero_proxy.api, 'GET', 'api/portfolio')
        self.assertEqual(json.loads(first.body), {'summary': {'total_value_krw': 1}})
        self.assertEqual(second.body, first.body)
        fetch.assert_called_once()

    def test_failures_return_fixed_codes_only(self):
        with mock.patch.object(zero_proxy, '_secret', lambda name: SECRET if name.startswith('CF_') else None), \
                mock.patch('urllib.request.OpenerDirector.open', side_effect=OSError('boom ' + SECRET)):
            response = call(zero_proxy.api, 'GET', 'api/desk')
        self.assertEqual((response.status_code, json.loads(response.body)), (503, {'error': 'SITE_UNREACHABLE'}))

    def test_status_reports_shape_without_values(self):
        with mock.patch.object(zero_proxy, '_secret', lambda name: SECRET if name.startswith('CF_') else None), \
                mock.patch.object(zero_proxy, 'fetch', side_effect=zero_proxy.Unavailable('ACCESS_REFUSED')):
            response = call(zero_proxy.status, 'GET', 'status')
        body = response.body.decode('utf-8')
        self.assertEqual(response.status_code, 200)
        self.assertNotIn(SECRET, body)
        self.assertEqual(json.loads(body)['site'], 'ACCESS_REFUSED')
        with mock.patch.object(zero_proxy, '_secret', lambda name: None):
            self.assertEqual(json.loads(call(zero_proxy.status, 'GET', 'status').body)['site'], 'NOT_CONFIGURED')

    def test_dashboard_prefix_is_stripped_from_secrets(self):
        with mock.patch.dict('os.environ', {'ZERO_CF_ACCESS_CLIENT_ID': 'CF-Access-Client-Id: abc.access'}):
            self.assertEqual(zero_proxy._secret('CF_ACCESS_CLIENT_ID'), 'abc.access')


def feed(*items):
    body = ''.join(f'<item><title>{t}</title><link>{l}</link><pubDate>{p}</pubDate><source url="https://x.example">{s}</source></item>' for t, l, p, s in items)
    return ('<?xml version="1.0"?><rss><channel>' + body + '</channel></rss>').encode()


class HeadlineTests(unittest.TestCase):
    NOW = datetime(2026, 10, 13, 9, 0, tzinfo=timezone.utc)

    def setUp(self):
        zero_proxy._cache.clear(); zero_proxy._failed.clear()

    def stamp(self, hours):
        return (self.NOW - timedelta(hours=hours)).strftime('%a, %d %b %Y %H:%M:%S GMT')

    def test_only_trusted_fresh_https_politics_economy_titles_survive_with_one_line_per_story(self):
        body = feed(('Fed holds rates steady - Reuters', 'https://news.google.com/rss/articles/r', self.stamp(1), 'Reuters'),
                    ('Fed holds interest rates steady as inflation cools - Bloomberg.com', 'https://news.google.com/rss/articles/b', self.stamp(2), 'Bloomberg.com'),
                    ('Celebrity gossip of the day - Daily Gossip', 'https://n.example/g', self.stamp(1), 'Daily Gossip'),
                    ('Old Reuters story - Reuters', 'https://n.example/o', self.stamp(60), 'Reuters'),
                    ('Plain http - Reuters', 'http://n.example/p', self.stamp(1), 'Reuters'),
                    ('금리 동결 한은 총재 발언 - 연합뉴스', 'https://n.example/y', self.stamp(3), '연합뉴스'))
        value = zero_headlines.collect(self.NOW, fetch=lambda url: body, cached=lambda row: (True, '연준 금리 동결'))
        self.assertEqual(value['failed'], [])
        titles = {row['title'] for row in value['items']}
        self.assertEqual(titles, {'Fed holds rates steady', '금리 동결 한은 총재 발언'}, 'duplicates collapse to the best-ranked publisher; untrusted, stale and http rows are dropped')
        self.assertEqual({row['publisher'] for row in value['items']}, {'Reuters', '연합뉴스'})
        self.assertTrue(all(row['url'].startswith('https://') for row in value['items']))

    def test_dedupe_keeps_the_higher_ranked_publisher_even_when_it_is_older(self):
        rows = [{'title': '신현송 한은 총재 중·일 중앙은행 총재와 경제동향 논의', 'publisher': '연합뉴스', 'published_at': '2026-10-13T08:00:00+00:00'},
                {'title': '신현송 총재 日 우에다 中 판궁성과 경제 금융 동향 논의', 'publisher': '연합인포맥스', 'published_at': '2026-10-13T08:30:00+00:00'},
                {'title': 'Bearish Bets Dominate Treasuries Before Key Inflation Data', 'publisher': 'Bloomberg.com', 'published_at': '2026-10-13T08:10:00+00:00'},
                {'title': 'ECB Not Seeing Second-Round Inflation Effects, Lagarde Says', 'publisher': 'Bloomberg.com', 'published_at': '2026-10-13T08:20:00+00:00'}]
        kept = zero_headlines.dedupe(rows)
        self.assertEqual(len(kept), 3)
        self.assertEqual([row['publisher'] for row in kept if '신현송' in row['title']], ['연합뉴스'])

    def test_a_failing_feed_is_reported_by_market(self):
        def fetch(url):
            raise OSError('SECRET-TOKEN-XYZ-31415')
        value = zero_headlines.collect(self.NOW, fetch=fetch)
        self.assertEqual((value['items'], value['failed']), ([], ['미국', '한국']))
        self.assertNotIn('SECRET', json.dumps(value))

    def test_route_serves_cached_headlines_and_never_caches_total_failure(self):
        good = {'schema_version': 1, 'items': [{'title': 'T'}], 'failed': []}
        with mock.patch.object(zero_headlines, 'collect', return_value=good) as collect:
            first, second = call(zero_proxy.api, 'GET', 'api/headlines'), call(zero_proxy.api, 'GET', 'api/headlines')
        self.assertEqual((json.loads(first.body), second.body), (good, first.body))
        collect.assert_called_once()
        zero_proxy._cache.clear(); zero_proxy._failed.clear()
        with mock.patch.object(zero_headlines, 'collect', return_value={'items': [], 'failed': ['미국', '한국']}):
            response = call(zero_proxy.api, 'GET', 'api/headlines')
        self.assertEqual((response.status_code, json.loads(response.body)), (503, {'error': 'HEADLINES_UNAVAILABLE'}))
        self.assertNotIn('headlines', zero_proxy._cache)
        self.assertEqual(call(zero_proxy.api, 'POST', 'api/headlines').status_code, 403)

class BuildTests(unittest.TestCase):
    def test_invalid_build_source_preserves_current_output(self):
        import tempfile
        import build_ui
        with tempfile.TemporaryDirectory() as tmp:
            output = Path(tmp) / 'ui'
            output.mkdir()
            marker = output / 'keeper.txt'
            marker.write_text('keep', encoding='utf-8')
            with mock.patch.object(build_ui, 'OUT', output):
                with self.assertRaisesRegex(ValueError, 'HOSTED_SOURCE_MISSING'):
                    build_ui.build(Path(tmp) / 'missing')
                self.assertEqual(marker.read_text(encoding='utf-8'), 'keep')

    def test_failed_build_preflight_preserves_existing_ui(self):
        import tempfile
        import build_ui
        import subprocess
        for scenario in ('invalid-api', 'missing-manifest', 'late-git-error'):
            with self.subTest(scenario=scenario), tempfile.TemporaryDirectory() as tmp:
                source, output = Path(tmp) / 'source', Path(tmp) / 'ui'
                (source / 'assets').mkdir(parents=True)
                (source / 'index.html').write_text('<html data-zero-hosted="true"></html>', encoding='utf8')
                if scenario != 'missing-manifest':
                    (source / 'assets/manifest.webmanifest').write_text('{}', encoding='utf8')
                output.mkdir()
                marker = output / 'keeper.txt'
                marker.write_bytes(b'KEEP_CURRENT_UI')
                def committed(args, **kwargs):
                    if args[-1] == 'HEAD:zero/data/research_connections.json':
                        raise subprocess.CalledProcessError(1, ['git'])
                    return mock.Mock(stdout='{}')
                with mock.patch.object(build_ui, 'OUT', output), mock.patch.object(build_ui, 'EXTRAS', Path(tmp) / 'extras'), mock.patch.dict('os.environ', {'ZERO_LOBBY_API': 'invalid' if scenario == 'invalid-api' else ''}), mock.patch.object(build_ui.subprocess, 'run', side_effect=committed):
                    with self.assertRaises((SystemExit, OSError, subprocess.CalledProcessError)):
                        build_ui.build(source, checkout=Path(tmp) / 'checkout' if scenario == 'late-git-error' else None)
                self.assertTrue(marker.exists(), 'failed input validation must preserve existing UI')
                self.assertEqual(marker.read_bytes(), b'KEEP_CURRENT_UI')

    def test_ui_is_the_hosted_original_with_relative_paths(self):
        html = (ROOT / 'ui' / 'index.html').read_text(encoding='utf-8')
        self.assertIn('data-zero-hosted="true"', html)
        self.assertNotIn('data-zero-public', html)
        self.assertFalse((ROOT / 'ui' / 'assets' / 'public.js').exists())
        for path in list((ROOT / 'ui').rglob('*.js')) + list((ROOT / 'ui').rglob('*.html')) + list((ROOT / 'ui').rglob('*.css')):
            self.assertIsNone(re.search(r"""['"`(]/(api|assets)/""", path.read_text(encoding='utf-8')), path.name)

    def test_ui_files_are_revalidated_on_every_load(self):
        scope = {'type': 'http', 'method': 'GET', 'path': '/index.html', 'root_path': '', 'query_string': b'', 'headers': []}
        app = zero_proxy._UI(directory=zero_proxy.UI, html=True)
        response = asyncio.run(app.get_response('index.html', scope))
        self.assertEqual(response.headers['Cache-Control'], 'no-cache')

    def test_frame_is_pinned_to_the_viewport_so_no_dark_band_shows(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_file(str(ROOT / 'zero_page.py'), default_timeout=240).run()
        css = ''.join(block.value for block in app.markdown)
        for rule in ('position:fixed!important', 'inset:0!important', 'height:100dvh!important', 'overflow:hidden!important',
                     'background:#f2f4f6!important'):
            self.assertIn(rule, css)

    def test_page_script_renders(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_file(str(ROOT / 'zero_page.py'), default_timeout=240).run()
        self.assertFalse(app.exception)

    def test_no_secrets_file_in_repo(self):
        self.assertFalse((ROOT / '.streamlit' / 'secrets.toml').exists())
        self.assertIn('secrets.toml', (ROOT / '.gitignore').read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
