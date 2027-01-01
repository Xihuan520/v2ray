# v2ray 镜像修复与补全报告

- 生成时间：2027-01-01T16:52:49.754716+00:00
- 上游：https://github.com/free18/v2ray
- 镜像：https://github.com/Xihuan520/v2ray
- 首个归档 Release：https://github.com/Xihuan520/v2ray/releases/tag/mirror-archive-20270102-000727
- 本次状态：**complete**

## 修复内容

- 从 Git 引用生成/补全 **4** 个 PR 的 `.patch` 与 `.diff`。
- 讨论区：**11** 个，含全部可见评论和回复；提交评论 **2** 条。
- 附件清单：**36** 项，成功 **34**，失败 **2**。
- 上游没有 Release 附件、Actions 制品或可用 Wiki 提交；这些状态已写入元数据。
- 原始失败 JSON、API 响应和旧补丁均保留在 `mirror/repair/` 与备份目录。

## PR 补丁明细

| PR | API | 来源 | Patch SHA256 | Diff SHA256 |
|---:|---:|---|---|---|
| 3 | 0 | github-web-diff-restored-from-first-download | `c09e312be393f8c3` | `238a54504943fc58` |
| 12 | 404 | github-merge-ref-first-parent | `bf4a385af8e724bf` | `e1f5aefb031c037b` |
| 13 | 404 | github-merge-ref-first-parent | `fc6390801c289d33` | `40a512643f4f14f2` |
| 16 | 0 | github-web-diff-restored-from-first-download | `7518076464e83bc5` | `423fce5d5eec154a` |

所有可从 Git 引用恢复的 PR 补丁均已生成。

## 后续附件分类勘误

初次统计中的 2 个“失败”是带时效 JWT 签名的私有图片直链，访问时已过期并返回 404；同一图片的永久 `github.com/user-attachments/assets/...` 链接已成功下载。实际归档图片为 **2 个**，均保留无扩展名原始文件和内容识别后的 `.png` 副本。详见 `MIRROR-ATTACHMENT-ADDENDUM.md`。
