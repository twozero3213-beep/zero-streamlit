# zero-streamlit

ZERO 포트폴리오 화면(로컬 `127.0.0.1:8765`와 같은 화면)을 Streamlit으로 배포하는 저장소.
링크를 아는 누구나 볼 수 있다(2026-10-13 소유자 결정: 계좌 금액·수량·수익률까지 전부 공개).
화면의 새로고침은 공개 시세로 평가액을 다시 계산한다. **계좌 새로고침과 업무 요청 제출은 소유자 PC에서만** 되며
이 앱은 모든 쓰기 요청을 `OWNER_PC_ONLY`로 거부한다. 주문 기능은 없다.

## 구조
- `streamlit_app.py` — 진입점. `st.App`(Streamlit 1.65+)이 아래 경로를 함께 제공한다.
- `zero_page.py` — `/` 페이지. 원래 화면을 전체 크기로 연다. Community Cloud는 이 Streamlit 화면이 준비됐다고 알릴 때까지 앱 틀을 숨기므로 `/`를 화면 파일로 바로 넘기지 않는다.
- `ui/` — 원래 ZERO 웹 화면(Cloudflare 빌드 `public/`의 사본, 경로만 상대경로로 변환). `/zero/`에서 서빙.
- `zero_proxy.py` — `/zero/api/*`를 ZERO Cloudflare 사이트에서 서버가 대신 읽는다(허용 목록 GET만, 짧은 캐시). 원본 서버가 멈추면 6시간까지 지난 답을 대신 준다. 화면이 쓰지 않는 내부 자료 경로(team, office, funds, institutions, chief-verdict, debate, recommendations, consult-asset)는 404로 닫았다.
  `/zero/status`는 키 설정 모양과 연결 결과만 알려준다(키 값 없음, 항상 200).
- `zero_headlines.py` — `/zero/api/headlines`: 뉴스 검색 결과 제목만 요청 때 모아 1분 캐시(https 링크만, 전부 실패하면 캐시하지 않고 503).
- `zero_research.py` — `/zero/api/desk`를 읽을 때 서버 공통 작업 하나가 공식 보고서·지표를 15분마다 확인한다. 첫 응답은 기존 값을 반환하고 실패한 값·원래 조회 시각·검토 기록은 보존한다. BLS 최근 관측은 1시간, 과거 이력은 7일 캐시하며 무인증 25회/일 한도를 제한한다. 제공자 발표가 있어야 관측값이 바뀐다.
- `zero_macro.py`, `zero_gauges.py`, `zero_reports.py`, `zero_statistics.py`, `briefing_sources.json`은 빌더가 지정된 Git 추적 수집기·순수 함수에서 생성한다. 소유자 CLI·원장·인증 파일 로더는 포함하지 않는다.
- `zero_charts.py` — `/zero/api/chart`의 국내 1개월, 3개월, 1년 차트: `market-data` 브랜치의 달별 종가 파일 `fsc_closes_YYYYMM.json`으로 그린다. 국내 5년과 미국 차트는 전처럼 원본 서버로 넘긴다.
- `zero_stockinfo.py` — `/zero/api/stock-info`: 종목 핵심 숫자와 같은 업종. 종가 파일(아래 배포 절)과 `stock_facts.json`만 읽고 외부 화면을 긁지 않는다. `stock_facts.json`(시장, 업종, 주당순이익, 주당순자산, 주당배당금)은 원본 저장소의 `scripts/build_stock_facts.py <사업연도> <이 폴더>/stock_facts.json`으로 매년 4월에 다시 만든다.
- `/zero/api/listings` — 검색창이 쓰는 국내 상장 종목 전체의 코드와 이름. 종가 파일(아래 배포 절)에서 만든다.
- `build_ui.py` — `ui/`를 다시 만든다. 화면은 zero-bot 0.7.0의 새 화면(홈, 내 주식, 발견, 더보기)이다.
- `/zero/api/decade` — 10년 전 1억원을 넣었다면(S&P 500, TQQQ, SOXL, SCHD) 참고 계산. `zero/decade_reference.py`, 키 없음, 6시간 캐시.
  닉네임 계정 서버 주소는 환경변수 `ZERO_LOBBY_API`로 주입한다(현재 `https://zero-lobby.zero-cloudflare.workers.dev`, zero-bot의 `scripts/build_lobby_worker.py`로 만든 Worker). 비우면 가입 버튼은 "준비 중"이다. 빌드 때 이 값을 빼먹으면 가입이 꺼지니 주의.

