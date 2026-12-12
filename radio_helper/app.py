"""관리 화면 (Flask). PC: 127.0.0.1 + 원격 주소(로그인). 서버 모드: 127.0.0.1 에만 열고 Cloudflare 터널로
https://radio.haetsallab.com 에서 로그인해 연다 (server.py)."""

from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

from flask import Flask, abort, flash, g, redirect, render_template, request, send_from_directory, session, url_for

from . import (__version__, aside, aside_cli, aside_records, boards, broadcast_seed, collect, db, evidence, gates, generator, notices, quiz, remote,
               repair, schedules, server, stations, tabbridge, updater)
from .errors import error_page
from .gates import STATUS_LABELS
from .quizbot import config as qconfig
from .quizbot import lanes
from .quizbot import live
from .quizbot import schedule as qschedule
from .quizbot import vbcable

PROJECT_ROOT = Path(__file__).resolve().parent.parent
YES_NO = {"unknown": "미확인", "yes": "예", "no": "아니오"}
RECRUITING = {"unknown": "미확인", "open": "모집 중", "closed": "모집 안 함"}
AI_POLICY = {"unknown": "미확인", "allowed": "제한 없음 확인", "restricted": "제한 있음"}
DRAFT_STATUS = {"draft": "작성 중", "approved": "승인됨", "archived": "보관"}
SOURCE = {"template": "템플릿 초안", "pasted": "AI 결과 붙여넣음", "manual": "직접 작성"}
STORY_SOURCE = {"ai": "AI 초안", "ai_generated": "AI 초안", "user_line": "직접 쓴 한 줄", "edited": "고친 글", "manual": "직접 씀",
                "approved": "승인한 내 사연 그대로", "song": "신청곡 (DJ 한마디)"}
LIVE_OPTIONS = (("live.auto_quiz", "auto_quiz"), ("live.auto_story", "auto_story"), ("live.gift", "gift"),
                ("live.captions", "captions"), ("live.witty", "witty"), ("live.quiz_always", "quiz_always"),
                ("live.board_auto", "board_auto"), ("live.story_approved", "story_approved"),
                ("live.song_free", "song_free"), ("live.sms_fallback", "sms_fallback"), ("live.dj_song", "dj_song"),
                ("live.chat_consensus", "chat_consensus"), ("live.keep_awake", "keep_awake"))
# 서버 모드에서 막는 화면 동작: 청취·퀴즈 실행기·받아쓰기·고릴라/문자 도구 (윈도우 PC 전용)
PC_ONLY_ENDPOINTS = {"listen_start", "listen_skip", "stt_test", "quizbot_start", "quizbot_tool",
                     "listen_lanes", "listen_lanes_test", "stt_gpu_recheck", "listen_vbcable",
                     "corners_login", "corners_login_check", "corners_collect", "corners_browser", "quizbot_chatgpt_login",
                     "draft_run", "corner_inspect", "repair_stt", "corner_auto_run"}   # 마지막 둘: 사용자가 보는 브라우저 창을 띄움
TEST_MESSAGE_MAX = 200   # 채팅 앱 입력칸 글자 수 (고릴라 공감로그 200자 내외)
INSPECT_IMAGE = re.compile(r"(" + "|".join(sorted(qconfig.CHAT_APPS)) + r"|sms|ld)_[a-z0-9_]+\.png")


