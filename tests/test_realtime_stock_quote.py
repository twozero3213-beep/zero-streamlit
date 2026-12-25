# -*- coding: utf-8 -*-
"""Unit tests for real-time stock quote provider (network is mocked)."""
import json
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).parent.parent))

import unittest
from unittest.mock import patch
from zero import realtime_stock_quote as rq


def _quote(code, price, market="KR", currency="KRW", source="FSC_DAILY_CLOSE"):
    return {"symbol": code, "identity": f"{market}:{code}", "name": code, "market": market,
            "currency": currency, "current_price": price, "change": 1.0, "change_percent": 0.5,
            "previous_close": price - 1.0, "market_time": "2026-11-01T00:00:00+00:00", "source": source}


def _all_sources_down():
    return (patch.object(rq, "_fetch_from_toss", return_value={}),
            patch.object(rq, "_fetch_from_kis_kr", return_value=None),
            patch.object(rq, "_fetch_from_fsc_kr", return_value=None),
            patch.object(rq, "_fetch_from_yahoo", return_value=None))


class TestRealtimeStockQuote(unittest.TestCase):
    def setUp(self):
        rq._QUOTE_CACHE.clear()
        self.original_env_loader = rq._get_zero_env
        loader = patch.object(rq, "_get_zero_env", return_value={})
        loader.start()
        self.addCleanup(loader.stop)

    def test_clean_symbol(self):
        self.assertEqual(rq._clean_symbol("005930"), ("005930", "KR", "KRW"))
        self.assertEqual(rq._clean_symbol("KR:005930"), ("005930", "KR", "KRW"))
        self.assertEqual(rq._clean_symbol("NVDA"), ("NVDA", "US", "USD"))
        self.assertEqual(rq._clean_symbol("US:NVDA"), ("NVDA", "US", "USD"))
        with self.assertRaises(ValueError):
            rq._clean_symbol("INVALID!@#")

    def test_live_source_is_returned_as_is(self):
        with patch.object(rq, "_fetch_from_toss", return_value={}), \
             patch.object(rq, "_fetch_from_kis_kr", return_value=None), \
             patch.object(rq, "_fetch_from_fsc_kr", return_value=_quote("005930", 71000.0)), \
             patch.object(rq, "_fetch_from_yahoo", return_value=None):
            q = rq.fetch_stock_quote("005930")
        self.assertEqual(q["current_price"], 71000.0)
        self.assertEqual(q["source"], "FSC_DAILY_CLOSE")

    def test_no_source_means_no_price_never_a_made_up_one(self):
        a, b, c, d = _all_sources_down()
        with a, b, c, d:
            self.assertIsNone(rq.fetch_stock_quote("005930"))
            self.assertIsNone(rq.fetch_stock_quote("NVDA"))
            self.assertEqual(rq.fetch_multiple_quotes(["005930", "NVDA", "SPY"]), {})
        self.assertEqual(rq._QUOTE_CACHE, {}, "failed lookups must not be cached")

    def test_multiple_quotes_keep_only_real_ones(self):
        def fsc(code, env, **kwargs):
            return _quote(code, 71000.0) if code == "005930" else None
        with patch.object(rq, "_fetch_from_toss", return_value={}), \
             patch.object(rq, "_fetch_from_kis_kr", return_value=None), \
             patch.object(rq, "_fetch_from_fsc_kr", side_effect=fsc), \
             patch.object(rq, "_fetch_from_yahoo", return_value=None):
            res = rq.fetch_multiple_quotes(["005930", "000660"])
        self.assertEqual(list(res), ["005930"])

    def test_router_reports_missing_and_unavailable(self):
        a, b, c, d = _all_sources_down()
        with a, b, c, d:
            code, resp = rq.get_quote_response("/api/market/quote?symbols=005930,NVDA")
            self.assertEqual(code, 200)
            self.assertEqual(resp["quotes"], {})
            self.assertEqual(resp["missing"], ["005930", "NVDA"])
            code, resp = rq.get_quote_response("/api/market/quote?symbol=005930")
            self.assertEqual(code, 503)
            self.assertEqual(resp["status"], "UNAVAILABLE")
            self.assertIsNone(resp["quote"])

    def test_live_quotes_unavailable_is_not_reported_available(self):
        a, b, c, d = _all_sources_down()
        with a, b, c, d:
            code, body = rq.get_live_quotes_endpoint(None)
        self.assertEqual(code, 503)
        self.assertEqual(body["state"], "UNAVAILABLE")
        self.assertEqual(body["quotes"], [])

    def test_live_quotes_has_no_invented_fx_or_benchmark(self):
        def fsc(code, env, **kwargs):
            return _quote(code, 71000.0)
        with patch.object(rq, "_fetch_from_toss", return_value={}), \
             patch.object(rq, "_fetch_from_kis_kr", return_value=None), \
             patch.object(rq, "_fetch_from_fsc_kr", side_effect=fsc), \
             patch.object(rq, "_fetch_from_yahoo", return_value=None):
            code, body = rq.get_live_quotes_endpoint(None)
        self.assertEqual(code, 200)
        self.assertEqual(body["state"], "AVAILABLE")
        self.assertNotIn("fx", body)
        self.assertNotIn("benchmarks", body, "SPY was not fetched, so no benchmark may be shown")
        self.assertTrue(all("price" in row for row in body["quotes"]))

    def test_live_quotes_omits_previous_close_when_unknown(self):
        toss_like = {"005930": {"symbol": "005930", "identity": "KR:005930", "name": "삼성전자", "market": "KR",
                                "currency": "KRW", "current_price": 71000.0, "market_time": "t", "source": "TOSS_SECURITIES"}}
        with patch.object(rq, "_fetch_from_toss", return_value=toss_like), \
             patch.object(rq, "_fetch_from_kis_kr", return_value=None), \
             patch.object(rq, "_fetch_from_fsc_kr", return_value=None), \
             patch.object(rq, "_fetch_from_yahoo", return_value=None):
            code, body = rq.get_live_quotes_endpoint(None)
        row = next(r for r in body["quotes"] if r["symbol"] == "005930")
        self.assertNotIn("previous_close", row)


    def test_prefixed_invalid_symbols_never_reach_providers(self):
        a, b, c, d = _all_sources_down()
        with a as toss, b as kis, c as fsc, d as yahoo:
            for symbol in ("US:BAD&X", "US:", "US:123456", "KR:NVDA", "KR:005930/other"):
                with self.subTest(symbol=symbol):
                    code, body = rq.get_quote_response("/api/market/quote?identity=" + rq.urlencode({"x": symbol})[2:])
                    self.assertEqual((code, body.get("error")), (400, "SYMBOL_INVALID"))
            for provider in (toss, kis, fsc, yahoo):
                provider.assert_not_called()

    def test_batch_over_limit_is_rejected_before_deduplication_or_providers(self):
        a, b, c, d = _all_sources_down()
        with a as toss, b as kis, c as fsc, d as yahoo:
            for raw in (",".join(["NVDA"] * 31), "NVDA" + "," * 30):
                code, body = rq.get_quote_response("/api/market/quote?symbols=" + raw)
                self.assertEqual((code, body.get("error")), (400, "QUOTE_BATCH_LIMIT"))
            for provider in (toss, kis, fsc, yahoo):
                provider.assert_not_called()

    def test_batch_validation_is_atomic(self):
        a, b, c, d = _all_sources_down()
        with a as toss, b as kis, c as fsc, d as yahoo:
            with self.assertRaisesRegex(ValueError, "^SYMBOL_INVALID$"):
                rq.fetch_multiple_quotes(["NVDA", "KR:BAD"])
            for provider in (toss, kis, fsc, yahoo):
                provider.assert_not_called()

    def test_batch_deduplicates_normalized_symbols_and_accepts_30(self):
        a, b, c, d = _all_sources_down()
        with a, b, c as fsc, d as yahoo:
            self.assertEqual(rq.fetch_multiple_quotes(["NVDA", "US:NVDA"]), {})
            self.assertEqual(yahoo.call_count, 1)
            self.assertEqual(yahoo.call_args.args, ("NVDA", "US", "USD"))
            fsc.assert_not_called()
            code, body = rq.get_quote_response("/api/market/quote?symbols=" + ",".join("S" + str(i) for i in range(30)))
            self.assertEqual(code, 200)
            self.assertEqual(len(body["missing"]), 30)

    def test_fallback_preserves_explicit_market(self):
        with patch.object(rq, "_fetch_from_toss", return_value={}), patch.object(rq, "_fallback_quote", return_value=None) as fallback:
            rq.fetch_multiple_quotes(["US:NVDA", "KR:005930"])
        self.assertEqual([item.args[:3] for item in fallback.call_args_list], [("NVDA", "US", "USD"), ("005930", "KR", "KRW")])

    def test_cache_prunes_expired_entries_and_caps_512(self):
        rq._QUOTE_CACHE.update({"S" + str(i): (_quote("S" + str(i), 1, "US", "USD"), 1015) for i in range(512)})
        rq._QUOTE_CACHE["EXPIRED"] = (_quote("EXPIRED", 1, "US", "USD"), 999)
        a, b, c, d = _all_sources_down()
        with a, b, c, d as yahoo, patch.object(rq.time, "time", return_value=1000):
            yahoo.return_value = _quote("NVDA", 10, "US", "USD")
            self.assertEqual(rq.fetch_stock_quote("NVDA")["symbol"], "NVDA")
        self.assertEqual(len(rq._QUOTE_CACHE), 512)
        self.assertNotIn("EXPIRED", rq._QUOTE_CACHE)
        self.assertNotIn("S0", rq._QUOTE_CACHE)
        self.assertIn("NVDA", rq._QUOTE_CACHE)

    def test_empty_env_does_not_use_cached_broker_tokens(self):
        with patch.dict(rq._TOSS_TOKEN_CACHE, {"token": "SYNTHETIC", "expires_at": 10**20}), patch.dict(rq._KIS_TOKEN_CACHE, {"token": "SYNTHETIC", "expires_at": 10**20}), patch.object(rq.urllib.request, "urlopen") as http:
            self.assertIsNone(rq._get_toss_token({}))
            self.assertIsNone(rq._get_kis_token({})[0])
            http.assert_not_called()

    def test_unsupported_saved_holding_preserves_default_quotes_and_other_holdings(self):
        class Store:
            def snapshot(self):
                return {"holdings": [{"market": "US", "symbol": "123"}, {"market": "US", "symbol": "AAPL"}]}
        a, b, c, d = _all_sources_down()
        with a, b, c as fsc, d as yahoo:
            fsc.side_effect = lambda code, env, **kwargs: _quote(code, 71000) if code == "005930" else None
            yahoo.side_effect = lambda code, market, currency, **kwargs: _quote(code, 200, market, currency) if code == "AAPL" else None
            try:
                code, body = rq.get_live_quotes_endpoint(Store())
            except ValueError:
                self.fail("An unsupported saved holding aborted quote refresh")
        self.assertEqual(code, 200)
        self.assertEqual({row["symbol"] for row in body["quotes"]}, {"005930", "AAPL"})
        self.assertIn(("AAPL", "US", "USD"), [item.args for item in yahoo.call_args_list])

    def test_live_quotes_chunks_saved_holdings_without_private_reads(self):
        class Store:
            def snapshot(self):
                return {"holdings": [{"symbol": "S" + str(i)} for i in range(35)]}
        with patch.object(rq, "fetch_multiple_quotes", return_value={}) as fetch:
            code, body = rq.get_live_quotes_endpoint(Store())
        self.assertEqual(code, 503)
        self.assertEqual([len(item.args[0]) for item in fetch.call_args_list], [30, 11])
        self.assertEqual(len({symbol for item in fetch.call_args_list for symbol in item.args[0]}), 41)

    def test_router_never_returns_unexpected_exception_text(self):
        with patch.object(rq, "fetch_stock_quote", side_effect=RuntimeError("SYNTHETIC_PRIVATE_PROVIDER_TEXT")):
            code, body = rq.get_quote_response("/api/market/quote?symbol=NVDA")
        self.assertEqual((code, body.get("error")), (400, "QUOTE_REQUEST_INVALID"))

    def test_public_loader_never_reads_files_or_broker_environment(self):
        with patch("builtins.open", side_effect=AssertionError("PRIVATE_FILE_READ")), patch("pathlib.Path.is_file", side_effect=AssertionError("PRIVATE_FILE_CHECK")), patch.dict("os.environ", {"TOSS_APP_KEY": "SYNTHETIC", "TOSS_SECRET_KEY": "SYNTHETIC", "KIS_MOCK_APP_KEY": "SYNTHETIC", "KIS_MOCK_APP_SECRET": "SYNTHETIC"}, clear=True):
            self.assertEqual(self.original_env_loader(), {})


