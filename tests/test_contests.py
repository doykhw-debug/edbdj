"""1.07: 공모전·이벤트 — 매주 월요일 에고라이트로 찾고 자동 응모 (가짜 작업자·가짜 AI 로)."""

import json
from datetime import datetime
from types import SimpleNamespace

from conftest import csrf, make_experience

from radio_helper import contests as ct
from radio_helper import db

MON_11 = datetime(2026, 12, 14, 11, 0)       # 월요일


def contest(url, kind="naming", **over):
    c = dict(title=f"{kind} 공모 {url[-3:]}", host="○○시청", url=url, kind=kind, scope="local", deadline="2026-12-31",
             prize="상품권", topic="새 다리 이름", eligibility="누구나", word_limit=0, needs_login=False, needs_signup=False,
             needs_identity=False, needs_captcha=False, needs_payment=False, needs_upload=False, ai_banned=False,
             eligible=True, fields=["name", "phone"])
    c.update(over)
    return c


FOUND = [
    contest("https://a.go.kr/001"),                                             # 이름짓기 → 응모
    contest("https://a.go.kr/002", kind="story", topic="가족과 함께한 순간", fields=["name", "phone", "address"]),
    contest("https://a.go.kr/003", ai_banned=True),                             # AI 금지 → 건너뜀 (1.08: 사연·수기도)
    contest("https://a.go.kr/004", kind="simple", fields=["name", "email"]),   # 이메일 없음 → 건너뜀
    contest("https://a.go.kr/005", needs_payment=True),
    contest("https://a.go.kr/006", deadline="2026-12-01"),                      # 마감 지남
    contest("https://a.go.kr/007", needs_identity=True),                        # 본인 인증 → 직접 해야 함
    contest("https://a.go.kr/008", kind="other"),                               # 작품 필요
    contest("not-a-url"),
]


class Worker:
    """가짜 에고라이트 작업자: 찾기 → FOUND, 응모 → applied (화면 사진도 저장)."""

    def __init__(self, found=FOUND, result="applied"):
        self.found, self.result, self.calls = found, result, []

    def __call__(self, system, user, schema, timeout):
        self.calls.append((system, user, schema))
        if schema is ct.CONTEST_SCHEMA:
            return {"contests": self.found}
        shot = system.split("이 파일에 저장합니다: ")[1].split("\n")[0]
        open(shot, "wb").write(b"\x89PNG fake")
        return {"status": self.result, "reason": "제출 완료", "confirmation": "접수번호 12", "screenshot": True}


def writer(conn):
    def call(system, user, schema):
        if "사연·수기를 씁니다" in system:
            eid = conn.execute("SELECT id FROM experiences ORDER BY id LIMIT 1").fetchone()[0]
            return json.dumps({"experience_id": eid, "entry": "주말에 첫째가 편집 화면을 봤습니다.", "reason": "가족"})
        return json.dumps({"experience_id": 0, "entry": "푸른물결다리", "reason": "강"})
    return call


def setup(conn):
    for k, v in {"name": "김라디오", "phone": "010-1111-2222", "address": "서울시 어딘가"}.items():
        db.set_setting(conn, f"contest.me.{k}", v)
    make_experience(conn)


def test_monday_once_a_week_after_set_hour(conn):
    launched = []
    launch = lambda args: launched.append(args) or "contests_x.log"   # noqa: E731
    assert not ct.tick(conn, datetime(2026, 12, 14, 9, 0), launch)              # 월요일 10시 전
    assert ct.tick(conn, MON_11, launch) and launched == [["run"]]
    assert not ct.tick(conn, datetime(2026, 12, 14, 15, 0), launch)             # 같은 주 두 번 안 함
    assert not ct.tick(conn, datetime(2026, 12, 15, 11, 0), launch)             # 화요일도 (이미 했음)
    assert ct.tick(conn, datetime(2026, 12, 23, 8, 0), launch)                  # 1.08: 월요일에 꺼져 있었으면 수요일 켤 때
    assert ct.tick(conn, datetime(2026, 12, 28, 10, 5), launch)                 # 다음 주 월요일
    db.set_setting(conn, "contest.enabled", "0")
    assert not ct.tick(conn, datetime(2027, 1, 4, 11, 0), launch)


