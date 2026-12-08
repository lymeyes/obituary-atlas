#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
驾鹤集 · 统一发布脚本（master 真源 + gh-pages 站点）

由 rebuild.sh --push 调用，也可单独运行。
关键经验：
- gh-pages 用独立 worktree，避免污染 master 工作区
- rsync 必须 --exclude=.git，否则 worktree 的 .git 指针文件被 --delete 删掉
- commit 加 -c commit.gpgsign=false（无 GPG 签名环境）
"""
import subprocess, os, shutil, sys
from datetime import datetime

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WT = "/tmp/jh-gh-worktree"
SRC = os.path.join(ROOT, "out", "site")
# HTTPS 走代理时可能 502，优先 SSH（无需改全局 insteadOf）
PUSH_URL = "git@github.com:lymeyes/obituary-atlas.git"


def push(branch_arg, cwd=ROOT):
    """优先 SSH 推送，失败则回退 origin（兼容无 SSH key 的环境）"""
    env = dict(os.environ, GIT_SSH_COMMAND="ssh -o StrictHostKeyChecking=no")
    p = subprocess.run(["git", "push", PUSH_URL, branch_arg],
                       cwd=cwd, capture_output=True, text=True, timeout=900, env=env)
    if p.returncode == 0:
        print(f"[OK] push {branch_arg} via SSH")
        return
    print(f"[--] SSH 推送失败，回退 origin：{p.stderr.strip()[:200]}")
    run(["git", "push", "origin", branch_arg], cwd=cwd)


def run(args, cwd=ROOT, check=True):
    p = subprocess.run(args, cwd=cwd, capture_output=True, text=True, timeout=900)
    tag = "OK" if p.returncode == 0 else "FAIL"
    print(f"[{tag}] {' '.join(args[:5])}")
    if p.returncode != 0:
        print("  stdout:", p.stdout.strip()[:400])
        print("  stderr:", p.stderr.strip()[:400])
        if check:
            raise SystemExit(f"命令失败：{' '.join(args[:3])}")
    return p


def has_changes(cwd):
    p = subprocess.run(["git", "status", "--porcelain"], cwd=cwd,
                       capture_output=True, text=True)
    return bool([l for l in p.stdout.splitlines() if l.strip()])


def main():
    stamp = datetime.now().strftime("%Y-%m-%d %H:%M")

    # 1) master: 真源 + 代码 + 文档
    print("=== master ===")
    run(["git", "add", "-A"])
    if has_changes(ROOT):
        run(["git", "-c", "commit.gpgsign=false", "commit",
             "-m", f"data: rebuild {stamp}"])
    else:
        print("[--] master 无变更，跳过 commit")
    push("master")

    # 2) gh-pages: 独立 worktree + rsync
    print("=== gh-pages ===")
    if not os.path.isdir(SRC):
        raise SystemExit(f"站点目录不存在：{SRC}，请先跑 rebuild.sh")
    if os.path.exists(WT):
        # 仅清理本脚本自建的临时 worktree 路径
        if os.path.exists(os.path.join(WT, ".git")):
            run(["git", "worktree", "remove", "--force", WT], check=False)
        if os.path.exists(WT):
            shutil.rmtree(WT)
    run(["git", "worktree", "prune"])
    run(["git", "worktree", "add", "--force", WT, "origin/gh-pages"])
    run(["rsync", "-a", "--delete", "--exclude=.git", SRC + "/", WT + "/"])
    run(["git", "add", "-A"], cwd=WT)
    if has_changes(WT):
        run(["git", "-c", "commit.gpgsign=false", "commit",
             "-m", f"site: publish {stamp}"], cwd=WT)
    else:
        print("[--] gh-pages 无变更，跳过 commit")
    push("HEAD:gh-pages", cwd=WT)

    # 3) 清理
    print("=== cleanup ===")
    run(["git", "worktree", "remove", "--force", WT], check=False)
    if os.path.exists(WT):
        shutil.rmtree(WT)
    run(["git", "worktree", "prune"])
    p = run(["git", "status", "--short"])
    print("最终工作区:", p.stdout.strip() or "clean")
    print("发布完成:", stamp)


if __name__ == "__main__":
    main()
