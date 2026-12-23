#!/bin/bash
# Behavioral tests for hooks/. Each case feeds a hook the JSON that Claude Code
# sends on stdin and checks the exit code (2 = blocked) and the side effect.
# The hooks get no CLAUDE_FILE_PATH / CLAUDE_BASH_COMMAND variables, so a test
# that sets them would pass against a hook that does nothing in a real session.

set -u

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HOOKS_DIR="$ROOT_DIR/hooks"
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT

failures=0
checked=0

# expect <want-exit> <label> <script> <stdin-json>
expect() {
  local want=$1 label=$2 script=$3 input=$4 got
  checked=$((checked + 1))
  printf '%s' "$input" | python3 "$HOOKS_DIR/$script" >"$WORK/out" 2>"$WORK/err"
  got=$?
  if [[ $got -eq $want ]]; then
    echo "[OK] $label"
  else
    echo "[FAIL] $label - exit $got, want $want"
    sed 's/^/       /' "$WORK/err"
    failures=$((failures + 1))
  fi
}

check() { # check <label> <command...>
  local label=$1
  shift
  checked=$((checked + 1))
  if "$@" >/dev/null 2>&1; then
    echo "[OK] $label"
  else
    echo "[FAIL] $label"
    failures=$((failures + 1))
  fi
}

edit_input() { printf '{"tool_name":"Edit","tool_input":{"file_path":"%s"}}' "$1"; }
bash_input() { # bash_input <command> [cwd]
  if command -v jq >/dev/null 2>&1; then
    jq -nc --arg c "$1" --arg d "${2:-$WORK}" '{tool_name:"Bash",cwd:$d,tool_input:{command:$c}}'
  else
    python3 -c 'import json,sys; print(json.dumps({"tool_name":"Bash","cwd":sys.argv[2],"tool_input":{"command":sys.argv[1]}}))' "$1" "${2:-$WORK}"
  fi
}

echo "protect-sensitive-files"
for path in /repo/.env /repo/.env.production /repo/certs/server.pem /repo/deploy.key \
  /repo/secrets/db.yaml /repo/aws-credentials.json /home/u/.ssh/config /home/u/.aws/config \
  /home/u/.aws/credentials /home/u/.ssh/id_rsa /repo/id_ed25519 /repo/token.json \
  /repo/kubeconfig /repo/prod.kubeconfig "/repo/my dir/.env"; do
  expect 2 "blocks $path" protect_sensitive_files.py "$(edit_input "$path")"
done
for path in /repo/src/main.py /repo/.env.example /repo/.env.sample /repo/.env.local.example \
  /repo/README.md /repo/src/environment.ts /repo/src/credentials.py /repo/docs/credentials.md \
  /repo/design-token.json /repo/src/secrets/index.ts /repo/tests/valid_rsa_test.py \
  /repo/kubeconfig_test.go /home/u/.ssh/id_rsa.pub; do
  expect 0 "allows $path" protect_sensitive_files.py "$(edit_input "$path")"
done
expect 0 "allows input without a file path" protect_sensitive_files.py '{"tool_name":"Edit","tool_input":{}}'

