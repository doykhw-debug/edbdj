# 인수 문서 — 지금 상태와 남은 일 (2026-12-12, 1.10 기준)

## 무엇을 하는 프로그램인가
윈도우 PC 에서 도는 Flask 관리 화면(127.0.0.1:5000) + 듣기 실행기(quizbot). 라디오 앱 소리를 받아쓰고(faster-whisper, RTX 5070 Ti),
퀴즈 정답·사연·신청곡을 채팅 앱(SBS 고릴라 · MBC mini · KBS 콩 · CBS 레인보우)으로 보내고, 코너 게시판에 사연을 올린다.
목표는 "100% 자동화". 서버 모드(Oracle, radio.haetsallab.com)는 관리 화면만.

## 판별 흐름 (최근)
| 판 | 내용 |
|---|---|
| 0.53~0.59 | 동시 청취(최대 4채널), 앱별 소리 직접 받기(프로세스 루프백), VB-CABLE 자동 설치, CBS 레인보우, 입력 잠금·재시도 |
| 0.60 | 매일 게시판 확인(시험 모드 기본·하루 5건), 게시판 글은 긴 사연, 모니터 여러 대 클릭 |
| 0.61 | 듣는 동안 화면 꺼짐·절전 막기, 소리 끊김 원인 자료, 레인보우 소리 0 안내 |
| 0.62 | 편성표·코너 게시판 기본값(broadcast_seed.json), 코너 게시판 모으기(collect.py) |
| 0.63 | 4개 방송국 라디오 첫 화면 경로(SBS·MBC·KBS·CBS), 지금 방송 프로그램 게시판 쓰기(onair) |
| 0.64 | **내 Aside 새 탭**으로 게시판 읽기·쓰기 (확장 다리 tabbridge.py — 데이터 폴더 aside_extension 을 사용자가 한 번 로드), 모으기의 '글 하나' 주소 정리 |
| 0.65 | 'AI 글·대필 제한' 공지도 올리기 (사용자 요청, 기본 켬, 설정으로 끔) |
| 0.66 | 사연 1시간 상한 해제(0 = 제한 없음), 작업 모델 Claude Sonnet 5.5 · low |
| 0.67 | GPT (OpenAI API 키) 분석 |
| 0.68 | **ChatGPT 구독(Codex CLI 'ChatGPT 로 로그인')** 분석, Claude 가 막히면 이어서 쓸 GPT 선택 |
| 0.69 | 레인보우: 확인 창 닫기(Esc) → 입력칸 두 번 클릭 → 붙여넣기 → 전송 → 확인 창 닫기. 다른 사용자 글 주소는 열지 않고, 권한 없는 화면이면 그 코너를 닫음 |
| 0.70 | **Aside 기록 가져오기·Aside 규칙** (aside_records.py): 등록 118·결과 불명 9 → 제출 이력, 실시간은 방송 게시판 멘트 때만, 상시·이벤트 정기 자동 제외, 같은 경험은 모든 방송국·채널에서 한 번, 조건 보류. GPT 기본 모델 gpt-4.1-mini |

