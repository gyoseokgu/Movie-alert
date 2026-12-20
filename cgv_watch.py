# CGV 용산아이파크몰 IMAX 취소표 알리미
# 남은 좌석 수가 늘어나면(취소표가 나오면) 텔레그램으로 알려줘요.

import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone

import requests

# ───────────── 설정 (여기만 바꾸면 돼요) ─────────────
MOVIE_KEYWORD = "듄"            # 영화 제목에 이 글자가 들어가면 감시
SITE_NO = "0013"                # CGV 용산아이파크몰
MOV_NO = "30001790"             # 듄-파트 3
SCREEN_KEYWORD = "IMAX"         # 상영관 이름에 이 글자가 들어가면 감시

# 요일별 감시 시간 (시작 시각 기준, 한국시간). 월=0 … 일=6
# (요일, 시작 "HHMM", 끝 "HHMM")
TIME_WINDOWS = [
    (5, "2000", "2959"),        # 토요일 20시 이후 (자정 넘는 심야 포함)
    (6, "1600", "2959"),        # 일요일 16시 이후
    (0, "0000", "2200"),        # 월요일 22시까지
]
STOP_AT = "2027-01-31 23:59"    # 이 시각이 지나면 알리미가 꺼져요
CHECK_EVERY_SEC = 60            # 몇 초마다 확인할지
RUN_MINUTES = 27                # 한 번 실행할 때 돌리는 시간 (분)
STATE_FILE = "state.json"
# ─────────────────────────────────────────────────

KST = timezone(timedelta(hours=9))
API = "https://cgv.co.kr/api/v1/booking"
BOOK_URL = "https://cgv.co.kr/cnm/movieBook/movie"
HEADERS = {
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "ko-KR,ko;q=0.9",
    "Referer": BOOK_URL,
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
}
WEEKDAY = "월화수목금토일"

TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "").strip()


def now():
    return datetime.now(KST)


def log(msg):
    print(f"[{now():%m-%d %H:%M:%S}] {msg}", flush=True)


# ───────────── 텔레그램 ─────────────
def find_chat_id():
    r = requests.get(f"https://api.telegram.org/bot{TOKEN}/getUpdates", timeout=15)
    for upd in reversed(r.json().get("result", [])):
        msg = upd.get("message") or upd.get("edited_message")
        if msg:
            return str(msg["chat"]["id"])
    return ""


def send(text):
    global CHAT_ID
    if not TOKEN:
        log("텔레그램 토큰이 없어요: " + text)
        return
    if not CHAT_ID:
        CHAT_ID = find_chat_id()
        if not CHAT_ID:
            log("봇에게 먼저 아무 메시지나 보내 주세요. 보낼 곳을 못 찾았어요.")
            return
    try:
        requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            json={"chat_id": CHAT_ID, "text": text, "disable_web_page_preview": True},
            timeout=15,
        )
    except Exception as e:
        log(f"텔레그램 전송 실패: {e}")


# ───────────── CGV ─────────────
def get(path, **params):
    r = requests.get(f"{API}/{path}", params={"coCd": "A420", **params}, headers=HEADERS, timeout=20)
    r.raise_for_status()
    j = r.json()
    if j.get("statusCode") not in (0, "0", None):
        raise RuntimeError(f"CGV 응답 오류: {j.get('statusMessage')}")
    return j.get("data") or []


def open_dates():
    return [d["scnYmd"] for d in get("searchSiteScnscYmdListByMov", siteNo=SITE_NO, movNo=MOV_NO)]


def in_window(ymd, hhmm):
    """상영 날짜(영업일)와 시작 시각이 감시 시간에 들어가는지."""
    wd = datetime.strptime(ymd, "%Y%m%d").weekday()
    return any(wd == w and lo <= hhmm <= hi for w, lo, hi in TIME_WINDOWS)