echo "block-dangerous-commands"
blocked_cmds=(
  'rm -rf /' 'rm -rf /*' 'rm -fr ~' 'rm -rf $HOME' 'rm -rf "$HOME"' 'rm -rf "/"'
  'rm --recursive --force /' 'rm -r -f ~/' 'rm -rf ~/*' 'rm -rf $HOME/*' 'rm -rf "$HOME"/'
  "rm -rf $HOME" 'rm -rf ./build /' 'rm -rf /tmp/x ~' 'rm / -rf' 'rm -rf />/dev/null'
  $'rm -rf \\\n /' '/bin/rm -rf /' 'FOO=1 rm -rf /'
  'sudo apt install x' 'cd /tmp && sudo rm x' 'FOO=1 sudo ls' 'time sudo ls' 'env sudo ls'
  'if sudo -n true; then echo; fi' 'find . | xargs sudo rm' '/usr/bin/sudo ls' 'echo `sudo ls`'
  'echo "$(sudo ls)"'
  'chmod 777 run.sh' 'chmod -R 777 .' 'chmod --recursive 777 .' 'chmod "777" x' 'chmod a+rwx x'
  'mkfs.ext4 /dev/sdb1' '/sbin/mkfs.ext4 /dev/sdb1'
  'dd if=/dev/zero of=/dev/sda' 'dd if=x.img of=/dev/disk2 bs=1m' 'dd if=x of="/dev/sda"' 'dd if=x of=/dev/vda'
  'echo x > /dev/sda' 'cat x > /dev/rdisk2' 'cat x > "/dev/sda"' 'cat x >| /dev/sda' 'cat x | tee /dev/sda'
  ':(){ :|:& };:' 'bomb() { bomb | bomb & }; bomb'
  $'grep -n "<<EOF" x.sh\nsudo ls' $'echo $((1 << n))\nsudo ls' $'# see <<EOF\nsudo ls'
  $'cat > f <<END-DOC\nx\nEND-DOC\nsudo ls' $'cat <<EOF\n$(sudo ls)\nEOF'
  'find . | xargs -I {} sudo rm {}' 'timeout 5 sudo ls' 'nice sudo ls' 'env -u FOO sudo ls'
  'function f { sudo ls; }; f' 'echo x &> /dev/sda' 'doas ls' 'x=$(sudo cat /etc/shadow)'
  $'if (( 1 << n )); then\nsudo ls\nfi' $'while (( x << 1 )); do\nsudo ls\ndone'
  $'case $x in\n  # it\'s a comment\n  a) echo A ;;\nesac\nsudo ls\n# don\'t forget'
  $'case "$1" in\n  help) cat <<EOF ;;\nusage\nEOF\nesac\nsudo ls'
  '[[ -f x ]]&& sudo ls' '[[ -f x ]]||sudo ls' 'find . -name x -exec sudo ls \;'
  'time -p sudo ls' 'coproc sudo ls' $'echo hi\r\nsudo ls\r'
  'x=${line%% #*}; sudo ls' 'echo ${x/ #/}; sudo ls' $'echo ${x:1<<2}\nsudo ls'
  $'echo ${arr[1<<2]}\nsudo ls' $'arr[1<<2]=x\nsudo ls' $'echo $[1<<2]\nsudo ls'
  'echo $(( $(sudo ls) + 1 ))' 'echo "$(( $(sudo ls | wc -l) ))"' '(( $(sudo ls) ))' '((sudo ls) | cat)'
  $'function f { (( x << 1 )); }\nf\nsudo ls' 'for ((i=0;i<1;i++)) do sudo ls; done'
  'coproc NAME { sudo ls; }' '2>/dev/null sudo ls' '2>&1 sudo ls' '{fd}>/dev/null sudo ls'
  $'cat <<EOF\\\n\nbody\nEOF\nsudo ls' 'echo `echo \`sudo ls\` `' 'case $x in $(sudo ls)) echo ;; esac'
  'find . -exec env sudo ls \;' 'find . | xargs -J % sudo cp % /x'
  $'echo $(\necho ${var/(/x}\nsudo ls\n)' $'echo "${x:-"it\'s"}"; sudo ls; echo \'done\''
)
for cmd in "${blocked_cmds[@]}"; do
  expect 2 "blocks: $cmd" block_dangerous_commands.py "$(bash_input "$cmd")"
