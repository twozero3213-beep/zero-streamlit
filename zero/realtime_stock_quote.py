# -*- coding: utf-8 -*-
"""Real-time Stock Quote Provider for ZERO.

Integrates:
1. Toss Securities Open API (openapi.tossinvest.com) - Primary for KR & US
2. Korea Investment & Securities mock Open API (openapivts.koreainvestment.com) - Secondary
3. Financial Services Commission daily closing prices (apis.data.go.kr) - latest published close for KR, not real time
4. Yahoo Finance Chart API - Fallback for US

Features:
- In-memory thread-safe caching (TTL 15s for quotes, token renewal based on expires_in)
- Zero credentials leak: Reads from env / zero.env locally, never returns secrets
- Normalizes output format with market, currency, current_price, change, change_percent, timestamp
"""
import base64
from datetime import datetime, timedelta, timezone
import json
import math
import os
from pathlib import Path
import re
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit
import urllib.request
import urllib.error

# Regex patterns
RE_KR_CODE = re.compile(r"^\d{6}$")
RE_KR_LISTED = re.compile(r"^\d[0-9A-Z]{5}$")  # newer listings carry letters, such as 0001A0
RE_US_CODE = re.compile(r"^[A-Z][A-Z0-9.-]{0,14}$")
RE_IDENTITY = re.compile(r"^(KR:\d{6}|US:[A-Z][A-Z0-9.-]{0,14})$")

_STOCK_NAMES_KR = {
    "005930": "삼성전자",
    "000660": "SK하이닉스",
    "035420": "NAVER",
    "035720": "카카오",
    "005380": "현대차",
    "000270": "기아",
    "068270": "셀트리온",
    "005490": "POSCO홀딩스",
    "105560": "KB금융",
    "055550": "신한지주",
}

_STOCK_NAMES_US = {
    "NVDA": "NVIDIA",
    "AAPL": "Apple",
    "MSFT": "Microsoft",
    "GOOGL": "Alphabet A",
    "AMZN": "Amazon",
    "TSLA": "Tesla",
    "AVGO": "Broadcom",
    "SPY": "SPDR S&P 500 ETF",
    "QQQ": "Invesco QQQ",
    "BIL": "SPDR 1-3 Month T-Bill",
}

# Cache containers
_QUOTE_CACHE = {}  # symbol -> (quote_dict, expire_timestamp)
_TOSS_TOKEN_CACHE = {"token": None, "expires_at": 0}
_KIS_TOKEN_CACHE = {"token": None, "expires_at": 0}
_CACHE_LOCK = threading.Lock()
QUOTE_TTL_SECONDS = 15
MAX_QUOTE_BATCH = 30
MAX_QUOTE_CACHE = 512
QUOTE_DEADLINE_SECONDS = 8
PROVIDER_TIMEOUT_SECONDS = 2
MAX_QUOTE_HTTP_WORKERS = 8
MAX_QUOTE_BODY_BYTES = 1_000_000
# The commission publishes each close after 13:00 on the next business day, so hourly refreshes are enough.
FSC_SERVICES = ("GetStockSecuritiesInfoService_V3/getStockPriceInfo_V3",
                "GetSecuritiesProductInfoService_V3/getETFPriceInfo_V3",
                "GetSecuritiesProductInfoService_V3/getETNPriceInfo_V3")
FSC_FIELDS = ("basDt", "srtnCd", "itmsNm", "clpr", "vs", "fltRt", "mrktTotAmt", "trPrc", "high52", "low52", "mrktCtg", "trqu", "split_factor")  # the 52-week range and the split factor are computed
# The hosted app holds no data.go.kr key; scripts/publish_fsc_closes.py uploads the same closes from the owner's PC.
FSC_PUBLISHED_URL = "https://raw.githubusercontent.com/twozero3213-beep/zero-streamlit/market-data/fsc_closes.json"
FSC_TTL_SECONDS = 3600
FSC_RETRY_SECONDS = 60
FSC_READ_SECONDS = 10
FSC_WAIT_SECONDS = 5
_FSC = {"quotes": {}, "loading": False, "expires_at": 0, "wait_until": 0}
_FSC_CHANGED = threading.Condition()
_HTTP_SLOTS = threading.BoundedSemaphore(MAX_QUOTE_HTTP_WORKERS)
_HTTP_PENDING = []
_HTTP_LOCK = threading.Lock()

