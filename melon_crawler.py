import requests
from bs4 import BeautifulSoup
import os
import sys
from datetime import datetime, timedelta
import random
import time

TELEGRAM_TOKEN = os.environ.get('TELEGRAM_TOKEN')
TELEGRAM_CHAT_ID = os.environ.get('TELEGRAM_CHAT_ID')
SEND_FAILURE_ALERT = os.environ.get("SEND_FAILURE_ALERT", "true").lower() == "true"

def send_telegram_message(text):
    """전송 성공 여부를 True/False로 반환. 실패 시 텔레그램 응답 본문을 로그에 남김."""
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("텔레그램 토큰 또는 챗 ID가 설정되지 않았습니다.")
        return False
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    # parse_mode 제거: 곡명/가수명의 _ * [ ` 때문에 Markdown 파싱 오류(400)가 나는 것을 방지
    payload = {
        'chat_id': TELEGRAM_CHAT_ID,
        'text': text,
        'disable_web_page_preview': True
    }
    try:
        response = requests.post(url, json=payload, timeout=10)
        if not response.ok:
            print(f"텔레그램 전송 실패: HTTP {response.status_code} / {response.text}")
            return False
        return True
    except requests.exceptions.RequestException as e:
        print(f"텔레그램 메시지 전송 실패: {e}")
        return False

def get_random_user_agent():
    user_agents = [
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.2.1 Safari/605.1.15",
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:121.0) Gecko/20100101 Firefox/121.0"
    ]
    return random.choice(user_agents)

def is_new_entry(song):
    """신규 진입 여부 판별.
    현재 멜론 구조: <span class="bullet_icons rank_new"><span class="none">순위 진입</span></span>
    (예전 구조: .rank_wrap 의 title='새로 진입' 도 함께 지원)
    """
    if song.select_one('.rank_new'):
        return True
    rank_wrap = song.select_one('.rank_wrap')
    if rank_wrap and '진입' in rank_wrap.get('title', ''):
        return True
    return False

def fetch_chart_with_retry(url, max_attempts=2):
    """멜론 차트 HTML을 재시도(백오프)하며 가져온다. 성공 시 (songs, None), 실패 시 (None, 에러문자열)."""
    last_error = "알 수 없는 오류"
    session = requests.Session()
    for attempt in range(1, max_attempts + 1):
        headers = {
            "User-Agent": get_random_user_agent(),
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ko-KR,ko;q=0.9,en;q=0.7",
            "Referer": "https://www.melon.com/",
        }
        try:
            response = session.get(url, headers=headers, timeout=(10, 30))
            response.raise_for_status()
            soup = BeautifulSoup(response.text, 'html.parser')
            songs = soup.select('tbody > tr')
            if songs:
                return songs, None
            last_error = "테이블에서 곡 정보를 찾을 수 없음 (HTML 구조 변경 또는 차단 의심)"
        except requests.exceptions.RequestException as e:
            last_error = str(e)
        print(f"[시도 {attempt}/{max_attempts}] 실패: {last_error}")
        if attempt < max_attempts:
            time.sleep(5 * attempt)  # 5초 대기 후 재시도
    return None, last_error

def fetch_new_entries_from_app_api():
    """www.melon.com 연결이 막힐 때 쓰는 대체 경로.
    멜론 앱이 쓰는 m2.melon.com JSON이라 호스트/IP가 달라 www 쪽 차단의 영향을 덜 받는다.
    성공 시 신규 진입 목록, 실패 시 None."""
    url = "https://m2.melon.com/m5/chart/top/daily/songChartList.json"
    params = {"cpId": "IS40", "cpKey": "17LNM9", "appVer": "6.22.1"}
    headers = {"User-Agent": get_random_user_agent(), "Accept": "application/json"}
    chart = None
    last_error = "알 수 없는 오류"
    for attempt in range(1, 3):
        try:
            response = requests.get(url, params=params, headers=headers, timeout=(10, 30))
            response.raise_for_status()
            chart = response.json()["response"]["CHARTLIST"]
            break
        except Exception as e:
            last_error = str(e)
            print(f"[앱 API 시도 {attempt}/2] 실패: {last_error}")
            if attempt < 2:
                time.sleep(5)
    if chart is None:
        print(f"앱 API 대체 경로도 실패: {last_error}")
        return None
    if not chart:
        return None
    new_entries = []
    for song in chart:
        if song.get("RANKTYPE") == "NEW":
            artists = ", ".join(a.get("ARTISTNAME", "") for a in song.get("ARTISTLIST", []))
            new_entries.append(f"* {song.get('CURRANK', '?')}위 (NEW) : {song.get('SONGNAME', '(곡명 파싱 실패)')} - {artists}")
    print(f"앱 API: 전체 {len(chart)}곡 중 신규 진입 {len(new_entries)}곡")
    return new_entries


def crawl_melon_new_entries():
    url = "https://www.melon.com/chart/day/index.htm"
    songs, error = fetch_chart_with_retry(url)
    if songs is None:
        # www 연결 자체가 막힌 경우(러너 IP 차단 등) 다른 호스트의 앱 API로 우회
        fallback_entries = fetch_new_entries_from_app_api()
        if fallback_entries is not None:
            return fallback_entries, None
        return None, error

    new_entries = []

    for song in songs:
        try:
            if not is_new_entry(song):
                continue

            rank_elem = song.select_one('span.rank')
            title_elem = song.select_one('div.ellipsis.rank01 a')
            artist_elem = song.select_one('div.ellipsis.rank02 a')

            rank = rank_elem.text.strip() if rank_elem else "?"
            title = title_elem.text.strip() if title_elem else "(곡명 파싱 실패)"
            artist = artist_elem.text.strip() if artist_elem else "(가수 파싱 실패)"
            # 파싱이 일부 실패해도 버리지 않고 표시
            new_entries.append(f"* {rank}위 (NEW) : {title} - {artist}")
        except Exception as e:
            print(f"곡 정보 파싱 중 에러: {e}")
            continue

    print(f"전체 {len(songs)}곡 중 신규 진입 {len(new_entries)}곡")
    return new_entries, None

if __name__ == "__main__":
    new_songs, error = crawl_melon_new_entries()

    if new_songs is None:
        # 재시도까지 모두 실패: 실패 알림을 보내고 Actions를 빨간불로 표시
        if SEND_FAILURE_ALERT:
            send_telegram_message(f"⚠️ 멜론 차트 수집 실패 (재시도 후에도 실패)\n상세: {error}")
        else:
            print(f"실패 알림 생략(SEND_FAILURE_ALERT=false), 다음 재시도 job 대기. 상세: {error}")
        sys.exit(1)

    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y년 %m월 %d일")

    message = f"🔔 [멜론 일간차트 신규 진입 곡]\n기준일: {yesterday}\n\n"

    if new_songs:
        message += "\n".join(new_songs)
    else:
        message += "오늘은 차트에 새로 진입한 곡이 없습니다."

    message += "\n\n🔗 차트 확인하기: https://www.melon.com/chart/day/index.htm"

    if send_telegram_message(message):
        print("크롤링 및 알림 전송 완료!")
    else:
        print("알림 전송 실패 - 위 로그 확인")
        sys.exit(1)  # 실패를 Actions에서 빨간불로 보이게 함
