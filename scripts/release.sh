#!/usr/bin/env bash
# 发版脚本：同步版本号 → 提交 → 打严格 vX.Y.Z tag → push（触发 CI 与打包发布）。
#
# 用法：
#   scripts/release.sh                # 自动按当前 APP_VERSION 递增 patch 位
#   scripts/release.sh 3.4.7          # 指定新版本号（x.y.z）
#   scripts/release.sh 3.4.7 --dry-run  # 只打印计划与将改的行，不动文件不动 git
#
# 版本定义处（v3.4.7 盘点，新增定义处要同步改本脚本）：
#   1. src/core/config.py    APP_VERSION = "x.y.z"
#   2. tests/test_config.py  test_version_pin 断言（CI 防版本号漂移）
#   3. scripts/setup.iss     #define MyAppVersion "x.y.z"
#   4. docs/版本日志.md      最新条目标题 `## vX.Y.Z …`；没有则插入「待补充」占位，
#                            正文必须人工补写（脚本绝不编造更新说明）
set -euo pipefail
cd "$(git rev-parse --show-toplevel)"

CONFIG=src/core/config.py
TESTPIN=tests/test_config.py
ISS=scripts/setup.iss
LOG=docs/版本日志.md
PY="${PYTHON:-python3}"

DRY=0
VER=""
for arg in "$@"; do
    case "$arg" in
        --dry-run|-n) DRY=1 ;;
        -*) echo "✗ 未知选项：$arg" >&2; exit 2 ;;
        *) VER="$arg" ;;
    esac
done

die()  { echo "✗ $*" >&2; exit 1; }
say()  { echo "· $*"; }
do_it(){ if [ "$DRY" = 1 ]; then echo "[dry-run] $*"; else "$@"; fi; }
# 原地替换（带出现次数校验）：file, pattern, replacement
sub() {
    local file="$1" pat="$2" rep="$3" n
    n=$(grep -c "$pat" "$file" || true)
    [ "$n" = 1 ] || die "$file 中模式「$pat」出现 $n 次（预期恰好 1 次），中止"
    if [ "$DRY" = 1 ]; then
        echo "[dry-run] $file: s/$pat/$rep/"
    else
        sed -i "s|$pat|$rep|" "$file"
    fi
}

cur=$(sed -n 's/^APP_VERSION = "\(.*\)"/\1/p' "$CONFIG")
[ -n "$cur" ] || die "读不到 $CONFIG 的 APP_VERSION"
if [ -z "$VER" ]; then
    VER=$(awk -v c="$cur" 'BEGIN{n=split(c,a,".");print a[1]"."a[2]"."(a[3]+1)}')
    say "未指定版本号，自动递增 patch：$cur → $VER"
fi

# ---------- 前置校验 ----------
[[ "$VER" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] \
    || die "版本号需形如 x.y.z（收到「$VER」）；CI 只认严格 vX.Y.Z 的 tag"
[ "$VER" != "$cur" ] || die "新版本号与当前版本相同（$cur）"
git rev-parse -q --verify "refs/tags/v$VER" >/dev/null \
    && die "tag v$VER 已存在，别复用版本号"
[ -z "$(git status --porcelain)" ] || die "工作区不干净，先提交或 stash"
branch=$(git branch --show-current)
[ "$branch" = master ] || die "发版必须在 master（当前 $branch）"
git fetch -q origin
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/master)" ] \
    || die "本地与 origin/master 不一致，先 pull 到最新"

say "版本链：$cur → $VER；同步四处定义 + 提交 + tag + push"

# ---------- 同步版本定义处 ----------
sub "$CONFIG"  '^APP_VERSION = ".*"'     "APP_VERSION = \"$VER\""
sub "$TESTPIN" 'cc.APP_VERSION == ".*"'  "cc.APP_VERSION == \"$VER\""
sub "$ISS"     '#define MyAppVersion ".*"' "#define MyAppVersion \"$VER\""

if grep -q "^## v$VER" "$LOG"; then
    say "$LOG 已有 v$VER 条目"
else
    if [ "$DRY" = 1 ]; then
        echo "[dry-run] $LOG: 在首个「## v」条目前插入 v$VER 占位标题（正文待人工补写）"
    else
        awk -v ver="$VER" -v d="$(date +%F)" '
            !done && /^## v/ { print "## v" ver " 待补充（" d "）"; print ""; done=1 }
            { print }' "$LOG" > "$LOG.tmp" && mv "$LOG.tmp" "$LOG"
    fi
    if [ "$DRY" = 1 ]; then
        echo "[dry-run] 将在版本日志插入「v$VER 待补充」占位标题——"
        echo "[dry-run] 正文更新说明请人工补写；正式执行时 push tag 即触发发布。"
    else
        echo "⚠ 已在版本日志插入「v$VER 待补充」占位标题——push tag 后 CI 即刻发布，"
        echo "  正文更新说明请人工补写（可 amend 后强推 tag，或先只 push master）。"
    fi
fi

# ---------- 质量门 ----------
if [ "$DRY" = 0 ]; then
    say "跑全量测试与编译检查"
    "$PY" -m pytest tests -q >/dev/null || die "pytest 未全绿，中止发版"
    "$PY" -m compileall src scripts -q >/dev/null || die "compileall 失败，中止发版"
    command -v ruff >/dev/null 2>&1 && { ruff check --select E,F,W src scripts tests || die "ruff 未通过，中止发版"; }
else
    say "[dry-run] 跳过 pytest / compileall / ruff（正式执行时强制）"
fi

# ---------- 提交 / tag / push ----------
do_it git add "$CONFIG" "$TESTPIN" "$ISS" "$LOG"
do_it git commit -m "chore: bump version to $VER（tag 校验要求严格 vX.Y.Z 格式）"
do_it git tag "v$VER"
say "push 后 tag 会触发 release.yml 打包发布——确认更新说明已写好再继续。"
if [ "$DRY" = 1 ]; then
    echo "[dry-run] git push origin master && git push origin v$VER"
    echo "[dry-run] 计划结束：未改文件、未提交、未打 tag、未 push"
    exit 0
fi
if [ -t 0 ]; then
    read -r -p "确认 push（将触发 GitHub 发布）？输入 yes 继续: " ans
    [ "$ans" = yes ] || die "已取消 push（提交与 tag 已在本地，可 git tag -d v$VER && git reset --soft HEAD^ 回退）"
else
    say "非交互环境，按脚本语义直接 push"
fi
git push origin master
git push origin "v$VER"
say "完成：v$VER 已推送，release.yml 开始打包"
