/* 여러 화면이 함께 쓰는 자료 묶음: 내 주식(시세 다시 계산 포함), 지표, 종목 목록.
   각 함수는 실패하면 null을 돌려주고 화면이 빈 상태를 보여 준다. */
(() => {
  'use strict';
  const C = window.ZeroCore, U = window.ZeroUI;

  // 내 주식: 저장된 참고 포트폴리오에 지금 시세를 입힌다. 시세를 못 받으면 저장된 값 그대로.
  // 지난번 보유 종목을 기억해 두었다가 포트폴리오를 받는 동안 시세를 함께 요청한다(두 요청이 줄 서지 않게).
  const HOLDINGS_KEY = 'zero-holding-ids';
  const IDENTITY = /^(KR:[0-9A-Z]{6}|US:[A-Z][A-Z0-9.-]{0,14})$/;

  async function portfolio(onSaved) {
    const deadline = performance.now() + 12000;
    const remembered = U.store.get(HOLDINGS_KEY, null);
    const known = Array.isArray(remembered) && remembered.length && remembered.length <= 60 && remembered.every((id) => IDENTITY.test(id)) ? remembered : null;
    const early = known ? U.quotes(known, deadline) : null;
    const data = await U.api('api/portfolio', 60, deadline);
    const scope = data?.summary?.zero_portfolio;
    if (!scope || performance.now() >= deadline) return null;
    const ids = (scope.holdings || []).map((row) => row.market + ':' + row.symbol);
    const saved = C.savedPortfolio(scope), savedFx = C.num(data.summary.fx?.usd_krw);
    const stored = {
      ...saved, live: false, pricedAt: scope.observed_at || null,
      fx: savedFx > 0 ? savedFx : null, fxLive: false, fxAt: data.summary.fx?.observed_at || null,
      startAt: scope.start_at || null, benchmark: data.benchmark || null, targets: data.allocations?.target_percent || null
    };
    if (saved) onSaved?.(stored);
    U.store.set(HOLDINGS_KEY, ids);
    let quoteMap = early && known.join() === ids.join() ? await early : await U.quotes(ids, deadline);
    let liveFx = null, fxAt = null, fxNote = null;
    if (ids.some((id) => !quoteMap.has(id))) {
      const live = await U.api('api/live-quotes', 15, deadline);
      quoteMap = new Map([...C.liveQuoteMap(live), ...quoteMap]);
      liveFx = C.num(live?.fx?.usd_krw) > 0 && live.fx.market_time ? C.num(live.fx.usd_krw) : null;
    }
    // 시세 응답에 환율이 없으면 장 전 점검표의 환율을 쓴다. 저장된 환율보다 새 값일 때만 바꾼다.
    const dollars = scope.holdings?.some((row) => row.currency === 'USD') || C.num(scope.remaining_funds_by_currency?.USD) > 0;
    const daily = liveFx || !dollars ? null : (await premarket(deadline))?.items?.find((item) => item?.unit === 'fx');
    if (C.num(daily?.price) > 0 && Date.parse(daily.market_time) > (Date.parse(stored.fxAt) || 0)) { liveFx = C.num(daily.price); fxAt = daily.market_time; }
    // 둘 다 없으면 유럽중앙은행 기준환율을 쓴다. 하루 한 번 나오는 값이라 시각 대신 기준일을 적는다.
    if (!liveFx && dollars) {
      const reference = await U.api('api/fx', 3600, deadline), day = /^\d{4}-\d{2}-\d{2}$/.test(reference?.base_date) ? reference.base_date : null;
      if (C.num(reference?.usd_krw) > 0 && Date.parse(day) > (Date.parse(stored.fxAt) || 0)) {
        liveFx = C.num(reference.usd_krw); fxAt = day; fxNote = '유럽중앙은행 ' + Number(day.slice(5, 7)) + '월 ' + Number(day.slice(8)) + '일 기준';
      }
    }
    const fx = liveFx || stored.fx;
    const live = C.reprice(scope, quoteMap, fx);
    const view = live || saved;
    if (!view) return null;
    const times = [...quoteMap.values()].map((quote) => Date.parse(quote.at)).filter(Number.isFinite);
    return {
      ...stored, ...view,
      live: Boolean(live),
      pricedAt: live && times.length ? new Date(Math.max(...times)).toISOString() : scope.observed_at || null,
      closeNote: live ? C.closeNote(quoteMap.values()) : null,
      fx: live ? fx : stored.fx, fxLive: Boolean(live && liveFx), fxAt: live && liveFx ? fxAt : stored.fxAt, fxNote: live ? fxNote : null
    };
  }

  // 서버가 뒤에서 새 자료를 모으는 동안 받은 옛 응답을 오래 붙들지 않는다.
  const desk = () => U.api('api/desk', 60);
  const research = () => U.api('api/research', 600);
  // 검색 대상: 연구 목록과 국내 상장 종목 전체. 전체 이름은 공개 앱만 주므로 없으면 연구 목록만 찾는다.
  async function searchable() {
    const [known, listed] = await Promise.all([research(), U.api('api/listings', 3600)]);
    const companies = known?.companies || [], ids = new Set(companies.map((company) => company.id));
    return [...companies, ...(Array.isArray(listed?.items) ? listed.items : []).filter(([code]) => !ids.has('KR:' + code))
      .map(([code, name]) => ({id: 'KR:' + code, symbol: code, name, market: 'KR'}))];
  }
  const decade = () => U.api('api/decade', 3600);
  const rank = async () => C.validRank(await U.api('api/market-rank', 60));
  // 공개 자료의 수집 상태와 소유자 사이트의 저장본을 화면에서 구분한다.
  const premarket = (deadline) => U.api('api/premarket', 300, deadline);
  const governance = () => U.api('api/governance', 120);
  let ownershipCompaniesRequest = null, ownershipCompaniesStamp = null, ownershipCompaniesCount = null, ownershipCompaniesLoaded = false;
  function ownershipStamp(value) {
    if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T(?:[01]\d|2[0-3]):[0-5]\d:[0-5]\d(?:\.\d{1,3})?(?:Z|[+-]\d{2}:\d{2})$/.test(value) || !Number.isFinite(Date.parse(value))) return null;
    if (new Date(value.slice(0, 10) + 'T00:00:00Z').toISOString().slice(0, 10) !== value.slice(0, 10)) return null;
    return new Date(value).toISOString();
  }
  async function ownershipCompanies(asOf, expectedCount) {
    const stamp = ownershipStamp(asOf);
    const count = Number.isInteger(expectedCount) && expectedCount >= 0 && expectedCount <= 10000 ? expectedCount : null;
    const newer = stamp && (!ownershipCompaniesStamp || stamp > ownershipCompaniesStamp);
    // 같은 명부 관측 시각에도 미연결 회사의 연결이 추가되거나 해제될 수 있다.
    if (newer || stamp === ownershipCompaniesStamp && count !== null && count !== ownershipCompaniesCount) {
      if (newer) ownershipCompaniesStamp = stamp;
      ownershipCompaniesCount = count;
      ownershipCompaniesRequest = null;
      U.forget('api/ownership/companies');
    }
    if (!ownershipCompaniesRequest) ownershipCompaniesRequest = U.api('api/ownership/companies', 3600);
    const request = ownershipCompaniesRequest, data = await request;
    if (ownershipCompaniesRequest !== request) return null;
    const valid = data?.scope === 'OWNERSHIP_COMPANIES' && Array.isArray(data.companies) && (data.companies.length > 0 || ownershipCompaniesCount === 0)
      && data.companies.every((company) => typeof company?.stock_code === 'string' && /^[0-9A-Z]{6}$/.test(company.stock_code) && typeof company.company === 'string' && company.company.trim());
    // 구형 명부는 첫 조회만 허용하고, 바뀐 기준은 중계 서버의 옛 캐시와 구별한다.
    const matches = !ownershipCompaniesStamp || ownershipStamp(data?.registry_as_of) === ownershipCompaniesStamp
      || !ownershipCompaniesLoaded && data?.registry_as_of == null;
    if (!valid || !matches || ownershipCompaniesCount !== null && data.companies.length !== ownershipCompaniesCount) {
      ownershipCompaniesRequest = null;
      U.forget('api/ownership/companies');
      return null;
    }
    ownershipCompaniesLoaded = true;
    return data;
  }


  // 차트 종가 배열(추세선용).
  async function closes(id, range = '3M') {
    const data = await U.api('api/chart?identity=' + encodeURIComponent(id) + '&range=' + range, 600);
    if (data?.status !== 'AVAILABLE' || !Array.isArray(data.bars)) return null;
    const values = data.bars.map((bar) => C.num(bar.close)).filter((value) => value > 0);
    return values.length >= 2 ? values : null;
  }

  window.ZeroData = {portfolio, desk, research, searchable, decade, rank, closes, premarket, governance, ownershipCompanies};
})();