| 0.71 | 확장이 연결돼 있을 때만 새 탭(아니면 도우미 Edge 창) — 로그인 확인 '응답 없음' 해결. 지금 방송 게시판 쓰기 켬·기본 '방송 중이면 바로'(듣기 안 켜도, 상시·올린 게시판도 다른 날은 씀), 상태 줄(boards.onair_status) |
| 0.72 | GPT 사용량: Codex 모델 기본 gpt-6-luna(Codex 목록에 gpt-4.1-mini 없음, 예전 비움 = gpt-6.1-sol), 빠른 모드 끔·짧은 기본 지시(model_instructions_file), 오늘 사용량·실제 모델 표시(quizbot.gpt_usage) |
| 0.73 | 게시판 작업 정지(채팅만): boards.paused / set_paused (잠금 잡은 프로세스 끝냄, 탭 작업 접음), 모든 게시판 경로·관련 화면 단추가 확인. GPT 모델 목록(answerer.GPT_MODELS·CHATGPT_MODELS)+직접 입력 |
| 0.74 | 게시판은 Aside 로만: aside_cli.py (`aside repl` 스크립트로 읽기·쓰기·로그인 확인, Aside CLI 1.26 API — gstack 문서 기준), 안 되면 확장, Edge 보조 창 뺌. 채팅 입력: 붙여넣기 뒤 기다림·입력칸 읽어 확인·유니코드 직접 입력·잘림 글자 수 기억 |
| 0.75 | 사용자 PC: Aside CLI 1.26.1022.0 `%LOCALAPPDATA%\Aside\CLI\current\aside.exe` 연결 확인됨. 'tab' 고정 → 'auto' 한 번, KBS 로그인: 늦은 화면 기다림·iframe 글·첫 화면으로 다시 |
| 0.76 | **무조건 채팅** (사용자 확인: '문자로만' 판단 구간은 모두 채팅 구간, 문자로만 받는 방송 없음) — gorilla_accepted 로 막지 않음·문자 자동 전환 없앰. 게시판 요청 사연은 채팅 먼저(story_posts target chat) + 게시판 줄(target board, 같은 draft_id). runner.resend_wrong_holds + '오늘 못 보낸 것 다시 보내기' 단추 |
| 0.77 | MBC mini 'mini 메세지를 작성해주세요.' 확인 창: gorilla.close_dialog (UI 자동화 → 보라색 '확인' 단추 찾기 find_dialog_button), 닫은 뒤 _fresh_point 로 자리 다시 찾기, 등록 뒤 창이 뜨면 failed(다시 보냄). mini·레인보우 SLOW_APPS 기다림 2배 |
| 0.78 | KBS 로그인 확인·미리 로그인은 radio.kbs.co.kr (boards.LOGIN_PAGES, HOMES) — 게시판 화면(knews 등)으로는 판단이 안 됨 |
| 0.79 | 채팅 입력 차례 줄: runner.shared_input_lock 이 데이터 폴더 input_queue 의 표(시각_pid)로 먼저 온 순서대로, 최대 300초, 넘어갈 때 0.8초. 채팅창 찍기의 확인 창 클릭은 차례가 비었을 때만 |
| 0.80 | **빈 글 원인**: 맞는 경험 없음 → message "" 인데 message_checks 가 exp 있을 때만 돌아 자동 전송됨 → story.decide·runner.deliver·Gorilla.send 에서 빈 글 막음. mini: gorilla._fill_checked (두 번 클릭·2초 뒤 확인·최대 3번 다시, 사진 비교 region_changed) |
| 0.81 | 레인보우도 PASTE_CHECK_APPS (_click_twice: 레인보우 첫 클릭은 더블클릭, _went_in: 글 못 읽고 사진도 못 찍으면 보냄). 사연 내보내기: /stories/sent/export (fmt csv·txt, b=방송국), radio_helper/story_export.py, app.sent_story_rows 를 보낸 사연 목록과 같이 씀 |
| 0.82 | gorilla._enter_retry: 보내기 뒤 입력칸에 글이 남으면(_text_left: uia 값 / 초점 Edit 값 / _remember_filled 사진 비교, 모르면 False) 입력칸 클릭 → {ENTER}, 그래도 남으면 failed. 사용자 수정본(E:\라디오 0.81 ZIP) 반영: 맞는 경험 없으면 AI 작성 source ai_generated (answerer STORY_SYSTEM·runner.analyze_story·story.message_checks/decide), ZIP 의 app.py·stories.html 은 0.81 내보내기가 빠진 옛 바탕이라 해당 줄만 옮김 |
| 0.83 | 레인보우: 글이 입력칸 한 칸을 넘으면 전송 안 됨(사용자 화면 사진) → config.APP_CHAT_LIMITS rainbow 60 (chat_limit 에 반영), config.fit_text(신청곡 꼬리 → 뒤 문장부터 뺌), runner.analyze_story 가 profile["chat_limit"] 로 AI에 알림(build_story_message), 제한 넘는 글은 막지 않고 줄임, Gorilla.send 도 레인보우 긴 글을 줄여 보냄. 60은 화면 사진으로 어림한 값(한 줄 17자 안팎×4줄) |
| 0.84 | 두 번 전송 원인: find_dialog_button 이 내가 보낸 보라색 말풍선을 확인 단추로 봄 → in_white_box(흰 상자 안·창 가장자리까지 이어지지 않음)일 때만. Gorilla._verified(등록 전 입력칸 글 확인) 이면 등록 뒤 확인 창이 보여도 unknown(다시 안 보냄), 엔터 뒤 확인 창 = entered. adopt_consensus 는 답만 보냄(사유는 from_chat 기록), answerer 프롬프트에 formatted_message 에 사유 금지 |
| 0.85 | 다시 보내기 2번까지: quizzes·story_posts.send_tries (deliver 의 claim 때 +1, 3번이면 RETRY_STOP 보류·approved=0), 사용자 승인(보내기) 때 send_tries=0, 신청곡은 프로그램·날짜당 줄 3개까지. runner.SEND_RETRIES |
| 0.86 | 자리 잘못 찾음: finder.auto(듣는 중 다시 찾기)가 정해 둔 자리를 UIA·템플릿 어림으로 덮어씀 → has_saved_points 면 아무것도 안 함. Gorilla._fresh_point 는 coords/screen 이면 언제나 저장한 자리(확인 창 닫은 뒤 UIA 어림 없앰). _moved_window 는 같은 크기 창이 하나일 때만 |
| 0.87 | 전송 재점검: gorilla.known_box(앱 배치 = finder.TEMPLATES, 사용자 화면 사진 4장으로 확인) + Gorilla._known_fix — 정해 둔 자리가 배치 네모(±15px) 밖이면 네모 가운데. _read_input 은 초점이 Edit/Document 일 때만 글을 믿음(레인보우 Pane). SEND_RETRIES 5, 멈출 때 마지막 까닭. runner.consensus_fits: 보기가 있으면 채팅 공통 답이 보기 중 하나일 때만 |
| 0.88 | LDPlayer: config.LD_APPS(bandi·ytn·kfn·cpbc·febc·ifm·gugak·btn·arirang, TBS 뺌) → CHAT_APPS, `{app}.platform` pc/ldplayer, `{app}.ld_index/ld_input/ld_send/ld_chat/ld_package`. quizbot/ldplayer.py: Console(ldconsole list2·adb shell input tap/keyevent·action call.input·screencap pull), LdSender(send·chat_image·send_test), sender_for, audio_process(그 창 pid·vbox pid 아래 소리 길). appaudio.ld_process. /ldplayer 화면(사진 클릭으로 자리). lanes.MAX_LANES 10, stt_compute(7칸↑ int8_float16). config.add_ld_channels(meta.channels_088). 실제 LDPlayer 미확인 |
| 0.89 | LD_APPS 6곳(bandi·ytn·kfn·cpbc·febc·ifm), config.drop_ld_extras(meta.channels_089: 국악·BTN·아리랑 줄·칸 한 번 뺌), config.chat_only(채팅만): boards.onair_now·collect.start_pages 에서 빼고 runner.analyze_story 게시판 요청 무시 |
| 0.90 | ldplayer.LD_LAYOUTS(사용자 6창 사진으로 잰 입력·전송·채팅 비율, 9:16), layout_point/layout_box — 정한 자리가 없을 때. match_instance(TITLE_HINTS, 창 이름으로 창 번호, 하나일 때만) — LdSender._ready·appaudio.ld_process·설정 화면. find_console 이 C:/D:/E:\LDPlayer·Program Files 아래 */ldconsole.exe·dnconsole.exe 도 찾음 |
| 0.91 | 첫 화면 30초 시간 초과(사용자 화면): app.home 의 lanes.devices()(PyAudio) → lanes.devices_cached(뒤 스레드, 3초만 기다림, 5분 캐시). __main__.self_check 시간 초과 때 dump_hang(faulthandler, logs/hang_*.txt) + 2분 더 기다림. 실제 원인은 hang 파일로 확인 필요 |
| 0.92 | radio_helper/cleanup.py: logs/ 3일 지난 파일 지움(server.log·server_crash.log 는 5MB 넘으면 뒤 1MB), evidence 표·사진 3일 지난 것 지움. __main__.watch_runner 에서 cleanup.tick (6시간마다, cleanup.last). 일수는 설정 cleanup.keep_days |
| 0.93 | 사용자 0xc000012d(가상 메모리 부족). quizbot __main__ --lane choices 2~4 → EXTRA_LANES(2~10) (5~10 칸이 바로 꺼졌음). quizbot/stt_server.py 공용 받아쓰기(ThreadingHTTPServer 127.0.0.1, WhisperModel num_workers, data/stt_server.json, 잠금 stt_server.lock, 15분 무요청 종료) + RemoteModel; runner.shared_model, lanes.shared_stt(3칸↑)/stt_workers, WhisperTranscriber(engine=). runner.uses_adb: LDPlayer 전송·채팅찍기는 input_turn 없이. lanes.ensure 한 번에 한 칸·free_commit_mb<2000 이면 안 띄움. __main__.quiet_error_boxes(SetErrorMode). ldplayer adb timeout 10 |
| 0.94 | KBS 클래식FM: 기본 channels 에 추가, config.add_classic(meta.channels_094 — KBS 1라디오 다음 줄에 한 번), stt 힌트 클래식FM |
| 0.95 | VBoxManage.exe 0xc0000142: ldplayer.Console — 같은 폴더 adb.exe 가 있으면 serial(ldconsole adb get-serialno, 1시간 기억)로 tap/keyevent/exec-out screencap 을 바로(direct), 실패하면 ldconsole. list2 는 10초 캐시(_cache, 프로세스 안 공용) |
| 0.96 | iFM 입력칸에 글만 남고 전송 안 됨(사용자 사진, 원인 미확정): CLEAR_KEYS 400, Console.screen_size(wm size, override 우선)·keyboard_shown(dumpsys input_method) — 사진 못 찍으면 wm size 로 자리 계산(list2 크기 안 씀), 자판 떠 있으면 BACK 후 전송, 확인 못 한 전송은 unknown, 결과에 단계 trace |
| 0.97 | PC 켤 때 VBoxManage 0xc0000142: Console.call 이 PC 켠 뒤 BOOT_WAIT(180초)는 ldconsole 안 부름(uptime_seconds=GetTickCount64, LdError '기다리는 중'), one_at_a_time(data/ldconsole.lock, msvcrt.locking·flock, 30초 넘으면 그냥 실행)으로 프로그램 간 하나씩, serial 실패는 1분만 기억(켠 직후는 기억 안 함). 실제 PC 미확인 |
| 0.98 | 사용자 PC: LDPlayer 화면 사진·wm size 모두 실패(= adb 연결 안 됨, ADB 디버깅 꺼짐 추정) → KFN '자리를 정하지 않았습니다'. Console.ld(ld.exe -s 번호 …) 를 direct adb 다음 대체로(tap·keys·shell·screenshot: stdout PNG 또는 /sdcard/Pictures→내 문서\\XuanZhi9\\Pictures), Console.check + POST /ldplayer/<app>/check(inspect/ld_check_<app>.json, 표), 크기 모르면 list2 크기 세로로, 크기도 없으면 ADB_HINT 오류, data-busy 단추, LOCK_WAIT 15. ld.exe 문법·공유 폴더 경로 실제 PC 미확인 |
| 0.99 | 사용자가 6창 모두 ADB 디버깅 '로컬 연결'로 켜고 adb 응답 확인함. ldplayer.html 전송 테스트 단추가 cfg.input/send 있을 때만 눌리던 것 → LD_LAYOUTS 앱이면 눌림(known) |
| 1.00 | POST /ldplayer/check-all(LDPlayer 앱마다 Console.check, inspect/ld_check_all.json, 저장 폼 밖 패널). 사용자 'PC 다운': crashcheck.py — wevtutil qe(System: WER-SystemErrorReporting 1001·Kernel-Power 41(BugcheckCode)·WHEA-Logger·Display 4101·nvlddmkm·Resource-Exhaustion-Detector 2004 / Application: Application Error 1000·Hang 1002, /f:RenderedXml) + GlobalMemoryStatusEx + C 드라이브 + tasklist 묶음 → verdicts(쉬운 말), /pc-check(inspect/pc_check.json). 실제 PC 기록 미확인 |
| 1.01 | 사용자 요청: 창 닫힘 실패는 20분까지 — runner.NOT_PRESSED·not_pressed(마지막 실패 문구) 이면 한도 WAIT_RETRIES(20), 아니면 SEND_RETRIES(5). 'ADB 오류 창 먹통': Console.direct 를 one_at_a_time 잠금 안에서, 잇달아 ADB_FAILS(3) 실패 시 ADB_PAUSE(120초) 쉼(_cache adb_fail), power.quiet_error_boxes 를 quizbot main 에서도, check(other_adb=문자용 find_adb) 에 'adb 판' 비교 단계. 오류 창 정체는 실제 PC 미확인 |
| 1.02 | 사용자 사진: adb.exe 0xc000012d(STATUS_COMMITMENT_LIMIT, 가상 메모리 부족) 계속 → Console._run 이 free_commit_mb < LOW_COMMIT_MB(1000) 이면 띄우지 않고 LdError(MEMORY_HINT: LDPlayer 창 메모리 1GB·페이징 파일·칸 수), check 에 '메모리 여유' 단계. 근본 해결은 사용자 PC 설정 |
| 1.03 | 사용자가 6창 좌표(540×960, uiautomator bounds·resource-id)를 JSON 으로 보냄 → LD_LAYOUTS 를 그 값의 비율로(차이 ≤3px), ids·prepare(반디 tap when center_play_pause_button / KFN·FEBC swipe when check_paly·v_play2) 추가. LdSender._find_by_id: Console.ui_dump(uiautomator dump → cat) + find_ids, 못 찾으면 prepare 한 번 뒤 다시, 직접 정한 자리가 있으면 안 함. 재생 버튼은 안 누름. 실제 PC 미확인 |
| 1.04 | 사용자 모두 연결 점검 0/6: 4곳은 adb·wm size·화면 사진 됨, ld.exe 'not found emulator!' 만 실패 / cpbc·극동 창 꺼짐. check: 창 켜짐 단계(꺼지면 바로 멈춤), ld.exe 단계는 adb 되면 ok. Console._run(strict=True) — direct adb·ld.exe 는 끝 번호≠0 또는 'not found' 면 LdError (예전엔 실패를 성공으로 봐 ldconsole 로 안 넘어감). ld.exe 가 왜 'not found emulator' 인지는 모름 |
| 1.05 | 사용자 요청 Claude 모델 고르기: answerer.CLAUDE_MODELS(haiku-5-5·sonnet-5-5 기본·opus-5-5·fable-5-1) + 직접 입력, /quizbot/settings 의 claude_model → quizbot.model (일반 설정 목록에서는 뺌). claude_request_options: fallbacks "default" 는 FALLBACK_MODELS 만, claude_search_tool: web_search_20260209 는 NEW_SEARCH_MODELS 만 (Haiku 5.5 등은 20250305) |
| 1.06 | 사용자 'api 아닌 pc 구독제에서 똑같이': Claude 모델 select 를 quizbot.html 구독 칸(billing_fallback 위)으로 옮김. 구독 경로(cli.run model=self.model)는 1.05 에서도 적용됐음 — 시험 추가 |
| 1.07 | 공모전 자동 응모(사용자 결정: 완전 자동 제출 · 개인정보 6종 · 사연은 실제 경험만 · 이름짓기/간단 참여 AI · 범위 4종): contests.py + contests 표 + /contests. 매주 월요일 contest.hour 이후 tick → launch `python -m radio_helper.contests run`. 작업자 worker(): Claude 구독→claude_cli.run(tools Bash, allow 'Bash(ego-browser:*)'), ChatGPT→codex_cli.run(commands='ego-browser' → workspace-write+network). 찾기(CONTEST_SCHEMA)→screen(마감·결제·첨부·자격·AI금지·빈 내 정보·경험)→본인인증/가입은 needs_user→write_entry(answerer._call, 사연은 user_confirmed 경험 id 검증)→apply(APPLY_SCHEMA, 화면 사진 data/contests/contest_N.png). 내 정보 contest.me.* 는 기록에 안 남김. ego lite 실제 동작(ego-browser skill 명령) 미확인 |
| 1.08 | 사용자 PC pip `assert os.path.exists(pyc_path)`(백신+pyc 알려진 버그) → setup_packages PIP_FLAGS --no-compile, heal_pywin32(.pth 있고 bootstrap 없음 → 삭제+force-reinstall), missing(load=import_module)+reinstall_broken; repair.start_pip·bat 에도 --no-compile. 공모전 E2E 를 이 환경의 실제 Claude Code + 가짜 ego-browser(scratch) 로 돌림: worker allow 'Bash(ego-browser:*)' bare 이름 + PATH, 중괄호 금지 지시(Claude Code 'expansion obfuscation' 차단), eligible 모르면 true, 응모 글은 '칸 이름: 내용' 줄로 모든 칸, due()는 월요일 놓치면 그 주 처음 켤 때, ai_banned 는 모든 kind. 실제 ego lite 미확인 |
| 1.09 | 사용자 '눌러도 반응 없음': contests.progress()/progress_view()(contest.progress JSON {at,text,pid,done}, pid_alive 로 alive), run() 단계마다 progress, main() 예외도 progress+log, /contests 에 progress·log_tail·worker_ok, 돌면 meta refresh 15초, /contests/run 은 작업자 없음·이미 도는 중이면 flash |
| 1.10 | 사용자 PC: 10초 만에 찾음 0 (원인 미확인 — 작업자 기록 없었음). claude_cli.run/codex_cli.run 이 steps(▶ tool_use 명령·◀ tool_result·✖ is_error/permission_denied·💬 text)를 돌려주고, contests.record() 가 data/contests/worker.txt(60KB 유지)+stdout 에 남김(내 정보 값 ■■■). /contests 에 worker_log details(0건이면 open). 다음: 사용자 작업자 기록 보고 ego-browser 실제 문법·오류 대응 |