def create_app(data_dir: str | None = None) -> Flask:
    if data_dir:
        os.environ["RADIO_HELPER_DATA_DIR"] = data_dir
    app = Flask(__name__)
    app.config.update(
        SECRET_KEY=session_key(),   # 데이터 폴더에 고정: 관리 화면을 다시 켜도 열려 있던 화면이 그대로 동작
        SESSION_COOKIE_SAMESITE="Lax",   # 위조 요청은 화면마다 붙는 확인값으로 막는다 (Cloudflare 인증 뒤 다시 로그인하지 않게)
        SESSION_COOKIE_HTTPONLY=True,
        PERMANENT_SESSION_LIFETIME=timedelta(days=14),   # 원격 로그인 유지 기간
        SESSION_COOKIE_SECURE=server.is_server(),         # 서버는 https(터널)로만 열린다
        SERVER_PORT=server.port(),                         # __main__ 이 실제 번호로 바꾼다
        START_UPDATE=start_update_thread,                  # 시험에서는 가짜로 바꾼다
    )
    conn = db.connect()
    db.init_db(conn)
    qconfig.migrate_defaults(conn)
    qconfig.migrate_channels(conn)
    qconfig.migrate_billing(conn, server.is_server())
    if not server.is_server():
        try:
            tabbridge.ensure(conn)
            tabbridge.write_extension(conn)              # 내 Aside 확장 다리 폴더 (0.64)
        except OSError:
            pass
    broadcast_seed.seed_schedules(conn)                  # 비어 있는 채널 편성표 · 기본 코너 게시판 (0.62)
    broadcast_seed.seed_boards(conn)
    if db.get_setting(conn, "meta.cleanup_posts_069") != "1":   # 0.63 모으기가 넣은 '글 보기' 주소 정리 (0.69 판별 넓힘)
        gone = collect.cleanup_posts(conn)
        db.set_setting(conn, "meta.cleanup_posts_069", "1")
        if gone:
            db.log(conn, "post", f"코너 목록 정리: 게시판이 아닌 '글 하나' 주소 {gone}개를 지웠습니다 (0.63 코너 게시판 모으기가 잘못 넣은 것)")
    if not server.is_server():
        boards.enable_daily_once(conn)
        if db.get_setting(conn, "meta.browser_075") != "1":    # 0.75: Aside CLI 를 먼저 쓰도록 'Aside 확장 새 탭' 고정을 '자동'으로
            db.set_setting(conn, "meta.browser_075", "1")
            if db.get_setting(conn, aside.BROWSER_KEY) == "tab":
                db.set_setting(conn, aside.BROWSER_KEY, "auto")
                db.log(conn, "post", "게시판 작업을 '자동 (Aside CLI, 안 되면 확장 새 탭)'으로 바꿨습니다")
        if db.get_setting(conn, "meta.logins_074") != "1":     # 0.74: Edge 보조 창 시절의 로그인 표시는 내 Aside 와 달라 지움
            db.set_setting(conn, "meta.logins_074", "1")
            db.set_setting(conn, boards.LOGIN_KEY, "")
        if db.get_setting(conn, boards.ONAIR_ON_071) != "1":   # 0.71 사용자 요청: 지금 방송 프로그램 게시판 쓰기 켬
            db.set_setting(conn, boards.ONAIR_ON_071, "1")
            if db.get_setting(conn, boards.ONAIR_KEY, "1") != "1":
                db.set_setting(conn, boards.ONAIR_KEY, "1")
                db.log(conn, "post", "지금 방송 프로그램 게시판 쓰기를 켰습니다 (방송 중이면 프로그램마다 하루 한 번)")
        try:                                              # 이 PC 의 Aside 기록 폴더 (0.70, 바뀌었을 때만)
            aside_records.auto_import(conn)
        except Exception as e:                            # 가져오기가 실패해도 관리 화면은 켠다
            db.log(conn, "post", f"Aside 기록 자동 가져오기 못 함: {type(e).__name__}: {str(e)[:200]}")
    conn.close()

    app.jinja_env.globals.update(
        YES_NO=YES_NO, RECRUITING=RECRUITING, AI_POLICY=AI_POLICY, DRAFT_STATUS=DRAFT_STATUS,
        SOURCE=SOURCE, POST_STATUS=STATUS_LABELS, QUIZ_KIND=quiz.KIND_LABELS, QUIZ_ENTRY=quiz.ENTRY_LABELS,
        entry_label=quiz.entry_label,
        STORY_SOURCE=STORY_SOURCE,
        SERVER_MODE=server.is_server(), PUBLIC_URL=server.public_url(),
        VIA={"sms": "문자", "board": "게시판", **{k: v["label"] for k, v in qconfig.CHAT_APPS.items()}},
    )

    # ── 보안: 이 PC + 원격 주소(로그인) + 위조 요청 차단 ──────────────
    @app.before_request
    def guard():
        host = (request.host or "").split(":")[0].lower()
        g.conn = db.connect()
        if not remote.allowed_host(g.conn, host):
            abort(403)
        if request.path.startswith("/bridge/"):
            # 내 Aside 확장 다리 (0.64): 이 PC(127.0.0.1)에서, 확장에 넣어 둔 열쇠가 맞을 때만. 화면 로그인·CSRF 와 따로.
            if server.is_server() or remote.is_remote(host, request.headers) or \
                    request.headers.get("X-Radio-Helper-Token") != tabbridge.token(g.conn):
                abort(403)
            return None
        # 서버 모드: 같은 서버의 다른 프로그램도 127.0.0.1 로 들어올 수 있으므로 모든 요청을 원격으로 보고 로그인을 받는다
        g.remote = server.is_server() or remote.is_remote(host, request.headers)
        if g.remote and request.endpoint not in remote.REMOTE_ENDPOINTS:
            if not remote.enabled(g.conn):
                return render_template("remote_off.html"), 403
            if session.get("remote_ok") != remote.session_mark(g.conn):
                if server.is_server() and request.endpoint == "home" and request.method in ("GET", "HEAD"):
                    # 서버 첫 주소는 그 자리에서 로그인 화면(200, 관리 내용 없음): curl -I http://127.0.0.1:5002 점검이 200
                    session.setdefault("csrf", secrets.token_hex(16))
                    return render_template("login.html", error="", next="/"), 200
                return redirect(url_for("remote_login", next=request.full_path.rstrip("?")))
        if "csrf" not in session:
            session["csrf"] = secrets.token_hex(16)
        if request.method == "POST" and request.form.get("csrf_token") != session["csrf"]:
            # 다시 켜기 전에 열어 둔 화면 등에서 누른 것: 처리하지 않고 원래 화면으로 돌려보낸다 (외부 위조 요청도 마찬가지)
            flash("화면이 오래되어 방금 누른 것은 처리하지 않았습니다 (관리 화면이 다시 켜졌거나 브라우저를 다시 열었을 때 생김). "
                  "새로 불러온 이 화면에서 한 번 더 눌러 주세요.", "warn")
            back = request.referrer or ""
            return redirect(back if back.startswith(request.host_url) else url_for("home"))
        if server.is_server() and request.endpoint in PC_ONLY_ENDPOINTS:
            flash(server.PC_ONLY_MESSAGE, "warn")
            return redirect(url_for("home"))

    @app.teardown_request
    def close_conn(_exc):
        conn = g.pop("conn", None)
        if conn is not None:
            conn.close()

    @app.errorhandler(500)
    def server_error(e):
        """'Internal Server Error' 대신 무엇이 어디서 잘못됐는지 보여 주고 기록 파일에 남긴다.
        밖에서 로그인하지 않은 사람에게는 자세한 내용(파일 위치 등)을 보이지 않는다."""
        err = getattr(e, "original_exception", None) or e
        return error_page(err, request.method, request.full_path.rstrip("?"), detail=_may_see_detail()), 500

    def _may_see_detail() -> bool:
        if not g.get("remote") and not server.is_server():
            return True
        try:
            mark = remote.session_mark(g.conn) if "conn" in g else ""
        except Exception:
            return False
        return bool(mark) and session.get("remote_ok") == mark

    @app.errorhandler(server.PcOnly)
    def pc_only(e):
        flash(str(e), "warn")
        return redirect(url_for("home"))

    @app.context_processor
    def inject():
        if "conn" not in g:
            return {"csrf_token": session.get("csrf", ""), "stopped": False, "boards_paused": False, "nav_pending": {},
                    "listening": False,
                    "is_remote": False}
        return {"csrf_token": session.get("csrf", ""), "stopped": db.is_stopped(g.conn),
                "boards_paused": boards.paused(g.conn),
                "nav_pending": notices.unseen_counts(g.conn), "listening": live.is_active(g.conn),
                "is_remote": bool(g.get("remote"))}

    # ── 밖에서 보기 (radio.haetsallab.com) · 업데이트 ───────────────────
    @app.route("/login", methods=["GET", "POST"])
    def remote_login():
        nxt = request.values.get("next", "")
        nxt = nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("home")
        if not g.get("remote"):
            return redirect(nxt)   # PC 앞에서는 로그인하지 않는다
        if not remote.enabled(g.conn):
            return render_template("remote_off.html"), 403
        error = ""
        if request.method == "POST":
            error = remote.login(g.conn, request.form.get("password", ""),
                                 request.headers.get("Cf-Connecting-Ip", ""), datetime.now()) or ""
            if not error:
                session.clear()
                session.permanent = True
                session["remote_ok"] = remote.session_mark(g.conn)
                session["csrf"] = secrets.token_hex(16)
                return redirect(nxt)
        return render_template("login.html", error=error, next=nxt), (401 if error else 200)

    @app.post("/logout")
    def remote_logout():
        session.clear()
        return redirect(url_for("remote_login") if g.get("remote") else url_for("home"))

    def remote_view() -> dict:
        c = g.conn
        latest = db.get_setting(c, "update.latest") or ""
        rec = updater.last_record()
        return {"domain": remote.domain(c), "enabled": remote.enabled(c), "port": app.config["SERVER_PORT"],
                "tunnel_port": app.config["SERVER_PORT"] if server.is_server() else remote.TUNNEL_PORT,
                "cloudflared": remote.cloudflared_running(), "server": server.is_server(),
                "probe": db.get_setting(c, "remote.probe") or "", "probe_at": db.get_setting(c, "remote.probe_at") or "",
                "version": __version__, "latest": latest, "newer": bool(latest) and updater.newer(latest, __version__),
                "checked_at": db.get_setting(c, "update.checked_at") or "", "error": db.get_setting(c, "update.error") or "",
                "auto": (db.get_setting(c, "update.auto", "1") or "1") == "1",
                "hour": db.get_setting(c, "update.hour", "4") or "4", "last": rec,
                "updating": _fresh(db.get_setting(c, "update.started_at"), 300)}

    @app.route("/remote", methods=["GET", "POST"])
    def remote_page():
        c = g.conn
        if request.method == "POST":
            action = form("action")
            if action in ("password", "off", "domain") and server.is_server():
                flash("서버의 비밀번호는 서버에서 바꿉니다: ssh haetsal → cd /opt/radio → "
                      ".venv/bin/python -m radio_helper.remote set-password", "error")
            elif action in ("password", "off", "domain") and g.get("remote"):
                flash("원격 접속 비밀번호·주소는 PC 앞(이 PC의 관리 화면)에서만 바꿀 수 있습니다.", "error")
            elif action in ("check", "auto", "update") and server.is_server():
                flash("서버는 자동 업데이트를 쓰지 않습니다. 서버에서 /opt/radio/deploy.sh 로 업데이트합니다.", "warn")
            elif action == "password":
                error = remote.set_password(c, request.form.get("password", ""), request.form.get("password2", ""))
                flash(error or "비밀번호를 정했습니다. 이제 밖에서 그 주소로 열면 이 비밀번호로 로그인합니다.",
                      "error" if error else "message")
            elif action == "off":
                remote.turn_off(c)
                flash("원격 접속을 껐습니다. 밖에서 그 주소로 열어도 아무것도 보이지 않습니다.")
            elif action == "domain":
                value = form("domain").lower()
                if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", value):
                    flash("주소는 radio.haetsallab.com 처럼 적어 주세요.", "error")
                else:
                    db.set_setting(c, "remote.domain", value)
                    flash(f"원격 주소를 {value} 로 정했습니다.")
            elif action == "probe":
                state, text = remote.probe(remote.domain(c), port=app.config["SERVER_PORT"],
                                           cloudflared=None if server.is_server() else remote.cloudflared_running())
                db.set_setting(c, "remote.probe", text)
                db.set_setting(c, "remote.probe_at", db.now())
                flash(text, "message" if state in ("ok", "access") else "warn")
            elif action == "check":
                try:
                    latest = updater.fetch_latest(c)
                    flash(f"새 버전 {latest} 이(가) 있습니다." if updater.newer(latest, __version__)
                          else f"최신 버전입니다 ({__version__}).")
                except updater.UpdateError as e:
                    flash(str(e), "error")
            elif action == "auto":
                db.set_setting(c, "update.auto", "1" if request.form.get("auto") else "0")
                hour = form("hour")
                if hour.isdigit() and 0 <= int(hour) <= 23:
                    db.set_setting(c, "update.hour", str(int(hour)))
                flash("자동 업데이트 설정을 저장했습니다.")
            elif action == "update":
                if _fresh(db.get_setting(c, "update.started_at"), 300):
                    flash("업데이트가 이미 진행 중입니다.", "warn")
                else:
                    db.set_setting(c, "update.started_at", db.now())
                    app.config["START_UPDATE"]()
                    flash("업데이트를 시작했습니다. 받아서 설치한 뒤 관리 화면이 1~2분 안에 다시 켜집니다 "
                          "(청취는 이어서). 잠시 뒤 이 화면을 새로 고침하세요.")
            return redirect(url_for("remote_page"))
        return render_template("remote.html", r=remote_view())

    @app.post("/notices/seen")
    def notices_seen():
        """메뉴 알림 숫자 '확인함': 지금까지의 확인 대기 글을 숫자에서 뺀다 (글은 목록에 그대로)."""
        kind = form("kind")
        notices.mark_seen(g.conn, [kind] if kind in notices.KINDS else None)
        nxt = form("next")
        return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("home"))

    @app.get("/health")
    def health():
        """실행할 때 이 번호를 이미 이 도우미가 쓰는지, 서버가 떴는지 확인하는 용도."""
        return {"app": "radio_helper", "pid": os.getpid()}

    def one(sql, *params):
        row = g.conn.execute(sql, params).fetchone()
        if row is None:
            abort(404)
        return row

    def form(name: str, default: str = "") -> str:
        return (request.form.get(name) or default).strip()

    # ── 청취 (첫 화면) ─────────────────────────────────────────────
    def channel_list() -> list[str]:
        listed = list(qconfig.channels(g.conn))
        found = [r[0] for r in g.conn.execute(
            "SELECT DISTINCT channel FROM programs WHERE on_air = 1 AND channel NOT IN ('', '미확인')")]
        return listed + sorted(c for c in found if c not in listed)

    def channel_meta() -> list[dict]:
        """듣는 채널 목록: 이름·문자 번호·채팅 앱."""
        numbers = qconfig.channels(g.conn)
        out = []
        for name in channel_list():
            app_ = qconfig.chat_app(g.conn, name)
            out.append({"name": name, "number": numbers.get(name, ""), "app": app_ or "",
                        "app_label": qconfig.app_label(app_) if app_ else ""})
        return out

    def setup_items() -> list[dict]:
        from .quizbot import answerer

        c = g.conn
        try:
            check = json.loads(db.get_setting(c, "quizbot.check") or "null")
        except ValueError:
            check = None
        failed = [i["name"] for i in (check or {}).get("items", []) if not i.get("ok")]
        confirmed = c.execute("SELECT COUNT(*) FROM experiences WHERE user_confirmed = 1").fetchone()[0]
        channel, route = qconfig.get(c, "live.channel"), qconfig.route(c)
        app_ = qconfig.chat_app(c, channel)
        stt = live.view_model(c)["stt_test"] or {}
        if route == "sms":
            sms_check = _json(db.get_setting(c, "sms.check")) or {}
            sms_failed = [i["name"] for i in sms_check.get("items", []) if not i.get("ok")]
            send_item = {"name": "휴대폰 문자 연결 (USB)", "ok": bool(sms_check) and not sms_failed,
                         "url": url_for("sms_page"),
                         "detail": ("확인 필요: " + ", ".join(sms_failed)) if sms_failed else
                         ("" if sms_check else "문자 설정에서 '연결 점검'을 눌러 주세요")}
        elif app_:
            label = qconfig.app_label(app_)
            send_item = {"name": f"{label} 입력칸 지정", "url": url_for("gorilla", app=app_),
                         "ok": bool(qconfig.get(c, f"{app_}.input_rect") or qconfig.get(c, f"{app_}.input_x")),
                         "detail": f"{label} 채팅 입력칸·전송 버튼을 네모로 지정하고 전송 테스트"}
        else:
            send_item = {"name": "보내는 방법", "ok": False, "url": url_for("home"),
                         "detail": f"{channel}은(는) 채팅 앱이 정해지지 않았습니다 — '문자'를 고르거나 채널에 앱을 지정하세요"}
        heard = live.stt_from_listening(c)
        if stt.get("ok"):
            stt_detail = "성공 " + stt.get("at", "")[5:16]
        elif heard:
            stt_detail = f"청취 중 받아쓰기 확인됨 (마지막 {heard[5:16]})"
        elif stt.get("running") and not stt.get("stuck"):
            stt_detail = f"진행 중 — {stt.get('phase') or ''}".rstrip(" —")
        elif stt.get("stuck"):
            stt_detail = "도중에 멈춤 — 첫 화면에서 다시 해 보세요"
        else:
            stt_detail = "실패 — 결과 확인" if stt else "PC 소리 10초를 받아써 보기"
        return [
            {"name": "받아쓰기 테스트", "ok": bool(stt.get("ok") or heard), "url": url_for("home") + "#stt",
             "detail": stt_detail},
            claude_item(c, answerer),
            send_item,
            {"name": "환경 점검", "ok": bool(check) and not failed, "url": url_for("quizbot"),
             "detail": ("확인 필요: " + ", ".join(failed)) if failed else ("" if check else "아직 안 함")},
            {"name": "사연용 실제 경험", "ok": confirmed > 0, "url": url_for("experiences"),
             "detail": f"확인한 경험 {confirmed}건" if confirmed else "없으면 사연은 보내지 않음 (퀴즈는 됨)"},
        ]

    def home_vm() -> dict:
        vm = live.view_model(g.conn, lines=12)
        vm["captions_open"] = _fresh(db.get_setting(g.conn, "captions.heartbeat"), 15)
        vm["chunk_text"] = live.chunk_text(vm["last_chunk"])
        vm["log_tail"] = runner_log_tail(g.conn) if vm["status"] in ("stalled", "launching") else ""
        vm["sms_today"] = sms_today(g.conn)
        vm["repair_text"] = repair.message(repair.status(g.conn))
        vm["multi"] = lanes.enabled(g.conn)
        vm["lanes"] = lanes.status(g.conn) if vm["multi"] else []
        vm["unsent"] = live.recent_unsent(g.conn)
        return vm

    @app.get("/")
    def home():
        c = g.conn
        channels = channel_meta()
        ask = None
        if qconfig.get(c, "live.ask") == "1" and not live.is_active(c):
            # '뭐로 들으시겠어요?' — 채팅 앱(방송국)별로 채널 단추를 묶는다
            groups: dict[str, list] = {}
            for ch in channels:
                groups.setdefault(ch["app"] or "", []).append(ch)
            ask = {"last": qconfig.get(c, "live.channel"), "groups": [
                {"app": a, "label": (f"{qconfig.CHAT_APPS[a]['station']} {qconfig.app_label(a)}" if a else "문자로만 보내는 채널"),
                 "channels": groups[a]} for a in [*qconfig.CHAT_APPS, ""] if a in groups]}
        from .quizbot import gpu

        extra = lanes.extras(c)
        devices = lanes.devices_cached()      # 0.91: 장치 읽기가 멈춰도 첫 화면은 열리게
        multi = {"on": lanes.enabled(c), "device": qconfig.get(c, "live.device"), "device_mode": lanes.device_mode(c),
                 "lanes": [next((x for x in extra if x["lane"] == n), {"lane": n, "channel": "", "device": ""})
                           for n in lanes.EXTRA_LANES],
                 "app_audio": lanes.app_audio_supported(), "cable": vbcable.installed(devices),
                 "vbcable": vbcable.saved(c),
                 "devices": devices, "test": lanes.saved_test(c), "gpu": gpu.saved_check(c),
                 "problems": lanes.problems(c, lanes.all_lanes(c)) if lanes.enabled(c) else []}
        return render_template(
            "home.html", vm=home_vm(), setup=setup_items(), channels=channels, ask=ask, multi=multi,
            route=qconfig.route(c), options={name: live.flag(c, key) for key, name in LIVE_OPTIONS})

    @app.post("/listen/lanes")
    def listen_lanes():
        """동시 청취 설정: 켜기·주 채널 녹음 장치·보조 채널(채널·장치) 두 칸."""
        c = g.conn
        names = channel_list()
        extra = []
        for n in lanes.EXTRA_LANES:
            channel = form(f"lane{n}_channel")
            if channel and channel not in names:
                abort(400)
            extra.append({"channel": channel, "device": form(f"lane{n}_device")})
        db.set_setting(c, "live.device", form("device"))
        db.set_setting(c, "live.lanes", json.dumps(extra, ensure_ascii=False))
        db.set_setting(c, "live.device_mode", "1" if request.form.get("device_mode") else "0")
        wanted = bool(request.form.get("multi"))
        trial = [{"lane": "", "channel": qconfig.get(c, "live.channel"), "device": form("device")}] + \
            [{"lane": n, **x} for n, x in zip(lanes.EXTRA_LANES, extra) if x["channel"]]
        problems = lanes.problems(c, trial) if wanted else []
        if problems:
            db.set_setting(c, "live.multi", "0")
            flash("동시 청취를 켜지 않았습니다: " + " / ".join(problems), "error")
        else:
            db.set_setting(c, "live.multi", "1" if wanted else "0")
            db.log(c, "quizbot", "동시 청취 " + ("켬: " + ", ".join(f"{x['channel']}({lanes.source_label(c, x)})"
                                                               for x in trial) if wanted else "끔"))
            if wanted and live.is_active(c):
                started = lanes.ensure(c, launch_quizbot)
                flash("동시 청취 설정을 저장했습니다." + (f" 보조 청취기 {len(started)}개를 띄웠습니다." if started else ""))
            else:
                flash("동시 청취 설정을 저장했습니다." + (" 청취를 시작하면 함께 듣습니다." if wanted else ""))
        return redirect(url_for("home") + "#multi")

    @app.post("/listen/lanes/test")
    def listen_lanes_test():
        log_name = launch_quizbot(["device-test"])
        flash(f"채널마다 그 장치를 10초 함께 녹음해 소리·받아쓴 말을 확인합니다. 30초쯤 뒤 결과가 아래에 나옵니다 (기록: {log_name})")
        return redirect(url_for("home", wait=30) + "#multi")

    @app.post("/listen/vbcable")
    def listen_vbcable():
        log_name = launch_quizbot(["vbcable-install"])
        flash("무료 가상 오디오 장치(VB-CABLE)를 공식 사이트에서 내려받아 설치 창을 엽니다. 윈도우가 '이 앱이 디바이스를 "
              f"변경하도록 허용할까요?'와 '장치 소프트웨어 설치'를 물으면 '예'·'설치'를 누르세요 (기록: {log_name}). "
              "끝나면 PC 를 다시 켜는 것이 좋습니다.")
        return redirect(url_for("home", wait=60) + "#multi")

    @app.post("/stt/gpu-recheck")
    def stt_gpu_recheck():
        log_name = launch_quizbot(["gpu-recheck"])
        flash(f"그래픽카드 받아쓰기를 다시 점검합니다 (처음이면 작은 모델을 내려받아 1~3분). 결과는 아래에 나옵니다 (기록: {log_name}). "
              "통과하면 청취를 다시 시작할 때부터 그래픽카드로 받아씁니다.")
        return redirect(url_for("home", wait=60) + "#multi")

    @app.get("/live.json")
    def live_json():
        return home_vm()

    @app.post("/repair/stt")
    def repair_stt():
        """첫 화면 '지금 고치기': 음성 인식 부품 설치, 또는 Python 3.12 로 다시 설치하고 다시 켜기."""
        if not repair.status(g.conn)["missing"]:
            flash("음성 인식 부품이 이미 설치되어 있습니다.")
        else:
            flash(repair.repair_now(g.conn))
        return redirect(url_for("home"))

    @app.post("/listen/stt-test")
    def stt_test():
        c = g.conn
        current = live.view_model(c)["stt_test"]
        if current and current.get("running") and not current.get("stuck"):
            flash("받아쓰기 테스트가 이미 진행 중입니다.", "warn")
            return redirect(url_for("home") + "#stt")
        db.set_setting(c, "quizbot.stt_test", json.dumps(
            {"at": db.now(), "running": True, "ok": False, "phase": "시작하는 중", "steps": [], "text": ""},
            ensure_ascii=False))
        launch_quizbot(["stt-test"])
        flash("받아쓰기 테스트를 시작합니다. 고릴라에서 진행자 목소리가 나올 때 해 보세요. 결과는 아래에 단계별로 나옵니다.")
        return redirect(url_for("home") + "#stt")

    @app.post("/listen/start")
    def listen_start():
        c = g.conn
        if db.is_stopped(c):
            flash("일괄 중지가 켜져 있습니다. 설정에서 해제한 뒤 청취를 시작하세요.", "error")
            return redirect(url_for("home"))
        channel = form("channel") or qconfig.get(c, "live.channel")
        if channel not in channel_list():
            abort(400)
        db.set_setting(c, "live.channel", channel)
        db.set_setting(c, "live.ask", "0")
        if not form("keep_options"):   # '뭐로 들으시겠어요?'에서 고르면 선택 항목은 지난번 그대로
            for key, name in LIVE_OPTIONS:
                db.set_setting(c, key, "1" if request.form.get(name) else "0")
        route = form("route") or qconfig.route(c)
        if route not in qconfig.ROUTES:
            abort(400)
        if route == "app" and qconfig.chat_app(c, channel) is None:
            route = "sms"
            flash(f"{channel}은(는) 채팅 앱이 정해지지 않아 문자로 보냅니다.", "warn")
        if route == "sms" and not qconfig.sms_number(c, channel):
            flash(f"{channel}의 문자 번호가 없습니다. 아래 '채널 추가·번호 바꾸기'에서 넣어 주세요. 그전까지 보낼 글은 확인 대기에 남습니다.",
                  "warn")
        db.set_setting(c, "send.route", route)
        was_active = live.is_active(c)
        db.set_setting(c, "live.active", "1")
        db.set_setting(c, "quizbot.stop", "0")
        if not qconfig.runner_alive(c) and not _fresh(db.get_setting(c, "quizbot.launched_at"),
                                                      live.LAUNCH_GRACE_SECONDS):
            start_runner(c)  # 실행기는 하나만 뜬다 (두 번째는 잠금을 못 얻고 바로 끝남)
        if lanes.enabled(c):
            problems = lanes.problems(c, lanes.all_lanes(c))
            if problems:   # 주 채널을 바꾸어 보조 채널과 같은 앱이 됨 등
                db.set_setting(c, "live.multi", "0")
                flash("동시 청취를 껐습니다: " + " / ".join(problems), "warn")
            else:
                lanes.ensure(c, launch_quizbot)
        if live.flag(c, "live.captions") and not _fresh(db.get_setting(c, "captions.heartbeat"), 15):
            launch_quizbot(["captions"])
        if was_active:
            flash(f"청취 설정을 바꿨습니다 — {channel}")
        else:
            db.log(c, "quizbot", f"청취 시작 요청 — {channel}")
            flash(f"{channel} 청취를 시작합니다. 처음 한 번은 음성 인식 모델을 내려받느라 몇 분 걸릴 수 있습니다.")
        return redirect(url_for("home"))

    @app.post("/listen/skip")
    def listen_skip():
        """'뭐로 들으시겠어요?' → 지금은 듣지 않음."""
        db.set_setting(g.conn, "live.ask", "0")
        db.log(g.conn, "quizbot", "프로그램 시작 — 지금은 듣지 않음 (사용자)")
        if qconfig.get(g.conn, "quizbot.autostart") == "1" and not db.is_stopped(g.conn) and \
                not qconfig.runner_alive(g.conn):
            db.set_setting(g.conn, "quizbot.stop", "0")
            start_runner(g.conn)   # 예약(정해 둔 프로그램)으로 퀴즈 자동 참여는 예전처럼
        flash("지금은 듣지 않습니다. 들을 때 아래에서 채널을 고르고 '청취 시작'을 누르세요.")
        return redirect(url_for("home"))

    @app.post("/listen/channels")
    def listen_channels():
        """듣는 채널 추가·번호 바꾸기: '채널=문자번호=앱' 한 줄을 넣거나 고친다."""
        name = form("name")
        number = form("number").replace("-", "").replace(" ", "")
        app_ = form("app")
        if not name or len(name) > 20 or "=" in name or "\n" in name:
            flash("채널 이름은 20자 이내로, '='은 빼고 적어 주세요.", "error")
            return redirect(url_for("home"))
        if number and not re.fullmatch(r"#?\d{3,12}", number):
            flash("문자 번호는 #1077 처럼 적어 주세요.", "error")
            return redirect(url_for("home"))
        if app_ and app_ not in qconfig.CHAT_APPS:
            abort(400)
        lines = [ln for ln in qconfig.get(g.conn, "channels").splitlines()
                 if ln.strip() and ln.split("=", 1)[0].strip() != name]
        lines.append(f"{name}={number}" + (f"={qconfig.app_label(app_)}" if app_ else ""))
        db.set_setting(g.conn, "channels", "\n".join(lines))
        db.set_setting(g.conn, "live.channel", name)
        app_ = qconfig.chat_app(g.conn, name)
        flash(f"채널 '{name}'을(를) 저장했습니다 — 문자 {number or '번호 없음'}, 채팅 앱 "
              f"{qconfig.app_label(app_) if app_ else '없음(문자로만)'}.")
        return redirect(url_for("home"))

    @app.post("/listen/stop")
    def listen_stop():
        c = g.conn
        db.set_setting(c, "live.active", "0")
        if not c.execute("SELECT 1 FROM quiz_schedules WHERE enabled = 1").fetchone():
            db.set_setting(c, "quizbot.stop", "1")  # 예약이 없으면 실행기도 끝낸다
        db.log(c, "quizbot", "청취 중지 요청 (사용자)")
        flash("청취를 멈춥니다. 지금 듣고 있는 10초 조각이 끝나면 멈추고, 자막 창은 몇 초 뒤 닫힙니다.")
        return redirect(url_for("home"))

    # ── 게시판 사연 (원고·코너 제출 순서) ─────────────────────────
    @app.get("/board")
    def dashboard():
        c = g.conn
        counts = {
            "experiences": c.execute("SELECT COUNT(*) FROM experiences").fetchone()[0],
            "confirmed": c.execute("SELECT COUNT(*) FROM experiences WHERE user_confirmed = 1").fetchone()[0],
            "drafts": c.execute("SELECT COUNT(*) FROM drafts WHERE status = 'draft'").fetchone()[0],
            "approved": c.execute("SELECT COUNT(*) FROM drafts WHERE status = 'approved'").fetchone()[0],
            "unresolved": c.execute(
                "SELECT COUNT(*) FROM submissions WHERE post_status IN ('filled','unknown')").fetchone()[0],
            "quizzes": c.execute("SELECT COUNT(*) FROM quizzes WHERE entry_status = 'pending'").fetchone()[0],
        }
        targets = c.execute("SELECT * FROM corners WHERE is_target = 1").fetchall()
        target_status = [(t, gates.corner_blockers(t, ai_assist_ok=gates.ai_ok(g.conn))) for t in targets]
        events = c.execute("SELECT * FROM events ORDER BY id DESC LIMIT 8").fetchall()
        profile = db.get_profile(c)
        return render_template("dashboard.html", counts=counts, target_status=target_status,
                               events=events, profile_ready=bool(profile["nickname"]))

    # ── 기본 정보 ─────────────────────────────────────────────────
    @app.route("/profile", methods=["GET", "POST"])
    def profile():
        if request.method == "POST":
            db.save_profile(g.conn, {k: request.form.get(k, "") for k in db.PROFILE_KEYS})
            flash("기본 정보를 저장했습니다.")
            return redirect(url_for("profile"))
        return render_template("profile.html", p=db.get_profile(g.conn))

    # ── 코너 ──────────────────────────────────────────────────────
    @app.get("/corners")
    def corners():
        program = request.args.get("program", "")
        if program:
            rows = g.conn.execute("SELECT * FROM corners WHERE program = ? ORDER BY is_target DESC, id",
                                  (program,)).fetchall()
        else:
            rows = g.conn.execute("SELECT * FROM corners ORDER BY is_target DESC, program, id").fetchall()
        programs_ = [r["program"] for r in g.conn.execute(
            "SELECT DISTINCT program FROM corners ORDER BY program").fetchall()]
        counts = g.conn.execute(
            """SELECT p.title, p.channel, p.checked_at, (SELECT COUNT(*) FROM corners c WHERE c.program = p.title) AS boards
               FROM programs p WHERE p.on_air = 1
               ORDER BY CASE p.channel WHEN '파워FM' THEN 0 WHEN '러브FM' THEN 1 ELSE 2 END, p.channel, p.start_time"""
        ).fetchall()
        groups: dict[str, list] = {}
        for c in counts:
            groups.setdefault(c["channel"], []).append(c)
        last = g.conn.execute("SELECT * FROM events WHERE kind = 'programs' ORDER BY id DESC LIMIT 1").fetchone()
        d = boards.daily(g.conn)
        board_daily = {**d, "today": boards.done_today(g.conn, datetime.now()), "logins": boards.logins(g.conn),
                       "targets": boards.login_targets(g.conn),
                       "eligible": sum(1 for r in g.conn.execute("SELECT * FROM corners WHERE board_exists = 1").fetchall()
                                       if stations.corner_station(r)),
                       "recent": g.conn.execute("SELECT * FROM events WHERE kind = 'post' ORDER BY id DESC LIMIT 6").fetchall(),
                       "aside": aside.describe(g.conn),
                       "cli": aside_cli.saved_status(g.conn), "cli_saved": db.get_setting(g.conn, aside_cli.PATH_KEY) or "",
                       "mode": board_mode_quick(g.conn),
                       "bridge": {"connected": tabbridge.connected(g.conn), "folder": str(tabbridge.extension_dir()),
                                  "tabs": tabbridge.use_tabs(g.conn),
                                  "last_ping": (datetime.fromtimestamp(tabbridge.last_ping(g.conn)).strftime("%m-%d %H:%M")
                                                if tabbridge.last_ping(g.conn) else "")},
                       "onair": db.get_setting(g.conn, boards.ONAIR_KEY, "1") == "1",
                       "onair_mode": aside_records.onair_mode(g.conn), "onair_modes": aside_records.ONAIR_MODES,
                       "onair_status": db.get_setting(g.conn, boards.ONAIR_STATUS) or "",
                       "ai_ok": gates.ai_ok(g.conn),
                       "rules": aside_records.rules_on(g.conn), "aside_import": aside_records.last(g.conn),
                       "aside_folder": aside_records.DEFAULT_FOLDER,
                       "collect_last": (db.get_setting(g.conn, collect.LAST_KEY) or "")[:16],
                       "collect_pages": len(collect.start_pages(g.conn)),
                       "collect_log": g.conn.execute("SELECT * FROM events WHERE kind = 'post' AND message LIKE "
                                                     "'코너 게시판 모으기%' ORDER BY id DESC LIMIT 1").fetchone()}
        return render_template("corners.html", corners=rows, programs=programs_, program=program,
                               groups=groups, total=sum(c["boards"] for c in counts), last=last, daily=board_daily,
                               aside_choices=aside.CHOICES)

    @app.post("/corners/daily")
    def corners_daily():
        """매일 게시판 확인: 켜기·시각·시험(입력만)·하루 상한."""
        c = g.conn
        at = form("time")
        db.set_setting(c, boards.DAILY_KEY, "1" if request.form.get("on") else "0")
        db.set_setting(c, boards.DAILY_TIME_KEY, at if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at) else "10:30")
        db.set_setting(c, boards.DAILY_TEST_KEY, "1" if request.form.get("test") else "0")
        db.set_setting(c, boards.ONAIR_KEY, "1" if request.form.get("onair") else "0")
        if form("onair_mode") in aside_records.ONAIR_MODES:
            db.set_setting(c, aside_records.ONAIR_MODE_KEY, form("onair_mode"))
        db.set_setting(c, gates.AI_OK_KEY, "1" if request.form.get("ai_ok") else "0")
        cap = form("cap")
        db.set_setting(c, boards.DAILY_CAP_KEY, str(max(0, min(50, int(cap)))) if cap.isdigit() else "5")
        d = boards.daily(c)
        db.log(c, "post", f"매일 게시판 확인 {'켬' if d['on'] else '끔'} · {d['time']} · "
                          f"{'시험(입력만)' if d['test'] else '등록까지'} · 하루 {d['cap'] or '제한 없이'}건")
        flash("매일 게시판 확인 설정을 저장했습니다." + (" 지금은 시험 모드라 등록은 누르지 않습니다 — 증거 사진을 확인한 뒤 "
                                                       "'시험'을 끄면 등록까지 합니다." if d["on"] and d["test"] else ""))
        return redirect(url_for("corners") + "#daily")

    @app.post("/corners/aside-import")
    def corners_aside_import():
        """Aside 로 따로 한 게시판 점검·등록 기록 가져오기: 이 PC 의 artifacts 폴더 경로 또는 그 폴더를 묶은 zip."""
        upload = request.files.get("file")
        try:
            if upload and upload.filename:
                summary = aside_records.apply(g.conn, aside_records.read_source(data=upload.read()),
                                              source=upload.filename)
            else:
                summary = aside_records.import_path(g.conn, form("folder").strip().strip('"')
                                                    or aside_records.DEFAULT_FOLDER)
        except aside_records.AsideImportError as e:
            flash(str(e), "error")
            return redirect(url_for("corners") + "#aside")
        flash("Aside 기록을 가져왔습니다: " + aside_records.describe(summary))
        return redirect(url_for("corners") + "#aside")

    def board_mode_quick(c) -> str | None:
        """화면용: 마지막 확인 결과로만 (화면을 열 때마다 Aside 를 부르지 않음)."""
        choice = aside.settings(c)["choice"]
        if choice in ("auto", "cli") and aside_cli.saved_status(c).get("ok"):
            return "cli"
        return "tab" if choice in ("auto", "tab") and tabbridge.use_tabs(c) else None

    @app.post("/corners/aside-cli")
    def corners_aside_cli():
        """Aside CLI 경로 저장 · 연결 확인 · Claude Code 에 Aside 스킬 설치 (사용자 요청 명령)."""
        path = form("cli_path").strip().strip('"')
        db.set_setting(g.conn, aside_cli.PATH_KEY, path)
        if form("do") == "skills":
            text = aside_cli.install_skills(g.conn)
            db.log(g.conn, "post", text)
            flash(text)
        else:
            st = aside_cli.probe(g.conn)
            flash(("Aside CLI 연결됨 — " if st["ok"] else "Aside CLI 안 됨 — ") + st["detail"], "info" if st["ok"] else "warn")
        return redirect(url_for("corners") + "#aside-cli")

    @app.post("/corners/bridge-folder")
    def corners_bridge_folder():
        """Aside 확장 폴더를 탐색기로 연다 (확장 로드할 때 고르기 쉽게)."""
        folder = tabbridge.write_extension(g.conn)
        try:
            os.startfile(str(folder))                     # type: ignore[attr-defined]  (윈도우)
            flash(f"확장 폴더를 열었습니다: {folder} — Aside 의 '압축해제된 확장 프로그램을 로드합니다'에서 이 폴더를 고르세요.")
        except (AttributeError, OSError):
            flash(f"확장 폴더: {folder}")
        return redirect(url_for("corners") + "#bridge")

    def paused_back(url: str):
        flash(boards.PAUSE_TEXT + " — 게시판을 열지 않습니다. 다시 하려면 '게시판 작업 다시 켜기'를 누르세요.", "warn")
        return redirect(url)

    @app.post("/quizbot/resend-held")
    def quizbot_resend_held():
        """'문자로만 받는다'·'게시판에만' 판단으로 못 보낸 오늘의 정답·사연을 채팅으로 다시 보낸다 (0.76, 사용자가 누름)."""
        from .quizbot import runner as runner_mod

        hours = form("hours")
        since = (datetime.now() - timedelta(hours=int(hours))).strftime("%Y-%m-%d %H:%M:%S") if hours.isdigit() else \
            datetime.now().strftime("%Y-%m-%d 00:00:00")
        got = runner_mod.resend_wrong_holds(g.conn, since)
        total = got["quizzes"] + got["stories"] + got["board_to_chat"]
        flash(f"채팅으로 다시 보냅니다: 정답 {got['quizzes']}건 · 사연 {got['stories']}건 · 게시판에만 둔 사연 {got['board_to_chat']}건"
              + (" — 듣기 실행기가 켜져 있으면 바로 보냅니다." if total else " (다시 보낼 것이 없습니다)"))
        return redirect(form("next") if form("next").startswith("/") and not form("next").startswith("//") else url_for("home"))

    @app.post("/boards/pause")
    def boards_pause():
        """게시판 읽기·쓰기 정지 / 다시 켜기 (채팅 퀴즈·사연은 그대로)."""
        flash(boards.set_paused(g.conn, form("on") == "1"))
        back = form("next")
        return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("corners"))

    @app.post("/corners/aside-rules")
    def corners_aside_rules():
        on = bool(request.form.get("on"))
        db.set_setting(g.conn, aside_records.RULES_KEY, "1" if on else "0")
        db.log(g.conn, "post", f"Aside 규칙 {'켬' if on else '끔'}")
        flash("Aside 규칙을 " + ("켰습니다: 실시간 게시판은 방송 멘트 때만, 상시·이벤트는 정기 자동 제외, 올린 곳·결과 불명은 다시 보내지 않음."
                                 if on else "껐습니다 (예전처럼 매일 확인·방송 중 모든 게시판)."))
        return redirect(url_for("corners") + "#aside")

    @app.post("/corners/<int:cid>/aside")
    def corner_aside(cid):
        """코너의 운영 분류 바꾸기 · 보류 풀기."""
        one("SELECT id FROM corners WHERE id = ?", cid)
        cls = form("run_class")
        if cls in aside_records.CLASSES:
            g.conn.execute("UPDATE corners SET run_class = ?, updated_at = ? WHERE id = ?", (cls, db.now(), cid))
        if request.form.get("release"):
            g.conn.execute("UPDATE corners SET hold_state = '', hold_reason = NULL, updated_at = ? WHERE id = ?",
                           (db.now(), cid))
            db.log(g.conn, "post", f"코너 #{cid} 보류 풀기 (사용자)")
        g.conn.commit()
        flash("저장했습니다." + (" 보류를 풀었습니다 — 같은 경험은 여전히 다시 쓰지 않습니다." if request.form.get("release") else ""))
        return redirect(url_for("corner_edit", cid=cid) + "#aside")

    @app.post("/corners/login")
    def corners_login():
        if boards.paused(g.conn):
            return paused_back(url_for("corners") + "#daily")
        log_name = launch_module("radio_helper.boards", ["login"], "boards")
        flash("내 Aside 에 방송국마다 새 탭을 엽니다. 로그인돼 있지 않은 곳만 Aside 에서 직접 로그인하고 '로그인 상태 확인'을 누르세요 "
              f"(로그인 정보는 이 프로그램이 읽지 않습니다). (기록: {log_name})")
        return redirect(url_for("corners") + "#daily")

    @app.post("/bridge/ping")
    def bridge_ping():
        data = request.get_json(silent=True) or {}
        db.set_setting(g.conn, tabbridge.PING_KEY, str(time.time()))
        db.set_setting(g.conn, tabbridge.VERSION_KEY, str(data.get("version") or "")[:20])
        return {"ok": True}

    @app.post("/bridge/task")
    def bridge_task():
        data = request.get_json(silent=True) or {}
        db.set_setting(g.conn, tabbridge.PING_KEY, str(time.time()))
        return tabbridge.task_for(g.conn, str(data.get("url") or "")) or {}

    @app.post("/bridge/report")
    def bridge_report():
        data = request.get_json(silent=True) or {}
        try:
            tid = int(data.get("id") or 0)
        except (TypeError, ValueError):
            return {"ok": False}, 400
        return tabbridge.report(g.conn, tid, data)

    @app.post("/corners/browser")
    def corners_browser():
        """게시판 작업 방식: 자동(CLI → 확장) / Aside CLI / Aside 확장 새 탭 (0.74: Edge 없음), Aside 경로를 직접 적기."""
        choice = form("browser")
        db.set_setting(g.conn, aside.BROWSER_KEY, choice if choice in aside.CHOICES else "auto")
        path = form("aside_path").strip().strip('"')
        db.set_setting(g.conn, aside.PATH_KEY, path)
        db.set_setting(g.conn, aside.ERROR_KEY, "")
        found = aside.describe(g.conn)["found"]
        msg = f"저장했습니다: {aside.CHOICES[aside.settings(g.conn)['choice']]}." + \
            (f" Aside 브라우저: {found}" if found else " Aside 브라우저 경로를 찾지 못했습니다 (탭 열기·미리 로그인에 필요).") + \
            " 'Aside 연결 확인'으로 CLI 가 되는지 보세요."
        flash(msg)
        return redirect(url_for("corners") + "#daily")

    @app.post("/corners/collect")
    def corners_collect():
        if boards.paused(g.conn):
            return paused_back(url_for("corners") + "#daily")
        log_name = launch_module("radio_helper.collect", ["run"], "collect")
        db.set_setting(g.conn, "collect.started_at", datetime.now().strftime("%Y-%m-%d %H:%M:%S"))
        flash("프로그램 홈페이지를 창 없이 하나씩 열어 사연·신청곡·코너 게시판 주소를 모읍니다 (몇 분 걸림, 게시판 작업이 "
              f"끝난 뒤 시작). 끝나면 아래 목록에 '코너 게시판 모으기'로 붙습니다. (기록: {log_name})")
        return redirect(url_for("corners") + "#daily")

    @app.post("/corners/login-check")
    def corners_login_check():
        if boards.paused(g.conn):
            return paused_back(url_for("corners") + "#daily")
        log_name = launch_module("radio_helper.boards", ["login-check"], "boards")
        flash(f"방송국마다 창 없이 열어 로그인이 살아 있는지 확인합니다. 1~2분 뒤 새로 고치세요. (기록: {log_name})")
        return redirect(url_for("corners") + "#daily")

    # ── 파워FM 프로그램 ───────────────────────────────────────────
    @app.get("/programs")
    def programs():
        rows = g.conn.execute(
            """SELECT p.*, (SELECT COUNT(*) FROM corners c WHERE c.program = p.title) AS boards
               FROM programs p WHERE p.on_air = 1
               ORDER BY CASE p.channel WHEN '파워FM' THEN 0 WHEN '러브FM' THEN 1 ELSE 2 END, p.channel, p.start_time"""
        ).fetchall()
        candidates = g.conn.execute("SELECT * FROM programs WHERE on_air = 0 AND main_url LIKE '%sbs.co.kr%' "
                                    "ORDER BY id").fetchall()
        last = g.conn.execute(f"SELECT * FROM events WHERE kind = 'programs' AND NOT {schedules.LOG_LIKE} "
                              "ORDER BY id DESC LIMIT 1").fetchone()
        last_sched = g.conn.execute(f"SELECT * FROM events WHERE kind = 'programs' AND {schedules.LOG_LIKE} "
                                    "ORDER BY id DESC LIMIT 1").fetchone()
        return render_template("programs.html", rows=rows, candidates=candidates, last=last, last_sched=last_sched,
                               other_channels=schedules.channels_to_fetch(g.conn))

    @app.post("/programs/schedules")
    def programs_schedules():
        if db.is_stopped(g.conn):
            flash("일괄 중지가 켜져 있습니다.", "error")
            return redirect(url_for("programs"))
        db.set_setting(g.conn, "schedules.started_at", db.now())
        log_name = launch_module("radio_helper.schedules", ["refresh"], "schedules")
        flash("MBC·KBS·CBS 편성표를 웹에서 찾는 중입니다 (채널마다 1~3분). 끝나면 이 화면을 새로 고치세요. "
              f"(기록: {log_name})")
        return redirect(url_for("programs"))

    @app.post("/programs/refresh")
    def programs_refresh():
        back = "corners" if request.form.get("back") == "corners" else "programs"
        if db.is_stopped(g.conn):
            flash("일괄 중지가 켜져 있습니다.", "error")
            return redirect(url_for(back))
        log_name = launch_programs_refresh()
        flash("공식 페이지에서 방송 시간과 코너·게시판을 읽는 중입니다. 프로그램이 많아 3~5분 걸립니다. "
              f"끝나면 이 화면을 새로 고치세요. (기록: {log_name})")
        return redirect(url_for(back))

    @app.route("/programs/<int:pid>", methods=["GET", "POST"])
    def program_edit(pid):
        prog = one("SELECT * FROM programs WHERE id = ?", pid)
        if request.method == "POST":
            title = form("title") or prog["title"]
            g.conn.execute(
                """UPDATE programs SET channel = ?, title = ?, host = ?, start_time = ?, end_time = ?, days = ?,
                       on_air = ?, source = ?, updated_at = ? WHERE id = ?""",
                (form("channel", prog["channel"]), title, form("host") or None, form("start_time") or None,
                 form("end_time") or None, form("days") or None, 1 if request.form.get("on_air") else 0,
                 "사용자 수정", db.now(), pid))
            if title != prog["title"]:
                g.conn.execute("UPDATE corners SET program = ? WHERE program = ?", (title, prog["title"]))
            g.conn.commit()
            flash("프로그램 정보를 저장했습니다.")
            return redirect(url_for("programs"))
        return render_template("program_edit.html", p=prog)

    @app.route("/corners/<int:cid>", methods=["GET", "POST"])
    def corner_edit(cid):
        corner = one("SELECT * FROM corners WHERE id = ?", cid)
        if request.method == "POST":
            limit = form("char_limit")
            g.conn.execute(
                """UPDATE corners SET title = ?, recruiting = ?, char_limit = ?, deadline = ?, required_fields = ?,
                       ai_assist_policy = ?, is_target = ?, write_url = ?, title_selector = ?, body_selector = ?,
                       song_selector = ?, submit_selector = ?, updated_at = ? WHERE id = ?""",
                ((form("corner_title") or corner["title"])[:80],
                 form("recruiting", "unknown"), int(limit) if limit.isdigit() else None, form("deadline") or None,
                 form("required_fields") or None, form("ai_assist_policy", "unknown"),
                 1 if request.form.get("is_target") else 0, form("write_url") or None,
                 form("title_selector") or None, form("body_selector") or None, form("song_selector") or None,
                 form("submit_selector") or None, db.now(), cid))
            g.conn.commit()
            if db.update_corner_notice(g.conn, cid, request.form.get("notice_text", "")):
                db.log(g.conn, "notice", f"{corner['title']} 공지 변경 감지 → 재검토 전 제출 중지")
                flash("공지 내용이 이전과 다릅니다. 재검토 후 '공지 확인 완료'를 눌러야 제출할 수 있습니다.", "warn")
            else:
                flash("코너 정보를 저장했습니다.")
            return redirect(url_for("corner_edit", cid=cid))
        blockers, warnings = gates.corner_blockers(corner, ai_assist_ok=gates.ai_ok(g.conn))
        reports = sorted((db.data_dir() / "inspect").glob(f"corner{cid}_*.json"), reverse=True)[:3]
        try:
            found = json.loads(corner["found_links"] or "[]")
        except ValueError:
            found = []
        known = {r[0] for r in g.conn.execute("SELECT board_url FROM corners")}
        return render_template("corner_edit.html", c=corner, blockers=blockers, warnings=warnings,
                               reports=[(r.name, r.read_text(encoding="utf-8")) for r in reports],
                               station=stations.corner_station(corner), notice=boards.notice_of(corner),
                               next_run=boards.next_run(corner, datetime.now()),
                               aside_classes=aside_records.CLASSES, aside_holds=aside_records.HOLDS,
                               aside_block=aside_records.block_reason(g.conn, corner, "scheduled"),
                               found=[f for f in found if f.get("url") not in known], days=boards.DAYS)

    # ── 방송국 상관없는 코너 게시판 자동 등록 (boards.py) ─────────────
    @app.post("/corners/add-url")
    def corner_add_url():
        try:
            cid = boards.add_corner(g.conn, form("url"))
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("corners"))
        flash("코너를 추가했습니다. '지금 공지 읽고 시험'을 누르면 홈페이지 공지를 읽고 맞는 사연을 입력까지 해 봅니다 "
              "(등록은 누르지 않음).")
        return redirect(url_for("corner_edit", cid=cid))

    @app.post("/corners/<int:cid>/auto")
    def corner_auto(cid):
        one("SELECT id FROM corners WHERE id = ?", cid)
        at = form("auto_time")
        at = at if re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", at) else "10:30"
        days = "".join(d for d in boards.DAYS if request.form.get(f"day_{d}"))
        g.conn.execute("UPDATE corners SET auto_on = ?, auto_time = ?, auto_days = ?, auto_test = ?, updated_at = ? "
                       "WHERE id = ?", (1 if request.form.get("auto_on") else 0, at,
                                        "" if len(days) == 7 else days, 1 if request.form.get("auto_test") else 0,
                                        db.now(), cid))
        g.conn.commit()
        flash("매일 자동 등록 설정을 저장했습니다.")
        return redirect(url_for("corner_edit", cid=cid) + "#auto")

    @app.post("/corners/<int:cid>/auto-run")
    def corner_auto_run(cid):
        corner = one("SELECT * FROM corners WHERE id = ?", cid)
        if boards.paused(g.conn):
            return paused_back(url_for("corner_edit", cid=cid) + "#auto")
        if db.is_stopped(g.conn):
            flash("일괄 중지가 켜져 있습니다.", "error")
            return redirect(url_for("corner_edit", cid=cid))
        mode = "--real" if form("mode") == "real" else "--test"
        log_name = launch_module("radio_helper.boards", ["run", "--corner", str(cid), mode], "boards")
        flash(f"{corner['title']}: 홈페이지 공지를 읽고 맞는 사연을 고른 뒤 "
              + ("등록까지 합니다" if mode == "--real" else "입력까지만 합니다 (등록 안 누름)")
              + f". 1~3분 뒤 새로 고치세요. 로그인이 필요하면 브라우저 창이 뜹니다. (기록: {log_name})")
        return redirect(url_for("corner_edit", cid=cid) + "#auto")

    @app.post("/corners/<int:cid>/add-found")
    def corner_add_found(cid):
        corner = one("SELECT * FROM corners WHERE id = ?", cid)
        try:
            found = json.loads(corner["found_links"] or "[]")
        except ValueError:
            found = []
        wanted = set(request.form.getlist("url"))
        added = 0
        for f in found:
            if f.get("url") in wanted and stations.station_of(f["url"]):
                before = g.conn.execute("SELECT COUNT(*) FROM corners").fetchone()[0]
                boards.add_corner(g.conn, f["url"], f.get("text") or "")
                added += g.conn.execute("SELECT COUNT(*) FROM corners").fetchone()[0] - before
        flash(f"코너 {added}개를 추가했습니다. 각 코너에서 '지금 공지 읽고 시험'을 해 보세요.")
        return redirect(url_for("corners", program=corner["program"]))

    @app.post("/corners/<int:cid>/confirm-notice")
    def corner_confirm_notice(cid):
        corner = one("SELECT * FROM corners WHERE id = ?", cid)
        g.conn.execute("UPDATE corners SET notice_checked_at = ?, notice_changed = 0, updated_at = ? WHERE id = ?",
                       (db.now(), db.now(), cid))
        g.conn.commit()
        db.log(g.conn, "notice", f"{corner['title']} 모집 공지 확인 완료 (사용자)")
        flash("공지 확인 시각을 기록했습니다.")
        return redirect(url_for("corner_edit", cid=cid))

    @app.post("/corners/<int:cid>/inspect")
    def corner_inspect(cid):
        corner = one("SELECT * FROM corners WHERE id = ?", cid)
        if boards.paused(g.conn):
            return paused_back(url_for("corner_edit", cid=cid))
        result = gates.evaluate_inspect(g.conn, cid)
        if not result.ok:
            for b in result.blockers:
                flash(b, "error")
            return redirect(url_for("corner_edit", cid=cid))
        log_name = launch_autofill(["--corner", str(cid), "--mode", gates.MODE_INSPECT])
        flash(f"{corner['title']} 글쓰기 화면 점검용 브라우저를 엽니다. 직접 로그인하면 입력 요소만 읽고 닫습니다. "
              f"(기록: {log_name})")
        return redirect(url_for("corner_edit", cid=cid))

    # ── 실제 경험 ─────────────────────────────────────────────────
    EXP_FIELDS = ["label", "when_text", "people", "story", "quotes", "quote_kind", "highlight", "ending",
                  "fixed_facts", "hide", "song", "prior_history", "gorilla_line", "about_person_id"]

    def people_options():
        return g.conn.execute("SELECT id, name, alias, grp, side FROM people ORDER BY sort, id").fetchall()

    @app.get("/experiences")
    def experiences():
        only = request.args.get("only", "")
        rows = g.conn.execute(
            """SELECT e.*, p.alias AS about_alias, (SELECT COUNT(*) FROM submissions s WHERE s.experience_id = e.id
                            AND s.post_status IN ('filled','posted','unknown'))
                         + (SELECT COUNT(*) FROM story_posts sp WHERE sp.experience_id = e.id
                            AND sp.status IN ('entered','posted','unknown')) AS used
               FROM experiences e LEFT JOIN people p ON p.id = e.about_person_id"""
            + (" WHERE e.from_event IS NOT NULL AND e.user_confirmed = 0" if only == "events" else
               " WHERE e.from_library_id IS NOT NULL AND e.user_confirmed = 0" if only == "library" else "")
            + " ORDER BY e.id DESC").fetchall()
        from .quizbot import enrich

        pending_events = g.conn.execute(
            "SELECT COUNT(*) FROM experiences WHERE from_event IS NOT NULL AND user_confirmed = 0").fetchone()[0]
        pending_library = g.conn.execute(
            "SELECT COUNT(*) FROM experiences WHERE from_library_id IS NOT NULL AND user_confirmed = 0").fetchone()[0]
        ev = enrich.view(g.conn)
        if ev["state"] in ("stalled", "done") or ev.get("error"):
            ev["log"] = log_tail(db.get_setting(g.conn, enrich.LOG_KEY) or "", 1500)
        return render_template("experiences.html", rows=rows, only=only, pending_events=pending_events,
                               pending_library=pending_library, enrich_left=ev["left"], enrich_status=ev)

    @app.post("/experiences/reset")
    def experiences_reset():
        """사연 전체 초기화 (보관함 + 실제 경험 + 원고). '초기화'를 직접 적어야 하고, 먼저 데이터 파일을 백업한다."""
        from . import people as people_mod

        if form("confirm") != people_mod.RESET_WORD:
            flash(f"지우지 않았습니다. 확인 칸에 '{people_mod.RESET_WORD}'라고 적어야 지웁니다.", "error")
            return redirect(url_for("experiences") + "#reset")
        r = people_mod.reset_stories(g.conn, include_history=bool(request.form.get("history")))
        flash(f"사연을 초기화했습니다: 보관함 {r['library']}편 · 실제 경험 {r['experiences']}건 · 원고 {r['drafts']}건"
              + (f" · 보낸 기록 {r['history']}건 · 증거 사진 {r['photos']}장" if request.form.get("history") else "")
              + f". 지우기 전 데이터는 데이터 폴더 backups\\{Path(r['backup']).name} 에 백업해 두었습니다."
              + (f" 게시판 제출 기록과 이어진 경험 {r['kept']}건은 기록을 지키려고 남겼습니다." if r["kept"] else ""))
        return redirect(url_for("experiences"))

    @app.get("/experiences/export")
    def experiences_export():
        """정리된 사연 목록 파일 받기: 읽기용(.txt) / 다시 가져오기용(.jsonl). all=1 이면 확인 전 것도."""
        from urllib.parse import quote

        from flask import Response

        from . import people as people_mod

        rows = people_mod.export_rows(g.conn, include_unconfirmed=request.args.get("all") == "1",
                                      include_library=request.args.get("library") == "1")
        stamp = datetime.now().strftime("%Y%m%d")
        if request.args.get("fmt") == "jsonl":
            data, ext, mime = people_mod.export_jsonl(rows), "jsonl", "application/x-ndjson; charset=utf-8"
        else:   # 메모장에서 한글이 깨지지 않게 BOM 을 붙인다
            data, ext, mime = "\ufeff" + people_mod.export_text(rows, datetime.now().strftime("%Y-%m-%d")), "txt", \
                "text/plain; charset=utf-8"
        name = f"사연목록_{stamp}.{ext}"
        db.log(g.conn, "people", f"사연 목록 내보내기: {len(rows)}편 ({ext})")
        return Response(data.encode("utf-8"), mimetype=mime, headers={
            "Content-Disposition": f"attachment; filename=radio_stories_{stamp}.{ext}; filename*=UTF-8''{quote(name)}"})

    REVIEW_PAGE = 10

    def review_where(src: str) -> str:
        return ("e.user_confirmed = 0" + (" AND e.from_library_id IS NOT NULL" if src == "library" else ""))

    @app.get("/experiences/review")
    def experiences_review():
        """확인 전 경험을 10개씩 펼쳐 보고, 그 자리에서 고치고, 맞는 것만 체크해 다음 10개로 넘긴다."""
        src = "all" if request.args.get("src") == "all" else "library"
        after = request.args.get("after", 0, type=int)
        rows = g.conn.execute(
            f"""SELECT e.*, p.alias AS about_alias, l.code AS lib_code, l.origin AS lib_origin FROM experiences e
                LEFT JOIN people p ON p.id = e.about_person_id LEFT JOIN story_library l ON l.id = e.from_library_id
                WHERE {review_where(src)} AND e.id > ? ORDER BY e.id LIMIT ?""", (after, REVIEW_PAGE)).fetchall()
        left = g.conn.execute(f"SELECT COUNT(*) FROM experiences e WHERE {review_where(src)}").fetchone()[0]
        later = g.conn.execute(f"SELECT COUNT(*) FROM experiences e WHERE {review_where(src)} AND e.id > ?",
                               (rows[-1]["id"] if rows else after,)).fetchone()[0]
        return render_template("experiences_review.html", rows=rows, src=src, after=after, left=left, later=later,
                               page_size=REVIEW_PAGE)

    @app.post("/experiences/review")
    def experiences_review_save():
        src = "all" if form("src") == "all" else "library"
        ids = [int(x) for x in request.form.getlist("ids") if x.isdigit()]
        from . import people as people_mod

        confirmed = edited = deleted = 0
        for eid in ids:
            e = g.conn.execute("SELECT * FROM experiences WHERE id = ? AND user_confirmed = 0", (eid,)).fetchone()
            if e is None:
                continue
            if request.form.get(f"del_{eid}"):   # 아닌 것은 지운다 (보관함 원본도 — 다시 가져오지 않도록)
                deleted += people_mod.delete_unconfirmed_experience(g.conn, eid)
                continue
            values = {k: (request.form.get(f"{k}_{eid}") or "").strip() for k in ("label", "when_text", "story")}
            values["story"] = values["story"] or e["story"]          # 본문을 지우면 원래 글을 둔다
            if any((e[k] or "") != values[k] for k in values):
                g.conn.execute("UPDATE experiences SET label = ?, when_text = ?, story = ?, updated_at = ? WHERE id = ?",
                               (values["label"], values["when_text"], values["story"], db.now(), eid))
                edited += 1
            if request.form.get(f"ok_{eid}"):
                g.conn.execute("UPDATE experiences SET user_confirmed = 1, updated_at = ? WHERE id = ?", (db.now(), eid))
                confirmed += 1
        g.conn.commit()
        if confirmed:
            db.log(g.conn, "record", f"경험 {confirmed}건을 '실제로 있었던 일'로 확인 (10개씩 확인, 사용자)")
        if deleted:
            db.log(g.conn, "record", f"확인 전 경험 {deleted}건 지움 (10개씩 확인, 사용자)")
        kept = len(ids) - confirmed - deleted
        flash(f"{confirmed}건 확인" + (f" · {edited}건 고침" if edited else "") + (f" · {deleted}건 지움" if deleted else "")
              + (f" · {kept}건은 확인 전으로 남김(나중에 다시 볼 수 있음)" if kept > 0 else "") + ".")
        return redirect(url_for("experiences_review", src=src, after=max(ids) if ids else 0))

    @app.post("/experiences/confirm")
    def experiences_confirm():
        """관계도 실제 사건에서 옮긴 경험 중 사용자가 하나씩 체크한 것만 '실제로 있었던 일'로 확인한다."""
        ids = [int(x) for x in request.form.getlist("eid") if x.isdigit()]
        n = 0
        for eid in ids:
            n += g.conn.execute("UPDATE experiences SET user_confirmed = 1, updated_at = ? WHERE id = ? "
                                "AND from_event IS NOT NULL AND user_confirmed = 0", (db.now(), eid)).rowcount
        g.conn.commit()
        if n:
            db.log(g.conn, "record", f"관계도 실제 사건 경험 {n}건을 '실제로 있었던 일'로 확인 (사용자)")
        flash(f"{n}건을 '실제로 있었던 일'로 확인했습니다. 이제 사연 재료로 씁니다." if n else "체크한 사건이 없습니다.",
              "message" if n else "warn")
        return redirect(url_for("experiences", only=form("only")))

    @app.post("/experiences/<int:eid>/delete")
    def experience_delete(eid):
        """'확인 전' 경험 지우기 (원고·전송 기록이 있거나 이미 확인한 것은 지우지 않음)."""
        from . import people as people_mod

        e = one("SELECT id, label FROM experiences WHERE id = ?", eid)
        if people_mod.delete_unconfirmed_experience(g.conn, eid):
            db.log(g.conn, "record", f"확인 전 경험 #{eid} 지움 (사용자)")
            flash(f"경험 #{eid} '{(e['label'] or '')[:30]}'을(를) 지웠습니다.")
            return redirect(url_for("experiences"))
        flash("이미 '실제로 있었던 일'로 확인했거나 원고·전송 기록이 있는 경험은 지우지 않습니다.", "error")
        return redirect(url_for("experience_edit", eid=eid))

    @app.route("/experiences/new", methods=["GET", "POST"])
    @app.route("/experiences/<int:eid>", methods=["GET", "POST"])
    def experience_edit(eid=None):
        exp = one("SELECT * FROM experiences WHERE id = ?", eid) if eid else None
        corners_ = g.conn.execute("SELECT id, title, is_target FROM corners ORDER BY is_target DESC, id").fetchall()
        if request.method == "POST":
            values = {f: form(f) for f in EXP_FIELDS}
            about = request.form.get("about_person_id", type=int)
            values["about_person_id"] = about if about and g.conn.execute(
                "SELECT 1 FROM people WHERE id = ? AND side != 'self'", (about,)).fetchone() else None
            if not values["story"]:
                flash("'실제로 있었던 일'은 비워 둘 수 없습니다.", "error")
                return render_template("experience_edit.html", e=values, eid=eid, drafts=[], corners=corners_,
                                       people=people_options())
            values["quote_kind"] = values["quote_kind"] if values["quote_kind"] in ("exact", "gist") else "none"
            confirmed = 1 if request.form.get("user_confirmed") else 0
            if exp:
                changed = any((exp[f] or "") != (values[f] or "") for f in EXP_FIELDS)
                g.conn.execute(
                    f"UPDATE experiences SET {', '.join(f'{f} = ?' for f in EXP_FIELDS)}, user_confirmed = ?, "
                    "updated_at = ? WHERE id = ?",
                    (*values.values(), confirmed, db.now(), eid))
                if changed:
                    # 재료가 바뀌면 그 재료로 만든 승인 원고는 다시 확인한다.
                    g.conn.execute("UPDATE drafts SET status = 'draft', fact_confirmed = 0, approved_at = NULL "
                                   "WHERE experience_id = ? AND status = 'approved'", (eid,))
            else:
                cur = g.conn.execute(
                    f"INSERT INTO experiences ({', '.join(EXP_FIELDS)}, user_confirmed, created_at, updated_at) "
                    f"VALUES ({', '.join('?' * len(EXP_FIELDS))}, ?, ?, ?)",
                    (*values.values(), confirmed, db.now(), db.now()))
                eid = cur.lastrowid
            g.conn.commit()
            flash("경험을 저장했습니다.")
            return redirect(url_for("experience_edit", eid=eid))
        drafts = g.conn.execute(
            "SELECT d.*, c.title AS corner_title FROM drafts d JOIN corners c ON c.id = d.corner_id "
            "WHERE d.experience_id = ? ORDER BY d.id DESC", (eid,)).fetchall() if eid else []
        prefill = None
        if exp is None and request.args.get("about", type=int):
            # 인물 화면의 '실제 경험 만들기': 그 사람 이야기로 미리 채움
            prefill = {f: "" for f in EXP_FIELDS}
            prefill.update({"about_person_id": request.args.get("about", type=int),
                            "when_text": request.args.get("when", ""), "story": request.args.get("text", ""),
                            "label": request.args.get("text", "")[:30], "quote_kind": "none"})
        return render_template("experience_edit.html", e=exp or prefill, eid=eid, drafts=drafts, corners=corners_,
                               people=people_options())

    # ── 원고 ──────────────────────────────────────────────────────
    @app.get("/drafts")
    def drafts():
        rows = g.conn.execute(
            """SELECT d.*, c.title AS corner_title, e.label AS exp_label, e.story AS exp_story
               FROM drafts d JOIN corners c ON c.id = d.corner_id JOIN experiences e ON e.id = d.experience_id
               WHERE d.status != 'archived' ORDER BY d.id DESC""").fetchall()
        return render_template("drafts.html", rows=rows)

    @app.post("/drafts/new")
    def draft_new():
        exp = one("SELECT * FROM experiences WHERE id = ?", int(form("experience_id") or 0))
        corner = one("SELECT * FROM corners WHERE id = ?", int(form("corner_id") or 0))
        from . import people as people_mod
        from .quizbot import story as story_mod

        d = generator.template_draft(exp, db.get_profile(g.conn), corner, about=story_mod.about_of(g.conn, exp),
                                     private=people_mod.private_terms(g.conn))
        cur = g.conn.execute(
            "INSERT INTO drafts (experience_id, corner_id, title, body, song, source, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, 'template', ?, ?)",
            (exp["id"], corner["id"], d["title"], d["body"], d["song"], db.now(), db.now()))
        g.conn.commit()
        flash("템플릿 초안을 만들었습니다. 그대로 다듬거나, 아래 'AI 요청문'으로 다듬은 결과를 붙여 넣으세요.")
        return redirect(url_for("draft_edit", did=cur.lastrowid))

    @app.route("/drafts/<int:did>", methods=["GET", "POST"])
    def draft_edit(did):
        d = one("SELECT * FROM drafts WHERE id = ?", did)
        if request.method == "POST":
            title, body, song = form("title"), request.form.get("body", "").strip(), form("song")
            source = form("source", d["source"])
            if source not in SOURCE:
                source = d["source"]
            if (title, body, song) != (d["title"], d["body"], d["song"]):
                g.conn.execute(
                    "UPDATE drafts SET title = ?, body = ?, song = ?, source = ?, status = 'draft', fact_confirmed = 0, "
                    "approved_at = NULL, updated_at = ? WHERE id = ?", (title, body, song, source, db.now(), did))
                g.conn.commit()
                flash("원고를 저장했습니다. 내용이 바뀌어 승인이 해제되었습니다." if d["status"] == "approved"
                      else "원고를 저장했습니다.")
            else:
                g.conn.execute("UPDATE drafts SET source = ?, updated_at = ? WHERE id = ?", (source, db.now(), did))
                g.conn.commit()
                flash("바뀐 내용이 없습니다.")
            return redirect(url_for("draft_edit", did=did))
        exp = one("SELECT * FROM experiences WHERE id = ?", d["experience_id"])
        corner = one("SELECT * FROM corners WHERE id = ?", d["corner_id"])
        findings = gates.draft_findings(g.conn, d)
        fill_gate = gates.evaluate(g.conn, did, gates.MODE_FILL)
        subs = g.conn.execute("SELECT * FROM submissions WHERE draft_id = ? ORDER BY id DESC", (did,)).fetchall()
        prompt = generator.chat_prompt(exp, db.get_profile(g.conn), corner)
        return render_template("draft_edit.html", d=d, exp=exp, corner=corner, findings=findings,
                               fill_gate=fill_gate, subs=subs, prompt=prompt, length=len(d["body"]))

    @app.post("/drafts/<int:did>/paste")
    def draft_paste(did):
        d = one("SELECT * FROM drafts WHERE id = ?", did)
        parsed = generator.parse_chat_result(request.form.get("result", ""))
        if not parsed["body"]:
            flash("'본문:' 부분을 찾지 못했습니다. 요청문의 출력 형식대로 받은 결과를 붙여 넣으세요.", "error")
            return redirect(url_for("draft_edit", did=did))
        title = parsed["titles"][0] if parsed["titles"] else d["title"]
        g.conn.execute(
            "UPDATE drafts SET title = ?, body = ?, song = ?, source = 'pasted', status = 'draft', fact_confirmed = 0, "
            "approved_at = NULL, updated_at = ? WHERE id = ?",
            (title, parsed["body"], parsed["song"] or d["song"], db.now(), did))
        g.conn.commit()
        if len(parsed["titles"]) > 1:
            flash("다른 제목 후보: " + " / ".join(parsed["titles"][1:]))
        if parsed["needs_check"]:
            flash("AI가 '확인 필요'로 표시한 항목 — 실제와 다르면 본문에 넣지 마세요: "
                  + " / ".join(parsed["needs_check"]), "warn")
        flash("붙여 넣은 결과로 원고를 바꿨습니다. 사실 확인 후 승인하세요.")
        return redirect(url_for("draft_edit", did=did))

    @app.post("/drafts/<int:did>/approve")
    def draft_approve(did):
        d = one("SELECT * FROM drafts WHERE id = ?", did)
        if not request.form.get("fact_confirmed"):
            flash("'실제와 같음' 확인란을 체크해야 승인할 수 있습니다.", "error")
            return redirect(url_for("draft_edit", did=did))
        blocking = [f.message for f in gates.draft_findings(g.conn, d) if f.level == "block"]
        if blocking:
            for m in blocking:
                flash(m, "error")
            flash("위 문제를 고친 뒤 승인할 수 있습니다.", "error")
            return redirect(url_for("draft_edit", did=did))
        g.conn.execute("UPDATE drafts SET status = 'approved', fact_confirmed = 1, approved_at = ?, updated_at = ? "
                       "WHERE id = ?", (db.now(), db.now(), did))
        g.conn.commit()
        db.log(g.conn, "approve", f"원고 #{did} 승인 (사용자)")
        flash("승인했습니다.")
        return redirect(url_for("draft_edit", did=did))

    @app.post("/drafts/<int:did>/unapprove")
    def draft_unapprove(did):
        one("SELECT id FROM drafts WHERE id = ?", did)
        g.conn.execute("UPDATE drafts SET status = 'draft', fact_confirmed = 0, approved_at = NULL, updated_at = ? "
                       "WHERE id = ?", (db.now(), did))
        g.conn.commit()
        flash("승인을 취소했습니다.")
        return redirect(url_for("draft_edit", did=did))

    @app.post("/drafts/<int:did>/archive")
    def draft_archive(did):
        one("SELECT id FROM drafts WHERE id = ?", did)
        g.conn.execute("UPDATE drafts SET status = 'archived', updated_at = ? WHERE id = ?", (db.now(), did))
        g.conn.commit()
        flash(f"원고 #{did}을(를) 보관했습니다.")
        return redirect(url_for("drafts"))

    @app.post("/drafts/<int:did>/run")
    def draft_run(did):
        one("SELECT id FROM drafts WHERE id = ?", did)
        mode = form("mode")
        if mode not in (gates.MODE_MOCK, gates.MODE_FILL):
            abort(400)
        if mode != gates.MODE_MOCK and boards.paused(g.conn):     # 모의 화면은 실제 게시판이 아니라 됨
            return paused_back(url_for("draft_edit", did=did))
        result = gates.evaluate(g.conn, did, mode)
        if not result.ok:
            for b in result.blockers:
                flash(b, "error")
            return redirect(url_for("draft_edit", did=did))
        args = ["--draft", str(did), "--mode", mode]
        if mode == gates.MODE_MOCK:
            args += ["--base-url", request.host_url]
        log_name = launch_autofill(args)
        if mode == gates.MODE_MOCK:
            flash(f"모의 글쓰기 화면에 입력 시험을 시작합니다. (기록: {log_name})")
        else:
            flash("실제 글쓰기 화면용 브라우저를 엽니다. 직접 로그인하면 원고를 입력만 합니다. "
                  f"등록 버튼은 내용을 확인한 뒤 직접 누르세요. (기록: {log_name})")
        return redirect(url_for("draft_edit", did=did))

    @app.post("/drafts/<int:did>/record")
    def draft_record(did):
        """도구 없이 직접 복사·붙여넣기로 올린 경우의 기록."""
        d = one("SELECT * FROM drafts WHERE id = ?", did)
        status = form("post_status", "unknown")
        if status not in STATUS_LABELS:
            abort(400)
        cur = g.conn.execute(
            "INSERT INTO submissions (draft_id, experience_id, corner_id, title, body, post_status, post_url, note, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (did, d["experience_id"], d["corner_id"], d["title"], d["body"], status, form("post_url") or None,
             "사용자가 직접 등록 후 기록", db.now(), db.now()))
        g.conn.commit()
        db.log(g.conn, "record", f"원고 #{did} 직접 등록 기록 → 제출 이력 #{cur.lastrowid} ({STATUS_LABELS[status]})")
        flash("제출 이력에 기록했습니다.")
        return redirect(url_for("submissions"))

    # ── 제출 이력 ─────────────────────────────────────────────────
    @app.get("/submissions")
    def submissions():
        rows = g.conn.execute(
            """SELECT s.*, c.title AS corner_title, e.label AS exp_label FROM submissions s
               JOIN corners c ON c.id = s.corner_id JOIN experiences e ON e.id = s.experience_id
               ORDER BY s.id DESC""").fetchall()
        return render_template("submissions.html", rows=rows, shots=evidence.counts(g.conn, "submissions"))

    @app.post("/submissions/<int:sid>")
    def submission_update(sid):
        one("SELECT id FROM submissions WHERE id = ?", sid)
        vals = {k: form(k) for k in ("post_status", "adopted", "won", "prize_received")}
        if vals["post_status"] not in STATUS_LABELS or any(vals[k] not in YES_NO for k in ("adopted", "won", "prize_received")):
            abort(400)
        g.conn.execute(
            "UPDATE submissions SET post_status = ?, post_url = ?, adopted = ?, won = ?, prize_received = ?, note = ?, "
            "updated_at = ? WHERE id = ?",
            (vals["post_status"], form("post_url") or None, vals["adopted"], vals["won"], vals["prize_received"],
             form("note") or None, db.now(), sid))
        g.conn.commit()
        flash(f"제출 이력 #{sid}을(를) 저장했습니다.")
        return redirect(url_for("submissions"))

    # ── 퀴즈 ──────────────────────────────────────────────────────
    @app.get("/quizzes")
    def quizzes():
        c = g.conn
        rows = c.execute("SELECT * FROM quizzes WHERE source IS NULL OR source != 'auto' "
                         "ORDER BY broadcast_date DESC, id DESC").fetchall()
        stopped = db.is_stopped(c)
        on_air = c.execute("SELECT title FROM programs WHERE on_air = 1 ORDER BY start_time").fetchall()
        pending = c.execute("SELECT * FROM quizzes WHERE source = 'auto' AND entry_status IN ('pending', 'failed') "
                            "ORDER BY id DESC LIMIT 30").fetchall()
        auto = c.execute("SELECT * FROM quizzes WHERE source = 'auto' AND entry_status NOT IN ('pending', 'failed') "
                         "ORDER BY id DESC LIMIT 100").fetchall()
        progs = c.execute("SELECT title, channel FROM programs WHERE on_air = 1 ORDER BY channel, start_time").fetchall()
        return render_template("quizzes.html", rows=[(q, quiz.hold_reasons(q, stopped)) for q in rows],
                               report=live.listening_report(c), program_rows=progs,
                               pending=pending, auto=auto, YES_NO_KEYS=list(YES_NO),
                               today=time.strftime("%Y-%m-%d"), programs=[r["title"] for r in on_air],
                               channels=channel_list(), shots=evidence.counts(g.conn, "quizzes"))

    @app.post("/quizzes/new")
    def quiz_new():
        fields = {k: form(k) for k in ("account", "channel", "program", "broadcast_date", "question_key", "kind",
                                       "question", "options", "deadline", "entry_channel", "gorilla_accepted")}
        if not fields["program"] or not fields["broadcast_date"]:
            flash("프로그램과 방송일은 꼭 적어야 합니다.", "error")
            return redirect(url_for("quizzes"))
        try:
            qid, created = quiz.add_or_bump(g.conn, fields)
        except ValueError as e:
            flash(str(e), "error")
            return redirect(url_for("quizzes"))
        flash(f"퀴즈 #{qid}을(를) 추가했습니다." if created
              else f"같은 문제(#{qid})가 이미 있습니다. 재안내로 보고 한 건으로 묶었습니다.",
              "message" if created else "warn")
        return redirect(url_for("quizzes"))

    @app.post("/quizzes/<int:qid>")
    def quiz_update(qid):
        one("SELECT id FROM quizzes WHERE id = ?", qid)
        vals = {k: form(k) for k in ("kind", "gorilla_accepted", "entry_status", "answer_accepted", "won",
                                     "prize_received")}
        if (vals["kind"] not in quiz.KIND_LABELS or vals["entry_status"] not in quiz.ENTRY_LABELS
                or any(vals[k] not in YES_NO for k in ("gorilla_accepted", "answer_accepted", "won", "prize_received"))):
            abort(400)
        g.conn.execute(
            """UPDATE quizzes SET kind = ?, question = ?, options = ?, deadline = ?, gorilla_accepted = ?, answer = ?,
                   answer_verified = ?, entry_status = ?, answer_accepted = ?, won = ?, prize_received = ?, note = ?,
                   updated_at = ? WHERE id = ?""",
            (vals["kind"], form("question") or None, form("options") or None, form("deadline") or None,
             vals["gorilla_accepted"], form("answer") or None, 1 if request.form.get("answer_verified") else 0,
             vals["entry_status"], vals["answer_accepted"], vals["won"], vals["prize_received"],
             form("note") or None, db.now(), qid))
        g.conn.commit()
        flash(f"퀴즈 #{qid}을(를) 저장했습니다.")
        return redirect(url_for("quizzes"))

    @app.post("/quizzes/<int:qid>/result")
    def quiz_result(qid):
        """자동으로 보낸 퀴즈의 결과(정답 인정·당첨·상품 수령)만 기록한다."""
        one("SELECT id FROM quizzes WHERE id = ?", qid)
        vals = {k: form(k, "unknown") for k in ("answer_accepted", "won", "prize_received")}
        if any(v not in YES_NO for v in vals.values()):
            abort(400)
        g.conn.execute("UPDATE quizzes SET answer_accepted = ?, won = ?, prize_received = ?, updated_at = ? WHERE id = ?",
                       (vals["answer_accepted"], vals["won"], vals["prize_received"], db.now(), qid))
        g.conn.commit()
        flash(f"퀴즈 #{qid} 결과를 저장했습니다.")
        return redirect(url_for("quizzes") + "#auto")

    # ── 설정·일괄 중지 ────────────────────────────────────────────
    @app.route("/settings", methods=["GET", "POST"])
    def settings():
        if request.method == "POST":
            stop = "1" if form("global_stop") == "1" else "0"
            db.set_setting(g.conn, "global_stop", stop)
            if stop == "1":
                db.set_setting(g.conn, "quizbot.stop", "1")  # 퀴즈 자동 참여도 멈춘다
            db.log(g.conn, "stop", "일괄 중지 켬" if stop == "1" else "일괄 중지 해제")
            flash("일괄 중지를 켰습니다. 모든 입력 작업이 멈춥니다." if stop == "1" else "일괄 중지를 해제했습니다.")
            return redirect(url_for("settings"))
        events = g.conn.execute("SELECT * FROM events ORDER BY id DESC LIMIT 100").fetchall()
        log_dir = db.data_dir() / "logs"
        logs = sorted(log_dir.glob("*.log"), key=lambda f: f.stat().st_mtime, reverse=True)[:6] if log_dir.exists() else []
        return render_template("settings.html", events=events,
                               logs=[(p.name, p.read_text(encoding="utf-8", errors="replace")[-4000:]) for p in logs],
                               data_dir=db.data_dir())

    # ── 퀴즈 자동 참여 ────────────────────────────────────────────
    def schedule_rows():
        return g.conn.execute(
            """SELECT s.*, p.title AS program FROM quiz_schedules s JOIN programs p ON p.id = s.program_id
               ORDER BY s.start_time""").fetchall()

    def claude_item(c, answerer) -> dict:
        """첫 화면 준비 목록: 고른 방식(API 키 / 구독)대로 Claude 를 부를 수 있는지."""
        ok, why = answerer.ready(c)
        if answerer.billing(c) == "subscription":
            from .quizbot import claude_cli

            check = claude_cli.saved_check(c) or {}
            if ok and check.get("subscription") is False:
                ok, why = False, check.get("detail") or ""
            return {"name": "Claude 구독 (Claude Code)", "ok": ok, "url": url_for("quizbot") + "#claude",
                    "detail": why or check.get("detail") or "퀴즈·사연 분석에 필요 — 설정에서 '연결 확인'"}
        if answerer.billing(c) == "openai":
            return {"name": "AI 연결: GPT (OpenAI API 키, 충전 요금)", "ok": ok, "url": url_for("quizbot") + "#claude",
                    "detail": why or "퀴즈·사연 분석에 필요"}
        if answerer.billing(c) == "chatgpt":
            from .quizbot import codex_cli

            check = codex_cli.saved_check(c) or {}
            if ok and check.get("subscription") is False:
                ok, why = False, check.get("detail") or ""
            return {"name": "ChatGPT 구독 (Codex)", "ok": ok, "url": url_for("quizbot") + "#claude",
                    "detail": why or check.get("detail") or "퀴즈·사연 분석에 필요 — 설정에서 'ChatGPT 연결 확인'"}
        return {"name": "Claude 연결: API 키 (충전 요금)", "ok": ok, "url": url_for("quizbot") + "#claude",
                "detail": why or "퀴즈·사연 분석에 필요 — PC 에서는 'Claude 구독'을 권장"}

    def fresh_claude_check(c):
        """구독으로 골랐는데 마지막 확인이 '안 됨'이면 화면을 열 때 다시 확인한다 (로그인한 뒤 예전 결과가 남아 있지 않게)."""
        from .quizbot import answerer, claude_cli

        check = claude_cli.saved_check(c)
        if answerer.billing(c) != "subscription" or (check and check.get("subscription")):
            return check
        age = claude_cli.check_age(check)
        if claude_cli.find_claude() and (age is None or age > 15):
            check = claude_cli.status()
            claude_cli.save_check(c, check)
            check = claude_cli.saved_check(c)
        return check

    @app.get("/quizbot")
    def quizbot():
        from .quizbot import answerer, claude_cli, codex_cli

        c = g.conn
        schedules = schedule_rows()
        now = datetime.now()
        active = qschedule.active_window(schedules, now)
        nxt = qschedule.next_window(schedules, now)
        by_id = {s["id"]: s for s in schedules}
        try:
            check = json.loads(db.get_setting(c, "quizbot.check") or "null")
        except ValueError:
            check = None
        programs_ = c.execute("SELECT id, channel, title, start_time, end_time FROM programs WHERE on_air = 1 "
                              "ORDER BY channel, start_time").fetchall()
        return render_template(
            "quizbot.html", schedules=schedules, active=active, nxt=nxt, by_id=by_id,
            alive=qconfig.runner_alive(c), state=db.get_setting(c, "quizbot.state"),
            heartbeat=db.get_setting(c, "quizbot.heartbeat"), check=check, has_key=bool(answerer.get_api_key()),
            billing=answerer.billing(c), billings=answerer.BILLINGS, claude_check=fresh_claude_check(c),
            claude_found=bool(claude_cli.find_claude()), billing_fallback=qconfig.get(c, "quizbot.billing_fallback") == "1",
            has_openai=bool(answerer.get_openai_key()), gpt_fallback=answerer.gpt_backup(c), gpt_backups=answerer.GPT_BACKUPS,
            gpt_model=qconfig.get(c, "quizbot.gpt_model"), chatgpt_model=qconfig.get(c, "quizbot.chatgpt_model"),
            codex_check=codex_cli.saved_check(c), codex_found=bool(codex_cli.find_codex()),
            gpt_usage=answerer.usage_today(c), gpt_models=answerer.GPT_MODELS, chatgpt_models=answerer.CHATGPT_MODELS,
            claude_model=qconfig.get(c, "quizbot.model"), claude_models=answerer.CLAUDE_MODELS,
            custom_model=CUSTOM_MODEL,
            can_open_login=not server.is_server() and not g.get("remote"),
            programs=programs_, days_label=qschedule.days_label, day_names=qschedule.DAY_NAMES,
            autostart=qconfig.get(c, "quizbot.autostart") == "1",
            live_min_confidence=qconfig.get(c, "live.min_confidence"))

    @app.post("/quizbot/start")
    def quizbot_start():
        if db.is_stopped(g.conn):
            flash("일괄 중지가 켜져 있습니다. 설정에서 해제한 뒤 시작하세요.", "error")
        elif qconfig.runner_alive(g.conn):
            flash("이미 실행 중입니다.", "warn")
        else:
            db.set_setting(g.conn, "quizbot.stop", "0")
            log_name = start_runner(g.conn)
            flash(f"예약 듣기 실행기를 시작합니다. 예약 시간에만 듣습니다. 바로 들으려면 첫 화면의 '청취 시작'을 누르세요. (기록: {log_name})")
        return redirect(url_for("quizbot"))

    @app.post("/quizbot/stop")
    def quizbot_stop():
        db.set_setting(g.conn, "quizbot.stop", "1")
        db.set_setting(g.conn, "live.active", "0")
        db.log(g.conn, "quizbot", "멈춤 요청 (사용자)")
        flash("멈춤을 요청했습니다. 지금 듣고 있는 구간이 끝나면 멈춥니다 (최대 30초 정도).")
        return redirect(url_for("quizbot"))

    @app.post("/quizbot/settings")
    def quizbot_settings():
        from .quizbot import answerer as answerer_mod
        from .quizbot.answerer import BILLINGS

        db.set_setting(g.conn, "quizbot.autostart", "1" if request.form.get("autostart") else "0")
        chosen = form("billing")
        if chosen in BILLINGS and chosen != qconfig.get(g.conn, "quizbot.billing"):
            db.set_setting(g.conn, "quizbot.billing", chosen)
            db.log(g.conn, "quizbot", f"AI 연결 방식: {BILLINGS[chosen]}")
        if chosen in BILLINGS:
            db.set_setting(g.conn, "quizbot.billing_fallback", "1" if request.form.get("billing_fallback") else "0")
            backup = "openai" if form("gpt_fallback") == "1" else form("gpt_fallback")   # 0.67 체크 상자 값
            db.set_setting(g.conn, "quizbot.gpt_fallback", backup if backup in answerer_mod.GPT_BACKUPS else "0")
        def picked(name: str) -> str:      # 목록에서 고른 값, '직접 입력'이면 옆 칸 (0.73)
            value = form(name).strip()
            return form(name + "_custom").strip() if value == CUSTOM_MODEL else value

        if "claude_model" in request.form:     # 1.05: Claude 모델 고르기
            claude_model = picked("claude_model")
            if claude_model and re.fullmatch(r"[A-Za-z0-9._:\[\]-]{2,60}", claude_model):
                if claude_model != qconfig.get(g.conn, "quizbot.model"):
                    db.log(g.conn, "quizbot", f"Claude 모델: {claude_model}")
                db.set_setting(g.conn, "quizbot.model", claude_model)
        gpt_model = picked("gpt_model")
        if gpt_model and re.fullmatch(r"[A-Za-z0-9._:-]{2,60}", gpt_model):
            db.set_setting(g.conn, "quizbot.gpt_model", gpt_model)
        if "chatgpt_model" in request.form:
            chatgpt_model = picked("chatgpt_model")
            if not chatgpt_model or re.fullmatch(r"[A-Za-z0-9._:-]{2,60}", chatgpt_model):
                db.set_setting(g.conn, "quizbot.chatgpt_model", chatgpt_model)
        openai_key = (request.form.get("openai_key") or "").strip()
        if openai_key and server.is_server():
            flash("서버의 OpenAI 키는 서버의 /opt/radio/.env 파일(OPENAI_API_KEY)에 둡니다. 화면에서는 저장하지 않습니다.", "warn")
        elif openai_key:
            from .quizbot.answerer import save_openai_key

            try:
                save_openai_key(openai_key)
                db.log(g.conn, "quizbot", "OpenAI(GPT) API 키를 윈도우 자격 증명 관리자에 저장함")
                flash("GPT(OpenAI) API 키를 저장했습니다. (이 PC의 자격 증명 관리자에만 저장되며 화면·기록에 남지 않습니다)")
            except Exception as e:
                flash(f"OpenAI API 키를 저장하지 못했습니다: {type(e).__name__}. 환경 변수 OPENAI_API_KEY 로 설정할 수도 있습니다.",
                      "error")
        if form("live_min_confidence"):
            db.set_setting(g.conn, "live.min_confidence", str(_confidence(form("live_min_confidence"))))
        key = (request.form.get("api_key") or "").strip()
        if key and server.is_server():
            flash("서버의 API 키는 서버의 /opt/radio/.env 파일(ANTHROPIC_API_KEY)에 둡니다. 화면에서는 저장하지 않습니다.",
                  "warn")
        elif key:
            from .quizbot.answerer import save_api_key

            try:
                save_api_key(key)
                db.log(g.conn, "quizbot", "Claude API 키를 윈도우 자격 증명 관리자에 저장함")
                flash("API 키를 저장했습니다. (이 PC의 자격 증명 관리자에만 저장되며 화면·기록에 남지 않습니다)")
            except Exception as e:
                flash(f"API 키를 저장하지 못했습니다: {type(e).__name__}. 환경 변수 ANTHROPIC_API_KEY 로 설정할 수도 있습니다.",
                      "error")
        else:
            flash("설정을 저장했습니다.")
        return redirect(url_for("quizbot"))

    @app.post("/quizbot/claude-check")
    def quizbot_claude_check():
        """Claude Code 설치·로그인 확인 (모델은 부르지 않음, 몇 초)."""
        from .quizbot import claude_cli

        info = claude_cli.status()
        claude_cli.save_check(g.conn, info)
        flash(info["detail"] + (f" · {info['version']}" if info.get("version") else ""),
              "message" if info["subscription"] else "error")
        return redirect(url_for("quizbot") + "#claude")

    @app.post("/quizbot/chatgpt-check")
    def quizbot_chatgpt_check():
        """Codex 설치·ChatGPT 로그인 확인 (모델은 부르지 않음, 몇 초)."""
        from .quizbot import codex_cli

        info = codex_cli.status()
        codex_cli.save_check(g.conn, info)
        flash(info["detail"] + (f" · {info['version']}" if info.get("version") else ""),
              "message" if info["subscription"] else "error")
        return redirect(url_for("quizbot") + "#claude")

    @app.post("/quizbot/chatgpt-login")
    def quizbot_chatgpt_login():
        """이 PC 에 Codex 로그인 창을 연다 (ChatGPT 계정 로그인은 사용자가 브라우저에서 직접)."""
        from .quizbot import codex_cli

        if server.is_server():
            flash("서버에서는 ssh 로 들어가 codex login --device-auth 로 로그인하세요.", "warn")
        elif g.get("remote"):
            flash("로그인 창은 PC 화면에 열리므로 PC 앞에서 누르세요.", "warn")
        else:
            try:
                codex_cli.open_login()
                db.log(g.conn, "quizbot", "Codex(ChatGPT) 로그인 창을 열었음")
                flash("Codex 로그인 창(검은 창)을 열었습니다. 브라우저가 열리면 'ChatGPT 로 로그인'을 골라 구독 계정으로 로그인하고, "
                      "검은 창에 로그인 성공이 보이면 그 창을 닫은 뒤 'ChatGPT 연결 확인'을 누르세요.")
            except codex_cli.CodexCliError as e:
                flash(str(e), "error")
        return redirect(url_for("quizbot") + "#claude")

    @app.post("/quizbot/claude-login")
    def quizbot_claude_login():
        """이 PC 에 Claude Code 로그인 창을 연다 (로그인은 사용자가 브라우저에서 직접)."""
        from .quizbot import claude_cli

        if server.is_server():
            flash("서버에서는 ssh 로 들어가 ubuntu 사용자로 claude auth login 을 실행해 로그인하세요.", "warn")
        elif g.get("remote"):
            flash("로그인 창은 PC 화면에 열리므로 PC 앞에서 누르세요.", "warn")
        else:
            try:
                claude_cli.open_login()
                db.log(g.conn, "quizbot", "Claude Code 로그인 창을 열었음")
                flash("Claude Code 로그인 창(검은 창)을 열었습니다. 브라우저가 열리면 claude.ai 계정(구독)으로 로그인하고, "
                      "검은 창에 로그인 성공이 보이면 그 창을 닫은 뒤 '연결 확인'을 누르세요.")
            except claude_cli.ClaudeCliError as e:
                flash(str(e), "error")
        return redirect(url_for("quizbot") + "#claude")

    @app.post("/quizbot/schedules")
    def quizbot_schedule_new():
        prog = one("SELECT * FROM programs WHERE id = ?", int(form("program_id") or 0))
        start, end = form("start_time") or prog["start_time"], form("end_time") or prog["end_time"]
        days = "".join(sorted(d for d in request.form.getlist("days") if d in "0123456"))
        if not (start and end and days):
            flash("시작·끝 시간과 요일을 정하세요.", "error")
            return redirect(url_for("quizbot"))
        if not (qschedule.valid_hm(start) and qschedule.valid_hm(end)) or start == end:
            flash("시간은 HH:MM 형식(00:00~23:59)으로, 시작과 끝을 다르게 적어 주세요.", "error")
            return redirect(url_for("quizbot"))
        g.conn.execute(
            """INSERT INTO quiz_schedules (program_id, days, start_time, end_time, auto_submit, min_confidence,
                   gorilla_confirmed, story_enabled, story_auto_user_line, story_auto_ai, gift_enabled, enabled,
                   created_at, updated_at)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)""",
            (prog["id"], days, start, end, 1 if request.form.get("auto_submit") else 0,
             _confidence(form("min_confidence")), 1 if request.form.get("gorilla_confirmed") else 0,
             1 if request.form.get("story_enabled") else 0, 1 if request.form.get("story_auto_user_line") else 0,
             1 if request.form.get("story_auto_ai") else 0,
             1 if request.form.get("gift_enabled") else 0, db.now(), db.now()))
        g.conn.commit()
        db.log(g.conn, "quizbot", f"예약 추가: {prog['title']} {qschedule.days_label(days)} {start}~{end}")
        flash(f"{prog['title']} 예약을 추가했습니다.")
        return redirect(url_for("quizbot"))

    @app.post("/quizbot/schedules/<int:sid>")
    def quizbot_schedule_update(sid):
        sch = one("SELECT * FROM quiz_schedules WHERE id = ?", sid)
        if form("action") == "delete":
            g.conn.execute("DELETE FROM quiz_schedules WHERE id = ?", (sid,))
            g.conn.commit()
            flash("예약을 지웠습니다.")
            return redirect(url_for("quizbot"))
        g.conn.execute(
            """UPDATE quiz_schedules SET enabled = ?, auto_submit = ?, min_confidence = ?, gorilla_confirmed = ?,
                   story_enabled = ?, story_auto_user_line = ?, story_auto_ai = ?, gift_enabled = ?, updated_at = ?
               WHERE id = ?""",
            (1 if request.form.get("enabled") else 0, 1 if request.form.get("auto_submit") else 0,
             _confidence(form("min_confidence"), sch["min_confidence"]),
             1 if request.form.get("gorilla_confirmed") else 0, 1 if request.form.get("story_enabled") else 0,
             1 if request.form.get("story_auto_user_line") else 0, 1 if request.form.get("story_auto_ai") else 0,
             1 if request.form.get("gift_enabled") else 0, db.now(), sid))
        g.conn.commit()
        flash("예약을 저장했습니다.")
        return redirect(url_for("quizbot"))

    def back_to(default: str) -> str:
        """확인 대기 글을 처리한 뒤 돌아갈 화면 (첫 화면에서 눌렀으면 첫 화면으로)."""
        return "home" if form("back") == "home" else default

    @app.post("/quizbot/quizzes/<int:qid>/approve")
    def quizbot_approve(qid):
        q = one("SELECT * FROM quizzes WHERE id = ?", qid)
        answer = form("answer") or (q["answer"] or "")
        if q["entry_status"] not in ("pending", "failed"):
            flash("이미 보냈거나 결과 불명인 문제는 다시 보내지 않습니다.", "error")
            return redirect(url_for(back_to("quizzes")) + "#pending")
        if not answer:
            flash("정답을 적어 주세요.", "error")
            return redirect(url_for(back_to("quizzes")) + "#pending")
        send_text = form("send_text") or None
        route = form("route") if form("route") in qconfig.ROUTES else None
        kind = "witty" if send_text and q["witty_answer"] and q["witty_answer"] in send_text else "correct"
        g.conn.execute(
            "UPDATE quizzes SET answer = ?, send_text = ?, route = ?, answer_kind = ?, approved = 1, kind = 'new', "
            "entry_status = 'pending', decision = '승인됨 — 실행기가 곧 보냄', send_tries = 0, updated_at = ? WHERE id = ?",
            (answer, send_text, route, kind, db.now(), qid))
        g.conn.commit()
        db.log(g.conn, "quizbot", f"퀴즈 #{qid} 보내기 승인 (사용자): {answer}")
        if qconfig.runner_alive(g.conn):
            flash("승인했습니다. 실행기가 고릴라로 보냅니다.")
        else:
            flash("승인했습니다. 청취가 꺼져 있어 첫 화면에서 '청취 시작'을 눌러야 보내집니다.", "warn")
        return redirect(url_for(back_to("quizzes")) + "#pending")

    @app.post("/quizbot/quizzes/<int:qid>/skip")
    def quizbot_skip(qid):
        one("SELECT id FROM quizzes WHERE id = ?", qid)
        g.conn.execute("UPDATE quizzes SET entry_status = 'skipped', approved = 0, updated_at = ? "
                       "WHERE id = ? AND entry_status IN ('pending', 'failed')", (db.now(), qid))
        g.conn.commit()
        flash(f"퀴즈 #{qid}은(는) 보내지 않습니다.")
        return redirect(url_for(back_to("quizzes")) + "#pending")

    @app.post("/quizbot/stories/<int:pid>/approve")
    def story_approve(pid):
        from .quizbot import story

        post = one("SELECT * FROM story_posts WHERE id = ?", pid)
        if post["status"] not in ("pending", "failed"):
            flash("이미 보냈거나 결과 불명인 글은 다시 보내지 않습니다.", "error")
            return redirect(url_for(back_to("stories")))
        message = (request.form.get("message") or "").strip()
        exp = g.conn.execute("SELECT * FROM experiences WHERE id = ?", (post["experience_id"],)).fetchone() \
            if post["experience_id"] else None
        if exp is None:
            source = "manual"          # 맞는 경험이 없어 사용자가 직접 쓴 글
        elif message == (exp["gorilla_line"] or "").strip():
            source = "user_line"
        else:
            source = "ai" if message == post["message"] else "edited"
        warnings = story.message_checks(g.conn, message, exp, source)
        if exp is not None:
            here = story.post_broadcaster(g.conn, post)
            for other in g.conn.execute("SELECT * FROM story_posts WHERE experience_id = ? AND id != ? "
                                        "AND status IN ('entered','posted','unknown')", (exp["id"], pid)):
                if story.post_broadcaster(g.conn, other) == here:
                    warnings.append({"level": "block", "message": f"이 경험은 {here}에 이미 보냈습니다 (사연 #{other['id']}, "
                                                                  f"{other['program']}). 같은 방송국에는 다시 보내지 않습니다."})
                    break
        g.conn.execute("UPDATE story_posts SET message = ?, source = ?, warnings = ?, updated_at = ? WHERE id = ?",
                       (message, source, json.dumps(warnings, ensure_ascii=False), db.now(), pid))
        if story.has_block(warnings):
            g.conn.commit()
            for w in warnings:
                if w["level"] == "block":
                    flash(w["message"], "error")
            flash("위 문제를 고친 뒤 다시 보내기를 누르세요.", "error")
            return redirect(url_for(back_to("stories")))
        route = form("route") if form("route") in qconfig.ROUTES else None
        g.conn.execute("UPDATE story_posts SET approved = 1, status = 'pending', route = ?, decision = ?, send_tries = 0, "
                       "updated_at = ? WHERE id = ?", (route, "승인됨 — 실행기가 곧 보냄", db.now(), pid))
        g.conn.commit()
        db.log(g.conn, "quizbot", f"사연 #{pid} 보내기 승인 (사용자)")
        flash("승인했습니다. 실행기가 고릴라로 보냅니다." if qconfig.runner_alive(g.conn)
              else "승인했습니다. 청취가 꺼져 있어 첫 화면에서 '청취 시작'을 눌러야 보내집니다.",
              "message" if qconfig.runner_alive(g.conn) else "warn")
        return redirect(url_for(back_to("stories")))

    @app.post("/quizbot/stories/<int:pid>/skip")
    def story_skip(pid):
        one("SELECT id FROM story_posts WHERE id = ?", pid)
        g.conn.execute("UPDATE story_posts SET status = 'skipped', approved = 0, updated_at = ? "
                       "WHERE id = ? AND status IN ('pending', 'failed')", (db.now(), pid))
        g.conn.commit()
        flash(f"사연 #{pid}은(는) 보내지 않습니다.")
        return redirect(url_for(back_to("stories")))

    @app.get("/quizbot/pending.json")
    def quizbot_pending():
        return {**pending_counts(g.conn), "unseen": notices.unseen_counts(g.conn),
                "state": db.get_setting(g.conn, "quizbot.state")}

    @app.get("/stories")
    def stories():
        c = g.conn
        pending = c.execute(
            """SELECT sp.*, e.label AS exp_label, e.story AS exp_story, c.title AS board_name FROM story_posts sp
               LEFT JOIN experiences e ON e.id = sp.experience_id
               LEFT JOIN drafts d ON d.id = sp.draft_id LEFT JOIN corners c ON c.id = d.corner_id
               WHERE sp.status IN ('pending', 'failed') ORDER BY sp.id DESC LIMIT 30""").fetchall()
        recent = c.execute(
            """SELECT sp.*, e.label AS exp_label FROM story_posts sp LEFT JOIN experiences e ON e.id = sp.experience_id
               WHERE sp.status NOT IN ('pending', 'failed') ORDER BY sp.id DESC LIMIT 100""").fetchall()
        counts = {
            "confirmed": c.execute("SELECT COUNT(*) FROM experiences WHERE user_confirmed = 1").fetchone()[0],
            "experiences": c.execute("SELECT COUNT(*) FROM experiences").fetchone()[0],
            "drafts": c.execute("SELECT COUNT(*) FROM drafts WHERE status = 'draft'").fetchone()[0],
            "unresolved": c.execute(
                "SELECT COUNT(*) FROM submissions WHERE post_status IN ('filled','unknown')").fetchone()[0],
        }
        return render_template("stories.html", pending=[(p, json.loads(p["warnings"] or "[]")) for p in pending],
                               recent=recent, counts=counts)

    def sent_story_rows() -> list[dict]:
        """보낸 사연 줄 (앱 채팅·문자·게시판, 최근 것부터). 보낸 사연 목록 화면과 내보내기에 같이 쓴다."""
        from .quizbot import story

        rows = []
        # 게시판 자동 등록한 사연은 제출 이력(아래)이 생기면 그쪽 한 줄로 보인다
        on_board = {r[0] for r in g.conn.execute("SELECT DISTINCT draft_id FROM submissions WHERE draft_id IS NOT NULL "
                                                 "AND post_status IN ('filled', 'posted', 'unknown')")}
        for sp in g.conn.execute(
                """SELECT sp.*, e.label AS exp_label FROM story_posts sp LEFT JOIN experiences e ON e.id = sp.experience_id
                   WHERE sp.status IN ('entered', 'posted', 'unknown')"""):
            if sp["sent_via"] == "board" and sp["draft_id"] in on_board:
                continue
            rows.append({"at": sp["sent_at"] or sp["updated_at"], "broadcaster": story.post_broadcaster(g.conn, sp),
                         "where": " · ".join(x for x in (sp["channel"], sp["program"]) if x),
                         "how": qconfig.app_label(sp["sent_via"]) if sp["sent_via"] in qconfig.CHAT_APPS
                         else {"sms": "문자", "board": "게시판 (자동 등록 중)"}.get(sp["sent_via"], "앱 채팅"),
                         "status": quiz.entry_label(sp["status"], sp["sent_via"]), "ok": sp["status"] == "posted",
                         "topic": sp["topic"], "text": sp["message"], "exp_id": sp["experience_id"],
                         "exp_label": sp["exp_label"], "ev_t": "story_posts", "ev_id": sp["id"]})
        for sub in g.conn.execute(
                """SELECT s.*, c.program, c.title AS corner_title, e.label AS exp_label FROM submissions s
                   JOIN corners c ON c.id = s.corner_id LEFT JOIN experiences e ON e.id = s.experience_id
                   WHERE s.post_status IN ('filled', 'posted', 'unknown')"""):
            rows.append({"at": sub["updated_at"], "broadcaster": "SBS", "where": sub["program"],
                         "how": f"게시판 · {sub['corner_title']}", "status": STATUS_LABELS.get(sub["post_status"],
                                                                                        sub["post_status"]),
                         "ok": sub["post_status"] == "posted", "topic": sub["title"] or "", "text": sub["body"] or "",
                         "exp_id": sub["experience_id"], "exp_label": sub["exp_label"],
                         "ev_t": "submissions", "ev_id": sub["id"]})
        shot_counts = {t: evidence.counts(g.conn, t) for t in ("story_posts", "submissions")}
        for r in rows:
            r["shots"] = shot_counts[r["ev_t"]].get(r["ev_id"], 0)
        rows.sort(key=lambda r: r["at"] or "", reverse=True)
        return rows

    @app.get("/stories/sent")
    def stories_sent():
        """보낸 사연 목록: 앱 채팅·문자·게시판으로 보낸 글을 방송국별로, 경험마다 보낸 방송국을 한눈에."""
        from .quizbot import story

        who = request.args.get("b", "")
        rows = sent_story_rows()
        order = list(qconfig.BROADCASTERS)
        counts = [(b, sum(1 for r in rows if r["broadcaster"] == b))
                  for b in sorted({r["broadcaster"] for r in rows}, key=lambda b: (order.index(b) if b in order else 9, b))]
        shown = [r for r in rows if not who or r["broadcaster"] == who]
        used = story.sent_broadcasters(g.conn)
        others = sorted({b for where in used.values() for b in where} - set(qconfig.BROADCASTERS))
        columns = list(qconfig.BROADCASTERS) + others
        matrix = [{"id": e["id"], "label": e["label"] or (e["story"] or "")[:30], "sent": used.get(e["id"], set())}
                  for e in g.conn.execute("SELECT * FROM experiences WHERE user_confirmed = 1 ORDER BY id")]
        return render_template("stories_sent.html", rows=shown, total=len(rows), counts=counts, who=who,
                               columns=columns, matrix=matrix)

    @app.get("/stories/sent/export")
    def stories_sent_export():
        """사연 내보내기 (0.81): 보낸 사연을 파일로 — 엑셀용(.csv) / 읽기용(.txt). b=방송국 이면 그 방송국만."""
        from urllib.parse import quote

        from flask import Response

        from . import story_export

        who = request.args.get("b", "")
        rows = [r for r in sent_story_rows() if not who or r["broadcaster"] == who]
        stamp = datetime.now().strftime("%Y%m%d")
        if request.args.get("fmt") == "txt":
            data, ext, mime = story_export.to_text(rows, datetime.now().strftime("%Y-%m-%d"), who), "txt", \
                "text/plain; charset=utf-8"
        else:
            data, ext, mime = story_export.to_csv(rows), "csv", "text/csv; charset=utf-8"
        name = f"보낸사연{'_' + who if who else ''}_{stamp}.{ext}"
        db.log(g.conn, "story", f"보낸 사연 내보내기: {len(rows)}건 ({ext}{', ' + who if who else ''})")
        # 엑셀·메모장에서 한글이 깨지지 않게 BOM 을 붙인다
        return Response(("\ufeff" + data).encode("utf-8"), mimetype=mime, headers={
            "Content-Disposition": f"attachment; filename=radio_sent_stories_{stamp}.{ext}; filename*=UTF-8''{quote(name)}"})

    @app.get("/inspect-image/<name>")
    def inspect_image(name):
        if not INSPECT_IMAGE.fullmatch(name):
            abort(404)
        return send_from_directory(db.data_dir() / "inspect", name, max_age=0)

    @app.get("/gifts")
    def gifts():
        channel, program = request.args.get("channel", ""), request.args.get("program", "")
        where, params = [], []
        if channel:
            where.append("channel = ?")
            params.append(channel)
        if program:
            where.append("program = ?")
            params.append(program)
        rows = g.conn.execute(
            "SELECT * FROM gift_events" + (" WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY channel, program, broadcast_date DESC, id DESC LIMIT 300", params).fetchall()
        groups: dict[tuple[str, str], list] = {}
        for r in rows:
            groups.setdefault((r["channel"], r["program"]), []).append(r)
        channels = [r[0] for r in g.conn.execute("SELECT DISTINCT channel FROM gift_events ORDER BY channel")]
        programs_ = [r[0] for r in g.conn.execute("SELECT DISTINCT program FROM gift_events ORDER BY program")]
        return render_template("gifts.html", groups=groups, channels=channels, programs=programs_,
                               channel=channel, program=program, total=len(rows))

    @app.route("/import", methods=["GET", "POST"])
    def import_page():
        from . import importer

        if request.method == "POST":
            upload = request.files.get("file")
            text = upload.read().decode("utf-8", errors="replace") if upload and upload.filename else \
                request.form.get("text", "")
            if not text.strip():
                flash("가져올 파일을 고르거나 내용을 붙여 넣으세요.", "error")
                return redirect(url_for("import_page"))
            from . import people as people_mod

            kind = people_mod.detect(text)
            try:
                if kind == "people":
                    added, updated = people_mod.import_people(g.conn, people_mod.parse_character_map(text))
                    db.log(g.conn, "people", f"인물 관계도 가져오기: 새 인물 {added}명, 고침 {updated}명")
                    flash(f"인물 관계도를 가져왔습니다: 새 인물 {added}명, 고침 {updated}명. 사연에는 실명 대신 '호칭'을 씁니다 — "
                          "인물 화면에서 호칭을 확인하세요.")
                    return redirect(url_for("people_page"))
                if kind == "library":
                    persons = people_mod.parse_person_records(text)
                    rows = people_mod.parse_story_log(text) if '"body"' in text else []
                    if persons:   # 사연을 붙일 인물(친구 등)을 먼저 넣는다
                        p_added, p_updated = people_mod.import_person_records(g.conn, persons)
                        db.log(g.conn, "people", f"인물 추가: 새 인물 {p_added}명, 직업 등 적음 {p_updated}명")
                        guessed = any(rec["job"] and rec["job_tag"] != "주신" for rec in persons)
                        flash(f"인물 {len(persons)}명: 새로 넣음 {p_added} · 직업 등을 적음 {p_updated}."
                              + (" 직업에 '임의'가 붙은 것은 사연 묶음용으로 정한 값이니 인물 화면에서 확인하세요." if guessed else
                                 " 인물 화면에서 호칭·관계를 확인하세요."))
                    if not rows and persons:
                        return redirect(url_for("people_page"))
                    added, updated = people_mod.import_library(g.conn, rows)
                    fiction = sum(1 for r in rows if r["kind"] == "fiction")
                    db.log(g.conn, "people", f"사연 보관함 가져오기: 새 사연 {added}편, 고침 {updated}편")
                    flash(f"사연 보관함에 {added + updated}편을 넣었습니다 (새 {added} · 고침 {updated}).")
                    restored = people_mod.restore_confirmed(g.conn, text)
                    if restored:
                        db.log(g.conn, "people", f"내보낸 사연 되살리기: 확인한 사연 {restored}편 → 확인된 실제 경험")
                        flash(f"내보낼 때 '실제로 있었던 일'로 확인해 둔 사연 {restored}편은 확인된 실제 경험으로 되살렸습니다 "
                              "(바로 사연 재료로 씀).")
                    if fiction:
                        flash(f"그중 {fiction}편은 원본 사연을 각색한 가상 사연이라 읽기용으로만 둡니다. "
                              "실제로 있었던 일이 아니므로 이 프로그램은 보내지 않습니다.", "warn")
                    return redirect(url_for("library"))
            except people_mod.PeopleImportError as e:
                flash(str(e), "error")
                return redirect(url_for("import_page"))
            try:
                report = importer.import_data(g.conn, importer.parse(text),
                                              overwrite_profile=bool(request.form.get("overwrite")))
            except importer.ImportError_ as e:
                flash(str(e), "error")
                return redirect(url_for("import_page"))
            flash("가져왔습니다: " + report.summary())
            for note in report.notes:
                flash(note, "warn")
            if report.added:
                flash("가져온 경험은 '실제로 있었던 일' 확인이 꺼져 있습니다. 실제 경험 화면에서 하나씩 읽고 체크해 주세요.", "warn")
            return redirect(url_for("experiences"))
        return render_template("import.html",
                               template=json.dumps(importer.TEMPLATE, ensure_ascii=False, indent=2))

    # ── 인물 관계도 · 사연 보관함 ─────────────────────────────────
    def person_rows():
        return g.conn.execute(
            """SELECT p.*,
                      (SELECT COUNT(*) FROM experiences e WHERE e.about_person_id = p.id) AS exp_count,
                      (SELECT COUNT(*) FROM story_library l WHERE l.person_id = p.id) AS lib_count
               FROM people p ORDER BY p.sort, p.id""").fetchall()

    @app.get("/people")
    def people_page():
        from . import people as people_mod

        rows = person_rows()
        groups: dict[str, list] = {}
        for r in rows:
            groups.setdefault(r["grp"] or "기타", []).append({**dict(r), "events_n": len(json.loads(r["events"] or "[]"))})
        own = g.conn.execute("SELECT COUNT(*) FROM experiences WHERE about_person_id IS NULL").fetchone()[0]
        return render_template("people.html", d=people_mod.diagram(rows) if rows else None, groups=groups,
                               sides=people_mod.SIDES, total=len(rows), own_experiences=own,
                               library_n=g.conn.execute("SELECT COUNT(*) FROM story_library").fetchone()[0],
                               events_left=people_mod.events_left(g.conn) if rows else 0)

    @app.post("/people/events-to-experiences")
    def people_events_to_experiences():
        from . import people as people_mod

        pid = request.form.get("person", type=int)
        if pid:
            one("SELECT id FROM people WHERE id = ?", pid)
        added, skipped = people_mod.events_to_experiences(g.conn, pid)
        earlier = people_mod.confirm_moved_events(g.conn)   # 예전에 '확인 전'으로 옮긴 사건도 확인
        if added or earlier:
            db.log(g.conn, "record", f"관계도 실제 사건 {added + earlier}건 → 실제 경험 (확인됨)")
        msg = (f"실제 사건 {added}건을 실제 경험으로 옮겼습니다" if added else "새로 옮길 실제 사건이 없습니다") \
            + (f" (이미 있던 {skipped}건은 건너뜀)" if skipped else "") + "."
        flash(msg + " " + start_enrich(g.conn), "message" if added or earlier else "warn")
        return redirect(url_for("experiences"))

    @app.post("/experiences/enrich")
    def experiences_enrich():
        flash(start_enrich(g.conn) or "풀어 쓸 사건이 없습니다.")
        return redirect(url_for("experiences"))

    @app.route("/people/<int:pid>", methods=["GET", "POST"])
    def person_page(pid):
        from . import people as people_mod

        p = one("SELECT * FROM people WHERE id = ?", pid)
        if request.method == "POST":
            alias = form("alias") or p["alias"]
            closeness = form("closeness") if form("closeness") in ("", "가까움", "보통", "서먹") else p["closeness"]
            g.conn.execute("UPDATE people SET alias = ?, closeness = ?, note = ?, updated_at = ? WHERE id = ?",
                           (alias[:20], closeness, form("note") or None, db.now(), pid))
            g.conn.commit()
            flash("저장했습니다.")
            return redirect(url_for("person_page", pid=pid))
        exps = g.conn.execute(
            "SELECT * FROM experiences WHERE " + ("about_person_id IS NULL" if p["side"] == "self" else "about_person_id = ?")
            + " ORDER BY id DESC", () if p["side"] == "self" else (pid,)).fetchall()
        library_rows = g.conn.execute("SELECT id, code, title, event_date, kind FROM story_library WHERE person_id = ? "
                                      "ORDER BY code", (pid,)).fetchall()
        events = json.loads(p["events"] or "[]")
        # 사건에서 만든 경험: 날짜 + 미리 채운 짧은 이름(사건 앞 30자)으로 알아본다 (본문은 고쳐도 됨)
        made = {(e["when_text"] or "", (e["label"] or "")[:30]) for e in exps}
        return render_template("person.html", p=p, details=json.loads(p["details"] or "[]"), events=events, made=made,
                               exps=exps, library=library_rows, sides=people_mod.SIDES,
                               events_left=people_mod.events_left(g.conn, pid),
                               intro=people_mod.intro_for(p["alias"] if p["side"] != "self" else None))

    @app.get("/library")
    def library():
        person = request.args.get("person", type=int)
        kind = request.args.get("kind", "")
        q = (request.args.get("q") or "").strip()
        where, params = [], []
        if person:
            where.append("l.person_id = ?")
            params.append(person)
        if kind in ("fiction", "real"):
            where.append("l.kind = ?")
            params.append(kind)
        if q:
            where.append("(l.title LIKE ? OR l.body LIKE ? OR l.summary LIKE ?)")
            params += [f"%{q}%"] * 3
        rows = g.conn.execute(
            "SELECT l.*, p.name AS person_name, p.alias AS person_alias, "
            "(SELECT MAX(user_confirmed) FROM experiences e WHERE e.from_library_id = l.id) AS moved "
            "FROM story_library l "
            "LEFT JOIN people p ON p.id = l.person_id" + (" WHERE " + " AND ".join(where) if where else "")
            + " ORDER BY l.code, l.id", params).fetchall()
        not_moved = g.conn.execute("SELECT COUNT(*) FROM story_library l WHERE NOT EXISTS "
                                   "(SELECT 1 FROM experiences e WHERE e.from_library_id = l.id)").fetchone()[0]
        return render_template("library.html", rows=rows, people=people_options(), person=person, kind=kind, q=q,
                               not_moved=not_moved,
                               counts={k: g.conn.execute("SELECT COUNT(*) FROM story_library WHERE kind = ?",
                                                         (k,)).fetchone()[0] for k in ("fiction", "real")})

    @app.get("/library/<int:lid>")
    def library_item(lid):
        item = one("SELECT l.*, p.name AS person_name, p.alias AS person_alias FROM story_library l "
                   "LEFT JOIN people p ON p.id = l.person_id WHERE l.id = ?", lid)
        moved = g.conn.execute("SELECT id, user_confirmed FROM experiences WHERE from_library_id = ? ORDER BY id LIMIT 1",
                               (lid,)).fetchone()
        return render_template("library_item.html", s=item, moved=moved)

    @app.post("/library/<int:lid>/delete")
    def library_delete(lid):
        """보관함 사연 지우기 (거기서 옮긴 '확인 전' 경험도 함께, 확인한 경험은 남김)."""
        from . import people as people_mod

        item = one("SELECT id, code, title FROM story_library WHERE id = ?", lid)
        gone = people_mod.delete_library_item(g.conn, lid)
        db.log(g.conn, "people", f"보관함 사연 {item['code'] or item['id']} 지움" + (f" (확인 전 경험 {gone}건 함께)" if gone else ""))
        flash(f"보관함 사연 '{item['title'][:30]}'을(를) 지웠습니다" + (f" — 옮겨 둔 확인 전 경험 {gone}건도 함께." if gone else "."))
        return redirect(url_for("library", **({"person": form("person")} if form("person").isdigit() else {})))

    @app.post("/library/<int:lid>/to-experience")
    def library_to_experience(lid):
        """보관함 사연 하나를 '확인 전' 실제 경험으로 옮긴다. 사용자가 실제와 다른 부분을 고치고 확인해야 쓰인다."""
        from . import people as people_mod

        item = one("SELECT * FROM story_library WHERE id = ?", lid)
        eid, created = people_mod.library_to_experience(g.conn, item)
        if not created:
            return redirect(url_for("experience_edit", eid=eid))
        g.conn.commit()
        db.log(g.conn, "record", f"사연 보관함 {item['code'] or lid} → 경험 #{eid} (확인 전)")
        flash("경험으로 옮겼습니다. 실제로 있었던 일과 다른 부분을 고친 뒤, 맞을 때만 '실제로 있었던 일'을 체크하고 저장하세요. "
              "체크하기 전에는 보내지 않습니다.", "warn")
        return redirect(url_for("experience_edit", eid=eid))

    @app.post("/library/to-experiences")
    def library_to_experiences():
        """보관함 사연을 모두 '확인 전' 경험으로 가져온다. 사용자가 하나씩 열어 고치고 확인한 것만 보낸다."""
        from . import people as people_mod

        added, skipped = people_mod.library_to_experiences(g.conn)
        if added:
            db.log(g.conn, "record", f"사연 보관함 {added}편 → 확인 전 경험 (일괄 가져오기)")
        flash((f"보관함 사연 {added}편을 '확인 전' 경험으로 가져왔습니다" if added else "새로 가져올 보관함 사연이 없습니다")
              + (f" (이미 옮긴 {skipped}편은 건너뜀)" if skipped else "")
              + ". 하나씩 열어 실제와 다른 부분을 고치고 '실제로 있었던 일'을 체크한 것만 보냅니다.", "warn")
        return redirect(url_for("experiences", only="library"))

    @app.post("/quizbot/tool")
    def quizbot_tool():
        tool = form("tool")
        app_ = form("app", "gorilla")
        if app_ not in qconfig.CHAT_APPS:
            abort(400)
        if tool in ("sms-check", "sms-test"):
            if tool == "sms-test" and db.is_stopped(g.conn):
                flash("일괄 중지가 켜져 있습니다.", "error")
                return redirect(url_for("sms_page"))
            launch_quizbot([tool])
            flash("휴대폰 문자 연결을 점검합니다. 10초쯤 뒤 이 화면이 새로 고쳐집니다." if tool == "sms-check" else
                  "시험 문자를 실제로 보냅니다 (요금 발생). 20초쯤 뒤 휴대폰 화면 사진이 아래에 나옵니다.")
            return redirect(url_for("sms_page", wait=10 if tool == "sms-check" else 20))
        args = {"check": ["check"], "auto-setup": ["auto-setup"], "find": ["find"], "find-all": ["find", "--all"],
                "inspect": ["inspect-gorilla"],
                "select-window": ["select", "window"], "select-input": ["select", "input"],
                "select-send": ["select", "send"], "select-chat": ["select", "chat"], "chat-test": ["chat-test"],
                "calibrate-input": ["calibrate", "input"],
                "calibrate-send": ["calibrate", "send"], "send-test": ["send-test"]}.get(tool)
        if args is None:
            abort(400)
        if tool != "check" and db.is_stopped(g.conn):
            flash("일괄 중지가 켜져 있습니다.", "error")
            return redirect(url_for("gorilla", app=app_))
        if tool == "send-test" and "test_message" in request.form:
            # 전송 테스트 버튼 옆 칸에 적은 글을 보낸다 (다음에도 그 글이 칸에 남음)
            text = " ".join(form("test_message").split())
            if not text:
                flash("보낼 시험 글을 적어 주세요.", "error")
                return redirect(url_for("gorilla", app=app_))
            if len(text) > TEST_MESSAGE_MAX:
                flash(f"시험 글이 너무 깁니다 ({len(text)}자). {TEST_MESSAGE_MAX}자 안으로 적어 주세요.", "error")
                return redirect(url_for("gorilla", app=app_))
            db.set_setting(g.conn, f"{app_}.test_message", text)
        if tool != "check":
            args = args + ["--app", app_]
        log_name = launch_quizbot(args)
        messages = {
            "check": "환경을 점검합니다. 10~30초 뒤 이 화면을 새로 고치세요.",
            "auto-setup": "열린 창 중에서 고릴라 채팅창을 찾습니다 (읽기만 함). 10~30초 뒤 이 화면을 새로 고치세요.",
            "find": "원버튼 찾기: 고릴라 앱이 켜져 있는지 보고 입력칸·전송 버튼·채팅 목록을 찾아 저장합니다. 고릴라 창이 잠깐 "
                    "앞으로 나오고, 채팅이 닫혀 있으면 말풍선 버튼을 한 번 누릅니다 (20~60초, 글은 보내지 않음).",
            "find-all": "원버튼 찾기: 고릴라·콩·mini·레인보우를 차례로 찾습니다 (켜져 있는 앱만, 1~2분, 글은 보내지 않음).",
            "inspect": "고릴라 창의 화면 요소를 읽습니다 (아무것도 누르지 않음).",
            "select-window": "화면이 어두워지면 고릴라 창 전체를 마우스로 끌어 네모로 감싸세요. 손을 떼면 저장됩니다.",
            "select-input": "화면이 어두워지면 고릴라의 '공감로그 글쓰기' 칸을 마우스로 끌어 네모로 그리세요.",
            "select-send": "화면이 어두워지면 고릴라의 파란 '전송' 버튼을 마우스로 끌어 네모로 그리세요.",
            "select-chat": "화면이 어두워지면 고릴라의 채팅 목록(다른 청취자 글이 올라오는 곳)을 크게 네모로 감싸세요.",
            "chat-test": "고릴라 채팅 목록 영역을 지금 찍어 봅니다 (읽기만 함).",
            "calibrate-input": "지금 7초 안에 마우스를 고릴라의 '공감로그 글쓰기' 칸 위에 올려 두고 움직이지 마세요.",
            "calibrate-send": "지금 7초 안에 마우스를 고릴라의 파란 '전송' 버튼 위에 올려 두고 움직이지 마세요.",
            "send-test": f"고릴라 채팅에 '{qconfig.get(g.conn, app_ + '.test_message')}'를 입력하고 전송을 누릅니다. "
                         "끝나면 누르기 직전·보낸 뒤 사진이 아래에 나옵니다.",
        }
        flash(f"{qconfig.localize(app_, messages[tool])} (기록: {log_name})")
        wait = 25 if tool.startswith(("select", "calibrate")) else 40 if tool.startswith("find") else 12
        if tool == "check":
            return redirect(url_for("quizbot", wait=wait))
        return redirect(url_for("gorilla", app=app_, wait=wait))

    # ── LDPlayer (안드로이드 앱 플레이어) 앱 ─────────────────────────
    def ld_console():
        from .quizbot import ldplayer

        return ldplayer.console(g.conn)

    def sms_adb():
        """1.01: 휴대폰 문자용 adb (LDPlayer adb 와 판이 같은지 연결 점검에서 비교). 없으면 None."""
        from .quizbot import sms as sms_mod

        try:
            return sms_mod.find_adb(qconfig.get(g.conn, "sms.adb_path"))
        except Exception:
            return None

    @app.get("/ldplayer")
    def ldplayer_page():
        """0.88: LDPlayer 로 켠 방송국 앱 — 앱마다 PC/LDPlayer, 몇 번 창, 앱 패키지, 화면 사진을 눌러 입력칸·전송·채팅 자리."""
        from .quizbot import ldplayer

        app_ = request.args.get("app", "")
        if app_ and app_ not in qconfig.CHAT_APPS:
            abort(404)
        instances, error, packages = [], "", []
        try:
            con = ld_console()
            instances = con.instances()
            if app_ and request.args.get("pk") and ldplayer.LdConfig.load(g.conn, app_).index is not None:
                packages = con.packages(ldplayer.LdConfig.load(g.conn, app_).index)
        except Exception as e:
            error = str(e)
        rows = []
        for key, meta in qconfig.CHAT_APPS.items():
            cfg = ldplayer.LdConfig.load(g.conn, key)
            matched = ldplayer.match_instance(key, instances) if cfg.index is None else None   # 0.90: 창 이름으로
            rows.append({"app": key, "label": meta["label"], "station": meta["station"], "kind": meta.get("kind", "chat"),
                         "platform": qconfig.platform(g.conn, key), "cfg": cfg, "matched": matched,
                         "ready": (cfg.index is not None or matched is not None)
                         and ((cfg.input is not None and cfg.send is not None) or key in ldplayer.LD_LAYOUTS)})
        shot, check = None, None
        try:
            check_all = json.loads((db.data_dir() / "inspect" / "ld_check_all.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            check_all = None
        if app_:
            f = db.data_dir() / "inspect" / f"ld_{app_}.png"
            if f.exists():
                shot = {"file": f.name, "v": int(f.stat().st_mtime)}
            try:
                check = json.loads((db.data_dir() / "inspect" / f"ld_check_{app_}.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                check = None
        return render_template("ldplayer.html", rows=rows, app=app_, instances=instances, error=error,
                               console=qconfig.get(g.conn, "ldplayer.console"), shot=shot, packages=packages,
                               check=check, adb_hint=ldplayer.ADB_HINT,
                               known=app_ in ldplayer.LD_LAYOUTS, check_all=check_all,
                               cfg=ldplayer.LdConfig.load(g.conn, app_) if app_ else None,
                               label=qconfig.app_label(app_) if app_ else "",
                               test_message=qconfig.get(g.conn, f"{app_}.test_message") if app_ else "",
                               shots=image_list([(f"{app_}_chat", "채팅 목록 찍어 보기 — 글자가 읽혀야 함")]) if app_ else [])

    @app.post("/ldplayer/save")
    def ldplayer_save():
        db.set_setting(g.conn, "ldplayer.console", form("console"))
        for key in qconfig.CHAT_APPS:
            plat = form(f"{key}_platform")
            if plat in qconfig.PLATFORMS:
                db.set_setting(g.conn, f"{key}.platform", plat)
            if f"{key}_index" in request.form:
                index = form(f"{key}_index")
                if index and not index.isdigit():
                    abort(400)
                db.set_setting(g.conn, f"{key}.ld_index", index)
            if f"{key}_package" in request.form:
                db.set_setting(g.conn, f"{key}.ld_package", form(f"{key}_package"))
        flash("LDPlayer 설정을 저장했습니다. 청취 중이면 다시 시작하면 적용됩니다.")
        return redirect(url_for("ldplayer_page", app=form("app") or None))

    @app.post("/ldplayer/<app_>/shot")
    def ldplayer_shot(app_):
        """그 앱 창의 안드로이드 화면을 찍어 이 화면에 보인다 (누르는 것 없음)."""
        from .quizbot import ldplayer

        if app_ not in qconfig.CHAT_APPS:
            abort(404)
        try:
            png = ldplayer.LdSender(ldplayer.LdConfig.load(g.conn, app_), make_console=ld_console).screen_png()
            if not png:
                raise ldplayer.LdError("화면 사진을 받지 못했습니다 (LDPlayer 창이 켜져 있는지 확인)")
            out = db.data_dir() / "inspect"
            out.mkdir(exist_ok=True)
            (out / f"ld_{app_}.png").write_bytes(png)
            flash(f"{qconfig.app_label(app_)} 화면을 찍었습니다. 사진에서 입력칸·전송 버튼을 차례로 누르세요.")
        except Exception as e:
            flash(f"화면을 찍지 못했습니다: {e}", "error")
        return redirect(url_for("ldplayer_page", app=app_) + "#calibrate")

    @app.post("/ldplayer/<app_>/point")
    def ldplayer_point(app_):
        """화면 사진에서 누른 자리 (안드로이드 화면 픽셀): target=input|send → x,y / chat → x1,y1,x2,y2."""
        if app_ not in qconfig.CHAT_APPS:
            abort(404)
        target = form("target")
        try:
            nums = [int(float(v)) for v in form("value").split(",")]
        except ValueError:
            abort(400)
        if target in ("input", "send") and len(nums) == 2 and min(nums) >= 0:
            db.set_setting(g.conn, f"{app_}.ld_{target}", f"{nums[0]},{nums[1]}")
        elif target == "chat" and len(nums) == 4 and min(nums) >= 0:
            x1, y1, x2, y2 = nums
            db.set_setting(g.conn, f"{app_}.ld_chat", f"{min(x1, x2)},{min(y1, y2)},{max(x1, x2)},{max(y1, y2)}")
        else:
            abort(400)
        db.log(g.conn, "quizbot", f"[{qconfig.app_label(app_)}] LDPlayer {target} 자리 저장: {form('value')}")
        flash({"input": "입력칸", "send": "전송 버튼", "chat": "채팅 목록"}[target] + " 자리를 저장했습니다.")
        return redirect(url_for("ldplayer_page", app=app_) + "#calibrate")

    @app.post("/ldplayer/<app_>/check")
    def ldplayer_check(app_):
        """0.98: 연결 점검 — LDPlayer 와 adb 연결이 되는지 단계마다 확인해 보인다 (누르거나 보내지 않음)."""
        from .quizbot import ldplayer

        if app_ not in qconfig.CHAT_APPS:
            abort(404)
        try:
            con = ld_console()
            cfg = ldplayer.LdConfig.load(g.conn, app_)
            index = cfg.index
            if index is None:
                found = ldplayer.match_instance(app_, con.instances())
                index = found["index"] if found else None
            rows = con.check(index, other_adb=sms_adb())
        except Exception as e:
            rows = [{"step": "ldconsole.exe", "ok": False, "detail": str(e), "sec": 0}]
        out = db.data_dir() / "inspect"
        out.mkdir(exist_ok=True)
        (out / f"ld_check_{app_}.json").write_text(json.dumps({"at": db.now(), "rows": rows}, ensure_ascii=False),
                                                   encoding="utf-8")
        bad = [r["step"] for r in rows if not r["ok"]]
        db.log(g.conn, "quizbot", f"[{qconfig.app_label(app_)}] LDPlayer 연결 점검: "
               + ("모두 됨" if not bad else "안 됨 — " + ", ".join(bad)))
        flash("연결 점검을 마쳤습니다. 아래 결과를 보세요." if bad else "연결 점검: 모두 됩니다.", "warn" if bad else "message")
        return redirect(url_for("ldplayer_page", app=app_) + "#check")

    @app.post("/ldplayer/check-all")
    def ldplayer_check_all():
        """1.00: LDPlayer 로 쓰는 앱 모두 연결 점검 (앱마다 결과도 저장, 위쪽에 한 줄씩)."""
        from .quizbot import ldplayer

        summary = []
        try:
            con = ld_console()
            instances = con.instances()
        except Exception as e:
            con, instances = None, []
            summary.append({"app": "", "label": "LDPlayer", "ok": False, "detail": str(e), "sec": 0})
        out = db.data_dir() / "inspect"
        out.mkdir(exist_ok=True)
        for key in qconfig.CHAT_APPS:
            if con is None or qconfig.platform(g.conn, key) != "ldplayer":
                continue
            cfg = ldplayer.LdConfig.load(g.conn, key)
            found = ldplayer.match_instance(key, instances) if cfg.index is None else None
            index = cfg.index if cfg.index is not None else (found["index"] if found else None)
            try:
                rows = con.check(index, other_adb=sms_adb())
            except Exception as e:
                rows = [{"step": "점검", "ok": False, "detail": str(e), "sec": 0}]
            (out / f"ld_check_{key}.json").write_text(json.dumps({"at": db.now(), "rows": rows}, ensure_ascii=False),
                                                      encoding="utf-8")
            bad = [r for r in rows if not r["ok"]]
            summary.append({"app": key, "label": qconfig.app_label(key), "index": index, "ok": not bad,
                            "detail": "모두 됨 (누르기·화면 찍기 가능)" if not bad else
                            " · ".join(f"{r['step']}: {str(r['detail'])[:80]}" for r in bad[:3]),
                            "sec": round(sum(r["sec"] for r in rows), 1)})
        (out / "ld_check_all.json").write_text(json.dumps({"at": db.now(), "rows": summary}, ensure_ascii=False),
                                               encoding="utf-8")
        n_ok = sum(1 for r in summary if r["ok"])
        db.log(g.conn, "quizbot", f"LDPlayer 모두 연결 점검: {n_ok}/{len(summary)} 됨")
        flash(f"모두 연결 점검: {len(summary)}곳 중 {n_ok}곳 됨", "message" if n_ok == len(summary) else "warn")
        return redirect(url_for("ldplayer_page") + "#check-all")

    @app.post("/ldplayer/<app_>/run")
    def ldplayer_run(app_):
        """그 창에서 앱을 켠다 (패키지를 정했을 때만, LDPlayer 창이 꺼져 있으면 먼저 켬)."""
        from .quizbot import ldplayer

        if app_ not in qconfig.CHAT_APPS:
            abort(404)
        cfg = ldplayer.LdConfig.load(g.conn, app_)
        try:
            if cfg.index is None or not cfg.package:
                raise ldplayer.LdError("창 번호와 앱 패키지를 먼저 정하세요")
            con = ld_console()
            inst = con.instance(cfg.index)
            if inst is None:
                raise ldplayer.LdError(f"LDPlayer {cfg.index}번 창이 없습니다")
            if not inst["started"]:
                con.launch(cfg.index)
            con.run_app(cfg.index, cfg.package)
            flash(f"LDPlayer {cfg.index}번 창에서 {qconfig.app_label(app_)} 앱을 켰습니다. 로그인·채팅 열기는 직접 해 주세요.")
        except Exception as e:
            flash(f"앱을 켜지 못했습니다: {e}", "error")
        return redirect(url_for("ldplayer_page", app=app_))

    # ── 공모전·이벤트 자동 응모 (1.07, 매주 월요일 · 에고라이트) ──────────────
    @app.get("/contests")
    def contests_page():
        from . import contests as ct

        status = request.args.get("status", "")
        q = "SELECT * FROM contests" + (" WHERE status = ?" if status in ct.STATUS else "") + \
            " ORDER BY CASE status WHEN 'applied' THEN 0 WHEN 'needs_user' THEN 1 WHEN 'found' THEN 2 ELSE 3 END, id DESC LIMIT 300"
        rows = g.conn.execute(q, (status,) if status in ct.STATUS else ()).fetchall()
        counts = dict(g.conn.execute("SELECT status, COUNT(*) FROM contests GROUP BY status").fetchall())
        items = [{**dict(r), "rules": json.loads(r["rules"] or "{}")} for r in rows]
        return render_template("contests.html", items=items, counts=counts, status=status, ct=ct,
                               settings={k: ct.get(g.conn, k) for k in ct.DEFAULTS}, me=ct.me(g.conn),
                               scopes=set((ct.get(g.conn, "contest.scopes") or "").split(",")),
                               ego=ct.find_ego(ct.get(g.conn, "contest.ego_path")),
                               last_week=db.get_setting(g.conn, ct.LAST_KEY), started=db.get_setting(g.conn, ct.STARTED_KEY),
                               log=db.get_setting(g.conn, ct.LOG_KEY), region=db.get_profile(g.conn).get("region"),
                               progress=ct.progress_view(g.conn), log_tail=contests_log_tail(db.get_setting(g.conn, ct.LOG_KEY)),
                               worker_ok=contests_worker_ok(), worker_log=contests_worker_log(),
                               experiences=len(ct.experiences(g.conn)), server_mode=server.is_server())

    def contests_log_tail(name: str, chars: int = 1500) -> str:
        if not re.fullmatch(r"contests_[0-9_a-f]+\.log", name or ""):
            return ""
        path = db.data_dir() / "logs" / name
        try:
            return path.read_text(encoding="utf-8", errors="replace")[-chars:]
        except OSError:
            return ""

    def contests_worker_log(chars: int = 6000) -> str:
        from . import contests as ct

        try:
            return (ct.folder() / ct.WORKER_LOG).read_text(encoding="utf-8", errors="replace")[-chars:]
        except OSError:
            return ""

    def contests_worker_ok() -> str:
        """에고라이트를 움직일 AI 작업자(Claude Code / Codex)가 있는지. 없으면 안내 글, 있으면 빈 글."""
        from .quizbot import claude_cli, codex_cli

        if claude_cli.find_claude() or codex_cli.find_codex():
            return ""
        return ("에고라이트를 움직일 AI 작업자가 없습니다 — Claude Code(Claude 구독) 또는 Codex(ChatGPT 구독)를 설치하고 "
                "로그인하세요 (설정 → AI 연결).")

    @app.post("/contests/settings")
    def contests_settings():
        from . import contests as ct

        db.set_setting(g.conn, "contest.enabled", "1" if request.form.get("enabled") else "0")
        for key, pattern in (("hour", r"\d{1,2}"), ("max_per_week", r"\d{1,3}")):
            value = form(key).strip()
            if re.fullmatch(pattern, value):
                db.set_setting(g.conn, f"contest.{key}", str(min(int(value), 23 if key == "hour" else 100)))
        db.set_setting(g.conn, "contest.scopes", ",".join(s for s in ct.SCOPES if request.form.get(f"scope_{s}")))
        db.set_setting(g.conn, "contest.ego_path", form("ego_path").strip())
        for k in ct.ME_KEYS:                         # 내 정보: 이 PC 데이터베이스에만 (기록에 남기지 않음)
            if k in request.form:
                db.set_setting(g.conn, f"contest.me.{k}", form(k).strip()[:200])
        db.log(g.conn, "contest", "공모전 자동 응모 설정을 저장했습니다")
        flash("공모전 자동 응모 설정을 저장했습니다.")
        return redirect(url_for("contests_page"))

    @app.post("/contests/run")
    def contests_run():
        from . import contests as ct

        if server.is_server():
            flash("공모전 응모는 PC(에고라이트가 있는 컴퓨터)에서만 합니다.", "warn")
        elif not ct.find_ego(ct.get(g.conn, "contest.ego_path")):
            flash("에고라이트의 ego-browser 명령을 찾지 못했습니다 — 에고라이트를 설치하고 첫 설정을 마치세요.", "error")
        elif contests_worker_ok():
            flash(contests_worker_ok(), "error")
        elif (ct.progress_view(g.conn) or {}).get("alive"):
            flash("이미 찾기·응모가 돌고 있습니다. 아래 진행 상황을 보세요.", "warn")
        else:
            ct.start(g.conn)
            flash("공모전·이벤트 찾기·응모를 뒤에서 시작했습니다 (에고라이트 · 몇십 분 걸릴 수 있음).")
        return redirect(url_for("contests_page"))

    @app.post("/contests/<int:cid>/retry")
    def contests_retry(cid):
        g.conn.execute("UPDATE contests SET status = 'found', tries = 0, reason = '다시 하기', updated_at = ? WHERE id = ?",
                       (db.now(), cid))
        g.conn.commit()
        flash("다음 찾기·응모 때 다시 해 봅니다 ('지금 찾기·응모'를 누르면 바로).")
        return redirect(url_for("contests_page"))

    @app.get("/contests/shot/<name>")
    def contests_shot(name):
        from . import contests as ct

        if not re.fullmatch(r"contest_\d+\.png", name):
            abort(404)
        return send_from_directory(ct.folder(), name, max_age=0)

    # ── PC 다운 원인 찾기 (1.00) ─────────────────────────────────
    def pc_check_file():
        return db.data_dir() / "inspect" / "pc_check.json"

    @app.get("/pc-check")
    def pc_check_page():
        try:
            result = json.loads(pc_check_file().read_text(encoding="utf-8"))
        except (OSError, ValueError):
            result = None
        return render_template("pccheck.html", result=result)

    @app.post("/pc-check")
    def pc_check_run():
        from . import crashcheck

        days = request.form.get("days", type=int) or crashcheck.DAYS
        result = crashcheck.scan(days=max(1, min(days, 60)))
        result["at"] = db.now()
        pc_check_file().parent.mkdir(exist_ok=True)
        pc_check_file().write_text(json.dumps(result, ensure_ascii=False), encoding="utf-8")
        db.log(g.conn, "system", "PC 다운 원인 찾기: " + " / ".join(result.get("verdicts") or [result.get("error", "")])[:300])
        return redirect(url_for("pc_check_page"))

    # ── 보낸 증거 사진 ──────────────────────────────────────────
    @app.get("/evidence")
    def evidence_page():
        """퀴즈 정답·사연을 보낼 때 찍어 둔 화면. ?t=quizzes|story_posts|submissions &id=번호 &day=YYYY-MM-DD"""
        table = request.args.get("t", "")
        table = table if table in evidence.ITEM_LABELS else ""
        item_id = request.args.get("id", type=int) if table else None
        day = request.args.get("day", "")
        day = day if re.fullmatch(r"\d{4}-\d{2}-\d{2}", day) else ""
        rows = evidence.listing(g.conn, table or None, item_id, day or None, limit=200 if item_id is None else 50)
        items = []
        for r in rows:
            if r["item_table"] == "submissions":
                status, link = STATUS_LABELS.get(r["status"], r["status"]), url_for("submissions")
            elif r["item_table"] == "tests":
                status = quiz.entry_label(r["status"], r["via"])
                link = url_for("gorilla", app=r["via"] if r["via"] in qconfig.CHAT_APPS else "gorilla")
            else:
                status = quiz.entry_label(r["status"], r["via"])
                link = url_for("quizzes") + "#auto" if r["item_table"] == "quizzes" else url_for("stories_sent")
            items.append({**dict(r), "kind": evidence.ITEM_LABELS.get(r["item_table"], r["item_table"]),
                          "via_label": "게시판" if r["via"] == "board" else
                          ("문자" if r["via"] == "sms" else qconfig.app_label(r["via"]) if r["via"] else ""),
                          "status_label": status, "ok": r["status"] == "posted", "link": link})
        n, size = evidence.usage(g.conn)
        return render_template("evidence.html", items=items, table=table, item_id=item_id, day=day,
                               labels=evidence.ITEM_LABELS, total=n, size_mb=size / 1_000_000,
                               folder=str(evidence.root()))

    @app.get("/evidence/<int:eid>/image")
    def evidence_image(eid):
        path = evidence.file_of(g.conn, eid)
        if path is None:
            abort(404)
        return send_from_directory(path.parent, path.name, max_age=0)

    @app.route("/gorilla", methods=["GET", "POST"])
    def gorilla():
        """채팅 앱(고릴라·mini·콩·레인보우) 창 맞추기와 인식 설정. ?app= 으로 앱을 고른다."""
        app_ = request.args.get("app", "gorilla")
        if app_ not in qconfig.CHAT_APPS:
            abort(404)
        if qconfig.platform(g.conn, app_) == "ldplayer":          # 0.88: LDPlayer 로 쓰는 앱은 그 화면에서
            return redirect(url_for("ldplayer_page", app=app_, wait=request.args.get("wait")))
        keys = [k for k in qconfig.DEFAULTS if k.startswith(f"{app_}.") and not k.endswith(("_x", "_y"))
                and not k.startswith((f"{app_}.ld_", f"{app_}.platform"))] + \
               [k for k in qconfig.DEFAULTS if k.startswith("quizbot.")
                and k not in ("quizbot.autostart", "quizbot.billing", "quizbot.billing_fallback",
                              "quizbot.gpt_fallback", "quizbot.gpt_model", "quizbot.chatgpt_model", "quizbot.model")]   # AI 연결은 설정 화면에서
        if request.method == "POST":
            for k in keys:
                if k in request.form:
                    db.set_setting(g.conn, k, request.form[k].strip())
            flash(f"{qconfig.app_label(app_)}·인식 설정을 저장했습니다. 청취 중이면 '설정 바꾸기'나 다시 시작하면 적용됩니다.")
            return redirect(url_for("gorilla", app=app_))

        def latest(pattern):
            files = sorted((db.data_dir() / "inspect").glob(pattern), reverse=True)[:1]
            if not files:
                return None
            try:
                data = json.loads(files[0].read_text(encoding="utf-8"))
            except ValueError:
                return None
            data["file"] = files[0].name
            return data

        found = latest(f"{app_}_found_*.json")   # 원버튼 찾기
        report = latest(f"{app_}_2*.json")       # 창 점검
        auto = latest(f"{app_}_auto_*.json")     # 자동 찾기
        if report and auto and report["file"][len(app_) + 1:] < auto["file"][len(app_) + 6:]:
            report = None  # 자동 찾기 이전의 점검 결과는 다른 창을 봤을 수 있다
        from .quizbot.gorilla import is_excluded

        if report and is_excluded(report.get("title") or "", report.get("process") or ""):
            report = None  # 브라우저(이 도우미 화면)를 점검한 결과는 채팅 앱 설정에 쓸모가 없어 보여 주지 않는다
        coords = {k: qconfig.get(g.conn, f"{app_}.{k}")
                  for k in ("input_x", "input_y", "send_x", "send_y", "input_point", "send_point")}
        from .quizbot.gorilla import parse_rect

        rects = {k: parse_rect(qconfig.get(g.conn, f"{app_}.{k}_rect")) for k in ("input", "send")}
        region = parse_rect(qconfig.get(g.conn, f"{app_}.screen_region"))
        log_dir = db.data_dir() / "logs"
        tool_logs = sorted(log_dir.glob("quizbot_*.log"), key=lambda f: f.stat().st_mtime, reverse=True) \
            if log_dir.exists() else []
        last_tool = None
        for f in tool_logs[:5]:
            text = f.read_text(encoding="utf-8", errors="replace").strip()
            if "퀴즈 자동 참여를 시작합니다" in text or "받아쓰기" in text or "문자" in text[:200]:
                continue  # 실행기·받아쓰기·문자 기록은 제외하고 화면 설정 도구 결과만
            last_tool = (f.name, text[-1500:] or "(아직 진행 중이거나 출력 없음)")
            break
        label = qconfig.app_label(app_)
        shots = image_list([(f"{app_}_found", "원버튼 찾기 — 파랑 입력칸 · 초록 전송 버튼 · 보라 채팅 목록 (제자리에 있어야 함)"),
                            (f"{app_}_chat", "④ 채팅창 읽기 — 키워드가 들리면 이 영역을 녹취와 함께 분석 (글자가 읽혀야 함)"),
                            (f"{app_}_select_chat", "④ 채팅 목록으로 지정한 영역"),
                            (f"{app_}_test", "③ 전송 테스트 — 누르기 직전, 또는 보내지 못했을 때 (빨강: 입력칸 클릭, 초록: 전송 버튼 클릭 위치)"),
                            (f"{app_}_test_sent", "③ 전송 테스트 — 보낸 뒤 (채팅에 글이 올라왔는지 확인)"),
                            (f"{app_}_select_input", "① 입력칸으로 지정한 영역"),
                            (f"{app_}_select_send", "② 전송 버튼으로 지정한 영역"),
                            (f"{app_}_select_window", f"{label} 창으로 지정한 영역")])
        return render_template("gorilla.html", app=app_, label=label,
                               apps={k: v for k, v in qconfig.CHAT_APPS.items() if qconfig.platform(g.conn, k) == "pc"},
                               keys=keys, values={k: qconfig.get(g.conn, k) for k in keys},
                               labels=qconfig.LABELS, report=report, auto=auto, found=found, coords=coords,
                               last_tool=last_tool,
                               rects=rects, region=region, shots=shots,
                               waiting=request.args.get("wait", type=int))

    @app.route("/sms", methods=["GET", "POST"])
    def sms_page():
        """휴대폰 문자 설정 (안드로이드 + USB)."""
        keys = ["channels", "sms.signature", "sms.quiz_template", "sms.verify_number", "sms.adb_path"]
        if request.method == "POST":
            for k in keys:
                if k in request.form:
                    db.set_setting(g.conn, k, request.form[k].replace("\r\n", "\n").strip())
            flash("문자 설정을 저장했습니다.")
            return redirect(url_for("sms_page"))
        from .quizbot.sms import find_adb

        return render_template(
            "sms.html", keys=keys, values={k: qconfig.get(g.conn, k) for k in keys}, labels=qconfig.LABELS,
            check=_json(db.get_setting(g.conn, "sms.check")), adb=find_adb(qconfig.get(g.conn, "sms.adb_path")),
            today=sms_today(g.conn), channel=qconfig.get(g.conn, "live.channel"),
            number=qconfig.sms_number(g.conn, qconfig.get(g.conn, "live.channel")),
            nickname=db.get_profile(g.conn).get("nickname"), route=qconfig.route(g.conn),
            events=g.conn.execute("SELECT * FROM events WHERE kind = 'sms' OR message LIKE '%문자(%' "
                                  "ORDER BY id DESC LIMIT 10").fetchall(),
            shots=image_list([("sms_test", "시험 문자 — 전송 버튼 누르기 직전 휴대폰 화면"),
                              ("sms_test_sent", "시험 문자 — 보낸 뒤 휴대폰 화면")]),
            waiting=request.args.get("wait", type=int))

    def image_list(items) -> list[dict]:
        shots = []
        for name, label in items:
            f = db.data_dir() / "inspect" / f"{name}.png"
            if f.exists():
                stamp = datetime.fromtimestamp(f.stat().st_mtime)
                shots.append({"file": f.name, "label": label, "at": f"{stamp:%m/%d %H:%M:%S}",
                              "v": int(stamp.timestamp())})
        return shots

    # ── 로컬 모의 글쓰기 화면 ─────────────────────────────────────
    @app.route("/mock/write", methods=["GET", "POST"])
    def mock_write():
        if request.method == "POST":
            cur = g.conn.execute(
                "INSERT INTO mock_posts (cornerid, title, content, song, created_at) VALUES (?, ?, ?, ?, ?)",
                (request.args.get("cornerid"), request.form.get("title", ""), request.form.get("content", ""),
                 request.form.get("song", ""), db.now()))
            g.conn.commit()
            return redirect(url_for("mock_view", mid=cur.lastrowid))
        return render_template("mock_write.html", cornerid=request.args.get("cornerid", ""))

    @app.get("/mock/view/<int:mid>")
    def mock_view(mid):
        return render_template("mock_view.html", post=one("SELECT * FROM mock_posts WHERE id = ?", mid))

    return app


def start_update_thread() -> None:
    """업데이트를 뒤에서 받고 설치한 뒤 관리 화면을 다시 켠다 (실패하면 기록만 남기고 그대로 돈다)."""
    import threading

    def run():
        conn = db.connect()
        try:
            updater.update_now(conn, PROJECT_ROOT)
        except Exception as e:
            db.set_setting(conn, "update.error", f"{type(e).__name__}: {str(e)[:150]}")
            db.set_setting(conn, "update.started_at", "")
            db.log(conn, "update", f"업데이트 못 함: {str(e)[:150]}")
        finally:
            conn.close()
    threading.Thread(target=run, daemon=True).start()


def session_key() -> str:
    """세션 서명 키. 데이터 폴더에 한 번 만들어 계속 쓴다 (프로그램 폴더·GitHub 에는 남지 않음).
    예전에는 켤 때마다 새로 만들어, 다시 켠 뒤 열려 있던 화면에서 누르면 'Bad Request' 가 났다."""
    path = db.data_dir() / "session.key"
    try:
        key = path.read_text(encoding="ascii").strip()
        if len(key) >= 32:
            return key
    except (OSError, ValueError):
        pass
    key = secrets.token_hex(32)
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(key, encoding="ascii")
    except OSError:
        pass
    return key


CUSTOM_MODEL = "__custom__"   # 설정 화면 모델 목록의 '직접 입력'


def launch_module(module: str, args: list[str], prefix: str) -> str:
    """도구를 별도 프로세스로 실행한다. 출력은 data/logs 에 남는다."""
    log_dir = db.data_dir() / "logs"
    log_dir.mkdir(exist_ok=True)
    name = f"{prefix}_{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(2)}.log"
    env = os.environ.copy()
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    # 윈도우: 새 프로세스 그룹으로 띄워 검은 창의 Ctrl+C 가 듣기·자막·도구까지 끄지 않게 한다 (창을 닫으면 함께 끝남)
    flags = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0) if sys.platform == "win32" else 0
    with open(log_dir / name, "w", encoding="utf-8") as out:
        subprocess.Popen([sys.executable, "-m", module, *args], stdout=out, stderr=subprocess.STDOUT,
                         cwd=str(PROJECT_ROOT), env=env, creationflags=flags)
    return name


def launch_autofill(args: list[str]) -> str:
    return launch_module("radio_helper.autofill", args, "autofill")


def launch_programs_refresh() -> str:
    return launch_module("radio_helper.programs", ["refresh"], "programs")


def start_enrich(conn) -> str:
    """관계도 사건 풀어 쓰기를 뒤에서 시작하고 안내 글을 돌려준다 (풀어 쓸 것이 없으면 빈 글)."""
    from .quizbot import enrich
    from .quizbot.answerer import ready

    left = len(enrich.pending(conn))
    if not left:
        return ""
    ok, why = ready(conn)
    if not ok:
        return f"사연처럼 풀어 쓰기({left}건)는 Claude 를 연결하면 시작할 수 있습니다 ({why}). 그전에도 한 줄 그대로 사연 재료로 씁니다."
    v = enrich.view(conn)
    if v["state"] == "running":
        return f"사연처럼 풀어 쓰는 중입니다 ({v['progress']}/{v.get('total', left)})."
    enrich.save_status(conn, running=True, done=0, kept=0, total=left, started=db.now())
    db.set_setting(conn, enrich.LOG_KEY, launch_quizbot(["enrich"]))
    return f"{left}건을 사연처럼 풀어 쓰기 시작했습니다 (Claude, 8건씩 · 첫 숫자가 바뀌는 데 1~2분). 끝난 사건부터 바로 사연에 씁니다."


def log_tail(name: str, chars: int = 2500) -> str:
    """data/logs 의 실행 기록 끝부분 (꺼졌을 때 원인 확인용)."""
    if not re.fullmatch(r"quizbot_[0-9_a-f]+\.log", name or ""):
        return ""
    path = db.data_dir() / "logs" / name
    if not path.exists():
        return ""
    return f"[{name}]\n" + path.read_text(encoding="utf-8", errors="replace")[-chars:]


def launch_quizbot(args: list[str]) -> str:
    server.check_tool(args)   # 서버에서는 Claude API 만 쓰는 도구(풀어 쓰기)만
    return launch_module("radio_helper.quizbot", args, "quizbot")


def start_runner(conn) -> str:
    """듣기 실행기를 띄우고, 화면이 상태·기록을 찾을 수 있게 남긴다."""
    db.set_setting(conn, "quizbot.state", "시작 중")
    db.set_setting(conn, "quizbot.launched_at", db.now())
    log_name = launch_quizbot(["run"])
    db.set_setting(conn, "quizbot.run_log", log_name)
    return log_name


RUNNER_START_GRACE = 120      # 막 띄운 실행기는 이 시간(초) 동안 살아 있는지 따지지 않는다
RUNNER_RESTART_LIMIT = 5      # 30분 안에 자동으로 다시 켜는 횟수 상한 (계속 꺼지면 원인을 봐야 함)


def ensure_runner(conn, restarts: list, now: float) -> str | None:
    """'청취 시작'이 켜져 있는데 듣기 실행기 프로세스가 없으면 다시 띄운다 (관리 화면 서버가 30초마다 부름).
    restarts: 자동으로 다시 켠 시각들(초). 한 일을 돌려준다: 기록 파일 이름 / 'limit' / None."""
    if qconfig.get(conn, "live.active") != "1" or db.is_stopped(conn) or db.get_setting(conn, "quizbot.stop") == "1":
        return None
    launched = db.get_setting(conn, "quizbot.launched_at")
    try:
        if launched and (datetime.now() - datetime.strptime(launched, "%Y-%m-%d %H:%M:%S")).total_seconds() \
                < RUNNER_START_GRACE:
            return None
    except ValueError:
        pass
    lock = qconfig.instance_lock("quizbot_run")
    if lock is None:
        return None              # 실행기 프로세스가 살아 있음 (잠금을 쥐고 있음)
    lock.close()
    restarts[:] = [t for t in restarts if now - t < 1800]
    if len(restarts) >= RUNNER_RESTART_LIMIT:
        if len(restarts) == RUNNER_RESTART_LIMIT:
            restarts.append(now)   # 한 번만 알린다
            db.log(conn, "quizbot", f"듣기 실행기가 30분 안에 {RUNNER_RESTART_LIMIT}번 꺼져 자동으로 다시 켜지 않습니다. "
                                    "첫 화면의 실행기 기록을 캡처해 보내 주세요.")
        return "limit"
    restarts.append(now)
    log_name = start_runner(conn)
    db.log(conn, "quizbot", f"듣기 실행기가 꺼져 있어 자동으로 다시 켰습니다 (기록: {log_name})")
    return log_name


def runner_log_tail(conn, chars: int = 2500) -> str:
    """듣기 실행기 기록 파일의 끝부분 (꺼졌을 때 원인 확인용)."""
    name = db.get_setting(conn, "quizbot.run_log") or ""
    if not re.fullmatch(r"quizbot_[0-9_a-f]+\.log", name):
        return ""
    path = db.data_dir() / "logs" / name
    if not path.exists():
        return ""
    return f"[{name}]\n" + path.read_text(encoding="utf-8", errors="replace")[-chars:]


def sms_today(conn) -> dict:
    """오늘 문자로 보낸 수와 대략의 요금."""
    from .quizbot.sms import COST_PER_SMS

    day = datetime.now().strftime("%Y-%m-%d")
    n = sum(conn.execute(f"SELECT COUNT(*) FROM {t} WHERE sent_via = 'sms' AND sent_at >= ?", (day,)).fetchone()[0]
            for t in ("quizzes", "story_posts"))
    return {"count": n, "won": n * COST_PER_SMS}


def _json(text: str | None):
    try:
        return json.loads(text or "null")
    except ValueError:
        return None


def pending_counts(conn) -> dict:
    """확인을 기다리는 자동 감지 퀴즈·사연 수 (메뉴 알림 숫자는 '확인함' 뒤에 새로 생긴 것만: notices.unseen_counts)."""
    return notices.pending_counts(conn)


def _fresh(stamp: str | None, seconds: int) -> bool:
    """'YYYY-MM-DD HH:MM:SS' 기록이 지금부터 seconds 초 안쪽인지."""
    try:
        return (datetime.now() - datetime.strptime(stamp or "", "%Y-%m-%d %H:%M:%S")).total_seconds() < seconds
    except ValueError:
        return False


def _confidence(text: str, default: float = 0.8) -> float:
    try:
        return min(1.0, max(0.0, float(text)))
    except (TypeError, ValueError):
        return default
