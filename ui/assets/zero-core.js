/* ZERO 화면의 계산 규칙. DOM과 네트워크를 쓰지 않아 Node에서 그대로 검사한다.
   값이 없거나 형식이 틀리면 null을 돌려주고, 화면은 그 칸을 비운다(추정으로 채우지 않는다). */
(() => {
  'use strict';

  const DAY_MS = 86400000;
  const YAHOO_DAILY_CLOSE_BASIS = 'YAHOO_SPLIT_ADJUSTED_DAILY_CLOSE_EX_DIVIDENDS', FSC_DAILY_CLOSE_BASIS = 'FSC_SPLIT_ADJUSTED_DAILY_CLOSE_EX_DIVIDENDS';

  function num(value) {
    if (value === null || value === undefined || value === '') return NaN;
    return Number(value);
  }

  // 소수 둘째 자리에서 자른다(반올림하지 않는다). 3.9 - 4.3 같은 부동소수점 잡음은 먼저 걷어 낸다.
  function cut2(value) {
    return Math.trunc(Math.round(value * 1e6) / 1e4) / 100;
  }

  function direction(value) {
    return value > 0 ? 'up' : value < 0 ? 'down' : 'flat';
  }

  function signed(value, digits = 2) {
    const body = Math.abs(cut2(value)).toLocaleString('ko-KR', {minimumFractionDigits: digits, maximumFractionDigits: digits});
    return (value > 0 ? '+' : value < 0 ? '-' : '') + body;
  }

  // 차이를 부호와 함께, 소수는 필요한 만큼만(최대 둘째 자리).
  function diffText(value) {
    if (!Number.isFinite(value)) return null;
    const body = Math.abs(cut2(value)).toLocaleString('ko-KR', {maximumFractionDigits: 2});
    return (value > 0 ? '+' : value < 0 ? '-' : '') + body;
  }

  function percentText(value) {
    return Number.isFinite(value) ? signed(value) + '%' : null;
  }

  // 원화 금액: 1억 이상은 조·억, 그 아래는 원 단위 그대로.
  function wonText(value) {
    if (!Number.isFinite(value)) return null;
    const sign = value < 0 ? '-' : '', abs = Math.abs(Math.trunc(value));
    if (abs >= 1e12) {
      const jo = Math.floor(abs / 1e12), eok = Math.floor((abs % 1e12) / 1e8);
      return sign + jo.toLocaleString('ko-KR') + '조' + (eok ? ' ' + eok.toLocaleString('ko-KR') + '억' : '') + '원';
    }
    if (abs >= 1e8) {
      const eok = Math.floor(abs / 1e8), man = Math.floor((abs % 1e8) / 1e4);
      return sign + eok.toLocaleString('ko-KR') + '억' + (man ? ' ' + man.toLocaleString('ko-KR') + '만' : '') + '원';
    }
    return sign + abs.toLocaleString('ko-KR') + '원';
  }

  function priceText(value, currency) {
    if (!Number.isFinite(value)) return null;
    if (currency === 'USD') return '$' + cut2(value).toLocaleString('en-US', {minimumFractionDigits: 2, maximumFractionDigits: 2});
    return Math.trunc(value).toLocaleString('ko-KR') + '원';
  }

  // ---- 장 운영 시간 ---------------------------------------------------------------------------
  function offsetMinutes(timeZone, ms) {
    const formatter = new Intl.DateTimeFormat('en-US', {timeZone, hourCycle: 'h23', year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', second: '2-digit'});
    const parts = Object.fromEntries(formatter.formatToParts(new Date(ms)).filter((part) => part.type !== 'literal').map((part) => [part.type, Number(part.value)]));
    const local = Date.UTC(parts.year, parts.month - 1, parts.day, parts.hour, parts.minute, parts.second);
    return Math.round((local - Math.floor(ms / 1000) * 1000) / 60000);
  }

  function localClock(timeZone, ms) {
    const local = new Date(ms + offsetMinutes(timeZone, ms) * 60000);
    return {date: local.toISOString().slice(0, 10), day: local.getUTCDay(), minutes: local.getUTCHours() * 60 + local.getUTCMinutes()};
  }

  function hhmm(minutes) {
    const wrapped = ((minutes % 1440) + 1440) % 1440;
    return String(Math.floor(wrapped / 60)).padStart(2, '0') + ':' + String(wrapped % 60).padStart(2, '0');
  }

  // 한국거래소와 뉴욕증권거래소의 평일 휴장일. 해마다 12월에 다음 해를 더한다(없는 해는 주말만 쉰다고 본다).
  const HOLIDAYS = {
    KR: ['2026-12-25', '2026-12-31', '2027-01-01', '2027-02-08', '2027-02-09', '2027-03-01', '2027-05-03', '2027-05-05', '2027-05-13', '2027-07-19',
      '2027-08-16', '2027-09-14', '2027-09-15', '2027-09-16', '2027-10-04', '2027-10-11', '2027-12-27', '2027-12-31'],
    US: ['2026-12-25', '2027-01-01', '2027-01-18', '2027-02-15', '2027-03-26', '2027-05-31', '2027-06-18', '2027-07-05', '2027-09-06', '2027-11-25', '2027-12-24']
  };
  const LATE_OPENS = {'2027-01-04': 600};
  function tradingDay(market, date) {
    const day = new Date(date + 'T00:00:00Z').getUTCDay();
    return day >= 1 && day <= 5 && !HOLIDAYS[market].includes(date);
  }
  // 다음 국내 정규장: {date, minutes}. 오늘 장이 아직 열리지 않았으면 오늘이다.
  function nextKoreanOpen(ms = Date.now()) {
    const now = localClock('Asia/Seoul', ms);
    for (let add = 0; add < 15; add++) {
      const date = new Date(Date.parse(now.date + 'T00:00:00Z') + add * 86400000).toISOString().slice(0, 10), minutes = LATE_OPENS[date] || 540;
      if (tradingDay('KR', date) && (add > 0 || now.minutes < minutes)) return {date, time: hhmm(minutes)};
    }
    return null;
  }

  // 국내 정규장 09:00~15:30, 미국 정규장 현지 09:30~16:00. 임시 휴장과 조기 폐장은 반영하지 않는다.
  function sessions(ms = Date.now()) {
    const kr = localClock('Asia/Seoul', ms), us = localClock('America/New_York', ms);
    const gap = offsetMinutes('Asia/Seoul', ms) - offsetMinutes('America/New_York', ms);
    const krOpen = LATE_OPENS[kr.date] || 540;
    return {
      kr: {open: tradingDay('KR', kr.date) && kr.minutes >= krOpen && kr.minutes < 930, hours: hhmm(krOpen) + '~15:30'},
      us: {open: tradingDay('US', us.date) && us.minutes >= 570 && us.minutes < 960, hours: hhmm(570 + gap) + '~' + hhmm(960 + gap)}
    };
  }

  // ---- 내 주식 다시 계산 ----------------------------------------------------------------------
  // 미국 종목은 긴 상품명 대신 코드로 부른다. 한국 종목은 이름, 이름이 없으면 코드.
  function holdingName(row) {
    return row.market === 'US' ? row.symbol : row.name || row.symbol;
  }

  // quotes: Map('KR:005930' -> {price, previousClose}). fx: 원/달러. 한 종목이라도 시세가 없으면 null.
  function reprice(scope, quotes, fx) {
    if (scope?.state !== 'REFERENCE' || !Array.isArray(scope.holdings) || !scope.holdings.length) return null;
    const capital = num(scope.capital_krw), funds = scope.remaining_funds_by_currency || {};
    const cashKrw = num(funds.KRW), cashUsd = num(funds.USD);
    if (!(capital > 0) || !Number.isFinite(cashKrw) || !Number.isFinite(cashUsd)) return null;
    const needsFx = cashUsd !== 0 || scope.holdings.some((row) => row.currency === 'USD');
    if (needsFx && !(fx > 0)) return null;

    const rows = [];
    let held = 0, today = 0, todayKnown = true;
    for (const row of scope.holdings) {
      const quote = quotes.get(row.market + ':' + row.symbol);
      const price = num(quote?.price), quantity = num(row.quantity), average = num(row.average_price);
      if (!(price > 0) || !(quantity > 0) || !['KRW', 'USD'].includes(row.currency)) return null;
      const rate = row.currency === 'USD' ? fx : 1, valueKrw = price * quantity * rate;
      const previous = num(quote.previousClose);
      const dayChange = previous > 0 ? (price / previous - 1) * 100 : null;
      if (dayChange === null) todayKnown = false; else today += (price - previous) * quantity * rate;
      held += valueKrw;
      rows.push({
        id: row.market + ':' + row.symbol, name: holdingName(row), market: row.market, currency: row.currency,
        quantity, price, average: average > 0 ? average : null, valueKrw,
        returnPercent: average > 0 ? (price / average - 1) * 100 : null,
        dayChangePercent: dayChange
      });
    }
    const cash = cashKrw + cashUsd * (needsFx ? fx : 0), total = held + cash;
    rows.sort((a, b) => b.valueKrw - a.valueKrw);
    rows.forEach((row) => { row.weight = row.valueKrw / total * 100; });
    return {
      rows, held, cash, total, capital,
      gain: total - capital, returnPercent: (total / capital - 1) * 100,
      todayPnl: todayKnown ? today : null, todayPercent: todayKnown && total - today > 0 ? today / (total - today) * 100 : null
    };
  }

  // 저장된 화면 값만으로 만든 내 주식(시세를 새로 못 받았을 때).
  function savedPortfolio(scope) {
    if (scope?.state !== 'REFERENCE' || !Array.isArray(scope.holdings)) return null;
    const total = num(scope.total_value_krw), capital = num(scope.capital_krw);
    if (!(total > 0) || !(capital > 0)) return null;
    const rows = scope.holdings.map((row) => {
      const average = num(row.average_price), price = num(row.current_price), valueKrw = num(row.market_value_krw);
      return {
        id: row.market + ':' + row.symbol, name: holdingName(row), market: row.market, currency: row.currency,
        quantity: num(row.quantity), price, average: average > 0 ? average : null, valueKrw,
        returnPercent: average > 0 && price > 0 ? (price / average - 1) * 100 : null, dayChangePercent: null,
        weight: valueKrw / total * 100
      };
    }).filter((row) => Number.isFinite(row.valueKrw)).sort((a, b) => b.valueKrw - a.valueKrw);
    return {
      rows, held: num(scope.holdings_value_krw), cash: num(scope.remaining_funds_krw), total, capital,
      gain: total - capital, returnPercent: (total / capital - 1) * 100, todayPnl: null, todayPercent: null
    };
  }

  // ---- 그림용 좌표 ----------------------------------------------------------------------------
  // 숫자 배열을 작은 선 그래프 좌표로. 유효한 값이 두 개 미만이면 null.
  function sparkPoints(values, width = 96, height = 28, pad = 3) {
    const clean = (Array.isArray(values) ? values : []).map(Number).filter(Number.isFinite);
    if (clean.length < 2) return null;
    const low = Math.min(...clean), high = Math.max(...clean), span = high - low || 1;
    return clean.map((value, index) => [
      pad + (width - 2 * pad) * index / (clean.length - 1),
      pad + (height - 2 * pad) * (1 - (value - low) / span)
    ]);
  }

  function historyValues(history) {
    return (Array.isArray(history) ? history : [])
      .filter((row) => typeof row?.period === 'string' && Number.isFinite(num(row.value)))
      .sort((a, b) => a.period.localeCompare(b.period))
      .map((row) => Number(row.value));
  }

  // 직전 발표 대비 변화(같은 단위의 차이).
  function trendOf(latest, previous) {
    const a = num(latest), b = num(previous);
    if (!Number.isFinite(a) || !Number.isFinite(b)) return null;
    const diff = cut2(a - b);
    return {dir: direction(diff), diff};
  }

  // 최신 값이 과거 가운데 50% 범위(p25~p75)의 어디쯤인지. 눈금은 그 범위를 양옆으로 한 칸씩 넓힌다.
  function gauge(latest, statistics) {
    const value = num(latest), p25 = num(statistics?.p25), p75 = num(statistics?.p75);
    // 표본이 8년보다 짧으면 '지난 10년의 평소 범위'라고 부를 수 없다.
    const span = Number(String(statistics?.end_period).slice(0, 4)) - Number(String(statistics?.start_period).slice(0, 4));
    if (span < 8) return null;
    if (!statistics?.available || ![value, p25, p75].every(Number.isFinite) || !(p75 > p25)) return null;
    const room = p75 - p25, low = p25 - room, high = p75 + room;
    const zone = value < p25 ? 'low' : value > p75 ? 'high' : 'mid';
    return {
      pos: Math.min(1, Math.max(0, (value - low) / (high - low))),
      left: (p25 - low) / (high - low), right: (p75 - low) / (high - low), zone,
      label: {low: '평소보다 낮아요', mid: '평소 범위예요', high: '평소보다 높아요'}[zone]
    };
  }

  // ---- 일정 -----------------------------------------------------------------------------------
  // 다음 발표일이 확인된 지표만, 가까운 순서로. 지난 일정은 뺀다.
  function upcoming(macro, now = Date.now(), limit = 6) {
    return (Array.isArray(macro) ? macro : [])
      .map((item) => ({id: item.id, name: item.name, country: item.country, at: Date.parse(item.next_release_kst)}))
      .filter((item) => Number.isFinite(item.at) && item.at >= now)
      .sort((a, b) => a.at - b.at)
      .slice(0, limit)
      .map((item) => ({...item, days: daysUntil(item.at, now)}));
  }

  // 한국 날짜 기준으로 며칠 남았는지(오늘이면 0).
  function daysUntil(at, now = Date.now()) {
    const dayIndex = (ms) => Math.floor((ms + 9 * 3600000) / DAY_MS);
    return dayIndex(at) - dayIndex(now);
  }

  function ddayText(days) {
    return days <= 0 ? '오늘' : days === 1 ? '내일' : days + '일 뒤';
  }

  function ageText(date, now = Date.now()) {
    const time = Date.parse(date);
    if (!Number.isFinite(time)) return null;
    const minutes = Math.floor((now - time) / 60000);
    if (minutes < 1) return '방금';
    if (minutes < 60) return minutes + '분 전';
    if (minutes < 1440) return Math.floor(minutes / 60) + '시간 전';
    const days = Math.floor(minutes / 1440);
    if (days <= 30) return days + '일 전';
    return days > 365 ? Math.floor(days / 365) + '년 전' : Math.floor(days / 30) + '개월 전';
  }

  // ---- 자료 검증 ------------------------------------------------------------------------------
  const RANK_KINDS = {VOLUME: '거래량', UP: '급상승', DOWN: '급하락', AMOUNT: '거래대금'};
  const RANK_MARKETS = {KOSPI: '코스피', KOSDAQ: '코스닥'};

  function validRank(data) {
    if (data?.schema_version !== 1 || data.scope !== 'PUBLIC_MARKET_RANK' || data.orders_authorized !== false || !Array.isArray(data.lists)) return null;
    const lists = data.lists
      .filter((entry) => RANK_KINDS[entry?.kind] && RANK_MARKETS[entry.market] && Array.isArray(entry.items))
      .map((entry) => ({
        market: entry.market, kind: entry.kind,
        items: entry.items.filter((item) => /^[0-9A-Z]{6}$/.test(item?.code) && typeof item.name === 'string' && item.name
          && Number.isFinite(item.price) && item.price > 0 && Number.isFinite(item.change_rate)).slice(0, 10)
      }))
      .filter((entry) => entry.items.length);
    const date = closeDate(data);
    return lists.length && date ? {lists, closeDate: date} : null;
  }

  // /api/market/quote 응답을 Map('KR:005930' -> {price, previousClose, changePercent, name, currency, at})로.
  function quoteMap(data) {
    const map = new Map();
    Object.values(data?.quotes || {}).forEach((quote) => {
      const price = num(quote?.current_price);
      if (!/^(KR:[0-9A-Z]{6}|US:[A-Z][A-Z0-9.-]{0,14})$/.test(quote?.identity) || !(price > 0)) return;
      const previous = num(quote.previous_close);
      map.set(quote.identity, {
        price, previousClose: previous > 0 ? previous : null,
        changePercent: previous > 0 ? (price / previous - 1) * 100 : null,
        name: quote.name || null, currency: quote.currency === 'USD' ? 'USD' : 'KRW', at: quote.market_time || null, closeDate: closeDate(quote)
      });
    });
    return map;
  }

  // 금융위원회 종가는 실시간이 아니므로 시각 대신 기준일을 보여 준다.
  function closeDate(quote) { return /^\d{4}-\d{2}-\d{2}$/.test(quote.base_date) ? quote.base_date : null; }
  function closeNote(quotes) {
    const date = [...quotes].map((quote) => quote.closeDate).filter(Boolean).sort().pop();
    return date ? '국내 시세는 ' + Number(date.slice(5, 7)) + '월 ' + Number(date.slice(8)) + '일 종가예요. 자료: 금융위원회 주식시세정보(공공데이터포털, 공공누리 제1유형).' : null;
  }

  // 선택한 가격에 다른 원천의 등락·시각·기준일을 붙이지 않는다.
  function stockSnapshot(quote, card, info) {
    if (num(quote?.price) > 0) return {price: num(quote.price), changePercent: Number.isFinite(quote.changePercent) ? quote.changePercent : null, at: quote.at || null, closeDate: quote.closeDate || null};
    if (card?.quote?.status === 'AVAILABLE' && num(card.quote.price) > 0) return {price: num(card.quote.price), changePercent: null, at: card.quote.as_of || null};
    if (num(info?.price) > 0) return {price: num(info.price), changePercent: Number.isFinite(info.change_rate) ? info.change_rate : null, at: null, closeDate: closeDate({base_date: info.price_date})};
    return null;
  }

  // /api/live-quotes 응답(보유 종목 전용)을 같은 Map 모양으로.
  function liveQuoteMap(data) {
    const map = new Map();
    (Array.isArray(data?.quotes) ? data.quotes : []).forEach((quote) => {
      const price = num(quote?.price), previous = num(quote.previous_close);
      if (!['KR', 'US'].includes(quote?.market) || !quote.symbol || !(price > 0)) return;
      map.set(quote.market + ':' + quote.symbol, {
        price, previousClose: previous > 0 ? previous : null,
        changePercent: previous > 0 ? (price / previous - 1) * 100 : null,
        name: null, currency: quote.currency === 'USD' ? 'USD' : 'KRW', at: quote.market_time || null, closeDate: closeDate(quote)
      });
    });
    return map;
  }

  // ---- 검색 -----------------------------------------------------------------------------------
  // 미국 종목의 우리말 이름과 별칭. 위키데이터 한국어 표제(CC0)를 바탕으로 요즘 쓰는 이름으로 고쳤다.
  const US_KO = {
    AAPL: '애플', MSFT: '마이크로소프트,마소', NVDA: '엔비디아', AMZN: '아마존', GOOGL: '알파벳,구글', GOOG: '알파벳,구글', META: '메타,페이스북', AVGO: '브로드컴', TSLA: '테슬라',
    'BRK.B': '버크셔 해서웨이', LLY: '일라이 릴리', WMT: '월마트', JPM: 'JP모건 체이스,제이피모건', V: '비자', ORCL: '오라클', MA: '마스터카드', XOM: '엑슨모빌', NFLX: '넷플릭스',
    JNJ: '존슨앤드존슨', PLTR: '팔란티어', COST: '코스트코', ABBV: '애브비', HD: '홈디포', BAC: '뱅크오브아메리카', AMD: '에이엠디', PG: '프록터앤드갬블,피앤지', GE: 'GE 에어로스페이스', KO: '코카콜라',
    CVX: '셰브런', CSCO: '시스코', UNH: '유나이티드헬스', WFC: '웰스파고', MS: '모건스탠리', IBM: '아이비엠', PM: '필립모리스', GS: '골드만삭스', CAT: '캐터필러', CRM: '세일즈포스', MU: '마이크론',
    ABT: '애보트', AXP: '아메리칸 익스프레스,아멕스', MRK: '머크', MCD: '맥도날드', LIN: '린데', TMUS: '티모바일', RTX: '레이시온', PEP: '펩시코,펩시', DIS: '디즈니', APP: '앱러빈',
    LRCX: '램리서치', UBER: '우버', TMO: '써모피셔', BX: '블랙스톤', ISRG: '인튜이티브 서지컬', INTC: '인텔', AMAT: '어플라이드 머티어리얼즈', C: '씨티그룹', T: '에이티앤티', BLK: '블랙록',
    QCOM: '퀄컴', SCHW: '찰스슈왑', GEV: 'GE 버노바', VZ: '버라이즌', BA: '보잉', ACN: '액센츄어', AMGN: '암젠', TXN: '텍사스 인스트루먼트', SPGI: 'S&P 글로벌', ANET: '아리스타 네트웍스',
    KLAC: '케이엘에이', BKNG: '부킹홀딩스', TJX: 'TJX 컴퍼니스', DHR: '다나허', GILD: '길리어드', ADI: '아날로그 디바이스', PANW: '팔로알토 네트웍스', ETN: '이튼', PFE: '화이자', LOW: '로우스',
    SYK: '스트라이커', NOW: '서비스나우', UNP: '유니언 퍼시픽', HON: '하니웰', CRWD: '크라우드스트라이크', DE: '디어앤컴퍼니,존디어', WELL: '웰타워', MDT: '메드트로닉', PLD: '프로로지스', CB: '처브',
    PGR: '프로그레시브', ADP: '에이디피', VRTX: '버텍스', COP: '코노코필립스', MCK: '맥케슨', LMT: '록히드마틴', PH: '파커하니핀', SBUX: '스타벅스', DELL: '델', WDC: '웨스턴디지털',
    STX: '시게이트', MRVL: '마벨', FTNT: '포티넷', MO: '알트리아', APH: '암페놀', NEE: '넥스트에라 에너지', SNDK: '샌디스크', GLW: '코닝', NEM: '뉴몬트', BMY: '브리스톨마이어스스퀴브',
    COF: '캐피털원', ADBE: '어도비', INTU: '인튜이트', NKE: '나이키'
  };
  const koreanName = (company) => company?.market === 'US' ? US_KO[company.symbol]?.split(',')[0] || null : null;
  // 이름이나 코드로 찾는다(띄어쓰기 무시). 앞에서 맞으면 먼저, 그다음 이름 길이가 짧은 순.
  function searchCompanies(companies, query, limit = 8) {
    const fold = (text) => String(text || '').toLowerCase().replace(/\s+/g, '');
    const needle = fold(query);
    if (!needle) return [];
    const scored = [];
    (Array.isArray(companies) ? companies : []).forEach((company) => {
      const symbol = fold(company?.symbol), known = company?.market === 'US' ? US_KO[company.symbol] : null;
      const names = [company?.name, ...(known ? known.split(',') : [])].map(fold).filter(Boolean);
      if (!company?.id || (!names.length && !symbol)) return;
      const rank = symbol === needle ? 0 : symbol.startsWith(needle) || names.some((name) => name.startsWith(needle)) ? 1 : names.some((name) => name.includes(needle)) ? 2 : -1;
      if (rank >= 0) scored.push({rank, company});
    });
    scored.sort((a, b) => a.rank - b.rank || String(a.company.name).length - String(b.company.name).length || String(a.company.id).localeCompare(String(b.company.id)));
    return scored.slice(0, limit).map((entry) => entry.company);
  }

  // ---- 계산기 ---------------------------------------------------------------------------------
  // 매달 첫 거래일에 같은 금액을 샀을 때와 처음에 한 번에 샀을 때. bars: [{at, close}] 과거순.
  function savingsPlan(bars, amount) {
    if (!Array.isArray(bars) || !(amount > 0)) return null;
    const rows = bars.filter((bar) => Number.isFinite(bar?.close) && bar.close > 0 && typeof bar.at === 'string');
    const buyAt = new Set(), seen = new Set();
    rows.forEach((bar, index) => {
      const month = bar.at.slice(0, 7);
      if (!seen.has(month)) { seen.add(month); buyAt.add(index); }
    });
    if (buyAt.size < 2) return null;
    let invested = 0, shares = 0;
    const lumpShares = amount * buyAt.size / rows[0].close;
    const points = rows.map((bar, index) => {
      if (buyAt.has(index)) { invested += amount; shares += amount / bar.close; }
      return {at: bar.at, invested, plan: shares * bar.close, lump: lumpShares * bar.close};
    });
    const last = points[points.length - 1];
    const planReturn = (last.plan / last.invested - 1) * 100, lumpReturn = (last.lump / last.invested - 1) * 100;
    return {
      points, months: buyAt.size, invested: last.invested, planValue: last.plan, lumpValue: last.lump, planReturn, lumpReturn,
      averageCost: last.invested / shares,
      winner: Math.abs(planReturn - lumpReturn) < 0.005 ? 'tie' : planReturn > lumpReturn ? 'plan' : 'lump'
    };
  }

  // 물타기: 지금 가진 것에 더 샀을 때 평균 단가와, 본전까지 필요한 상승률.
  function averageDown(heldPrice, heldQuantity, buyPrice, buyQuantity) {
    const values = [heldPrice, heldQuantity, buyPrice, buyQuantity].map(num);
    if (!values.every((value) => Number.isFinite(value) && value > 0)) return null;
    const [p1, q1, p2, q2] = values, quantity = q1 + q2, average = (p1 * q1 + p2 * q2) / quantity;
    return {
      average, quantity, cost: p2 * q2,
      beforeNeeded: (p1 / p2 - 1) * 100,
      afterNeeded: (average / p2 - 1) * 100
    };
  }

  function maximumDrawdown(points) {
    if (!Array.isArray(points) || points.length < 2 || points.some((point) => !Number.isFinite(point?.time) || point.time <= 0 || !Number.isFinite(point.value) || point.value <= 0)) return null;
    const rows = [...points].sort((a, b) => a.time - b.time);
    if (rows.some((point, index) => index > 0 && point.time === rows[index - 1].time)) return null;
    let peak = rows[0], peakAt = peak.time, troughAt = peak.time, percent = 0;
    for (const point of rows) {
      if (point.value > peak.value) peak = point;
      const loss = (peak.value - point.value) / peak.value * 100;
      if (loss > percent) { percent = loss; peakAt = peak.time; troughAt = point.time; }
    }
    return {percent, peakAt, troughAt, startAt: rows[0].time, endAt: rows[rows.length - 1].time, count: rows.length};
  }

  function chartDrawdown(data) {
    if (data?.status !== 'AVAILABLE' || data.range !== '1Y' || data.interval !== '1d' || !Array.isArray(data.bars)) return {state: 'UNAVAILABLE', reason: 'HISTORY_UNAVAILABLE'};
    const checked = Date.parse(data.checked_at), market = typeof data.identity === 'string' ? data.identity.split(':')[0] : null;
    const official = market === 'KR' && data.basis === FSC_DAILY_CLOSE_BASIS;
    const basis = market === 'US' ? YAHOO_DAILY_CLOSE_BASIS : official ? FSC_DAILY_CLOSE_BASIS : 'UNADJUSTED_PROVIDER_COMPLETED_OHLCV';
    const source = typeof data.source_url === 'string' && data.source_url.match(/^https:\/\/query[12]\.finance\.yahoo\.com\/v8\/finance\/chart\/([A-Z0-9.-]+)\?range=1y&interval=1d&includePrePost=false$/);
    const identityMatches = official ? /^KR:\d[0-9A-Z]{5}$/.test(data.identity) && data.source_url === 'https://www.data.go.kr/data/15094808/openapi.do' : source && (market === 'US' ? /^US:[A-Z][A-Z0-9.-]{0,14}$/.test(data.identity) && source[1] === data.identity.slice(3).replace(/\./g, '-')
      : /^KR:\d{6}$/.test(data.identity) && new RegExp('^' + data.identity.slice(3) + '\\.(KS|KQ)$').test(source[1]));
    if (!Number.isFinite(checked) || !['US', 'KR'].includes(market) || data.market !== market || data.currency !== (market === 'US' ? 'USD' : 'KRW') || data.basis !== basis || !identityMatches) return {state: 'UNAVAILABLE', reason: 'HISTORY_INVALID'};
    const today = Math.floor(checked / DAY_MS) * DAY_MS, prior = new Date(today);
    prior.setUTCFullYear(prior.getUTCFullYear() - 1);
    const start = prior.getTime();
    const points = data.bars.map((bar) => ({time: num(bar?.time) * 1000, value: num(bar?.close)}));
    if (points.some((point) => !Number.isFinite(point.time) || point.time <= 0 || point.time > checked || !Number.isFinite(point.value) || point.value <= 0)) return {state: 'UNAVAILABLE', reason: 'HISTORY_INVALID'};
    const rows = points.filter((point) => point.time >= start).sort((a, b) => a.time - b.time);
    const result = maximumDrawdown(rows);
    if (!result || rows.some((point, index) => index > 0 && Math.floor(point.time / DAY_MS) === Math.floor(rows[index - 1].time / DAY_MS))) return {state: 'UNAVAILABLE', reason: 'HISTORY_INVALID'};
    if (rows.length < 200 || result.endAt - result.startAt < 350 * DAY_MS || result.startAt - start > 7 * DAY_MS || today - result.endAt > 7 * DAY_MS) return {state: 'UNAVAILABLE', reason: 'HISTORY_TOO_SHORT'};
    if (rows.some((point, index) => index > 0 && Math.floor(point.time / DAY_MS) - Math.floor(rows[index - 1].time / DAY_MS) > 7)) return {state: 'UNAVAILABLE', reason: 'HISTORY_GAP'};
    // 거래정지 동안에는 같은 종가만 이어져서 그 사이의 낙폭을 알 수 없다.
    let same = 1;
    if (rows.some((point, index) => (same = index > 0 && point.value === rows[index - 1].value ? same + 1 : 1) > 20)) return {state: 'UNAVAILABLE', reason: 'HISTORY_HALTED'};
    return {state: 'AVAILABLE', ...result, currency: data.currency, sourceUrl: data.source_url, checkedAt: data.checked_at, splitAdjusted: market === 'US' || official, sourceName: official ? '금융위원회' : 'Yahoo Finance'};
  }

  // 같은 날 넣은 돈의 지금 원화 수익률: 시작일(그날 또는 그 앞 거래일) 종가와 마지막 종가, 시작·지금 환율로.
  // bars는 /api/chart 일봉({time: 초, close}). 시작일이 기록 밖이거나 값이 비면 null.
  function sinceReturn(bars, startDate, fxStart, fxNow) {
    if (!Array.isArray(bars) || !/^\d{4}-\d{2}-\d{2}$/.test(String(startDate)) || !(fxStart > 0) || !(fxNow > 0)) return null;
    const rows = bars.filter((bar) => Number.isFinite(bar?.time) && bar.close > 0)
      .map((bar) => ({date: new Date(bar.time * 1000).toISOString().slice(0, 10), close: bar.close}));
    if (rows.length < 2 || rows[0].date > startDate) return null;
    const start = rows.filter((row) => row.date <= startDate).pop(), end = rows[rows.length - 1];
    if (end.date <= start.date) return null;
    return {percent: (end.close / start.close * fxNow / fxStart - 1) * 100, startDate: start.date, date: end.date};
  }

  const api = {
    num, cut2, direction, signed, diffText, percentText, wonText, priceText, sessions, nextKoreanOpen, reprice, savedPortfolio, sparkPoints, historyValues,
    maximumDrawdown, chartDrawdown, trendOf, gauge, upcoming, daysUntil, ddayText, ageText, validRank, quoteMap, liveQuoteMap, closeNote, stockSnapshot, searchCompanies, koreanName, savingsPlan, averageDown, sinceReturn,
    RANK_KINDS, RANK_MARKETS, YAHOO_DAILY_CLOSE_BASIS, FSC_DAILY_CLOSE_BASIS
  };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  if (typeof window !== 'undefined') window.ZeroCore = api;
})();