## Aside 규칙 요약 (사용자가 Aside 작업지침으로 정함 — 코드에 반영됨, 설정 boards.aside_rules)
- 정본 파일: 사용자 PC artifacts 폴더의 `나머지게시판_이어쓰기.json`·`실제등록_증빙.json`·`제출결과_미확인_보류.json`(+ `현재2804항목_참여유형_운영대상.csv`).
  **사용자 사연 본문이 들어 있으므로 저장소에 넣지 않는다.** 앱이 켜질 때 기본 폴더에서 저절로 가져옴(정본이 바뀌었을 때만).
- 코너 칼럼 `run_class`(mention/standing/alias) · `hold_state`(posted/unknown/hold) · `hold_reason`. `aside_records.block_reason(conn, corner, trigger)` 가 판단.
- 지금 방송: `boards.onair_mode` 기본 live(0.71, 사용자가 '지금 방송 프로그램에 사연을 쓰지 않음'을 문제로 봄) — 편성표의 지금 프로그램에 하루 한 번.
  mention 을 고르면 0.70 처럼 transcripts(최근 10분)의 `aside_records.board_mention` 이 있어야 하고 공지에 accepting=yes 가 있어야 올림.
- 공지 정리(NOTICE_SCHEMA)에 `entry`(write/comment/external)·`limit_unit`(chars/bytes) 추가.