# A socket timeout cannot interrupt DNS or a body that keeps trickling bytes.
_QUOTE_HTTP_CHILD = """
import base64,json,sys,time,urllib.request
class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs): return None
try:
    spec=json.load(sys.stdin)
    end=time.monotonic()+spec['timeout']
    data=None if spec['data'] is None else base64.b64decode(spec['data'])
    req=urllib.request.Request(spec['url'],data=data,headers=spec['headers'],method=spec['method'])
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect())
    with opener.open(req,timeout=spec['timeout']) as response:
        body=bytearray()
        while True:
            if time.monotonic()>=end: raise TimeoutError
            chunk=response.read1(min(65536,spec['limit']+1-len(body)))
            body.extend(chunk)
            if len(body)>spec['limit']: raise ValueError
            if not chunk: break
    sys.stdout.buffer.write(body)
except Exception:
    sys.exit(1)
"""


def _quote_deadline(deadline):
    return time.monotonic() + QUOTE_DEADLINE_SECONDS if deadline is None else deadline


def _reap_quote_http():
    with _HTTP_LOCK:
        for process in list(_HTTP_PENDING):
            if process.poll() is None:
                try:
                    process.kill()
                except OSError:
                    pass
            if process.poll() is not None:
                _HTTP_PENDING.remove(process)
                _HTTP_SLOTS.release()


def _read_json(request, *, deadline):
    end = min(deadline, time.monotonic() + PROVIDER_TIMEOUT_SECONDS)
    value = json.loads(_read_body(request, deadline=end))
    if not isinstance(value, dict):
        raise ValueError("QUOTE_SOURCE_INVALID")
    if time.monotonic() >= end:
        raise TimeoutError("QUOTE_DEADLINE")
    return value


