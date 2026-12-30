"""Bridge from /zero/api/* to the ZERO Cloudflare site.

Owner decision 2026-10-13: the whole ZERO view is public (account figures included) and the hosted
quote refresh is enabled. Account refresh and office job submission stay on the owner's PC only, so
every write is refused here. The Cloudflare Access service token stays on the server (Streamlit
Secrets or ZERO_* environment variables); errors are fixed codes, never provider bodies.
"""
from concurrent.futures import Future, TimeoutError as FutureTimeout
import asyncio
import gzip
import io
import json
import os
import re
import threading
import time
import xml.etree.ElementTree as ET
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlsplit

from starlette.concurrency import run_in_threadpool
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

import zero_charts
import zero_headlines
import zero_discovery
import zero_research
import zero_rankings
import zero_stockinfo
import zero_stocknews

DEFAULT_SITE = 'https://zero-portfolio.zero-cloudflare.workers.dev'
UI = Path(__file__).parent / 'ui'
RANGES = {'1D', '1W', '1M', '3M', '1Y', '5Y'}
IDENTITY = re.compile(r'(US:[A-Z][A-Z0-9.-]{0,14}|KR:\d{6})')
# path -> cache seconds; everything else is refused. live-quotes is the hosted "시세 새로고침".
# Only what the screens read is open; the site's team, office, fund and advice routes stay closed here.
PLAIN = {'/api/portfolio': 60, '/api/research': 1800, '/api/desk': 1800, '/api/tqqq': 1800, '/api/live-quotes': 20}
MAX_BYTES = 12_000_000
TRENDS_SECONDS = 3600
STOCK_SECONDS = 60
NEWS_SECONDS = 300
HEADLINES_SECONDS = 60  # live news-search titles; collected here, not on the Cloudflare site

RETRY_SECONDS = 15  # a failed load is not repeated sooner
STALE_SECONDS = 6 * 3600  # how long an expired answer may stand in for a failing source; every answer carries its own dates

_cache, _pending, _failed, _lock = {}, {}, {}, threading.Lock()
_upstream_slots = threading.BoundedSemaphore(4)
_local_slots = threading.BoundedSemaphore(6)  # a stalled Cloudflare site must not block rankings, stock facts and headlines
_quote_slots = threading.BoundedSemaphore(8)
_signal_slots = threading.BoundedSemaphore(3)
SIGNAL_DEADLINE_SECONDS = 9


class Unavailable(Exception):
    """A fixed reason code; never a provider body or exception text."""


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None  # an Access login redirect means the token is wrong; never follow it


def _secret(name):
    try:
        import streamlit as st
        value = st.secrets.get(name)
    except Exception:  # no secrets file (local run)
        value = None
    value = value or os.environ.get('ZERO_' + name)
    # The Cloudflare dashboard copies values as "CF-Access-Client-Id: ..."; keep only the value.
    return re.sub(r'^\s*CF-Access-Client-(Id|Secret)\s*:\s*', '', value, flags=re.I).strip() if isinstance(value, str) else None