done
allowed_cmds=(
  'echo hello' 'rm -rf /tmp/build' 'rm -rf ./dist' 'rm -f /' 'rm -rf "$HOME/cache"' 'ls -la /'
  'dd if=/dev/null of=/dev/null count=0' 'chmod 755 run.sh' 'chmod u+x run.sh' 'git status'
  'grep -rn "sudo" docs' 'grep -rn "foo|sudo " docs' 'grep -n "> /dev/disk" README.md'
  'echo "run sudo apt install later"' "echo 'rm -rf /'"
  $'cat > README.md <<EOF\n# Install\nsudo apt install jq\nrm -rf /\nEOF'
  $'git commit -m "docs: note\n\nsudo is now blocked"'
  $'gh issue create --body "Steps:\nrm -rf / is blocked"'
  'echo done # sudo rm -rf /'
  $'cat > f <<\\EOF\nsudo apt install x\nEOF' $'cat > f <<\'END-DOC\'\ndon\'t\nEND-DOC'
  $'cat <<\'EOF\'\n$(sudo ls)\nEOF' $'python3 -c \'x = 1 << n\nprint(x)\''
  $'gh pr create --body "use cat <<EOF\nmore"'
  "grep -n ':(){ :|:& };:' tests/hooks/test-hooks.sh"
  "git commit -m 'test: fork bomb f() { f | f & } is blocked'"
  $'echo "$(echo \')\')"' $'v=$(echo "$x" | cut -d\')\' -f1)' 'echo "$(echo "(")"' $'echo $\'it\\\'s\''
  'command -v sudo >/dev/null && echo yes' 'pkgs=(sudo curl)' 'pkgs+=("sudo" rm)'
  $'case "$1" in\n sudo) echo no ;;\n *) echo ok ;;\nesac' $'case $x in (sudo|rm) echo a;; esac; echo done'
  '[[ $x =~ ^(sudo|doas)$ ]] && echo y' 'rm -rf "$(pwd)"/*' 'rm -rf "$(mktemp -d)"/'
  'for ((i=0; i<3; i++)); do echo $i; done' 'diff <(sort a) <(sort b)' 'f() { echo hi; }; f'
  'if [[ $x =~ ^(sudo|doas)$ ]]; then echo priv; fi'
  'for a in "$@"; do case $a in sudo|doas) echo priv ;; esac; done'
  'f() { case $1 in rm|sudo) echo no ;; *) echo ok ;; esac; }; f x'
  $'case "$os" in\n  # it\'s the default\n  Darwin) echo mac ;;\nesac'
  $'pkgs=(\n  # don\'t reorder\n  jq\n  curl\n)' 'echo $([[ -f x ]])' 'x=$([[ -f a ]]); echo $?'
  $'x=$(cat <<EOF\nhi\nEOF)' 'git -C "$(pwd)" status' 'find . -name "*.py" -exec grep -l sudo {} +'
  $'echo hi\r\nls\r'
  'v=$(echo ${x#*(})' 'v=$(echo ${line%% #*})' $'echo "${x:-"it\'s"}"; echo \'done\'' 'find . -exec \;'
  'function f { [[ $x =~ ^(sudo|doas)$ ]] && echo; }' 'function f { case $1 in a) echo;; sudo) echo;; esac; }'
  $'[[ -n $x &&\n $x =~ ^(sudo|doas)$ ]]' 'case $x in a) sleep 1 &;; sudo) echo;; esac'
  'ls !(sudo)' 'ls @(sudo|doas)*' $'cat <<EOF\nuse `backticks in docs\nEOF'
  'echo ${#arr[@]} ${var//a/b} ${var:-default}' 'echo $((1 + (2 * 3)))' 'coproc cat'
  '2>/dev/null ls' 'for ((i=0;i<3;i++)) do echo $i; done'
)
for cmd in "${allowed_cmds[@]}"; do
  expect 0 "allows: $cmd" block_dangerous_commands.py "$(bash_input "$cmd")"
done
# The reader is linear: a 50 KB here-doc of one unbroken token must not stall the hook.
big=$(python3 -c 'print("cat > blob <<EOF\n" + "A" * 50000 + "\nEOF")')
started=$(date +%s)
expect 0 "allows a 50 KB single-token here-doc" block_dangerous_commands.py "$(bash_input "$big")"
check "the 50 KB here-doc is read in under 3 seconds" test $(($(date +%s) - started)) -lt 3