## 사용자 PC 에서 아직 확인 못 한 것 (다음에 확인받을 것)
0. **0.74·0.75**: Aside CLI 는 윈도우에서 연결 확인됨(1.26.1022.0, SBS·MBC·CBS 로그인됨 판정). 남은 것: KBS 로그인 판정,
   CLI 로 실제 게시판 글 입력(시험 모드)·등록이 되는지 (가짜 CLI+크로미움으로만 끝까지 확인함).
   mini·레인보우 채팅: 입력칸 글자를 UI 자동화로 읽을 수 있는지(못 읽으면 예전처럼 확인 없이 보냄).
0. **0.72**: 설정 화면 '오늘 GPT 사용량'에 찍히는 실제 모델·토큰 (gpt-6-luna 가 이 ChatGPT 계정에서 되는지, 줄었는지).
   Codex 옵션(features.fast_mode·include_*·model_instructions_file)은 codex-cli 0.164 가 받는 것만 확인함 — 실제 응답 품질 미확인.
0. **0.71**: 확장 연결(마지막 신호 시각), 연결 전 Edge 창 로그인 확인, '지금 방송 게시판 쓰기' 상태 줄이 실제로 쓰기까지 가는지.
   코너 프로그램 이름이 'KBS 프로그램 3' 처럼 모으기에서 이름을 못 찾은 게시판은 편성표 이름과 맞지 않아 지금 방송 게시판으로 못 찾음 (화면 사진 기준).