def fetch(path):
    client_id, secret = _secret('CF_ACCESS_CLIENT_ID'), _secret('CF_ACCESS_CLIENT_SECRET')
    if not (client_id and secret):
        raise Unavailable('NOT_CONFIGURED')
    base = (_secret('SITE_URL') or DEFAULT_SITE).rstrip('/')
    try:
        site = urlsplit(base)
        if (site.scheme != 'https' or not site.hostname or site.username is not None
                or site.password is not None or site.query or site.fragment or site.port == 0
                or '\\' in base or any(ord(char) < 33 for char in base)):
            raise ValueError
        request = urllib.request.Request(base + path, headers={
            'CF-Access-Client-Id': client_id, 'CF-Access-Client-Secret': secret, 'User-Agent': 'zero-streamlit/3'})
    except (ValueError, UnicodeError):
        raise Unavailable('BAD_SITE') from None
    try:
        if path.startswith('/api/ownership'):
            from zero.realtime_stock_quote import _read_body
            body = _read_body(request, deadline=time.monotonic() + 8, limit=2_000_000)
            gzipped = body.startswith(b'\x1f\x8b')
        else:
            with urllib.request.build_opener(_NoRedirect()).open(request, timeout=15) as response:
                body = response.read(MAX_BYTES + 1)
                gzipped = response.headers.get('Content-Encoding') == 'gzip'
    except urllib.error.HTTPError as error:
        # 3xx = Access refused the token (login redirect); others are the site's own status.
        raise Unavailable('ACCESS_REFUSED' if 300 <= error.code < 400 else f'SITE_HTTP_{error.code}') from None
    except Exception:
        raise Unavailable('SITE_UNREACHABLE') from None
    try:
        if len(body) > MAX_BYTES:
            raise ValueError
        if gzipped:
            with gzip.GzipFile(fileobj=io.BytesIO(body)) as stream:
                body = stream.read(MAX_BYTES + 1)
            if len(body) > MAX_BYTES:
                raise ValueError
        data = json.loads(body)
        json.dumps(data, allow_nan=False)
    except Exception:
        raise Unavailable('SITE_INVALID') from None
    if not isinstance(data, dict):
        raise Unavailable('SITE_INVALID')
    return data


def _upstream(path, query):
    """Map an allowed request to (upstream path, cache seconds) or raise."""
    if path in ('/api/ownership', '/api/ownership/companies'):
        if not query:
            return path, 60
        if path == '/api/ownership' and 'code' in query and set(query) <= {'code', 'page', 'revision'}:
            code, page, revision = query['code'], query.get('page', '1'), query.get('revision')
            if (re.fullmatch(r'[0-9A-Z]{6}', code) and re.fullmatch(r'[1-9]\d{0,3}', page)
                    and (revision is None or re.fullmatch(r'[a-f0-9]{64}', revision))):
                return f"/api/ownership?code={code}&page={page}" + (f"&revision={revision}" if revision else ''), 60
        raise Unavailable('NOT_PUBLIC')
    if path in PLAIN and not query:
        return path, PLAIN[path]
    if path == '/api/chart' and set(query) == {'identity', 'range'} and IDENTITY.fullmatch(query['identity']) and query['range'] in RANGES:
        return f"/api/chart?identity={quote(query['identity'], safe='')}&range={query['range']}", 300
    if path == '/api/company-news' and set(query) == {'identity'} and IDENTITY.fullmatch(query['identity']):
        return f"/api/company-news?identity={quote(query['identity'], safe='')}", 900
    if path == '/api/market-card' and set(query) == {'identity'} and IDENTITY.fullmatch(query['identity']):
        return f"/api/market-card?identity={quote(query['identity'], safe='')}", 60
    raise Unavailable('NOT_PUBLIC')


def _cached(key, seconds, load, *, wait_seconds=60, slots=None):
    slots = slots or _local_slots
    with _lock:
        now, hit = time.monotonic(), _cache.get(key)
        if hit and hit[0] > now:
            return hit[1]
        stale = hit[1] if hit and hit[0] + STALE_SECONDS > now else None
        failed = _failed.get(key)
        if failed and failed[0] > now:
            if stale is not None:
                return stale
            raise Unavailable(failed[1])
        waiting = _pending.get(key)
        owner = waiting is None
        if owner:
            waiting = _pending[key] = Future()
    if not owner:
        try:
            return waiting.result(timeout=wait_seconds)
        except FutureTimeout:
            raise Unavailable('BRIDGE_BUSY') from None
    try:
        if not slots.acquire(timeout=2):
            raise Unavailable('BRIDGE_BUSY')
        try:
            body = load()
        finally:
            slots.release()
        with _lock:
            if len(_cache) > 400:  # keep the few large shared answers; drop the per-stock ones
                for old in [name for name in _cache if name not in PLAIN]:
                    del _cache[old]
            _cache[key] = (time.monotonic() + seconds, body)
            _failed.pop(key, None)
        waiting.set_result(body)
        return body
    except Exception as error:
        if isinstance(error, Unavailable) and str(error) != 'BRIDGE_BUSY':
            with _lock:
                if len(_failed) > 400:
                    _failed.clear()
                _failed[key] = (time.monotonic() + RETRY_SECONDS, str(error))
        if stale is not None:
            waiting.set_result(stale)
            return stale
        waiting.set_exception(error)
        raise
    finally:
        with _lock:
            _pending.pop(key, None)


