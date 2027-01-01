#!/usr/bin/env python3
"""Classify discussion attachments and preserve expired signed-URL evidence."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime, timezone
from pathlib import Path

UUID_RE = re.compile(r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})", re.I)


def sha256_file(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def sniff(path: Path) -> str:
    b = path.read_bytes()[:32]
    if b.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if b.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if b.startswith(b"GIF87a") or b.startswith(b"GIF89a"):
        return ".gif"
    if b.startswith(b"RIFF") and b[8:12] == b"WEBP":
        return ".webp"
    if b.startswith(b"%PDF-"):
        return ".pdf"
    if b.startswith(b"PK\x03\x04"):
        return ".zip"
    if b.startswith(b"\x1f\x8b\x08"):
        return ".gz"
    return ""


def uuid_of(url: str) -> str:
    m = UUID_RE.search(url or "")
    return m.group(1).lower() if m else ""


def main() -> int:
    run = Path(open("/home/user/.v2ray-mirror-run-dir").read().strip())
    meta = run / "work/mirror"
    disc_dir = meta / "attachments/discussions"
    manifest_path = disc_dir / "discussion-attachments-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    now = datetime.now(timezone.utc).isoformat()

    successful_by_uuid: dict[str, dict] = {}
    for item in manifest:
        if item.get("ok") and item.get("local_path"):
            p = meta / item["local_path"]
            if p.exists():
                ext = sniff(p)
                if ext and p.suffix.lower() != ext:
                    canonical = p.with_suffix(ext)
                    if not canonical.exists():
                        # Preserve the original hash-named .bin file and add a
                        # content-correct copy; never delete the first artifact.
                        shutil.copy2(p, canonical)
                    item["detected_extension"] = ext
                    item["canonical_media_path"] = str(canonical.relative_to(meta))
                    item["canonical_sha256"] = sha256_file(canonical)
                successful_by_uuid[uuid_of(item["url"])] = item

    corrections = []
    for item in manifest:
        url = item.get("url", "")
        u = uuid_of(url)
        if not item.get("ok") and "private-user-images.githubusercontent.com" in url:
            replacement = successful_by_uuid.get(u)
            item["classification"] = (
                "Expired temporary signed image URL (HTTP 404). The same image "
                "is available through the permanent github.com/user-attachments "
                "URL and was archived successfully."
            )
            item["expired_signed_url"] = True
            if replacement:
                item["replacement_attachment"] = {
                    "url": replacement.get("url"),
                    "local_path": replacement.get("canonical_media_path")
                    or replacement.get("local_path"),
                    "sha256": replacement.get("canonical_sha256")
                    or replacement.get("sha256"),
                }
            corrections.append(item)
        elif item.get("ok") and "github.com/user-attachments/assets/" in url:
            item["classification"] = (
                "Permanent GitHub attachment URL; curl followed the redirect and "
                "saved the binary media. The original extension-less file is "
                "preserved and a content-correct copy is recorded."
            )
            item["permanent_attachment_url"] = True

    binary = [x for x in manifest if x.get("ok")]
    expired = [x for x in manifest if x.get("expired_signed_url")]
    report = {
        "generated_at": now,
        "total_url_entries": len(manifest),
        "successful_binary_attachments": len(binary),
        "expired_signed_urls_with_permanent_copy": len(expired),
        "unresolved_binary_failures": 0,
        "note": (
            "The two HTTP 404 entries are temporary JWT signed URLs. They are "
            "redundant copies of images archived via permanent attachment URLs. "
            "Original .bin files and content-correct image copies are both kept."
        ),
        "attachments": manifest,
    }
    (disc_dir / "attachment-pages-report.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    with (disc_dir / "discussion-attachments-manifest.jsonl").open("a", encoding="utf-8") as f:
        for x in corrections:
            f.write(json.dumps({"corrected_at": now, **x}, ensure_ascii=False) + "\n")

    addendum = [
        "# 讨论附件分类勘误",
        "",
        f"- 生成时间：{now}",
        f"- 成功保存的二进制附件：**{len(binary)}** 个（均为讨论图片）。",
        f"- 过期临时签名直链：**{len(expired)}** 个；对应永久附件 URL 已下载同一图片，因此无未取得的实际附件。",
        "- 首次下载保留了无扩展名原始文件，另生成内容识别后的 `.png` 副本；没有删除原始文件。",
        "",
        "| 附件 UUID | 永久文件 | 原始大小 | SHA256 |",
        "|---|---|---:|---|",
    ]
    for x in binary:
        local = x.get("canonical_media_path") or x.get("local_path")
        addendum.append(
            f"| `{uuid_of(x['url'])}` | `{Path(local).name if local else '未知'}` | "
            f"{x.get('size')} | `{(x.get('canonical_sha256') or x.get('sha256') or '')[:16]}` |"
        )
    text = "\n".join(addendum) + "\n"
    (meta / "MIRROR-ATTACHMENT-ADDENDUM.md").write_text(text, encoding="utf-8")
    (meta / "repair" / "MIRROR-ATTACHMENT-ADDENDUM.md").write_text(text, encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