def test_run_finds_screens_writes_and_applies(conn, data_dir):
    setup(conn)
    w = Worker()
    out = ct.run(conn, MON_11, ask=w, call=writer(conn), ego="ego-browser")
    by = {r["url"][-3:]: r for r in conn.execute("SELECT * FROM contests")}
    assert out["found"] == 8 and "-url" not in by
    assert by["001"]["status"] == "applied" and by["001"]["entry"] == "푸른물결다리" and by["001"]["evidence"]
    assert by["002"]["status"] == "applied" and by["002"]["experience_id"]                 # 사연은 실제 경험으로
    assert "AI 생성물 금지" in by["003"]["reason"] and by["003"]["status"] == "skipped"
    assert ct.screen(by["002"], {"name": "a", "phone": "b", "address": "c"}, MON_11, True) == ""
    assert "AI 생성물 금지" in ct.screen({**dict(by["002"]), "rules": json.dumps({"ai_banned": True})}, {"name": "a", "phone": "b", "address": "c"}, MON_11, True)
    assert "칸 이름: 내용" in ct.apply_prompt(by["001"], "다리 이름: 푸른물결다리\n뜻: 강", {}, ct.folder() / "x.png")[0]
    assert "이메일" in by["004"]["reason"] and "결제" in by["005"]["reason"] and "마감" in by["006"]["reason"]
    assert by["007"]["status"] == "needs_user" and "본인 인증" in by["007"]["reason"]
    assert "작품" in by["008"]["reason"]
    search_system = w.calls[0][0]
    assert "ego-browser skill" in search_system and "제출하지 않습니다" in search_system
    apply_system, apply_user = w.calls[1][0], w.calls[1][1]
    assert "선택' 동의는 체크하지 않습니다" in apply_system and "010-1111-2222" in apply_user   # 내 정보는 작업자에게만
    logs = " ".join(m for (m,) in conn.execute("SELECT message FROM events"))
    assert "010-1111-2222" not in logs and "김라디오" not in logs                          # 기록에는 남기지 않음

    w2 = Worker()
    out = ct.run(conn, MON_11, ask=w2, call=writer(conn), ego="ego-browser")                # 다시 돌아도
    assert out["found"] == 0 and len(w2.calls) == 1                                         # 같은 것을 또 응모하지 않음


def test_story_without_matching_real_experience_is_not_sent(conn, data_dir):
    setup(conn)
    conn.execute("UPDATE experiences SET user_confirmed = 0")
    conn.commit()
    ct.run(conn, MON_11, ask=Worker([FOUND[1]]), call=writer(conn), ego="ego-browser")
    row = conn.execute("SELECT * FROM contests").fetchone()
    assert row["status"] == "skipped" and "실제 경험" in row["reason"] and not row["entry"]

    make_experience(conn)
    conn.execute("UPDATE contests SET status = 'found'")
    conn.commit()
    made_up = lambda s, u, sc: json.dumps({"experience_id": 999, "entry": "지어낸 사연", "reason": ""})   # noqa: E731
    ct.run(conn, MON_11, ask=Worker([]), call=made_up, ego="ego-browser")
    row = conn.execute("SELECT * FROM contests").fetchone()
    assert row["status"] == "skipped" and not row["entry"]                                  # 없는 경험 번호면 보내지 않음


def test_weekly_limit_and_no_ego(conn, data_dir):
    setup(conn)
    db.set_setting(conn, "contest.max_per_week", "1")
    many = [contest(f"https://b.go.kr/{n:03d}") for n in range(3)]
    out = ct.run(conn, MON_11, ask=Worker(many), call=writer(conn), ego="ego-browser")
    assert out["applied"] == 1 and conn.execute("SELECT COUNT(*) FROM contests WHERE status = 'found'").fetchone()[0] == 2
    assert ct.run(conn, MON_11, ego=None, ask=Worker())["error"] == "ego-browser 없음" if not ct.find_ego() else True


def test_needs_user_from_worker_and_retry(conn, data_dir, client):
    setup(conn)
    ct.run(conn, MON_11, ask=Worker([FOUND[0]], result="needs_user"), call=writer(conn), ego="ego-browser")
    row = conn.execute("SELECT * FROM contests").fetchone()
    assert row["status"] == "needs_user"
    token = csrf(client, "/contests")
    client.post(f"/contests/{row['id']}/retry", data={"csrf_token": token})
    assert conn.execute("SELECT status FROM contests").fetchone()[0] == "found"