def _read_body(request, *, deadline, limit=MAX_QUOTE_BODY_BYTES):
    if type(limit) is not int or not 0 < limit <= 4_194_304:
        raise ValueError("QUOTE_SOURCE_INVALID")
    end = deadline
    _reap_quote_http()
    if end <= time.monotonic() or not _HTTP_SLOTS.acquire(blocking=False):
        raise TimeoutError("QUOTE_DEADLINE")
    process = None
    try:
        payload = json.dumps({"url": request.full_url, "method": request.get_method(),
                              "headers": dict(request.header_items()),
                              "data": None if request.data is None else base64.b64encode(request.data).decode(),
                              "timeout": max(.001, end - time.monotonic()), "limit": limit}).encode()
        environment = {key: os.environ[key] for key in ("SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP") if key in os.environ}
        process = subprocess.Popen([sys.executable, "-I", "-S", "-X", "utf8", "-c", _QUOTE_HTTP_CHILD],
                                   stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                   env=environment, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        remaining = end - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("QUOTE_DEADLINE")
        try:
            raw, _ = process.communicate(payload, timeout=remaining)
        except subprocess.TimeoutExpired:
            raise TimeoutError("QUOTE_DEADLINE") from None
        if time.monotonic() >= end:
            raise TimeoutError("QUOTE_DEADLINE")
        if process.returncode != 0 or len(raw) > limit:
            raise ValueError("QUOTE_SOURCE_INVALID")
        return raw
    finally:
        if process is not None and process.poll() is None:
            try:
                process.kill()
                process.communicate(timeout=.2)
            except (OSError, subprocess.TimeoutExpired):
                pass
        if process is None or process.poll() is not None:
            _HTTP_SLOTS.release()
        else:
            # A child still alive after cleanup retains its admission until a later reap.
            with _HTTP_LOCK:
                _HTTP_PENDING.append(process)


def _get_zero_env():
    return {}


def _clean_symbol(raw: str) -> tuple[str, str, str]:
    """Parse raw input into (clean_symbol, market, currency).

    e.g. 'KR:005930' -> ('005930', 'KR', 'KRW')
         '005930'    -> ('005930', 'KR', 'KRW')
         'US:NVDA'   -> ('NVDA', 'US', 'USD')
         'NVDA'      -> ('NVDA', 'US', 'USD')
    """
    if not isinstance(raw, str):
        raise ValueError("SYMBOL_INVALID")
    raw = raw.strip().upper()
    if raw.startswith("KR:") and RE_KR_CODE.fullmatch(raw[3:]):
        code = raw[3:]
        return code, "KR", "KRW"
    elif raw.startswith("US:") and RE_US_CODE.fullmatch(raw[3:]):
        code = raw[3:]
        return code, "US", "USD"
    elif RE_KR_CODE.fullmatch(raw):
        return raw, "KR", "KRW"
    elif RE_US_CODE.fullmatch(raw):
        return raw, "US", "USD"
    raise ValueError("SYMBOL_INVALID")


def _prune_quote_cache(now):
    """Call under _CACHE_LOCK; expired prices and old identities must not accumulate."""
    for code, (_, expires_at) in list(_QUOTE_CACHE.items()):
        if expires_at <= now:
            del _QUOTE_CACHE[code]
    while len(_QUOTE_CACHE) > MAX_QUOTE_CACHE:
        del _QUOTE_CACHE[next(iter(_QUOTE_CACHE))]


def _get_toss_token(env: dict, *, deadline=None) -> str | None:
    deadline = min(_quote_deadline(deadline), time.monotonic() + PROVIDER_TIMEOUT_SECONDS)
    app_key = env.get("TOSS_APP_KEY")
    secret = env.get("TOSS_SECRET_KEY")
    if not app_key or not secret:
        return None
    now = time.time()
    with _CACHE_LOCK:
        if _TOSS_TOKEN_CACHE["token"] and _TOSS_TOKEN_CACHE["expires_at"] > now + 30:
            return _TOSS_TOKEN_CACHE["token"]

    try:
        creds = base64.b64encode(f"{app_key}:{secret}".encode()).decode()
        req = urllib.request.Request(
            "https://openapi.tossinvest.com/oauth2/token",
            data=b"grant_type=client_credentials",
            headers={
                "Authorization": f"Basic {creds}",
                "Content-Type": "application/x-www-form-urlencoded",
                "User-Agent": "ZERO-Realtime-Quote/1.0",
            },
            method="POST",
        )
        data = _read_json(req, deadline=deadline)
        token = data.get("access_token")
        expires_in = int(data.get("expires_in", 3600))
        if token and time.monotonic() < deadline:
            with _CACHE_LOCK:
                if time.monotonic() >= deadline:
                    return None
                _TOSS_TOKEN_CACHE["token"] = token
                _TOSS_TOKEN_CACHE["expires_at"] = now + expires_in
            return token
    except Exception:
        pass
    return None


def _quote_number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        text = str(value)
        if "," in text and not re.fullmatch(r"[+-]?[0-9]{1,3}(?:,[0-9]{3})+(?:\.[0-9]+)?", text):
            return None
        number = float(text.replace(",", ""))
        return number if math.isfinite(number) else None
    except (ValueError, TypeError):
        return None


def _market_time(value):
    try:
        if type(value) in (int, float) and math.isfinite(value):
            stamp = datetime.fromtimestamp(value, timezone.utc)
        elif isinstance(value, str):
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            if stamp.tzinfo is None:
                return None
        else:
            return None
        epoch = stamp.timestamp()
        return stamp.astimezone(timezone.utc).isoformat() if 0 < epoch <= time.time() + 60 else None
    except (ValueError, OverflowError, OSError):
        return None


def _fetch_from_toss(symbols: list[str], env: dict, *, deadline=None) -> dict[str, dict]:
    """Fetch live prices for a batch of symbols from Toss Securities."""
    deadline = min(_quote_deadline(deadline), time.monotonic() + PROVIDER_TIMEOUT_SECONDS)
    token = _get_toss_token(env, deadline=deadline)
    if not token or not symbols:
        return {}

    results = {}
    try:
        query_syms = ",".join(symbols[:30])
        url = f"https://openapi.tossinvest.com/api/v1/prices?symbols={query_syms}"
        req = urllib.request.Request(
            url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/json",
                "User-Agent": "ZERO-Realtime-Quote/1.0",
            },
            method="GET",
        )
        data = _read_json(req, deadline=deadline)
        for item in data.get("result", []):
            if not isinstance(item, dict):
                continue
            sym = item.get("symbol")
            if not isinstance(sym, str) or sym not in symbols:
                continue
            market = "KR" if RE_KR_CODE.fullmatch(sym) else "US"
            currency = "KRW" if market == "KR" else "USD"
            price = _quote_number(item.get("lastPrice"))
            if item.get("currency", currency) != currency or price is None or price <= 0:
                continue
            results[sym] = {
                "symbol": sym, "identity": f"{market}:{sym}",
                "name": _STOCK_NAMES_KR.get(sym) or _STOCK_NAMES_US.get(sym) or sym,
                "market": market, "currency": currency, "current_price": price,
                "market_time": _market_time(item.get("timestamp")),
                "source": "TOSS_SECURITIES",
            }
    except Exception:
        pass
    return results