def wanted_dates(dates):
    days = {w for w, _, _ in TIME_WINDOWS}
    return [d for d in dates if datetime.strptime(d, "%Y%m%d").weekday() in days]


def label(ymd, hhmm):
    d = datetime.strptime(ymd, "%Y%m%d")
    h = int(hhmm[:2])
    extra = " (심야)" if h >= 24 else ""
    return f"{d:%m/%d}({WEEKDAY[d.weekday()]}) {h:02d}:{hhmm[2:]}{extra}"


def collect(dates):
    result = {}
    for ymd in dates:
        for s in get("searchSchByMov", siteNo=SITE_NO, scnYmd=ymd, movNo=MOV_NO, rtctlScopCd="08"):
            screen = f"{s.get('scnsNm', '')} {s.get('expoScnsNm', '')} {s.get('movkndDsplNm', '')}"
            if SCREEN_KEYWORD.upper() not in screen.upper():
                continue
            if MOVIE_KEYWORD not in str(s.get("movNm", "")):
                continue
            st = str(s.get("scnsrtTm", "")).zfill(4)
            if not in_window(ymd, st):
                continue
            try:
                free = int(s.get("frSeatCnt"))
            except (TypeError, ValueError):
                continue
            sid = f"{ymd}-{s.get('scnsNo')}-{s.get('scnSseq')}"
            result[sid] = {"when": label(ymd, st), "free": free, "total": s.get("stcnt")}
    return result


def load_state():
    try:
        with open(STATE_FILE, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False)


def main():
    stop_at = datetime.strptime(STOP_AT, "%Y-%m-%d %H:%M").replace(tzinfo=KST)
    if now() > stop_at:
        log("감시 기간이 끝났어요. GitHub에서 워크플로를 꺼 주세요.")
        return
    state = load_state()
    first_run = "_started" not in state
    finish = time.time() + RUN_MINUTES * 60
    errors, dates, dates_at = 0, [], 0

    while time.time() < finish and now() <= stop_at:
        try:
            if time.time() - dates_at > 600:          # 열린 날짜는 10분마다 갱신
                dates, dates_at = wanted_dates(open_dates()), time.time()
            shows = collect(dates)
            errors = 0
        except Exception as e:
            errors += 1
            log(f"CGV 조회 실패({errors}): {e}")
            if errors == 5:
                send("⚠️ CGV 좌석 조회가 계속 실패하고 있어요. GitHub Actions 로그를 확인해 주세요.")
            time.sleep(CHECK_EVERY_SEC)
            continue

        if first_run:
            lines = [f"• {v['when']}  남은 {v['free']}석" for _, v in sorted(shows.items())]
            send("🎬 용산 IMAX '듄' 취소표 감시를 시작했어요.\n"
                 "(토 20시~ / 일 16시~ / 월 22시까지)\n" + ("\n".join(lines) or "아직 해당 시간대 상영이 없어요."))
            first_run = False
        else:
            for sid, v in sorted(shows.items()):
                before = state.get(sid)
                if before is None:
                    send(f"🆕 새 상영이 열렸어요: {v['when']} · 남은 {v['free']}석\n👉 {BOOK_URL}")
                elif v["free"] > before:
                    send(
                        f"🔔 취소표 나왔어요! (+{v['free'] - before}석)\n"
                        f"CGV 용산아이파크몰 IMAX · 듄-파트 3\n"
                        f"{v['when']} · 남은 좌석 {v['free']}석\n"
                        f"명당인지 빨리 확인해 보세요 👉 {BOOK_URL}"
                    )

        if shows or first_run:
            state = {sid: v["free"] for sid, v in shows.items()}
        state["_started"] = 1
        save_state(state)
        log(f"확인 완료: 날짜 {len(dates)}개, 상영 {len(shows)}개")
        time.sleep(CHECK_EVERY_SEC)


if __name__ == "__main__":
    try:
        main()
    except Exception as e:
        log(f"오류: {e}")
        sys.exit(1)
