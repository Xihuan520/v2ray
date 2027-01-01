#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Append-only repair for free18/v2ray mirror artifacts.

The initial mirror preserved all Git refs, but GitHub's web patch endpoint
failed for two closed PRs and two older PR numbers were no longer returned by
the PR API. This script:
- regenerates .patch/.diff from saved PR head/merge/base commits;
- preserves original failed JSON and raw API responses;
- records deleted/inaccessible PR metadata and Git refs;
- commits repair metadata, creates a second release, and verifies uploads.

It never deletes refs, releases, assets, files, branches, or tags.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import subprocess
import tarfile
import time
import urllib.parse
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PR_REF_RE = re.compile(r"^refs/archive/pr/(\d+)/(head|merge)$")


def now_stamp() -> str:
    return datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def save_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def append_jsonl(path: Path, obj: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


def git(args: list[str], cwd: Path, check: bool = True) -> subprocess.CompletedProcess[bytes]:
    p = subprocess.run(
        ["git", *args], cwd=str(cwd), capture_output=True, check=False
    )
    if check and p.returncode != 0:
        raise RuntimeError(
            f"git {' '.join(args)} failed ({p.returncode}): "
            f"{p.stderr.decode('utf-8', 'replace')[-1800:]}"
        )
    return p


def gh_api(path: str, timeout: int = 180) -> tuple[int, str]:
    p = subprocess.run(
        ["gh", "api", path, "-i"],
        capture_output=True,
        timeout=timeout,
        check=False,
    )
    raw = p.stdout.decode("utf-8", "replace")
    if "\r\n\r\n" in raw:
        head, body = raw.split("\r\n\r\n", 1)
    elif "\n\n" in raw:
        head, body = raw.split("\n\n", 1)
    else:
        head, body = raw, ""
    status = 0
    m = re.search(r"\sHTTP/\S+\s+(\d{3})\b", head)
    if m:
        status = int(m.group(1))
    if status == 0:
        err = p.stderr.decode("utf-8", "replace") + body
        m = re.search(r"HTTP\s+(\d{3})", err)
        if m:
            status = int(m.group(1))
    if not body.strip():
        body = p.stderr.decode("utf-8", "replace")
    return status, body


def backup_if_different(path: Path, new_data: bytes, backup_dir: Path, stamp: str) -> None:
    if not path.exists() or path.read_bytes() == new_data:
        return
    backup_dir.mkdir(parents=True, exist_ok=True)
    dst = backup_dir / f"{path.name}.{stamp}.bak"
    if not dst.exists():
        shutil.copy2(path, dst)


def parse_ls_remote(text: str) -> dict[str, str]:
    refs: dict[str, str] = {}
    for line in text.splitlines():
        parts = line.split("\t", 1)
        if len(parts) == 2:
            refs[parts[1]] = parts[0]
    return refs


def tar_directory(src: Path, out: Path, arcname: str) -> None:
    out.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out, "w:gz") as tf:
        tf.add(src, arcname=arcname)