echo "pre-commit-guard"
MAIN="$WORK/main repo"
FEAT="$WORK/feat"
mkdir -p "$MAIN" "$FEAT" "$WORK/elsewhere"
for repo in "$MAIN" "$FEAT"; do
  git -C "$repo" init -q -b main
  git -C "$repo" -c user.name=t -c user.email=t@example.invalid commit -q --allow-empty -m "test: init"
  touch "$repo/file.txt"
done
git -C "$MAIN" branch topic
touch "$MAIN/gone.txt"
git -C "$MAIN" add gone.txt
git -C "$MAIN" -c user.name=t -c user.email=t@example.invalid commit -q -m "test: add gone.txt"
rm "$MAIN/gone.txt"
git -C "$FEAT" switch -q -c feature/x
msg='git commit -m "test: x"'
guard() { expect "$1" "$2" pre_commit_guard.py "$(bash_input "$3" "$4")"; }

guard 2 "blocks commit on main" "$msg" "$MAIN"
check "block reason is on stderr" grep -q "direct commit to main" "$WORK/err"
guard 2 "blocks after a quoted cd with a space" "cd \"$MAIN\" && $msg" "$WORK/elsewhere"
guard 2 "blocks git -C with a quoted path" "git -C \"$MAIN\" commit -m 'test: x'" "$WORK/elsewhere"
guard 2 "blocks cd -- <dir>" "cd -- \"$MAIN\" && $msg" "$FEAT"
guard 2 "blocks pushd <dir>" "pushd \"$MAIN\" && $msg" "$FEAT"
guard 2 "blocks --git-dir/--work-tree" "git --git-dir=\"$MAIN/.git\" --work-tree=\"$MAIN\" commit -m x" "$WORK/elsewhere"
main_blocked=(
  "GIT_EDITOR=true $msg" "GIT_AUTHOR_DATE='2026-01-01 00:00' $msg" "time $msg" "command $msg"
  "/usr/bin/$msg" "if $msg; then echo; fi" 'git --no-pager commit -m x' 'git -P commit -m x'
  'git -c user.name="A B" commit -m x' $'git \\\n commit -m x' 'git commit;' '(git commit)'
  'git commit&&ls' $'git status\ngit commit -m x' 'git add -A && git commit -m x'
  "(cd \"$FEAT\" && ls); $msg"
  $'grep -n "<<EOF" x.sh\ngit commit -m x' $'# see <<EOF\ngit commit -m x'
  $'v=$(cut -d\')\' -f1 <<<"a)b"); git commit -m x' 'timeout 30 git commit -m x'
  'cd "$(git rev-parse --show-toplevel)/." && git commit -m x'
  'git checkout HEAD file.txt && git commit -m x' 'git checkout gone.txt && git commit -m x'
  'git commit -m "--dry-run"' $'git commit -m "$(cat <<\'EOF\'\nmsg\nEOF\n)"'
  'git -C "$(pwd)" commit -m x' 'mkdir -p docs && cd docs && echo x > a.md && git add a.md && git commit -m x'
  'cd nonexistent; git commit -m x' '[[ -f x ]]&& git commit -m x'
  $'if (( 1 << n )); then\ngit commit -m x\nfi' 'git switch -; git commit -m x'
  'mkdir -p sub && git -C sub commit -m x' 'x=${line%% #*}; git commit -m x'
  'echo $(( $(git commit -m x | wc -l) + 1 ))' $'function f { (( x << 1 )); }\nf\ngit commit -m x'
  '2>/dev/null git commit -m x' $'echo ${x:1<<2}\ngit commit -m x'
)
for cmd in "${main_blocked[@]}"; do
  guard 2 "blocks on main: $cmd" "$cmd" "$MAIN"