class ProviderEvidenceTests(unittest.TestCase):
    def test_yahoo_uses_source_time_and_unknown_previous_stays_unknown(self):
        meta = {"symbol": "TQQQ", "currency": "USD", "regularMarketPrice": 100,
                "regularMarketTime": 1794430800}
        with patch.object(rq, "_read_json", return_value={"chart": {"result": [{"meta": meta}]}}):
            quote = rq._fetch_from_yahoo("TQQQ", "US", "USD")
        self.assertEqual(quote["market_time"], "2026-11-11T21:00:00+00:00")
        self.assertIsNone(quote["previous_close"])
        self.assertIsNone(quote["change"])
        self.assertIsNone(quote["change_percent"])

    def test_yahoo_rejects_wrong_identity_currency_and_invalid_price(self):
        base = {"symbol": "TQQQ", "currency": "USD", "regularMarketPrice": 100}
        for changes in ({"symbol": "SOXL"}, {"currency": "KRW"},
                        {"regularMarketPrice": float("inf")}, {"regularMarketPrice": True},
                        {"regularMarketPrice": -1}):
            with self.subTest(changes=changes), patch.object(rq, "_read_json",
                return_value={"chart": {"result": [{"meta": dict(base, **changes)}]}}):
                self.assertIsNone(rq._fetch_from_yahoo("TQQQ", "US", "USD"))

    def test_unknown_provider_time_and_changes_are_not_filled(self):
        quote = rq._fsc_quote({"basDt": "20261223", "srtnCd": "005930", "clpr": "100"}, "20261223")
        self.assertIsNone(quote["market_time"])
        self.assertIsNone(quote["previous_close"])
        self.assertIsNone(quote["change_percent"])
        with patch.object(rq, "_get_kis_token", return_value=("synthetic", "https://example.invalid", "synthetic")), \
             patch.object(rq, "_read_json", return_value={"output": {"stck_prpr": "100"}}):
            quote = rq._fetch_from_kis_kr("005930", {})
        self.assertIsNone(quote["market_time"])
        self.assertIsNone(quote["previous_close"])

    def test_toss_skips_unrequested_and_invalid_rows_preserving_valid(self):
        rows = [{"symbol": None, "lastPrice": 100}, {"symbol": "SOXL", "lastPrice": 100},
                {"symbol": "TQQQ", "lastPrice": float("inf")},
                {"symbol": "TQQQ", "currency": "KRW", "lastPrice": 100},
                {"symbol": "TQQQ", "currency": "USD", "lastPrice": 100}]
        with patch.object(rq, "_get_toss_token", return_value="synthetic"), \
             patch.object(rq, "_read_json", return_value={"result": rows}):
            quotes = rq._fetch_from_toss(["TQQQ"], {})
        self.assertEqual(list(quotes), ["TQQQ"])
        self.assertIsNone(quotes["TQQQ"]["market_time"])
        self.assertEqual(quotes["TQQQ"]["current_price"], 100)

    def test_live_endpoint_keeps_unknown_market_time_separate_from_checked_at(self):
        quote = _quote("005930", 100)
        quote.pop("market_time")
        with patch.object(rq, "fetch_multiple_quotes", return_value={"005930": quote}):
            status, data = rq.get_live_quotes_endpoint()
        self.assertEqual(status, 200)
        self.assertIsNone(data["quotes"][0]["market_time"])
        self.assertTrue(data["checked_at"])

    def test_malformed_grouping_is_not_normalized_into_a_different_price(self):
        for raw in ("1,23", "1,,234", "1234,567"):
            self.assertIsNone(rq._quote_number(raw))
        self.assertEqual(rq._quote_number("1,234.56"), 1234.56)

    def test_derived_overflow_never_reaches_json(self):
        meta = {"symbol": "TQQQ", "currency": "USD", "regularMarketPrice": 1e308, "chartPreviousClose": 1e-308}
        with patch.object(rq, "_read_json", return_value={"chart": {"result": [{"meta": meta}]}}):
            quote = rq._fetch_from_yahoo("TQQQ", "US", "USD")
        self.assertIsNone(quote["change_percent"])
        rq.json.dumps(quote, allow_nan=False)
        quote = rq._fsc_quote({"basDt": "20261223", "srtnCd": "005930", "clpr": "1e308", "vs": "-1e308"}, "20261223")
        self.assertIsNone(quote["previous_close"])
        rq.json.dumps(quote, allow_nan=False)