0. **0.70 Aside 기록 가져오기**: 관리 화면을 켠 뒤 코너 화면 'Aside 기록·규칙'의 '마지막 가져오기' 숫자 (등록함 118 · 결과 불명 9 · 보류 89 근처,
   '앱에 없는 경험 번호'가 0 인지). 방송 중 게시판 멘트로 실제로 게시판 쓰기가 뜨는지 (받아쓰기 품질에 달림).
   GPT 기본 모델 gpt-4.1-mini 는 API 키 연결일 때만 쓰임 — 실제 호출 미확인.
1. **0.68 ChatGPT 구독**: `npm install -g @openai/codex` → 설정 'ChatGPT 로그인' → '연결 확인' → 실제 분석 한 번.
   codex-cli 0.163 의 옵션은 확인했지만(`codex [--search] exec --skip-git-repo-check --ephemeral --sandbox read-only --json -o … --output-schema …`)
   실제 답 받기·`--output-schema` 가 우리 스키마(strict 변환)를 받는지는 미확인.
2. **0.64 Aside 확장 다리**: 확장 로드 → '확장 연결됨' → 로그인 상태 확인 → 시험 입력 증거 → 시험 끄고 실제 등록 1건.
   진짜 Chromium + 가짜 게시판으로는 끝까지 확인함(`RADIO_HELPER_E2E=1 pytest tests/test_bridge_e2e.py`).