done
main_allowed=(
  'git status' 'git commit --dry-run' 'echo "run git commit later"' "git log --grep 'a|git commit '"
  "git switch -c feature/y && git add -A && $msg" "git checkout -b feature/y && $msg"
  "git switch topic && $msg" "git checkout topic && $msg"
  $'cat > NOTES.md <<EOF\nthen run:\ngit commit -m x\nEOF'
  $'gh pr create --body "How to test:\ngit commit -m x"'
  'args=(git commit -m x); echo "${args[@]}"' 'git switch --detach main && git commit -m x'
)
for cmd in "${main_allowed[@]}"; do
  guard 0 "allows on main: $cmd" "$cmd" "$MAIN"
done
feat_blocked=(
  "git switch main && $msg" "git switch 'main' && $msg" "git checkout main && git checkout -- file.txt && $msg"
  "git switch - && $msg"
  "(cd \"$MAIN\"; for f in *; do case \$f in a) echo ;; esac; done; git commit -m x)"
)
for cmd in "${feat_blocked[@]}"; do
  guard 2 "blocks on a feature branch: $cmd" "$cmd" "$FEAT"
done
feat_allowed=(
  "$msg" "git checkout main -- file.txt && $msg" "(cd \"$MAIN\" && ls); $msg"
  "git commit -m 'explain cd \"$MAIN\" usage' && git commit --amend --no-edit"
  "git checkout main file.txt && $msg" "pushd \"$MAIN\" && ls && popd && $msg"
  "cd \"$MAIN\" && ls && cd - && $msg" "git switch --detach main && $msg"
  'git -C "$(pwd)" commit -m x'
)
for cmd in "${feat_allowed[@]}"; do
  guard 0 "allows on a feature branch: $cmd" "$cmd" "$FEAT"
done
guard 0 "allows commit outside a repository" "$msg" "$WORK/elsewhere"
mkdir -p "$MAIN/.claude" && touch "$MAIN/.claude/allow-main-commits"
guard 0 "allows commit on main with the opt-out file" "$msg" "$MAIN"
rm -r "$MAIN/.claude"
guard 2 "blocks again once the opt-out file is gone" "$msg" "$MAIN"
HOME="$WORK" guard 2 "blocks git -C with a tilde path" "git -C '~/main repo' commit -m x" "$FEAT"
guard 1 "an unreadable command is a visible error" 'git commit -m "abc' "$MAIN"
mkdir -p "$WORK/unborn" && git -C "$WORK/unborn" init -q -b main
guard 0 "allows the first commit of a new repository" "$msg" "$WORK/unborn"

# lint report: a failing linter reaches Claude as additionalContext and does not block
LINTSTUBS="$WORK/lintstubs"
mkdir -p "$LINTSTUBS"
printf '#!/bin/bash\necho "E501 line too long"\nexit 1\n' >"$LINTSTUBS/ruff"
chmod +x "$LINTSTUBS/ruff"
touch "$FEAT/pyproject.toml"
PATH="$LINTSTUBS:$PATH" guard 0 "a lint failure does not block the commit" "$msg" "$FEAT"
check "the lint failure is reported as additionalContext" grep -q '"additionalContext": ".*ruff check failed.*E501' "$WORK/out"
rm "$FEAT/pyproject.toml"

echo "guard_bash (the entry point hooks.json runs)"
expect 2 "blocks a dangerous command" guard_bash.py "$(bash_input 'sudo ls' "$FEAT")"
expect 2 "blocks a commit on main" guard_bash.py "$(bash_input "$msg" "$MAIN")"
expect 2 "blocks a dangerous command chained after a commit" guard_bash.py "$(bash_input "$msg && sudo ls" "$FEAT")"
expect 0 "allows a commit on a feature branch" guard_bash.py "$(bash_input "$msg" "$FEAT")"
expect 0 "allows an ordinary command" guard_bash.py "$(bash_input 'ls -la' "$MAIN")"
expect 1 "an unreadable command is a visible error" guard_bash.py "$(bash_input 'echo "abc' "$MAIN")"
expect 1 "unreadable input is a visible error" guard_bash.py '{'

