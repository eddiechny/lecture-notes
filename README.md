# Lecture Notes

Drop a recorded lecture video onto the window and it runs the whole pipeline on a Windows laptop:
**video → mp3 → local GPU transcription → AI summary → Notion page**, organized by subject.

- Local speech-to-text on an Intel GPU (no cloud transcription)
- Per-subject settings: source folder, Notion page, language, course context and common mis-hearing fixes
- Summaries follow a style example (`prompts/example.summary.md`) and are uploaded to Notion automatically
- Small Tkinter GUI plus a CLI; job queue with progress and retry
- 61 unit tests (`python -m unittest discover -s tests`)

Setup: run `setup.cmd`, then put `NOTION_TOKEN` in a `.env` file. The rest of this README is in Korean.

---

# 강의 노트

강의 영상을 창에 끌어다 놓으면 mp3 변환 → GPU 전사 → 요약 → 노션 업로드까지 자동으로 합니다. Alt는 필요 없습니다.
갤럭시북(Windows, Intel GPU) 전용입니다.

## 설치

`setup.cmd`를 실행합니다. 파이썬 환경을 만들고, 전사 모델(약 790MB)을 받고, 바탕화면에 `강의 노트` 바로가기를 만듭니다.
ffmpeg, Codex CLI, Claude CLI는 이미 설치돼 있어야 합니다.

## 노션 연결 (처음 한 번)

1. [노션 통합 페이지](https://www.notion.so/profile/integrations)에서 새 내부 통합을 만들고 토큰을 복사합니다.
2. 노션의 `강의` 페이지 오른쪽 위 `···` → 연결 → 방금 만든 통합을 추가합니다. 하위 과목 페이지에도 함께 적용됩니다.
3. 앱의 `설정`에 토큰을 넣고 `연결 확인` 후 저장합니다. 토큰은 git에 올라가지 않는 `.env`에만 저장됩니다.

## 쓰는 법

- 과목을 고르고 파일을 끌어다 놓습니다. 과목 폴더 안의 파일이면 과목은 자동으로 정해집니다.
- 노션 페이지 제목은 파일 이름 그대로입니다. 노션에 같은 제목이 있으면 건드리지 않습니다.
- 실패한 단계는 `다시 시도`로 그 단계부터 이어갑니다. `요약부터 다시`는 새 요약으로 노션 페이지를 바꿉니다.
- `과목의 mp4 폴더 자동 감지`를 켜면, 켠 뒤에 각 과목의 `mp4` 폴더에 새로 들어온 영상만 자동으로 처리합니다.
- 과목 추가, 자주 틀리는 말 교정 목록은 `과목 관리`에서 고칩니다.

## 파일 위치

| 무엇 | 어디 |
|---|---|
| 원본 영상 | `<과목 폴더>/mp4` |
| 음성 | `<과목 폴더>/mp3` |
| 전사본·요약·노션 원고 | `data/lectures/<과목>/<강의>/` |

과목 폴더의 하위 폴더에 이미 있는 파일은 옮기지 않고, 같은 이름의 다른 파일을 덮어쓰지 않습니다.

## 요약 엔진

Codex(`gpt-6.1-sol`, medium)를 먼저 쓰고, 실패하거나 한도가 소진되면 Claude CLI로 넘어갑니다.
`설정`에 Claude API 키를 넣은 경우에만, 둘 다 실패했을 때 키를 씁니다(요금 발생).

## 시험

```bash
.venv/Scripts/python.exe -m unittest tests.test_core tests.test_notion
```

창 없이 돌리기: `python -m app.cli <과목> <파일...>`