3. **0.63 방송국 라디오 화면 모으기**: 실제 사이트에서 프로그램·게시판이 제대로 모이는지(KBS 탭이 그림 글자, MBC 펼침 목록).
4. **0.61 화면 꺼짐 막기**로 '20분 뒤 모든 라디오 끊김'이 사라졌는지, 레인보우 소리 0 (출력 장치·재생 여부).
5. 매일 게시판 확인은 **시험 모드**로 켜져 있음 → 증거 사진 확인 뒤 사용자가 '시험'을 꺼야 실제 등록.

## 남은 일
- 레인보우 0.69 전송 순서를 실제 PC 에서 확인 (Esc 가 확인 창을 닫는지 — 안 닫히면 [확인] 자리를 템플릿에 더함).
- 비공개 저장소 `haetsal-radio` 로 옮겨 푸시 — 사용자가 저장소를 만들면 (아직 없음, 이 세션에서 접근 가능한 저장소는 edbdj 하나).
- KBS 코너 게시판 기본값: 개발 환경에서 kbs.co.kr 이 막혀 넣지 못함 → PC 의 '코너 게시판 모으기'가 채움.
- KBS 1라디오 편성표: 확인된 시간대가 적어 기본값에서 뺌 → 웹 검색 새로고침에 맡김.