echo "format-on-edit"
STUBS="$WORK/stubs"
mkdir -p "$STUBS"
for tool in ruff rustfmt gofmt prettier; do
  printf '#!/bin/bash\necho "%s $*" >> "%s/calls"\n' "$tool" "$WORK" >"$STUBS/$tool"
  chmod +x "$STUBS/$tool"
done
touch "$WORK/a.py" "$WORK/a.rs" "$WORK/a.go" "$WORK/a.ts" "$WORK/a.txt"
for f in a.py a.rs a.go a.ts a.txt; do
  PATH="$STUBS:$PATH" expect 0 "exit 0 for $f" format_on_edit.py "$(edit_input "$WORK/$f")"
done
check "ruff format gets the edited path" grep -qx "ruff format $WORK/a.py" "$WORK/calls"
check "rustfmt gets the edited path" grep -qx "rustfmt $WORK/a.rs" "$WORK/calls"
check "gofmt -w gets the edited path" grep -qx "gofmt -w $WORK/a.go" "$WORK/calls"
check "prettier --write gets the edited path" grep -qx "prettier --write $WORK/a.ts" "$WORK/calls"
check "no formatter runs for .txt" bash -c "! grep -q 'a.txt' '$WORK/calls'"
# Without a prettier of its own or on PATH, a TS edit is left alone: npx is never called.
NOPRETTIER="$WORK/noprettier"
mkdir -p "$NOPRETTIER" "$WORK/proj/src" "$WORK/proj/node_modules/.bin"
printf '#!/bin/bash\necho "npx $*" >> "%s/calls"\nexit 1\n' "$WORK" >"$NOPRETTIER/npx"
chmod +x "$NOPRETTIER/npx"
ln -s "$(python3 -c 'import sys; print(sys.executable)')" "$NOPRETTIER/python3"
PATH="$NOPRETTIER" expect 0 "exit 0 for a.ts when no prettier is installed" format_on_edit.py "$(edit_input "$WORK/a.ts")"
check "npx is never used to find prettier" bash -c "! grep -q '^npx' '$WORK/calls'"
printf '#!/bin/bash\necho "local-prettier $*" >> "%s/calls"\n' "$WORK" >"$WORK/proj/node_modules/.bin/prettier"
chmod +x "$WORK/proj/node_modules/.bin/prettier"
touch "$WORK/proj/src/b.ts"
expect 0 "exit 0 for a file in a project with its own prettier" format_on_edit.py "$(edit_input "$WORK/proj/src/b.ts")"
check "the project's own prettier formats the file" grep -qx "local-prettier --write $WORK/proj/src/b.ts" "$WORK/calls"
printf '#!/bin/bash\nexit 3\n' >"$STUBS/gofmt"
PATH="$STUBS:$PATH" expect 1 "a failing formatter is a visible error" format_on_edit.py "$(edit_input "$WORK/a.go")"
printf '#!/bin/bash\necho "gofmt $*" >> "%s/calls"\n' "$WORK" >"$STUBS/gofmt"

echo "unreadable input is a visible error, not a silent pass"
for script in protect_sensitive_files.py block_dangerous_commands.py pre_commit_guard.py format_on_edit.py; do
  expect 1 "$script: empty stdin" "$script" ''
  expect 1 "$script: truncated JSON" "$script" '{'
  expect 1 "$script: JSON that is not an object" "$script" '[]'
done
expect 1 "command that is not a string" block_dangerous_commands.py '{"tool_input":{"command":["sudo ls"]}}'
expect 1 "file path that is not a string" protect_sensitive_files.py '{"tool_input":{"file_path":["/repo/.env"]}}'
expect 0 "a missing command field is not an error" block_dangerous_commands.py '{"tool_input":{}}'
expect 1 "unterminated quote is reported" block_dangerous_commands.py "$(bash_input 'echo "abc')"