def latest_nonempty_backup(backup_dir: Path, filename_prefix: str) -> Path | None:
    candidates = sorted(backup_dir.glob(f"{filename_prefix}.*.bak"))
    candidates = [p for p in candidates if p.is_file() and p.stat().st_size > 0]
    return candidates[-1] if candidates else None


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--up", default="free18/v2ray")
    ap.add_argument("--target", default="Xihuan520/v2ray")
    ap.add_argument("--repo", default="v2ray")
    ap.add_argument("--run-dir", required=True)
    args = ap.parse_args()

    stamp = now_stamp()
    run_dir = Path(args.run_dir).resolve()
    bare = run_dir / "bare.git"
    work = run_dir / "work"
    meta = work / "mirror"
    pulls_dir = meta / "pulls"
    github_dir = meta / "github"
    api_dir = github_dir / "api-responses" / "pulls"
    repair_dir = meta / "repair"
    original_dir = repair_dir / "original-threads"
    patch_backup_dir = repair_dir / "original-patches"
    archive_dir = run_dir / "repair-archive" / stamp
    report_dir = run_dir / "repair-report"
    for d in (pulls_dir, api_dir, repair_dir, original_dir, patch_backup_dir,
              archive_dir, report_dir):
        d.mkdir(parents=True, exist_ok=True)

    upstream = args.up
    owner, repo = upstream.split("/", 1)

    # All PR refs saved by the initial run.
    ref_proc = git([
        "for-each-ref", "refs/archive/pr",
        "--format=%(refname)%09%(objectname)",
    ], bare)
    pr_refs: dict[int, dict[str, str]] = {}
    for line in ref_proc.stdout.decode().splitlines():
        if "\t" not in line:
            continue
        ref, sha = line.split("\t", 1)
        m = PR_REF_RE.match(ref)
        if not m:
            continue
        number, kind = int(m.group(1)), m.group(2)
        pr_refs.setdefault(number, {})[kind] = sha
    save_json(repair_dir / "pr-refs.json", pr_refs)

    old_verify_path = run_dir / "report" / "VERIFY.json"
    old_verify = json.loads(old_verify_path.read_text()) if old_verify_path.exists() else {}
    # The first discussion fetch wrote into the run root's mirror/github tree;
    # copy that append-only metadata into the committed work tree.
    legacy_github = run_dir / "mirror" / "github"
    if legacy_github.exists():
        for subname in ("discussions", "commit-comments"):
            src = legacy_github / subname
            if src.exists():
                shutil.copytree(src, github_dir / subname, dirs_exist_ok=True)
        legacy_summary = legacy_github / "extra-interactions-summary.json"
        summary_dst = github_dir / "extra-interactions-summary.json"
        if legacy_summary.exists() and not summary_dst.exists():
            shutil.copy2(legacy_summary, summary_dst)

    discussion_summary_path = github_dir / "extra-interactions-summary.json"
    discussion_summary = (
        json.loads(discussion_summary_path.read_text())
        if discussion_summary_path.exists() else {}
    )
    attachment_manifest_path = meta / "attachments" / "manifest.json"
    attachment_manifest = (
        json.loads(attachment_manifest_path.read_text())
        if attachment_manifest_path.exists() else []
    )
    discussion_attachment_path = (
        meta / "attachments" / "discussions" /
        "discussion-attachments-manifest.json"
    )
    if discussion_attachment_path.exists():
        discussion_attachments = json.loads(
            discussion_attachment_path.read_text(encoding="utf-8")
        )
        attachment_manifest.extend(discussion_attachments)

    results: list[dict[str, Any]] = []
    unresolved: list[dict[str, Any]] = []

    for number in sorted(pr_refs):
        refs = pr_refs[number]
        head_sha = refs.get("head")
        merge_sha = refs.get("merge")
        thread_path = pulls_dir / f"{number:04d}-pr.json"
        cached_thread: dict[str, Any] = {}
        if thread_path.exists():
            raw_thread = thread_path.read_bytes()
            backup_if_different(thread_path, raw_thread, original_dir, stamp)
            try:
                cached_thread = json.loads(raw_thread.decode("utf-8"))
            except json.JSONDecodeError:
                cached_thread = {"_parse_error": True}
        cached_pr = cached_thread.get("pull") or {}

        api_status, api_body = gh_api(f"repos/{upstream}/pulls/{number}")
        api_file = api_dir / f"{number:04d}-{api_status or 'unknown'}.txt"
        if not api_file.exists():
            api_file.write_text(
                f"HTTP {api_status}\n\n{api_body}", encoding="utf-8"
            )

        pr_json: dict[str, Any] | None = None
        if api_status == 200:
            try:
                pr_json = json.loads(api_body)
                save_json(api_dir / f"{number:04d}-pull.json", pr_json)
            except json.JSONDecodeError:
                pr_json = None

        base_sha = None
        source = None
        api_error = None
        if pr_json and pr_json.get("base", {}).get("sha"):
            base_sha = pr_json["base"]["sha"]
            head_sha = pr_json.get("head", {}).get("sha") or head_sha
            source = "github-pull-api"
        elif cached_pr.get("base", {}).get("sha"):
            # GitHub API can be rate-limited. The first run already saved the
            # complete PR object, including exact base/head commits.
            base_sha = cached_pr["base"]["sha"]
            head_sha = (cached_pr.get("head") or {}).get("sha") or head_sha
            source = "saved-pr-api-metadata"
        elif merge_sha:
            # For a GitHub merge ref, first parent is the base and second is
            # the PR head. This also recovers deleted/inaccessible PRs.
            base_p = git(["rev-parse", f"{merge_sha}^1"], bare, check=False)
            head_p = git(["rev-parse", f"{merge_sha}^2"], bare, check=False)
            if base_p.returncode == 0:
                base_sha = base_p.stdout.decode().strip()
                source = "github-merge-ref-first-parent"
            if head_p.returncode == 0:
                head_sha = head_p.stdout.decode().strip()
        else:
            api_error = f"API HTTP {api_status}; no merge ref available"

        patch_bytes = b""
        diff_bytes = b""
        patch_error = None
        if base_sha and head_sha:
            patch_p = git(
                ["format-patch", "--stdout", f"{base_sha}..{head_sha}"],
                bare, check=False,
            )
            diff_p = git(
                ["diff", "--binary", f"{base_sha}", f"{head_sha}"],
                bare, check=False,
            )
            if patch_p.returncode != 0:
                patch_error = patch_p.stderr.decode("utf-8", "replace")[-1200:]
            elif diff_p.returncode != 0:
                patch_error = diff_p.stderr.decode("utf-8", "replace")[-1200:]
            else:
                patch_bytes = patch_p.stdout
                diff_bytes = diff_p.stdout
        else:
            patch_error = patch_error or "missing base/head commit"

        patch_path = pulls_dir / f"{number:04d}-pr.patch"
        diff_path = pulls_dir / f"{number:04d}-pr.diff"

        generated_patch = patch_bytes
        generated_diff = diff_bytes
        patch_fallback: dict[str, Any] | None = None
        diff_fallback: dict[str, Any] | None = None

        # The first run downloaded GitHub's own .patch/.diff before a local
        # status-field bug marked them as failed. Prefer those authoritative
        # web artifacts when present; retain Git-regenerated bytes as sidecars.
        original_patch = latest_nonempty_backup(
            patch_backup_dir, f"{number:04d}-pr.patch"
        )
        if original_patch and original_patch.read_bytes() != patch_bytes:
            sidecar = pulls_dir / f"{number:04d}-pr.git-generated.patch"
            if generated_patch and not sidecar.exists():
                sidecar.write_bytes(generated_patch)
            patch_fallback = {
                "generated_size": len(generated_patch),
                "generated_sha256": sha256_bytes(generated_patch),
                "sidecar": str(sidecar.relative_to(meta)) if sidecar.exists() else None,
                "original_backup": str(original_patch.relative_to(run_dir)),
            }
            patch_bytes = original_patch.read_bytes()
            patch_error = None
            source = "github-web-patch-restored-from-first-download"

        original_diff = latest_nonempty_backup(
            patch_backup_dir, f"{number:04d}-pr.diff"
        )
        if original_diff and original_diff.read_bytes() != diff_bytes:
            sidecar = pulls_dir / f"{number:04d}-pr.git-generated.diff"
            if generated_diff and not sidecar.exists():
                sidecar.write_bytes(generated_diff)
            diff_fallback = {
                "generated_size": len(generated_diff),
                "generated_sha256": sha256_bytes(generated_diff),
                "sidecar": str(sidecar.relative_to(meta)) if sidecar.exists() else None,
                "original_backup": str(original_diff.relative_to(run_dir)),
            }
            diff_bytes = original_diff.read_bytes()
            patch_error = None
            source = "github-web-diff-restored-from-first-download"

        backup_if_different(patch_path, patch_bytes, patch_backup_dir, stamp)
        backup_if_different(diff_path, diff_bytes, patch_backup_dir, stamp)
        patch_path.write_bytes(patch_bytes)
        diff_path.write_bytes(diff_bytes)

        old_thread = cached_thread
        generated_at = datetime.now(timezone.utc).isoformat()

        def artifact_record(path: Path, data: bytes, kind: str) -> dict[str, Any]:
            return {
                "ok": patch_error is None,
                "status": "generated_from_git" if patch_error is None else "generation_failed",
                "source": source,
                "kind": kind,
                "url": f"https://github.com/{upstream}/pull/{number}.{kind}",
                "local_path": str(path.relative_to(meta)),
                "size": len(data),
                "sha256": sha256_bytes(data),
                "base_sha": base_sha,
                "head_sha": head_sha,
                "generated_at": generated_at,
                "error": patch_error,
            }

        patch_rec = artifact_record(patch_path, patch_bytes, "patch")
        diff_rec = artifact_record(diff_path, diff_bytes, "diff")
        if patch_fallback:
            patch_rec["generated_fallback"] = patch_fallback
        if diff_fallback:
            diff_rec["generated_fallback"] = diff_fallback
        prior_patch = old_thread.get("raw_patch")
        prior_diff = old_thread.get("raw_diff")

        if not old_thread:
            old_thread = {
                "number": number,
                "is_pr": True,
                "issue": {
                    "number": number,
                    "state": "unavailable_or_deleted",
                    "api_status": api_status,
                    "api_error": api_body[:2000],
                    "title": (pr_json or {}).get("title"),
                    "base": (pr_json or {}).get("base"),
                    "head": (pr_json or {}).get("head"),
                },
                "comments": [],
                "timeline": [],
                "pull": pr_json,
                "reviews": [],
                "review_comments": [],
                "files": [],
                "commits": [],
                "raw_patch": patch_rec,
                "raw_diff": diff_rec,
                "repair_note": (
                    "PR API was unavailable. Git head/merge refs and generated "
                    "diff/patch are preserved; no comments or reviews were invented."
                ),
                "git_refs": refs,
            }
        else:
            old_thread["raw_patch"] = patch_rec
            old_thread["raw_diff"] = diff_rec
            if prior_patch is not None:
                old_thread["raw_patch"]["prior_attempt"] = prior_patch
            if prior_diff is not None:
                old_thread["raw_diff"]["prior_attempt"] = prior_diff
            old_thread["repair_generated_at"] = generated_at
            old_thread["repair_api_status"] = api_status
            old_thread["git_refs"] = refs

        save_json(thread_path, old_thread)
        append_jsonl(repair_dir / "pr-patch-manifest.jsonl", {
            "number": number,
            "api_status": api_status,
            "base_sha": base_sha,
            "head_sha": head_sha,
            "merge_sha": merge_sha,
            "patch": patch_rec,
            "diff": diff_rec,
        })

        item = {
            "number": number,
            "api_status": api_status,
            "source": source,
            "base_sha": base_sha,
            "head_sha": head_sha,
            "merge_sha": merge_sha,
            "patch_size": len(patch_bytes),
            "diff_size": len(diff_bytes),
            "patch_sha256": patch_rec["sha256"],
            "diff_sha256": diff_rec["sha256"],
            "error": patch_error,
            "api_error": api_error,
        }
        results.append(item)
        if patch_error or not base_sha or not head_sha:
            unresolved.append(item)

    # Refresh the human index with repair status without deleting old rows.
    index_path = meta / "INDEX.md"
    index_append = [
        "",
        "## 补丁修复追加记录",
        "",
        f"- 生成时间：{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}",
        f"- PR 引用：{len(results)} 个；补丁和 diff 均从 Git 提交/合并引用重新生成。",
        f"- 讨论：{discussion_summary.get('discussions', 0)} 个；"
        f"提交评论：{discussion_summary.get('commit_comments', 0)} 条。",
        f"- 可识别附件：{len(attachment_manifest)} 个，"
        f"失败 {sum(not x.get('ok') for x in attachment_manifest)} 个。",
        "",
        "| PR | API | Base | Head/Merge | Patch bytes | Diff bytes |",
        "|---:|---:|---|---|---:|---:|",
    ]
    for x in results:
        index_append.append(
            f"| {x['number']} | {x['api_status']} | "
            f"`{(x['base_sha'] or '缺失')[:12]}` | "
            f"`{(x['head_sha'] or x['merge_sha'] or '缺失')[:12]}` | "
            f"{x['patch_size']} | {x['diff_size']} |"
        )
    with index_path.open("a", encoding="utf-8") as f:
        f.write("\n".join(index_append) + "\n")

    repair_summary = {
        "status": "complete" if not unresolved else "completed_with_warnings",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "upstream": upstream,
        "target": args.target,
        "run_dir": str(run_dir),
        "prs": results,
        "unresolved": unresolved,
        "discussions": discussion_summary,
        "attachments": {
            "total": len(attachment_manifest),
            "downloaded": sum(bool(x.get("ok")) for x in attachment_manifest),
            "failed": sum(not x.get("ok") for x in attachment_manifest),
        },
        "initial_verification": {
            "status": old_verify.get("status"),
            "release_url": old_verify.get("release_url"),
            "target_sha": old_verify.get("target_sha"),
            "upstream_sha": old_verify.get("upstream_sha"),
            "counts": old_verify.get("counts"),
        },
        "notes": [
            "Initial release and all old assets were retained.",
            "PR #12/#13 were absent from the current PR API, but their head/merge "
            "Git refs and generated patches were preserved.",
            "If the live PR API is rate-limited, exact base/head commits and "
            "comments from the first complete metadata fetch are used as fallback.",
            "The empty Wiki clone has no commits and is recorded as unavailable.",
        ],
    }
    save_json(repair_dir / "repair-summary.json", repair_summary)
    save_json(report_dir / "REPAIR.json", repair_summary)

    repair_md = [
        f"# {args.repo} 镜像修复与补全报告",
        "",
        f"- 生成时间：{repair_summary['generated_at']}",
        f"- 上游：https://github.com/{upstream}",
        f"- 镜像：https://github.com/{args.target}",
        f"- 首个归档 Release：{old_verify.get('release_url', '未知')}",
        f"- 本次状态：**{repair_summary['status']}**",
        "",
        "## 修复内容",
        "",
        f"- 从 Git 引用生成/补全 **{len(results)}** 个 PR 的 `.patch` 与 `.diff`。",
        f"- 讨论区：**{discussion_summary.get('discussions', 0)}** 个，"
        f"含全部可见评论和回复；提交评论 **{discussion_summary.get('commit_comments', 0)}** 条。",
        f"- 附件清单：**{len(attachment_manifest)}** 项，"
        f"成功 **{repair_summary['attachments']['downloaded']}**，"
        f"失败 **{repair_summary['attachments']['failed']}**。",
        "- 上游没有 Release 附件、Actions 制品或可用 Wiki 提交；这些状态已写入元数据。",
        "- 原始失败 JSON、API 响应和旧补丁均保留在 `mirror/repair/` 与备份目录。",
        "",
        "## PR 补丁明细",
        "",
        "| PR | API | 来源 | Patch SHA256 | Diff SHA256 |",
        "|---:|---:|---|---|---|",
    ]
    for x in results:
        repair_md.append(
            f"| {x['number']} | {x['api_status']} | {x['source']} | "
            f"`{x['patch_sha256'][:16]}` | `{x['diff_sha256'][:16]}` |"
        )
    if unresolved:
        repair_md += ["", "## 未解决项", ""]
        for x in unresolved:
            repair_md.append(f"- PR #{x['number']}: {x.get('error')}")
    else:
        repair_md += ["", "所有可从 Git 引用恢复的 PR 补丁均已生成。"]
    repair_text = "\n".join(repair_md) + "\n"
    (work / "MIRROR-REPAIR.md").write_text(repair_text, encoding="utf-8")
    (repair_dir / "MIRROR-REPAIR.md").write_text(repair_text, encoding="utf-8")

    # Copy this reproducible script into metadata.
    scripts_dir = meta / "scripts"
    scripts_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(__file__), scripts_dir / Path(__file__).name)

    git(["add", "MIRROR-REPAIR.md", "mirror"], work)
    status_p = git(["status", "--porcelain"], work)
    new_target_sha = old_verify.get("target_sha")
    if status_p.stdout.strip():
        git([
            "commit", "-m",
            "chore: repair generated PR patches and inaccessible PR metadata",
        ], work)
        push = git(["push", "origin", "HEAD:refs/heads/main"], work)
        new_target_sha = git(["rev-parse", "HEAD"], work).stdout.decode().strip()
        repair_summary["target_sha"] = new_target_sha
        save_json(repair_dir / "repair-summary.json", repair_summary)
        save_json(report_dir / "REPAIR.json", repair_summary)
        print(push.stderr.decode("utf-8", "replace"))
    else:
        print("no repair commit changes")

    # Fetch the new target commit into the bare repository without pruning.
    git([
        "fetch", "target",
        "+refs/heads/*:refs/heads/*",
        "+refs/tags/*:refs/tags/*",
        "+refs/archive/*:refs/archive/*",
    ], bare)

    source_tar = archive_dir / f"{args.repo}-source-{new_target_sha[:12]}-{stamp}.tar.gz"
    source_p = git([
        "archive", "--format=tar.gz",
        f"--prefix={args.repo}-{new_target_sha[:12]}/",
        "-o", str(source_tar), "HEAD",
    ], work)
    if source_p.returncode != 0 or not source_tar.exists():
        raise RuntimeError("source archive failed")

    metadata_tar = archive_dir / f"{args.repo}-github-metadata-repair-{stamp}.tar.gz"
    tar_directory(meta, metadata_tar, f"{args.repo}-mirror")

    bundle = archive_dir / f"{args.repo}-all-refs-repair-{stamp}.bundle"
    bundle_p = git(["bundle", "create", str(bundle), "--all"], bare)
    if bundle_p.returncode != 0 or not bundle.exists():
        raise RuntimeError("bundle create failed")

    for src, name in (
        (work / "MIRROR-REPAIR.md", "MIRROR-REPAIR.md"),
        (report_dir / "REPAIR.json", "REPAIR.json"),
    ):
        shutil.copy2(src, archive_dir / name)

    files = [source_tar, metadata_tar, bundle,
             archive_dir / "MIRROR-REPAIR.md", archive_dir / "REPAIR.json"]
    checksums = {p.name: sha256_file(p) for p in files}
    (archive_dir / "SHA256SUMS-repair.txt").write_text(
        "\n".join(f"{h}  {name}" for name, h in sorted(checksums.items())) + "\n",
        encoding="utf-8",
    )

    release_tag = f"mirror-repair-{stamp}"
    notes = f"""## {args.repo} 补丁修复与完整元数据追加归档

- 镜像仓库：https://github.com/{args.target}
- 上游仓库：https://github.com/{upstream}
- 修复提交：`{new_target_sha}`
- 生成时间：{datetime.now(timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')}
- 首个 Release 保留不变：{old_verify.get('release_url', '未知')}

### 本次内容

- 为 {len(results)} 个 PR 生成 patch/diff；#12/#13 即使当前 PR API 不可见，也通过已保存的 merge/head Git 引用恢复。
- 讨论区 {discussion_summary.get('discussions', 0)} 个、提交评论 {discussion_summary.get('commit_comments', 0)} 条。
- 附件 {len(attachment_manifest)} 项，成功 {repair_summary['attachments']['downloaded']}，失败 {repair_summary['attachments']['failed']}。
- 新增源码快照、完整元数据包、全引用 Git bundle、校验和与修复报告。

旧 Release、旧附件、旧分支、旧标签和历史 Git 引用均未删除。
"""
    notes_path = archive_dir / "RELEASE-NOTES-repair.md"
    notes_path.write_text(notes, encoding="utf-8")

    gh_release = subprocess.run(
        ["gh", "release", "create", release_tag, "--repo", args.target,
         "--title", f"{args.repo} 补丁修复与元数据补全 {stamp}",
         "--notes-file", str(notes_path)],
        capture_output=True, text=True, check=False,
    )
    if gh_release.returncode != 0 and "already exists" not in gh_release.stderr:
        raise RuntimeError(gh_release.stderr)

    uploaded: list[dict[str, Any]] = []
    for p in files + [archive_dir / "SHA256SUMS-repair.txt"]:
        print(f"uploading {p.name} ({p.stat().st_size} bytes)", flush=True)
        up = subprocess.run(
            ["gh", "release", "upload", release_tag, str(p),
             "--repo", args.target, "--clobber"],
            capture_output=True, text=True, check=False,
        )
        if up.returncode != 0:
            raise RuntimeError(up.stderr)
        uploaded.append({"name": p.name, "size": p.stat().st_size,
                         "sha256": sha256_file(p)})

    # Final independent verification.
    remote_p = git(["ls-remote", f"https://github.com/{args.target}.git"], run_dir)
    remote_refs = parse_ls_remote(remote_p.stdout.decode())
    local_p = git([
        "for-each-ref",
        "--format=%(refname)%09%(objectname)",
    ], bare)
    local_refs = parse_ls_remote(local_p.stdout.decode())
    mismatches = []
    compared = 0
    for ref, sha in local_refs.items():
        if not (ref.startswith("refs/heads/") or
                ref.startswith("refs/tags/") or
                ref.startswith("refs/archive/")):
            continue
        compared += 1
        if remote_refs.get(ref) != sha:
            mismatches.append({"ref": ref, "local": sha,
                               "remote": remote_refs.get(ref)})

    bundle_verify = git(["bundle", "verify", str(bundle)], bare, check=False)
    sum_check = subprocess.run(
        ["sha256sum", "-c", "SHA256SUMS-repair.txt"],
        cwd=archive_dir, capture_output=True, text=True, check=False,
    )
    release_info_p = subprocess.run(
        ["gh", "api", f"repos/{args.target}/releases/tags/{release_tag}"],
        capture_output=True, text=True, check=False,
    )
    release_info = json.loads(release_info_p.stdout) if release_info_p.returncode == 0 else {}
    remote_assets = [
        {"id": a.get("id"), "name": a.get("name"), "size": a.get("size"),
         "url": a.get("browser_download_url")}
        for a in release_info.get("assets", [])
    ]
    expected_names = {p.name for p in files} | {"SHA256SUMS-repair.txt"}
    missing_assets = sorted(expected_names - {a["name"] for a in remote_assets})

    verification = {
        "status": (
            "complete" if not mismatches and bundle_verify.returncode == 0
            and sum_check.returncode == 0 and not missing_assets
            and not unresolved
            and repair_summary["attachments"]["failed"] == 0
            else "completed_with_warnings"
        ),
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "release_tag": release_tag,
        "release_url": release_info.get("html_url"),
        "target_sha": new_target_sha,
        "upstream_sha": old_verify.get("upstream_sha"),
        "refs": {
            "compared": compared,
            "remote_count": len(remote_refs),
            "local_count": len(local_refs),
            "mismatches": mismatches,
        },
        "bundle_verify": {
            "returncode": bundle_verify.returncode,
            "stdout": bundle_verify.stdout.decode("utf-8", "replace")[-2000:],
            "stderr": bundle_verify.stderr.decode("utf-8", "replace")[-2000:],
        },
        "checksum_verify": {
            "returncode": sum_check.returncode,
            "stdout": sum_check.stdout[-3000:],
            "stderr": sum_check.stderr[-3000:],
        },
        "missing_release_assets": missing_assets,
        "uploaded": uploaded,
        "remote_assets": remote_assets,
        "unresolved": unresolved,
    }
    save_json(report_dir / "VERIFY-repair.json", verification)
    save_json(archive_dir / "VERIFY-repair.json", verification)

    verify_upload = subprocess.run(
        ["gh", "release", "upload", release_tag,
         str(archive_dir / "VERIFY-repair.json"),
         "--repo", args.target, "--clobber"],
        capture_output=True, text=True, check=False,
    )
    if verify_upload.returncode != 0:
        raise RuntimeError(verify_upload.stderr)

    final_checksums = {}
    for p in files + [
        archive_dir / "SHA256SUMS-repair.txt",
        archive_dir / "VERIFY-repair.json",
    ]:
        final_checksums[p.name] = sha256_file(p)
    (archive_dir / "SHA256SUMS-FINAL-repair.txt").write_text(
        "\n".join(f"{h}  {n}" for n, h in sorted(final_checksums.items())) + "\n",
        encoding="utf-8",
    )
    final_upload = subprocess.run(
        ["gh", "release", "upload", release_tag,
         str(archive_dir / "SHA256SUMS-FINAL-repair.txt"),
         "--repo", args.target, "--clobber"],
        capture_output=True, text=True, check=False,
    )
    if final_upload.returncode != 0:
        raise RuntimeError(final_upload.stderr)

    # Copy human-readable results into the chat project directory.
    dest = Path("/home/user/Doubao/chats/38462633971045378/v2ray-mirror-report")
    dest.mkdir(parents=True, exist_ok=True)
    for name in (
        "MIRROR-REPAIR.md", "REPAIR.json", "VERIFY-repair.json",
        "SHA256SUMS-repair.txt", "SHA256SUMS-FINAL-repair.txt",
    ):
        src = work / name if name == "MIRROR-REPAIR.md" else archive_dir / name
        if src.exists():
            shutil.copy2(src, dest / name)
    repair_meta_dest = dest / "repair"
    if repair_meta_dest.exists():
        for f in repair_dir.rglob("*"):
            if f.is_file():
                rel = f.relative_to(repair_dir)
                target = repair_meta_dest / rel
                target.parent.mkdir(parents=True, exist_ok=True)
                if not target.exists():
                    shutil.copy2(f, target)
    else:
        shutil.copytree(repair_dir, repair_meta_dest)

    print(json.dumps(verification, ensure_ascii=False, indent=2))
    return 0 if verification["status"] == "complete" else 2


if __name__ == "__main__":
    raise SystemExit(main())