## 주요 파일
- `radio_helper/quizbot/answerer.py` — Claude(API·구독)·GPT(API)·ChatGPT 구독(CodexAnswerer) 분석기, `make(conn)` 이 설정대로 고름
- `radio_helper/quizbot/claude_cli.py` · `codex_cli.py` — 구독 프로그램 실행 (로그인 정보는 다루지 않음)
- `radio_helper/boards.py` — 코너 게시판 공지 읽기·판단·입력·등록, 매일 확인·지금 방송·로그인
- `radio_helper/aside_records.py` — Aside 기록 가져오기·Aside 규칙(block_reason·board_mention)
- `radio_helper/aside_cli.py` — Aside CLI(aside repl)로 게시판 읽기·쓰기·로그인 확인 (0.74, 기본)
- `radio_helper/tabbridge.py` · `aside.py` — 내 Aside 새 탭 확장 다리 · Aside 찾기
- `tests/e2e/fake_aside.js` — 시험용 가짜 aside CLI (Node+Playwright, `RADIO_HELPER_E2E=1 NODE_PATH=$(npm root -g) pytest tests/test_aside_cli.py`)
- `radio_helper/collect.py` · `broadcast_seed.py/.json` — 게시판 모으기 · 기본 편성표·게시판
- `radio_helper/quizbot/runner.py` · `lanes.py` · `appaudio.py` · `power.py` · `clues.py` — 듣기·동시 청취·앱 소리·절전 막기·끊김 원인