def _read_fsc_rows(service, key, **query):
    params = urlencode({"serviceKey": key, "resultType": "json", "pageNo": 1, **query})
    request = urllib.request.Request(f"https://apis.data.go.kr/1160100/{service}?{params}",
                                     headers={"Accept": "application/json", "User-Agent": "ZERO-Daily-Close/1.0"})
    raw = _read_body(request, deadline=time.monotonic() + FSC_READ_SECONDS, limit=4_194_304)
    response = json.loads(raw)["response"]
    if response["header"]["resultCode"] != "00":
        raise ValueError("QUOTE_SOURCE_INVALID")
    rows = (response["body"].get("items") or {}).get("item", [])
    return [row for row in rows if isinstance(row, dict)]


def _fsc_quote(row, date):
    code, price = row.get("srtnCd"), _quote_number(row.get("clpr"))
    if not isinstance(code, str) or not RE_KR_LISTED.fullmatch(code) or row.get("basDt") != date or price is None or price <= 0:
        return None
    diff = _quote_number(row.get("vs"))
    return {
        "symbol": code,
        "identity": f"KR:{code}",
        "name": row.get("itmsNm") or _STOCK_NAMES_KR.get(code, code),
        "market": "KR",
        "currency": "KRW",
        "current_price": price,
        "change": diff,
        "change_percent": _quote_number(row.get("fltRt")),
        "previous_close": _quote_number(price - diff) if diff is not None and price - diff > 0 else None,
        "market_time": None,
        "base_date": f"{date[:4]}-{date[4:6]}-{date[6:]}",
        "market_cap": _quote_number(row.get("mrktTotAmt")),
        "trading_value": _quote_number(row.get("trPrc")),
        "high52": _quote_number(row.get("high52")),
        "low52": _quote_number(row.get("low52")),
        "board": row.get("mrktCtg"),
        "volume": _quote_number(row.get("trqu")),
        "split_factor": _quote_number(row.get("split_factor")),
        "source": "FSC_DAILY_CLOSE",
    }


def _read_published_closes():
    request = urllib.request.Request(FSC_PUBLISHED_URL, headers={"User-Agent": "ZERO-Daily-Close/1.0"})
    data = json.loads(_read_body(request, deadline=time.monotonic() + FSC_READ_SECONDS, limit=4_194_304))
    rows = (dict(zip(FSC_FIELDS, row)) for row in data["rows"])
    found = (_fsc_quote(row, row["basDt"]) for row in rows if re.fullmatch(r"\d{8}", str(row.get("basDt"))))
    return {quote["symbol"]: quote for quote in found if quote}