def test_contests_page_and_settings(client, conn, data_dir):
    page = client.get("/contests").get_data(as_text=True)
    assert "공모전·이벤트 자동 응모" in page and "에고라이트" in page and 'href="/contests"' in page
    token = csrf(client, "/contests")
    client.post("/contests/settings", data={"csrf_token": token, "enabled": "1", "hour": "9", "max_per_week": "5",
                                            "scope_public": "1", "scope_sites": "1", "ego_path": "",
                                            "name": "김라디오", "phone": "010-1111-2222", "email": "", "address": "",
                                            "birth": "", "gender": ""})
    assert ct.get(conn, "contest.hour") == "9" and ct.get(conn, "contest.scopes") == "public,sites"
    assert ct.me(conn)["phone"] == "010-1111-2222"
    assert "010-1111-2222" not in " ".join(m for (m,) in conn.execute("SELECT message FROM events"))
    setup(conn)
    ct.run(conn, MON_11, ask=Worker([FOUND[0]]), call=writer(conn), ego="ego-browser")
    page = client.get("/contests").get_data(as_text=True)
    assert "응모함 1" in page and "푸른물결다리" in page and "/contests/shot/contest_" in page
    name = conn.execute("SELECT evidence FROM contests").fetchone()[0]
    assert client.get(f"/contests/shot/{name}").status_code == 200
    assert client.get("/contests/shot/..%2Fsecret.png").status_code == 404


def test_workers_may_run_only_ego_browser(monkeypatch):
    from radio_helper.quizbot import claude_cli, codex_cli

    seen = {}

    def fake_run(cmd, stdin="", timeout=0, cwd=None):
        seen["cmd"] = cmd
        out = json.dumps({"type": "result", "subtype": "success", "result": "{}", "structured_output": {"contests": []}})
        return SimpleNamespace(stdout=out, stderr="", returncode=0)
    monkeypatch.setattr(claude_cli, "_run", fake_run)
    claude_cli.run("s", "u", schema=ct.CONTEST_SCHEMA, tools=("Bash",), exe=["claude"],
                   allow=("Bash(ego-browser:*)",))
    cmd = seen["cmd"]
    assert cmd[cmd.index("--tools") + 1] == "Bash" and cmd[cmd.index("--allowedTools") + 1] == "Bash(ego-browser:*)"

    def codex_runner(cmd, prompt, timeout, work):
        seen["codex"], seen["prompt"] = cmd, prompt
        open(cmd[cmd.index("-o") + 1], "w").write("{}")
        return SimpleNamespace(stdout="", stderr="", returncode=0)
    codex_cli.run("s", "u", exe=["codex"], runner=codex_runner, commands="ego-browser")
    assert "workspace-write" in seen["codex"] and "sandbox_workspace_write.network_access=true" in seen["codex"]
    assert "`ego-browser` 로 시작하는 것만" in seen["prompt"]
    codex_cli.run("s", "u", exe=["codex"], runner=codex_runner)
    assert "read-only" in seen["codex"]                                                     # 평소 분석은 그대로


def test_worker_allows_bare_command_name_and_puts_its_folder_on_path(conn, monkeypatch, tmp_path):
    """1.08: 작업자는 'ego-browser …' 라고 치므로 허용 규칙도 그 이름 (전체 경로면 모두 막힘)."""
    from radio_helper.quizbot import claude_cli

    monkeypatch.setattr(claude_cli, "find_claude", lambda: ["claude"])
    seen = {}
    monkeypatch.setattr(claude_cli, "run", lambda *a, **kw: seen.update(kw) or {"data": {"contests": []}})
    db.set_setting(conn, "quizbot.billing", "subscription")
    exe = str(tmp_path / "bin" / "ego-browser.cmd")
    ask, who = ct.worker(conn, exe)
    ask("s", "u", ct.CONTEST_SCHEMA, 10)
    assert who == "Claude Code" and seen["allow"] == ("Bash(ego-browser:*)",) and seen["tools"] == ("Bash",)
    import os
    assert os.environ["PATH"].startswith(str(tmp_path / "bin") + os.pathsep)
    assert "중괄호 { }" in ct.ego_rules("ego-browser")


