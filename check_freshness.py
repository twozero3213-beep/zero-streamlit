"""공개 앱의 자료가 멈췄는지 본다. 멈췄으면 실패로 끝나고 GitHub가 소유자에게 메일을 보낸다."""
from datetime import date, datetime, timedelta, timezone
from http.cookiejar import CookieJar
import json
import sys
from urllib.request import HTTPCookieProcessor, build_opener

APP = 'https://zero0-app-cetbxbxq3xmjpxotbyabfw.streamlit.app'
CLOSES = 'https://raw.githubusercontent.com/twozero3213-beep/zero-streamlit/market-data/fsc_closes.json'
MAX_WEEKDAYS = 4  # 종가는 다음 영업일에 나온다. 사흘 연휴가 끼어도 4일을 넘지 않는다.


def weekdays_since(base, today):
    return sum((base + timedelta(days=n)).weekday() < 5 for n in range(1, (today - base).days + 1))


def problems(base_date, status, today):
    found = []
    age = weekdays_since(date.fromisoformat(base_date), today)
    if age > MAX_WEEKDAYS:
        found.append(f'국내 종가가 {base_date}에서 멈췄습니다(평일 {age}일). 소유자 PC의 예약 작업 ZERO-FscCloses를 확인하세요.')
    if status and status.get('site') != 'OK':
        found.append(f"원본 서버를 읽지 못합니다: {status.get('site')}. 앱의 Secrets와 원본 서버를 확인하세요.")
    return found


def main():
    opener = build_opener(HTTPCookieProcessor(CookieJar()))
    latest = max(row[0] for row in json.load(opener.open(CLOSES, timeout=60))['rows'])  # YYYYMMDD
    base_date = date.fromisoformat(latest).isoformat()
    status = None
    try:
        opener.open(APP + '/', timeout=60).read()
        status = json.load(opener.open(APP + '/~/+/zero/status', timeout=60))
    except (OSError, ValueError) as error:
        print('앱 상태를 읽지 못했습니다(방문이 없어 잠들었을 수 있습니다):', type(error).__name__)
    found = problems(base_date, status, datetime.now(timezone(timedelta(hours=9))).date())
    print('\n'.join(found) or f'정상: 종가 기준일 {base_date}, 원본 서버 {status and status.get("site")}')
    return bool(found)


if __name__ == '__main__':
    sys.exit(main())