def _load_fsc_closes(key):
    """Refresh every Korean closing price; a failed table keeps its older rows, which carry their own date."""
    failed = True
    try:
        if not key:
            quotes = _read_published_closes()
            failed = not quotes
            with _FSC_CHANGED:
                _FSC["quotes"].update(quotes)
            return not failed
        begin = (datetime.now(timezone(timedelta(hours=9))) - timedelta(days=14)).strftime("%Y%m%d")
        # Samsung Electronics is listed on every trading day, so its rows give the published dates.
        probe = _read_fsc_rows(FSC_SERVICES[0], key, beginBasDt=begin, likeSrtnCd="005930", numOfRows=14)
        dates = sorted({row["basDt"] for row in probe if re.fullmatch(r"\d{8}", str(row.get("basDt")))}, reverse=True)
        failed = not dates
        for service in FSC_SERVICES:
            quotes = {}
            try:
                for date in dates[:3]:
                    found = (_fsc_quote(row, date) for row in _read_fsc_rows(service, key, basDt=date, numOfRows=5000))
                    quotes = {quote["symbol"]: quote for quote in found if quote}
                    if quotes:
                        break
            except Exception:
                pass
            failed = failed or not quotes
            with _FSC_CHANGED:
                _FSC["quotes"].update(quotes)
                _FSC_CHANGED.notify_all()
    except Exception:
        pass
    finally:
        with _FSC_CHANGED:
            _FSC["loading"] = False
            _FSC["expires_at"] = time.monotonic() + (FSC_RETRY_SECONDS if failed else FSC_TTL_SECONDS)
            _FSC_CHANGED.notify_all()
    return not failed


def _fetch_from_fsc_kr(code: str, env: dict, *, deadline=None) -> dict | None:
    """Latest published closing price from the Financial Services Commission (not a live price)."""
    deadline = _quote_deadline(deadline)
    key = env.get("DATA_GO_KR_SERVICE_KEY") or os.environ.get("DATA_GO_KR_SERVICE_KEY")
    if not RE_KR_LISTED.fullmatch(code):
        return None
    with _FSC_CHANGED:
        now = time.monotonic()
        if not _FSC["loading"] and now >= _FSC["expires_at"]:
            threading.Thread(target=_load_fsc_closes, args=(key,), daemon=True).start()
            _FSC.update(loading=True, wait_until=now + FSC_WAIT_SECONDS)
        # Every waiting symbol shares one limit, so a slow table cannot use up the time for US quotes.
        _FSC_CHANGED.wait_for(lambda: code in _FSC["quotes"] or not _FSC["loading"],
                              timeout=max(0, min(deadline, _FSC["wait_until"]) - time.monotonic()))
        return _FSC["quotes"].get(code)


def daily_close(code):
    """One Korean close and the whole table it belongs to, for the hosted stock facts."""
    quote = _fetch_from_fsc_kr(code, {})
    with _FSC_CHANGED:
        return quote, dict(_FSC["quotes"])


def _get_kis_token(env: dict, *, deadline=None) -> tuple[str | None, str, str]:
    deadline = min(_quote_deadline(deadline), time.monotonic() + PROVIDER_TIMEOUT_SECONDS)
    now = time.time()
    # ZERO keeps KIS on the mock server only (docs/ai-collaboration.md), so real keys are never read here.
    base = "https://openapivts.koreainvestment.com:29443"
    app_key = env.get("KIS_MOCK_APP_KEY")
    app_secret = env.get("KIS_MOCK_APP_SECRET")
    if not app_key or not app_secret:
        return None, base, ""
    with _CACHE_LOCK:
        if _KIS_TOKEN_CACHE["token"] and _KIS_TOKEN_CACHE["expires_at"] > now + 60:
            return _KIS_TOKEN_CACHE["token"], base, app_key

    try:
        body = json.dumps({"grant_type": "client_credentials", "appkey": app_key, "appsecret": app_secret}).encode("utf-8")
        req = urllib.request.Request(
            f"{base}/oauth2/tokenP",
            data=body,
            headers={"Content-Type": "application/json", "User-Agent": "ZERO-KIS/1.0"},
            method="POST",
        )
        data = _read_json(req, deadline=deadline)
        token = data.get("access_token")
        expires_in = int(data.get("expires_in", 86400))
        if token and time.monotonic() < deadline:
            with _CACHE_LOCK:
                if time.monotonic() >= deadline:
                    return None, base, ""
                _KIS_TOKEN_CACHE["token"] = token
                _KIS_TOKEN_CACHE["expires_at"] = now + expires_in
            return token, base, app_key
    except Exception:
        pass
    return None, base, ""