이메일 가입·로그인은 별도 공개 인증 서버의 `AUTH_EMAIL_ENABLED`와 Supabase SMTP·숫자 인증번호 메일 템플릿을 함께 설정해야 합니다. Streamlit의 HTTP 보안정책은 ZERO의 기존 공개 Supabase 프로젝트 한 곳을 기본 허용하며, `ZERO_AUTH_SUPABASE_ORIGIN`으로 지정된 HTTPS 프로젝트 주소로만 교체할 수 있습니다. Streamlit이 HTTP 보안 헤더를 전달하지 않아도 보호되도록 빌드 시 HTML CSP에도 같은 인증 주소를 반영합니다.

## 배포 (Streamlit Community Cloud)
New app → 저장소 `twozero3213-beep/zero-streamlit`, 브랜치 `main`, 파일 `streamlit_app.py`, Python 3.13.
Settings → Secrets (값은 소유자의 `zero-cloudflare.env`에서, 저장소에는 넣지 않는다):

```
CF_ACCESS_CLIENT_ID = "..."
CF_ACCESS_CLIENT_SECRET = "..."
```
국내 시세는 이 저장소 `market-data` 브랜치의 `fsc_closes.json`(금융위원회 주식시세정보, 공공누리 제1유형 출처표시)에서 읽는다. 공공데이터포털 키는 앱에 두지 않는다.
소유자 PC의 원본 저장소에서 `python scripts/publish_fsc_closes.py twozero3213-beep/zero-streamlit`을 실행하면 새 종가로 바뀐다. Windows 예약 작업 `ZERO-FscCloses`가 평일 14시와 18시에 실행하며, PC가 계속 꺼져 있으면 화면에 지난 기준일이 그대로 나온다.
Community Cloud는 앱의 오류 상태를 일반 500으로 바꾸므로, 데이터가 비면 `<앱 주소>/~/+/zero/status`로 원인을 본다.

## 갱신·검사
- 화면(`zero_page.py`, `ui/`)은 푸시하면 바로 반영된다. **프록시(`zero_proxy.py`)·`zero_headlines.py`를 고치면 앱 프로세스를 다시 시작해야** 새 경로가 보인다:
  `requirements.txt` 맨 아래 날짜 주석을 바꿔 푸시하거나 Manage app → Reboot.
```
python build_ui.py <...\d\sites\zero-cloudflare\public> <...\outputs\zero-v2>
python -m unittest discover -s tests
```
- `.github/workflows/checks.yml`이 푸시마다 시험을 돌리고, 평일 19시 30분에 `check_freshness.py`로 종가가 멈췄는지와 원본 서버를 읽는지 본다. 실패하면 GitHub가 소유자에게 메일을 보낸다. 비밀값은 쓰지 않는다.

## 되돌리기
```
git log --oneline -5
git revert --no-edit <잘못된 커밋>
git push origin main
```
Python 파일이 바뀌었으면 `requirements.txt` 맨 아래 날짜 주석도 바꿔 푸시한다. 종가 파일만 잘못됐으면 `market-data` 브랜치에서 같은 방법으로 되돌린다.

로컬 실행: 환경변수 `ZERO_CF_ACCESS_CLIENT_ID`, `ZERO_CF_ACCESS_CLIENT_SECRET`을 두고 `streamlit run streamlit_app.py`.