def _public_view(path, body):
    """Leave out stored tables the screens do not read, and rank Korean market values by the latest published closes."""
    if path == '/api/desk':
        return {key: value for key, value in body.items() if key not in ('companies', 'charts')}
    if path == '/api/research' and isinstance(body.get('universes'), list):
        try:
            return {**body, 'universes': zero_rankings.fresh_universes(body['universes'])}
        except Exception:  # the published closes are not readable now; the stored list keeps its own date
            return body
    return body


def get_public(path, query):
    upstream, seconds = _upstream(path, query)
    body = _cached(upstream, seconds, lambda: json.dumps(_public_view(path, fetch(upstream)), ensure_ascii=False, separators=(',', ':')).encode('utf-8'),
                   wait_seconds=10 if path.startswith('/api/ownership') else 60, slots=_upstream_slots)
    if path == '/api/desk':
        return json.dumps(zero_research.overlay(json.loads(body), copy=False), ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return body


def get_calendar():
    """Home needs only release dates; the full desk is about 218 KB on the wire (2026-11-14)."""
    desk = json.loads(get_public('/api/desk', {}))
    items = [{key: row.get(key) for key in ('id', 'name', 'country', 'next_release_kst')}
             for row in desk.get('macro') or [] if isinstance(row, dict) and isinstance(row.get('next_release_kst'), str)]
    return json.dumps({'schema_version': 1, 'scope': 'MACRO_RELEASE_CALENDAR', 'items': items},
                      ensure_ascii=False, separators=(',', ':')).encode('utf-8')


def get_headlines():
    def load():
        value = zero_headlines.collect()
        if not value['items'] and len(value['failed']) == len({q[0] for q in zero_headlines.QUERIES}):
            raise Unavailable('HEADLINES_UNAVAILABLE')
        return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return _cached('headlines', HEADLINES_SECONDS, load)


def get_rankings():
    def load():
        try:
            value = zero_rankings.collect()
        except Exception:  # the provider's text never reaches the client or the cache
            raise Unavailable('RANK_UNAVAILABLE') from None
        return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return _cached('market-rank', STOCK_SECONDS, load)


def get_listings():
    def load():
        try:
            value = zero_rankings.listings()
        except Exception:  # the provider's text never reaches the client or the cache
            raise Unavailable('LISTINGS_UNAVAILABLE') from None
        return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return _cached('listings', NEWS_SECONDS, load)


def get_stock_info(code):
    def load():
        try:
            value = zero_stockinfo.collect(code)
        except Exception:  # the provider's text never reaches the client or the cache
            raise Unavailable('STOCK_UNAVAILABLE') from None
        return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return _cached('stock-info:' + code, STOCK_SECONDS, load)


def get_korean_chart(identity, chart_range):
    def load():
        try:
            value = zero_charts.collect(identity, chart_range)
        except Exception:  # the provider's text never reaches the client or the cache
            raise Unavailable('CHART_UNAVAILABLE') from None
        return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return _cached(f'chart:{identity}:{chart_range}', STOCK_SECONDS, load)


def get_stock_news(code):
    def load():
        try:
            value = zero_stocknews.collect(code)
        except Exception:  # the provider's text never reaches the client or the cache
            raise Unavailable('STOCK_NEWS_UNAVAILABLE') from None
        return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return _cached('stock-news:' + code, NEWS_SECONDS, load)


def get_trends():
    def load():
        try:
            value = zero_discovery.collect_trends()
        except (OSError, ValueError, ET.ParseError):
            value = zero_discovery.filtered_trends(failed=True)
        value = zero_discovery.filtered_trends(value, failed=value.get('state') == 'UNAVAILABLE')
        return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return _cached('trends', TRENDS_SECONDS, load)


async def _quote_response(function, *args):
    from zero.realtime_stock_quote import QUOTE_DEADLINE_SECONDS
    deadline = time.monotonic() + QUOTE_DEADLINE_SECONDS

    def expired():
        return JSONResponse({'error': 'QUOTE_DEADLINE'}, status_code=503, headers={'Cache-Control': 'no-store'})

    slots = _quote_slots
    if not slots.acquire(blocking=False):
        return expired()
    state, lock = {'started': False, 'released': False}, threading.Lock()

    def run():
        with lock:
            if state['released']:
                return 503, {'error': 'QUOTE_DEADLINE'}
            state['started'] = True
        try:
            return function(*args, deadline=deadline)
        finally:
            with lock:
                if not state['released']:
                    state['released'] = True
                    slots.release()

    def settled(task):
        with lock:
            if not state['started'] and not state['released']:
                state['released'] = True
                slots.release()
        if not task.cancelled():
            task.exception()

    task = asyncio.create_task(run_in_threadpool(run))
    task.add_done_callback(settled)
    try:
        done, _ = await asyncio.wait({task}, timeout=max(0, deadline + .25 - time.monotonic()))
    except asyncio.CancelledError:
        task.cancel()
        raise
    if not done:
        # Cancelling a pool await does not stop its thread; run() owns the occupied slot.
        task.cancel()
        return expired()
    if task.cancelled() or time.monotonic() >= deadline:
        return expired()
    status_code, body = task.result()
    return JSONResponse(body, status_code=status_code, headers={'Cache-Control': 'public, max-age=15'})


async def _signal_response(function):
    deadline = time.monotonic() + SIGNAL_DEADLINE_SECONDS
    headers = {'Cache-Control': 'no-store', 'X-Content-Type-Options': 'nosniff'}

    def expired():
        return JSONResponse({'error': 'SIGNAL_DEADLINE'}, status_code=503, headers=headers)

    slots = _signal_slots
    if not slots.acquire(blocking=False):
        return expired()
    state, lock = {'started': False, 'released': False}, threading.Lock()

    def run():
        with lock:
            if state['released']:
                return 503, {'error': 'SIGNAL_DEADLINE'}
            state['started'] = True
        try:
            if time.monotonic() >= deadline:
                return 503, {'error': 'SIGNAL_DEADLINE'}
            return function(deadline=deadline - .25)
        finally:
            with lock:
                if not state['released']:
                    state['released'] = True
                    slots.release()

    def settled(task):
        with lock:
            if not state['started'] and not state['released']:
                state['released'] = True
                slots.release()
        if not task.cancelled():
            task.exception()

    task = asyncio.create_task(run_in_threadpool(run))
    task.add_done_callback(settled)
    try:
        done, _ = await asyncio.wait({task}, timeout=max(0, deadline + .25 - time.monotonic()))
    except asyncio.CancelledError:
        task.cancel()
        raise
    if not done:
        # A thread or cancellation-resistant pool job retains its slot until it exits.
        task.cancel()
        return expired()
    if task.cancelled() or time.monotonic() >= deadline:
        return expired()
    status_code, body = task.result()
    if status_code == 200:
        headers['Cache-Control'] = 'public, max-age=120'
    return JSONResponse(body, status_code=status_code, headers=headers)


async def api(request):
    path = '/api/' + request.path_params['path']
    if request.method != 'GET':
        # Account refresh and office requests run only on the owner's PC.
        return JSONResponse({'error': 'OWNER_PC_ONLY'}, status_code=403)
    query = dict(request.query_params)
    if len(query) != len(request.query_params.multi_items()):
        return JSONResponse({'error': 'NOT_PUBLIC'}, status_code=404)
    try:
        if path == '/api/trends' and not query:
            body = await run_in_threadpool(get_public_trends)
        elif path == '/api/calendar' and not query:
            body = await run_in_threadpool(get_calendar)
        elif path == '/api/headlines' and not query:
            body = await run_in_threadpool(get_headlines)
        elif path == '/api/stock-info' and set(query) == {'code'} and zero_stockinfo.CODE.fullmatch(query['code']):
            body = await run_in_threadpool(get_stock_info, query['code'])
        elif (path == '/api/chart' and set(query) == {'identity', 'range'} and query['range'] in zero_charts.DAYS
              and zero_charts.IDENTITY.fullmatch(query['identity'])):
            body = await run_in_threadpool(get_korean_chart, query['identity'], query['range'])
        elif path == '/api/stock-news' and set(query) == {'code'} and zero_stocknews.CODE.fullmatch(query['code']):
            body = await run_in_threadpool(get_stock_news, query['code'])
        elif path == '/api/market-rank' and not query:
            body = await run_in_threadpool(get_rankings)
        elif path == '/api/listings' and not query:
            body = await run_in_threadpool(get_listings)
        elif path == '/api/macro':
            from zero.macro_indicators import get_macro_indicators
            desk = json.loads(await run_in_threadpool(get_public, '/api/desk', {}))
            return JSONResponse({'macro': get_macro_indicators(search=query.get('q'), country=query.get('country', 'ALL'), category=query.get('category', 'ALL'), items=desk.get('macro', []))})
        elif path in ('/api/governance', '/api/premarket', '/api/market-watch') and not query:
            # 분쟁 레이더(DART 공개 RSS)와 장 전 점검표(Yahoo 일봉). 둘 다 키 없이 서버에서 모아 짧게 캐시한다.
            def build_view(*, deadline):
                if path == '/api/governance':
                    from zero.governance_radar import get_governance_radar as collect
                elif path == '/api/market-watch':
                    from zero.market_watch import get_market_watch as collect
                else:
                    from zero.premarket import get_premarket as collect
                return collect(deadline=deadline)
            return await _signal_response(build_view)
        elif path == '/api/decade' and not query:
            from zero.decade_reference import get_decade_reference
            status_code, body = await run_in_threadpool(get_decade_reference)
            return JSONResponse(body, status_code=status_code, headers={'Cache-Control': 'public, max-age=600'})
        elif path == '/api/fx' and not query:
            from zero.realtime_market_pulse import get_fx_reference
            status_code, body = await run_in_threadpool(get_fx_reference)
            return JSONResponse(body, status_code=status_code, headers={'Cache-Control': 'public, max-age=600' if status_code == 200 else 'no-store'})
        elif path == '/api/market/quote':
            from zero.realtime_stock_quote import get_quote_response
            full_path = path + ('?' + request.url.query if request.url.query else '')
            return await _quote_response(get_quote_response, full_path)
        elif path == '/api/live-quotes':
            from zero.realtime_stock_quote import get_live_quotes_endpoint
            return await _quote_response(get_live_quotes_endpoint, None)
        else:
            body = await run_in_threadpool(get_public, path, query)
    except Unavailable as error:
        code = str(error)
        return JSONResponse({'error': code}, status_code=404 if code == 'NOT_PUBLIC' else 503)
    except Exception as error:  # report the exception class only, never its message
        return JSONResponse({'error': 'BRIDGE_ERROR', 'kind': type(error).__name__}, status_code=500)
    return Response(body, media_type='application/json; charset=utf-8', headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff'})


def _status():
    client_id, secret = _secret('CF_ACCESS_CLIENT_ID'), _secret('CF_ACCESS_CLIENT_SECRET')
    shape = {'id_set': bool(client_id), 'id_looks_valid': bool(client_id and re.fullmatch(r'[0-9a-f]{32}(\.access)?', client_id)),
             'secret_set': bool(secret), 'secret_length_ok': bool(secret and len(secret) >= 40),
             'placeholder': '...' in (client_id or '') + (secret or '')}
    try:
        if not client_id or not secret:
            raise Unavailable('NOT_CONFIGURED')
        get_public('/api/portfolio', {})
        site = 'OK'
    except Unavailable as error:
        site = str(error)
    try:
        closes = zero_rankings.listings()['base_date']
    except Exception:
        closes = None
    return {**shape, 'site': site, 'closes_date': closes, 'research': zero_research.health(), 'bridge_version': '0.6.59', 'translation_diagnostic': zero_discovery.get_diagnostic()}


async def status(request):
    # Always 200 because Community Cloud rewrites app error statuses; key values are never included.
    return JSONResponse(await run_in_threadpool(_status), headers={'Cache-Control': 'no-store', 'Referrer-Policy': 'no-referrer', 'X-Content-Type-Options': 'nosniff'})


async def to_ui(request):
    return RedirectResponse('zero/', status_code=307)


class _UI(StaticFiles):
    # Revalidate every load (cheap 304 via ETag) so a redeploy is seen at once, not after heuristic caching.
    async def get_response(self, path, scope):
        response = await super().get_response(path, scope)
        response.headers['Cache-Control'] = 'no-cache'
        response.headers['Referrer-Policy'] = 'no-referrer'
        response.headers['X-Content-Type-Options'] = 'nosniff'
        auth_origin = os.environ.get('ZERO_AUTH_SUPABASE_ORIGIN', 'https://txhozsfszjryasemyecx.supabase.co').strip().rstrip('/')
        auth_origin = ' ' + auth_origin if re.fullmatch(r'https://[a-z0-9]{20}\.supabase\.co', auth_origin) else ''
        response.headers['Content-Security-Policy'] = f"default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' https: data:; font-src 'self'; connect-src 'self' https://zero-lobby.zero-cloudflare.workers.dev wss://zero-lobby.zero-cloudflare.workers.dev https://api.open-meteo.com https://date.nager.at{auth_origin}; object-src 'none'; base-uri 'self'; frame-ancestors 'self'"
        return response


import zero_lwc

# '/' is left to the Streamlit page: Community Cloud shows the app frame only after that page reports ready.
routes = [*zero_lwc.routes,
    Route('/zero/status', status),
    Route('/zero/api/{path:path}', api, methods=['GET', 'POST', 'PUT', 'DELETE', 'PATCH']),
    Route('/zero', to_ui),
    Mount('/zero', app=_UI(directory=UI, html=True)),
]

_trend_service = None


def configure_trends(service):
    """Trusted startup injection only; never called by a public request."""
    from zero_trends import TrendService
    if not isinstance(service, TrendService):
        raise ValueError('TREND_SERVICE_INVALID')
    global _trend_service
    _trend_service = service


def get_public_trends():
    global _trend_service
    if _trend_service is None:
        from zero_trends import TrendService
        _trend_service = TrendService()
    service = _trend_service
    def load():
        result = service.get_trends()
        live = [row for provider in result['providers'] if provider['state'] == 'AVAILABLE'
                for row in provider['items']]
        stamps = [provider['retrieved_at'] for provider in result['providers']
                  if provider['state'] == 'AVAILABLE' and provider['retrieved_at']]
        result.update(state='AVAILABLE' if live else 'UNAVAILABLE', items=live,
                      retrieved_at=max(stamps) if stamps else None,
                      source_label='공식 검색 관심·인기 영상 참고 · 전체 검색 순위 아님')
        return json.dumps(result, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return _cached(('public-trends', service), TRENDS_SECONDS, load)