def _fetch_from_kis_kr(code: str, env: dict, *, deadline=None) -> dict | None:
    deadline = min(_quote_deadline(deadline), time.monotonic() + PROVIDER_TIMEOUT_SECONDS)
    token, base_url, app_key = _get_kis_token(env, deadline=deadline)
    if not token or not RE_KR_CODE.fullmatch(code):
        return None
    try:
        url = f"{base_url}/uapi/domestic-stock/v1/quotations/inquire-price?FID_COND_MRKT_DIV_CODE=J&FID_INPUT_ISCD={code}"
        req = urllib.request.Request(
            url,
            headers={
                "content-type": "application/json",
                "authorization": f"Bearer {token}",
                "appkey": app_key,
                "appsecret": env.get("KIS_MOCK_APP_SECRET", ""),
                "tr_id": "FHKST01010100",
                "User-Agent": "ZERO-KIS/1.0",
            },
            method="GET",
        )
        data = _read_json(req, deadline=deadline)
        out = data.get("output", {})
        prpr = out.get("stck_prpr")
        if prpr:
            price = _quote_number(prpr)
            if price is None or price <= 0:
                return None
            vrss = _quote_number(out.get("prdy_vrss"))
            ctrt = _quote_number(out.get("prdy_ctrt"))
            return {
                "symbol": code,
                "identity": f"KR:{code}",
                "name": _STOCK_NAMES_KR.get(code, code),
                "market": "KR",
                "currency": "KRW",
                "current_price": price,
                "change": vrss,
                "change_percent": ctrt,
                "previous_close": _quote_number(price - vrss) if vrss is not None and price - vrss > 0 else None,
                "market_time": None,
                "source": "KIS_SECURITIES",
            }
    except Exception:
        pass
    return None


def _fetch_from_yahoo(symbol: str, market: str, currency: str, *, deadline=None) -> dict | None:
    """Yahoo Finance public chart quote (US only: a wrong Korean suffix returns months-old prices)."""
    deadline = min(_quote_deadline(deadline), time.monotonic() + PROVIDER_TIMEOUT_SECONDS)
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?range=1d&interval=1d"
    try:
        req = urllib.request.Request(
            url,
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            method="GET",
        )
        payload = _read_json(req, deadline=deadline)
        meta = payload.get("chart", {}).get("result", [{}])[0].get("meta", {})
        if meta.get("symbol") != symbol or meta.get("currency") != currency:
            return None
        price = _quote_number(meta.get("regularMarketPrice"))
        prev = _quote_number(meta.get("chartPreviousClose"))
        prev = prev if prev is not None and prev > 0 else None
        if price is not None and price > 0:
            diff = price - prev if prev is not None else None
            rate = _quote_number(diff / prev * 100) if prev is not None else None
            return {
                "symbol": symbol,
                "identity": f"{market}:{symbol}",
                "name": _STOCK_NAMES_US.get(symbol, symbol),
                "market": market,
                "currency": currency,
                "current_price": price,
                "change": round(diff, 2) if diff is not None else None,
                "change_percent": round(rate, 2) if rate is not None else None,
                "previous_close": prev,
                "market_time": _market_time(meta.get("regularMarketTime")),
                "source": "YAHOO_FINANCE",
            }
    except Exception:
        pass
    return None


def _fallback_quote(code, market, currency, env, deadline):
    if time.monotonic() >= deadline:
        return None
    if market == "US":
        return _fetch_from_yahoo(code, market, currency, deadline=deadline)
    quote = _fetch_from_kis_kr(code, env, deadline=deadline)
    if not quote and time.monotonic() < deadline:
        quote = _fetch_from_fsc_kr(code, env, deadline=deadline)
    return quote


