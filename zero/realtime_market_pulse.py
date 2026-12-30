# -*- coding: utf-8 -*-
"""공개 지수 및 환율 관측 수집 모듈.

주요 지수(코스피, 코스닥, S&P500, 나스닥, 다우)는 zero.analysis_feed의 관측을,
환율(USD/KRW, JPY/KRW, EUR/KRW)은 유럽중앙은행의 날짜별 기준환율을 그대로 씁니다.
둘 다 키가 없는 공개 자료이며 수집 실패 때 가격을 만들지 않습니다.
"""
from dataclasses import dataclass
from datetime import date, datetime, timezone
import math
import threading
import time
from typing import Dict, List, Optional
from urllib.request import urlopen
from xml.etree import ElementTree as ET

from zero import analysis_feed

FX_CACHE_SECONDS, FX_FAILURE_CACHE_SECONDS = 3600, 60
_fx = {'at': 0.0, 'body': None}
_fx_lock = threading.Lock()

@dataclass
class MarketIndexItem:
    symbol: str
    name: str
    price: float
    change: float
    change_percent: float
    updated_at: Optional[str]
    currency: str = "KRW"
    market: str = "KR"
    source_url: Optional[str] = None


@dataclass
class FxRateItem:
    pair: str  # e.g., "USD/KRW"
    name: str
    rate: float
    change: float
    change_percent: float
    updated_at: Optional[str]


class RealtimeMarketPulse:
    """공개 지수와 환율 관측. 수집 실패와 관측 시각을 그대로 보존한다."""

    FX_URL = 'https://www.ecb.europa.eu/stats/eurofxref/eurofxref-hist-90d.xml'
    FX_PAIRS = (('USD', '미국 달러', 1), ('JPY', '일본 100엔', 100), ('EUR', '유로', 1))

    @staticmethod
    def fetch_indices() -> List[MarketIndexItem]:
        """전일 대비를 계산할 수 있는 현물 지수만 반환한다."""
        return [MarketIndexItem(row['id'], row['name'], row['price'], round(row['price'] - row['previous_close'], 2), row['change_percent'],
                                row['market_time'], 'KRW' if row['market'] == 'KR' else 'USD', row['market'], row['source_url'])
                for row in analysis_feed.get_feed()['indices'] if row['kind'] == 'SPOT' and row['change_percent'] is not None]

    @classmethod
    def fetch_fx_rates(cls, timeout: int = 5) -> List[FxRateItem]:
        """최근 기준일의 원화 환율과 직전 기준일 대비 변동. 원자료는 1유로당 각 통화다."""
        try:
            with urlopen(cls.FX_URL, timeout=timeout) as resp:
                body = resp.read(1_000_001)
            if len(body) > 1_000_000 or b'<!DOCTYPE' in body:
                raise ValueError('FX_RESPONSE_INVALID')
            days = {date.fromisoformat(cube.get('time')): {'EUR': 1.0, **{rate.get('currency'): float(rate.get('rate')) for rate in cube}}
                    for cube in ET.fromstring(body).iterfind('.//{*}Cube[@time]')}
            latest, before = sorted(days, reverse=True)[:2]
            items = []
            for code, name, unit in cls.FX_PAIRS:
                rate, previous = (unit * days[day]['KRW'] / days[day][code] for day in (latest, before))
                if not (math.isfinite(rate) and math.isfinite(previous) and rate > 0 and previous > 0):
                    raise ValueError('FX_RESPONSE_INVALID')
                # 보고서가 기준일을 따로 보여 주지 않으므로 이름에 적는다.
                items.append(FxRateItem(f'{code}/KRW', f'{name}({latest.month}월 {latest.day}일 기준)', round(rate, 2), round(rate - previous, 2),
                                        round((rate / previous - 1) * 100, 2), latest.isoformat()))
            return items
        except (OSError, ValueError, TypeError, KeyError, ZeroDivisionError, ET.ParseError):
            return []

    @classmethod
    def get_market_pulse_summary(cls) -> Dict:
        """지수·환율 수집 결과와 별도 조회 시각을 반환한다."""
        indices = cls.fetch_indices()
        fx_rates = cls.fetch_fx_rates()
        return {
            "state": "AVAILABLE" if indices and fx_rates else "PARTIAL" if indices or fx_rates else "UNAVAILABLE",
            "checked_at": datetime.now(timezone.utc).isoformat(),
            "indices": [
                {
                    "symbol": idx.symbol,
                    "name": idx.name,
                    "price": idx.price,
                    "change": idx.change,
                    "change_percent": idx.change_percent,
                    "currency": idx.currency,
                    "market": idx.market,
                    "updated_at": idx.updated_at,
                    "source_url": idx.source_url
                }
                for idx in indices
            ],
            "fx_rates": [
                {
                    "pair": fx.pair,
                    "name": fx.name,
                    "rate": fx.rate,
                    "change": fx.change,
                    "change_percent": fx.change_percent,
                    "updated_at": fx.updated_at,
                    "source_url": cls.FX_URL
                }
                for fx in fx_rates
            ]
        }


def get_fx_reference() -> tuple:
    """모의 자산의 달러 환산용 원·달러 기준환율. 하루 한 번 바뀌는 값이라 한 시간, 실패는 1분 재사용한다."""
    with _fx_lock:
        keep = FX_CACHE_SECONDS if _fx['body'] else FX_FAILURE_CACHE_SECONDS
        if not _fx['at'] or time.monotonic() - _fx['at'] >= keep:
            usd = next((item for item in RealtimeMarketPulse.fetch_fx_rates() if item.pair == 'USD/KRW'), None)
            _fx.update(at=time.monotonic(), body=usd and {
                'schema_version': 1, 'scope': 'FX_REFERENCE', 'state': 'AVAILABLE', 'usd_krw': usd.rate, 'base_date': usd.updated_at,
                'source': 'European Central Bank euro reference rates', 'source_url': RealtimeMarketPulse.FX_URL})
        return (200, _fx['body']) if _fx['body'] else (503, {'schema_version': 1, 'scope': 'FX_REFERENCE', 'state': 'UNAVAILABLE'})