def test_progress_is_shown_while_running_and_errors_reach_the_screen(client, conn, data_dir, monkeypatch):
    """1.09 사용자: '눌러도 반응이 없으니 답답' — 단계별 진행·오류를 화면에."""
    setup(conn)
    ct.run(conn, MON_11, ask=Worker([FOUND[0]]), call=writer(conn), ego="ego-browser")
    st = ct.progress_view(conn)
    assert st["done"] and st["text"].startswith("끝: 새로 찾음 1") and not st["alive"]
    page = client.get("/contests").get_data(as_text=True)
    assert "끝: 새로 찾음 1" in page and "http-equiv=\"refresh\"" not in page

    ct.progress(conn, "[가] 에고라이트로 응모하는 중")                      # 이 프로세스가 살아 있으므로 '돌아가는 중'
    st = ct.progress_view(conn)
    assert st["alive"] and st["minutes"] == 0
    page = client.get("/contests").get_data(as_text=True)
    assert "돌아가는 중" in page and 'http-equiv="refresh" content="15"' in page and "응모하는 중" in page
    from radio_helper.quizbot import claude_cli
    monkeypatch.setattr(claude_cli, "find_claude", lambda: ["claude"])
    monkeypatch.setattr(ct, "find_ego", lambda saved="": "ego-browser")
    r = client.post("/contests/run", data={"csrf_token": csrf(client, "/contests")}, follow_redirects=True)
    assert "이미 찾기·응모가 돌고 있습니다" in r.get_data(as_text=True)

    db.set_setting(conn, ct.PROGRESS_KEY, json.dumps({"at": "2026-12-14 10:00:00", "text": "찾는 중", "pid": 999999999, "done": False}))
    page = client.get("/contests").get_data(as_text=True)
    assert "끝나지 않은 채 사라졌습니다" in page                                # 프로세스가 없음

    monkeypatch.setattr(claude_cli, "find_claude", lambda: None)
    from radio_helper.quizbot import codex_cli
    monkeypatch.setattr(codex_cli, "find_codex", lambda: None)
    r = client.post("/contests/run", data={"csrf_token": csrf(client, "/contests")}, follow_redirects=True)
    assert "AI 작업자가 없습니다" in r.get_data(as_text=True)                  # 누르자마자 알림 (뒤에서 죽지 않게)
    with __import__("pytest").raises(ct.ContestError):
        monkeypatch.setattr(ct, "run", lambda c: (_ for _ in ()).throw(ct.ContestError("작업자 없음")))
        ct.main(["run"])
    assert ct.progress_view(conn)["text"] == "못 함: 작업자 없음"


def test_worker_transcript_is_recorded_without_personal_values(monkeypatch, data_dir, capsys, client):
    """1.10 사용자 '수집이 하나도 안 되는데': 작업자가 친 명령·받은 답·막힌 것을 기록 파일에 남기고 화면에서 본다 (내 정보 값은 지움)."""
    from radio_helper.quizbot import claude_cli

    events = [
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ego-browser skill"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": "사용법 …", "is_error": False}]}},
        {"type": "assistant", "message": {"content": [{"type": "tool_use", "name": "Bash", "input": {"command": "ego-browser nodejs <<'EOF'\nx\nEOF"}}]}},
        {"type": "user", "message": {"content": [{"type": "tool_result", "content": [{"type": "text", "text": "Error: not onboarded 010-1111-2222"}], "is_error": True}]}},
        {"type": "system", "subtype": "permission_denied", "decision_reason": "Contains brace with quote character"},
        {"type": "assistant", "message": {"content": [{"type": "text", "text": "사이트가 열리지 않아 그만둡니다."}]}},
        {"type": "result", "subtype": "success", "result": "{}", "structured_output": {"contests": []}},
    ]
    monkeypatch.setattr(claude_cli, "_run", lambda cmd, stdin="", timeout=0, cwd=None: SimpleNamespace(
        stdout="\n".join(json.dumps(e, ensure_ascii=False) for e in events), stderr="", returncode=0))
    done = claude_cli.run("s", "u", schema=ct.CONTEST_SCHEMA, tools=("Bash",), exe=["claude"], allow=("Bash(ego-browser:*)",))
    assert done["steps"][0] == "▶ Bash: ego-browser skill" and done["steps"][1] == "◀ 사용법 …"
    assert done["steps"][3].startswith("✖ Error: not onboarded") and done["steps"][4].startswith("✖ 막힘: Contains brace")
    assert done["steps"][5].startswith("💬 사이트가")
    ct._mine_cache.update({"phone": "010-1111-2222"})
    assert ct.record(done) == {"contests": []}
    text = (ct.folder() / ct.WORKER_LOG).read_text(encoding="utf-8")
    assert "ego-browser skill" in text and "010-1111-2222" not in text and "■■■" in text
    assert "작업자 기록" in capsys.readouterr().out
    page = client.get("/contests").get_data(as_text=True)
    assert "작업자 기록" in page and "not onboarded" in page
    ct._mine_cache.clear()