def fetch_stock_quote(raw_symbol: str, *, deadline=None) -> dict:
    """Fetch live quote with priority fallback:

    1. Toss Securities (KR & US)
    2. KIS Securities (KR)
    3. Financial Services Commission daily close (KR)
    4. Yahoo Finance (US)
    """
    deadline = _quote_deadline(deadline)
    code, market, currency = _clean_symbol(raw_symbol)
    now = time.time()

    # Check cache
    with _CACHE_LOCK:
        _prune_quote_cache(now)
        cached = _QUOTE_CACHE.get(code)
        if cached and cached[1] > now:
            return cached[0]

    if time.monotonic() >= deadline:
        return None
    env = _get_zero_env()
    toss_res = _fetch_from_toss([code], env, deadline=deadline)
    quote = toss_res.get(code) or _fallback_quote(code, market, currency, env, deadline)

    # 변경: 모든 시세 소스가 실패하면 가짜 가격(OFFLINE_FALLBACK)을 만들지 않고 None을 돌려준다.
    # 이유: 지어낸 가격이 정상 시세처럼 화면·포트폴리오 재계산에 쓰이는 것을 막기 위함.
    if not quote or time.monotonic() >= deadline:
        return None

    with _CACHE_LOCK:
        if time.monotonic() >= deadline:
            return None
        _QUOTE_CACHE[code] = (quote, time.time() + QUOTE_TTL_SECONDS)
        _prune_quote_cache(now)

    return quote


def fetch_multiple_quotes(symbols: list[str], *, deadline=None) -> dict[str, dict]:
    """Fetch multiple quotes optimizing batch requests via Toss first."""
    if not isinstance(symbols, list) or len(symbols) > MAX_QUOTE_BATCH:
        raise ValueError("QUOTE_BATCH_LIMIT")
    parsed = list(dict.fromkeys(_clean_symbol(s) for s in symbols))

    deadline = _quote_deadline(deadline)
    now = time.time()
    results = {}
    missing_codes = []

    with _CACHE_LOCK:
        _prune_quote_cache(now)
        for code, market, curr in parsed:
            cached = _QUOTE_CACHE.get(code)
            if cached and cached[1] > now:
                results[code] = cached[0]
            else:
                missing_codes.append(code)

    if missing_codes and time.monotonic() < deadline:
        env = _get_zero_env()
        toss_res = _fetch_from_toss(missing_codes, env, deadline=deadline)
        with _CACHE_LOCK:
            for code in missing_codes:
                q = toss_res.get(code)
                if q and time.monotonic() < deadline:
                    _QUOTE_CACHE[code] = (q, now + QUOTE_TTL_SECONDS)
                    results[code] = q
            _prune_quote_cache(now)

        for code, market, curr in parsed:
            if code not in results:
                if time.monotonic() >= deadline:
                    break
                quote = _fallback_quote(code, market, curr, env, deadline)
                # 변경: 시세를 못 구한 종목은 결과에서 뺀다(가짜 값으로 채우지 않는다).
                if quote and time.monotonic() < deadline:
                    with _CACHE_LOCK:
                        if time.monotonic() >= deadline:
                            break
                        _QUOTE_CACHE[code] = (quote, time.time() + QUOTE_TTL_SECONDS)
                        _prune_quote_cache(time.time())
                    results[code] = quote

    return results


