#!/usr/bin/env bash
# 把当前项目推送到 https://github.com/kzyudehao/heyban
#
# 用法：
#   ./push_to_github.sh                    # 自动提交本地改动并推送
#   ./push_to_github.sh "提交说明"         # 指定提交说明
#   ./push_to_github.sh --check            # 只检查 SSH 认证与远端状态，不提交、不推送
#   ./push_to_github.sh --help             # 显示帮助
#
# 说明：
# - 使用 4096 位 RSA 密钥 ~/.ssh/id_rsa_heyban，不走 PAT。
# - 会自动把 origin 修正为 SSH 地址、提交所有未提交改动、rebase 后推送并核对远端 HEAD。
# - .gitignore 已排除登录态与凭据，脚本只提交 git 已跟踪规则允许的内容。

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
KEY="${HOME}/.ssh/id_rsa_heyban"
REMOTE="git@github.com:kzyudehao/heyban.git"
BRANCH="main"
CHECK_ONLY=0
MSG=""

for arg in "$@"; do
  case "$arg" in
    --check)
      CHECK_ONLY=1
      ;;
    -h|--help)
      sed -n '2,12p' "${BASH_SOURCE[0]}"
      exit 0
      ;;
    *)
      if [[ -z "$MSG" ]]; then
        MSG="$arg"
      else
        echo "错误：只能指定一个提交说明参数。用法见 --help" >&2
        exit 2
      fi
      ;;
  esac
done

cd "$ROOT"

if [[ ! -d .git ]]; then
  echo "错误：当前目录不是 Git 仓库：$ROOT" >&2
  exit 1
fi

if [[ ! -f "$KEY" ]]; then
  echo "错误：找不到 SSH 私钥 $KEY" >&2
  exit 1
fi

if [[ "$(git rev-parse --abbrev-ref HEAD)" != "$BRANCH" ]]; then
  echo "错误：当前分支不是 $BRANCH，本脚本只推送 $BRANCH。" >&2
  exit 1
fi

export GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new"

AUTH="$(ssh -i "$KEY" -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=accept-new -T git@github.com 2>&1 || true)"
if [[ "$AUTH" != *"successfully authenticated"* ]]; then
  echo "错误：GitHub SSH 认证失败。请确认 $KEY.pub 已添加到 kzyudehao 账号。" >&2
  echo "$AUTH" >&2
  exit 1
fi

CUR_REMOTE="$(git remote get-url origin 2>/dev/null || true)"
if [[ -z "$CUR_REMOTE" ]]; then
  git remote add origin "$REMOTE"
  echo "已添加 origin：$REMOTE"
elif [[ "$CUR_REMOTE" != "$REMOTE" ]]; then
  git remote set-url origin "$REMOTE"
  echo "已修正 origin：$REMOTE"
fi

if [[ "$CHECK_ONLY" -eq 1 ]]; then
  echo "SSH 认证正常；远端：$(git remote get-url origin)"
  echo "本地 HEAD：$(git rev-parse HEAD)"
  echo "远端 HEAD：$(git ls-remote origin "refs/heads/$BRANCH" | awk '{print $1}')"
  git status --short --branch
  exit 0
fi

if [[ -n "$(git status --porcelain)" ]]; then
  if [[ -z "$MSG" ]]; then
    MSG="Update Heyban promotion content $(date '+%Y-%m-%d %H:%M')"
  fi
  git add -A
  git commit -m "$MSG"
  echo "已提交本地改动：$MSG"
else
  echo "无本地改动，跳过提交。"
fi

git fetch origin "$BRANCH"
git pull --rebase origin "$BRANCH"
git push -u origin "$BRANCH"

LOCAL_SHA="$(git rev-parse HEAD)"
REMOTE_SHA="$(git ls-remote origin "refs/heads/$BRANCH" | awk '{print $1}')"
if [[ "$LOCAL_SHA" != "$REMOTE_SHA" ]]; then
  echo "错误：推送后 HEAD 不一致（本地 $LOCAL_SHA / 远端 $REMOTE_SHA）" >&2
  exit 1
fi

echo "推送完成：$LOCAL_SHA"
echo "仓库：https://github.com/kzyudehao/heyban"