echo "settings snippets (behavior)"
if command -v jq >/dev/null 2>&1; then
  # snippet_cmd <lang> <index>: the PostToolUse command a project would copy
  snippet_cmd() {
    jq -r ".hooks.PostToolUse[0].hooks[$2].command" "$ROOT_DIR/skills/$1-standards/references/settings-snippet.json"
  }
  # run_snippet <want-exit> <label> <command> <file>; UV_EXIT sets the stub uv's exit code
  run_snippet() {
    local want=$1 label=$2 command=$3 file=$4 got
    checked=$((checked + 1))
    edit_input "$file" | PATH="$STUBS:$PATH" CLAUDE_PROJECT_DIR="$WORK" bash -c "$command" >"$WORK/out" 2>"$WORK/err"
    got=$?
    if [[ $got -eq $want ]]; then echo "[OK] $label"; else
      echo "[FAIL] $label - exit $got, want $want"
      failures=$((failures + 1))
    fi
  }
  printf '#!/bin/bash\necho "uv $*" >> "%s/calls"\necho "stub diagnostics"\nexit "${UV_EXIT:-0}"\n' "$WORK" >"$STUBS/uv"
  chmod +x "$STUBS/uv"
  run_snippet 0 "python formatter snippet: exit 0 for a.py" "$(snippet_cmd python 0)" "$WORK/a.py"
  check "python formatter snippet passes the edited path to ruff" grep -qx "uv run ruff format --quiet $WORK/a.py" "$WORK/calls"
  run_snippet 0 "python formatter snippet: skips a.txt" "$(snippet_cmd python 0)" "$WORK/a.txt"
  check "python formatter snippet does not touch a.txt" bash -c "! grep -q 'a.txt' '$WORK/calls'"
  run_snippet 0 "python type-check snippet: exit 0 when ty passes" "$(snippet_cmd python 1)" "$WORK/a.py"
  UV_EXIT=1 run_snippet 2 "python type-check snippet: exit 2 when ty fails" "$(snippet_cmd python 1)" "$WORK/a.py"
  check "python type-check snippet puts diagnostics on stderr" grep -q "stub diagnostics" "$WORK/err"
  # Every other snippet command: it must act on a matching file (a hook that
  # does nothing also exits 0) and leave a non-matching one alone.
  for tool in pnpm golangci-lint cargo; do
    printf '#!/bin/bash\necho "%s $*" >> "%s/calls"\necho "stub diagnostics"\nexit "${TOOL_EXIT:-0}"\n' "$tool" "$WORK" >"$STUBS/$tool"
    chmod +x "$STUBS/$tool"
  done
  run_snippet 0 "go formatter snippet: exit 0 for a.go" "$(snippet_cmd go 0)" "$WORK/a.go"
  check "go formatter snippet passes the edited path to gofmt" bash -c "[[ \$(grep -cx 'gofmt -w $WORK/a.go' '$WORK/calls') -eq 2 ]]"
  run_snippet 0 "go lint snippet: exit 0 when golangci-lint passes" "$(snippet_cmd go 1)" "$WORK/a.go"
  check "go lint snippet passes the edited path to golangci-lint" grep -qx "golangci-lint run --quiet $WORK/a.go" "$WORK/calls"
  TOOL_EXIT=1 run_snippet 2 "go lint snippet: exit 2 when golangci-lint fails" "$(snippet_cmd go 1)" "$WORK/a.go"
  run_snippet 0 "rust formatter snippet: exit 0 for a.rs" "$(snippet_cmd rust 0)" "$WORK/a.rs"
  check "rust formatter snippet passes the edited path to rustfmt" bash -c "[[ \$(grep -cx 'rustfmt $WORK/a.rs' '$WORK/calls') -eq 2 ]]"
  run_snippet 0 "rust lint snippet: exit 0 when clippy passes" "$(snippet_cmd rust 1)" "$WORK/a.rs"
  check "rust lint snippet runs cargo clippy" grep -qx "cargo clippy --quiet" "$WORK/calls"
  TOOL_EXIT=1 run_snippet 2 "rust lint snippet: exit 2 when clippy fails" "$(snippet_cmd rust 1)" "$WORK/a.rs"
  run_snippet 0 "typescript snippet: exit 0 for a.ts" "$(snippet_cmd typescript 0)" "$WORK/a.ts"
  check "typescript snippet passes the edited path to prettier" grep -qx "pnpm exec prettier --write $WORK/a.ts" "$WORK/calls"
  check "typescript snippet passes the edited path to eslint" grep -qx "pnpm exec eslint --fix $WORK/a.ts" "$WORK/calls"
  # A checker that is not installed is skipped; a missing jq is reported.
  NOLINT="$WORK/nolint"
  mkdir -p "$NOLINT"
  ln -s "$(command -v jq)" "$NOLINT/jq"
  ln -s "$(command -v bash)" "$NOLINT/bash"
  ln -s "$(command -v head)" "$NOLINT/head"
  checked=$((checked + 1))
  edit_input "$WORK/a.go" | PATH="$NOLINT" CLAUDE_PROJECT_DIR="$WORK" bash -c "$(snippet_cmd go 1)" >/dev/null 2>&1
  if [[ $? -eq 0 ]]; then echo "[OK] go lint snippet: skipped when golangci-lint is not installed"; else
    echo "[FAIL] go lint snippet: skipped when golangci-lint is not installed"
    failures=$((failures + 1))
  fi
  rm "$NOLINT/jq"
  checked=$((checked + 1))
  edit_input "$WORK/a.go" | PATH="$NOLINT" CLAUDE_PROJECT_DIR="$WORK" "$(command -v bash)" -c "$(snippet_cmd go 0)" >/dev/null 2>&1
  if [[ $? -eq 1 ]]; then echo "[OK] go formatter snippet: a missing jq is a visible error"; else
    echo "[FAIL] go formatter snippet: a missing jq is a visible error"
    failures=$((failures + 1))
  fi
  before=$(wc -l <"$WORK/calls")
  for lang in go rust typescript; do
    run_snippet 0 "$lang snippet: exit 0 for a non-matching file" "$(snippet_cmd "$lang" 0)" "$WORK/a.txt"
  done
  check "no snippet tool runs for a non-matching file" bash -c "[[ \$(wc -l <'$WORK/calls') -eq $before ]]"
