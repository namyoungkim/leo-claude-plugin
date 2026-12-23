# Mistakes Log

### [2026-02-07] main 브랜치 직접 커밋 후 브랜치 이동
- **scope**: universal
- **project**: leo-claude-plugin
- **situation**: /reflect 결과를 적용하면서 4개 파일을 수정하고 커밋할 때 브랜치 생성을 깜빡함
- **cause**: 작업 흐름에 집중하다 보니 현재 브랜치 확인을 놓침
- **lesson**:
  - ALWAYS: 첫 커밋 전 `git branch --show-current` 확인
  - ALWAYS: 여러 파일 변경 시 브랜치 생성부터 시작
  - 발견 즉시 `git reset --soft HEAD~N` + 브랜치 생성 + 재커밋으로 복구
- **related**: skills/git-workflow/SKILL.md, skills/git-master/SKILL.md

### [2026-02-08] Hook에서 `command -v && tool` 패턴이 exit 1 반환
- **scope**: 🌍 universal
- **project**: leo-claude-plugin
- **situation**: SessionStart 훅과 PostToolUse 포맷터 4건이 startup hook error를 발생시킴
- **cause**: `command -v tool && tool <args>`에서 tool 미설치 시 `command -v`의 exit 1이 `if` 블록/스크립트 종료 코드가 됨. Claude Code는 non-zero exit를 에러로 해석
- **lesson**:
  - NEVER: `command -v tool && tool` 패턴을 hook에서 사용 (미설치 시 exit 1)
  - ALWAYS: `if command -v tool; then tool; fi` 패턴 사용 (미설치=exit 0, 실패=전달)
  - ALWAYS: hook 작성 후 validate.sh로 exit code 검증
- **related**: hooks/hooks.json, scripts/validate.sh

### [2026-12-23] 훅이 전달되지 않는 환경 변수를 읽어 전부 조용히 통과
- **scope**: 🌍 universal
- **project**: leo-claude-plugin
- **situation**: 민감 파일 보호, 위험 명령 차단, main 커밋 차단, 자동 포맷 훅이 실제 세션에서 한 번도 동작하지 않았는데 validate.sh와 CI는 계속 통과함 (#90)
- **cause**: 훅이 `$CLAUDE_FILE_PATH`, `$CLAUDE_BASH_COMMAND`를 읽었지만 Claude Code는 입력을 stdin JSON으로 준다. 커밋 훅의 matcher `Bash(git commit:*)`는 도구 이름과 일치하지 않아 실행조차 안 됨. validate.sh는 같은 환경 변수를 직접 넣고 exit code만 확인해서 잘못된 계약을 테스트가 그대로 따라감
- **lesson**:
  - 훅 입력은 stdin JSON에서 읽는다. matcher에는 도구 이름만 쓴다
  - 차단 훅의 테스트에는 차단되어야 하는 입력을 넣는다. 통과하는 입력만 넣은 테스트는 아무 일도 하지 않는 훅을 통과시킨다
  - 훅을 추가한 뒤 실제 세션에서 한 번 발동시켜 본다 (`claude --plugin-dir <repo>`)
  - Bash 명령을 정규식으로 해석하지 않는다. 첫 수정본이 그렇게 했다가 독립 검토에서 같은 부류의 오판이 열 건 넘게 나와(`git switch -c x && git commit` 차단, `rm -rf ~/*` 통과, 커밋 메시지 본문의 `sudo` 차단) `hooks/shell_parse.py`로 교체했다
- **related**: hooks/, hooks/shell_parse.py, tests/hooks/test-hooks.sh, scripts/validate.sh