def get_quote_response(path_or_query: str, *, deadline=None) -> tuple[int, dict]:
    """HTTP router helper for /api/market/quote."""
    deadline = _quote_deadline(deadline)
    try:
        parsed = urlsplit(path_or_query)
        qs = parse_qs(parsed.query)
        symbols_param = qs.get("symbols", [""])[0]
        symbol_param = qs.get("symbol", [""])[0] or qs.get("identity", [""])[0]

        now_iso = datetime.now(timezone.utc).isoformat()
        if symbols_param:
            syms = [s.strip() for s in symbols_param.split(",")]
            quotes = fetch_multiple_quotes(syms, deadline=deadline)
            # 변경: 못 구한 종목은 missing으로 알려 화면이 '시세 없음'을 정직하게 보여 주게 한다.
            missing = []
            for s in syms:
                try:
                    code = _clean_symbol(s)[0]
                except ValueError:
                    code = s
                if code not in quotes:
                    missing.append(code)
            return 200, {"status": "OK", "quotes": quotes, "missing": missing, "timestamp": now_iso}
        # 변경: 기본 종목(삼성전자) 가정은 유지하되, 시세를 못 구하면 503으로 알린다.
        quote = fetch_stock_quote(symbol_param or "005930", deadline=deadline)
        if not quote:
            return 503, {"status": "UNAVAILABLE", "quote": None, "timestamp": now_iso}
        return 200, {"status": "OK", "quote": quote, "timestamp": now_iso}
    except ValueError as error:
        code = "QUOTE_BATCH_LIMIT" if error.args == ("QUOTE_BATCH_LIMIT",) else "SYMBOL_INVALID"
        return 400, {"status": "ERROR", "error": code}
    except Exception:
        return 400, {"status": "ERROR", "error": "QUOTE_REQUEST_INVALID"}


def get_live_quotes_endpoint(store=None, *, deadline=None) -> tuple[int, dict]:
    """Produce the standard /api/live-quotes payload used by the portfolio dashboard."""
    deadline = _quote_deadline(deadline)
    symbols = ['005930', '000660', '035420', 'NVDA', 'SPY', 'BIL']
    if store is not None:
        try:
            snap = store.snapshot() if hasattr(store, 'snapshot') else {}
            scope = ((snap.get('summary') or {}).get('zero_portfolio') or {})
            holdings = scope.get('holdings') or snap.get('holdings') or []
            for h in holdings:
                sym = h.get('symbol')
                if sym and sym not in symbols:
                    try:
                        _clean_symbol(sym)
                    except ValueError:
                        continue
                    symbols.append(sym)
        except Exception:
            pass

    quotes = {}
    for offset in range(0, len(symbols), MAX_QUOTE_BATCH):
        quotes.update(fetch_multiple_quotes(symbols[offset:offset + MAX_QUOTE_BATCH], deadline=deadline))
    now_iso = datetime.now(timezone.utc).isoformat()

    quote_rows = []
    for q in quotes.values():
        row = {
            'market': q['market'],
            'symbol': q['symbol'],
            'currency': q['currency'],
            'price': q['current_price'],
            'market_time': q.get('market_time'),
        }
        if q.get('base_date'):
            row['base_date'] = q['base_date']
        # 변경: 전일 종가를 모르면 현재가로 대신 채우지 않고 키를 뺀다.
        if q.get('previous_close') is not None:
            row['previous_close'] = q['previous_close']
        quote_rows.append(row)

    # 변경: 실제 시세가 하나도 없으면 AVAILABLE로 속이지 않고 503을 돌려준다.
    if not quote_rows:
        return 503, {'schema_version': 1, 'scope': 'PUBLIC_REALTIME_QUOTES', 'state': 'UNAVAILABLE',
                     'checked_at': now_iso, 'quotes': []}

    payload = {
        'schema_version': 1,
        'scope': 'PUBLIC_REALTIME_QUOTES',
        'basis': 'BROKER_OR_DAILY_CLOSE_PRICE',
        'state': 'AVAILABLE',
        'checked_at': now_iso,
        'quotes': quote_rows,
    }
    # 변경: SPY를 실제로 구했을 때만 벤치마크를 싣는다. 환율(fx)은 이 모듈에 실제 출처가 없어
    # 고정값(1400)을 넣지 않고 뺀다. 클라이언트(livePortfolio)는 fx가 없으면 저장된 화면을 유지한다.
    if 'SPY' in quotes:
        spy = quotes['SPY']
        payload['benchmarks'] = {'SP500': {'price': spy['current_price'], 'market_time': spy.get('market_time')}}
    return 200, payload