else
  echo "[SKIP] jq required"
fi

echo "hooks.json and settings snippets (static)"
dead_vars='CLAUDE_(FILE_PATHS?|BASH_COMMAND|TOOL_INPUT|TOOL_NAME|NOTIFICATION)'
configs=("$ROOT_DIR/hooks/hooks.json" "$ROOT_DIR"/skills/*/references/settings-snippet.json)
for cfg in "${configs[@]}"; do
  name=${cfg#"$ROOT_DIR"/}
  check "$name: no variables that Claude Code does not set" bash -c "! grep -qE '$dead_vars' '$cfg'"
  if command -v jq >/dev/null 2>&1; then
    check "$name: matchers are tool names, not permission rules" \
      jq -e '[.. | objects | select(has("matcher")) | .matcher | select(test("\\("))] | length == 0' "$cfg"
    check "$name: timeouts are in seconds (<= 600)" \
      jq -e '[.. | objects | select(has("timeout")) | .timeout | select(. > 600)] | length == 0' "$cfg"
  fi
done
if command -v jq >/dev/null 2>&1; then
  while IFS= read -r script; do
    check "hooks.json references an existing script: $script" test -f "$HOOKS_DIR/$script"
  done < <(jq -r '.. | objects | select(has("command")) | .command' "$ROOT_DIR/hooks/hooks.json" |
    grep -oE 'hooks/[A-Za-z0-9_-]+\.py' | sed 's|^hooks/||' | sort -u)
fi

echo "Checked: $checked"
if [[ $failures -gt 0 ]]; then
  echo "Hook test failures: $failures"
  exit 1
fi
exit 0