class DailyCloseTests(unittest.TestCase):
    """Financial Services Commission closes: one table per market, never presented as a live price."""
    def setUp(self):
        for current in (patch.dict(rq._FSC, {"quotes": {}, "loading": False, "expires_at": 0, "wait_until": 0}),
                        patch.dict(rq.os.environ, {"DATA_GO_KR_SERVICE_KEY": "synthetic"})):
            current.start()
            self.addCleanup(current.stop)
        self.calls = []

    def row(self, code, date, price="100", change="-5"):
        return {"basDt": date, "srtnCd": code, "itmsNm": "이름" + code, "clpr": price, "vs": change, "fltRt": "-.5"}

    def read(self, service, key, **query):
        self.calls.append((service, query.get("basDt")))
        if "likeSrtnCd" in query:
            return [self.row("005930", "20261222"), self.row("005930", "20261223")]
        if service == rq.FSC_SERVICES[1] and query["basDt"] == "20261223":
            return []
        code = {rq.FSC_SERVICES[0]: "005930", rq.FSC_SERVICES[1]: "069500", rq.FSC_SERVICES[2]: "500001"}[service]
        return [self.row(code, query["basDt"]), self.row("000660", query["basDt"], "0"), self.row("000270", "20200102")]

    def test_latest_close_carries_its_date_and_is_loaded_once(self):
        with patch.object(rq, "_read_fsc_rows", side_effect=self.read):
            stock, etf = rq._fetch_from_fsc_kr("005930", {}), rq._fetch_from_fsc_kr("069500", {})
            self.assertIsNone(rq._fetch_from_fsc_kr("000660", {}), "a zero price is not a close")
            self.assertIsNone(rq._fetch_from_fsc_kr("000270", {}), "a row from another day is not used")
        self.assertEqual((stock["base_date"], stock["market_time"], stock["source"]), ("2026-12-23", None, "FSC_DAILY_CLOSE"))
        self.assertEqual((stock["current_price"], stock["change"], stock["change_percent"], stock["previous_close"]), (100, -5, -.5, 105))
        self.assertEqual(etf["base_date"], "2026-12-22", "a table not published yet falls back to the day before")
        self.assertEqual(len(self.calls), 5)
        self.assertGreater(rq._FSC["expires_at"], rq.time.monotonic() + rq.FSC_TTL_SECONDS - 60)

    def test_failed_refresh_keeps_the_dated_close_and_retries_soon(self):
        old = rq._fsc_quote(self.row("005930", "20261222"), "20261222")
        rq._FSC["quotes"]["005930"] = old
        with patch.object(rq, "_read_fsc_rows", side_effect=ValueError("QUOTE_SOURCE_INVALID")):
            self.assertEqual(rq._fetch_from_fsc_kr("005930", {}), old)
            self.assertIsNone(rq._fetch_from_fsc_kr("000660", {}))
        self.assertFalse(rq._FSC["loading"])
        self.assertLessEqual(rq._FSC["expires_at"], rq.time.monotonic() + rq.FSC_RETRY_SECONDS)

    def test_slow_table_releases_the_request_before_the_total_deadline(self):
        release = rq.threading.Event()
        self.addCleanup(release.set)
        def slow(*args, **query):
            release.wait(timeout=5)
            return []
        with patch.object(rq, "_read_fsc_rows", side_effect=slow), patch.object(rq, "FSC_WAIT_SECONDS", .1):
            started = rq.time.monotonic()
            self.assertIsNone(rq._fetch_from_fsc_kr("005930", {}))
            self.assertIsNone(rq._fetch_from_fsc_kr("069500", {}))
            self.assertLess(rq.time.monotonic() - started, 1)
            release.set()
            with rq._FSC_CHANGED:
                self.assertTrue(rq._FSC_CHANGED.wait_for(lambda: not rq._FSC["loading"], timeout=5))

    def test_without_a_key_the_published_closes_are_read_and_checked(self):
        rows = [["20261223", "005930", "삼성전자", 100, -5, -.5, 9000, 700, 120, 80, "KOSPI", 40], ["20261223", "000660", "이름", 0, 0, 0], ["bad", "000270", "이름", 1, 0, 0], [],
                ["20261223", "0001A0", "새 종목", 50, 0, 0]]
        with patch.dict(rq.os.environ), patch.object(rq, "_read_fsc_rows") as read, \
             patch.object(rq, "_read_body", return_value=json.dumps({"rows": rows}).encode()) as body:
            del rq.os.environ["DATA_GO_KR_SERVICE_KEY"]
            quote = rq._fetch_from_fsc_kr("005930", {})
            self.assertIsNone(rq._fetch_from_fsc_kr("000660", {}))
            self.assertIsNone(rq._fetch_from_fsc_kr("000270", {}))
            newer, table = rq.daily_close("0001A0")
            read.assert_not_called()
            body.assert_called_once()
        self.assertEqual((quote["base_date"], quote["current_price"], quote["previous_close"]), ("2026-12-23", 100, 105))
        self.assertEqual((quote["market_cap"], quote["trading_value"], quote["high52"], quote["low52"], quote["board"], quote["volume"]), (9000, 700, 120, 80, "KOSPI", 40))
        self.assertEqual((newer["current_price"], newer["market_cap"], set(table)), (50, None, {"005930", "0001A0"}))

    def test_korean_miss_never_reaches_another_source(self):
        with patch.object(rq, "_fetch_from_kis_kr", return_value=None), patch.object(rq, "_fetch_from_fsc_kr", return_value=None), \
             patch.object(rq, "_fetch_from_yahoo") as yahoo:
            self.assertIsNone(rq._fallback_quote("005930", "KR", "KRW", {}, rq.time.monotonic() + 5))
            yahoo.assert_not_called()

    def test_live_rows_pass_the_close_date_on(self):
        with patch.object(rq, "fetch_multiple_quotes", return_value={"005930": rq._fsc_quote(self.row("005930", "20261223"), "20261223")}):
            status, data = rq.get_live_quotes_endpoint()
        self.assertEqual((status, data["quotes"][0]["base_date"], data["quotes"][0]["market_time"]), (200, "2026-12-23", None))


if __name__ == "__main__":
    unittest.main()
