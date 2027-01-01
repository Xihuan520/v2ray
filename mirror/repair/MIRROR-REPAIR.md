# v2ray 镜像修复与补全报告

- 生成时间：2027-01-01T16:19:10.845342+00:00
- 上游：https://github.com/free18/v2ray
- 镜像：https://github.com/Xihuan520/v2ray
- 首个归档 Release：https://github.com/Xihuan520/v2ray/releases/tag/mirror-archive-20270102-000727
- 本次状态：**complete**

## 修复内容

- 从 Git 引用生成/补全 **4** 个 PR 的 `.patch` 与 `.diff`。
- 讨论区：**0** 个，含全部可见评论和回复；提交评论 **0** 条。
- 附件清单：**32** 项，成功 **32**，失败 **0**。
- 上游没有 Release 附件、Actions 制品或可用 Wiki 提交；这些状态已写入元数据。
- 原始失败 JSON、API 响应和旧补丁均保留在 `mirror/repair/` 与备份目录。

## PR 补丁明细

| PR | API | 来源 | Patch SHA256 | Diff SHA256 |
|---:|---:|---|---|---|
| 3 | 403 | saved-pr-api-metadata | `ef8781d3670f9264` | `cf1c779f9a8f6f6f` |
| 12 | 403 | github-merge-ref-first-parent | `bf4a385af8e724bf` | `e1f5aefb031c037b` |
| 13 | 403 | github-merge-ref-first-parent | `fc6390801c289d33` | `40a512643f4f14f2` |
| 16 | 403 | saved-pr-api-metadata | `981acbf1d0647b6b` | `eba980a20d373d33` |

所有可从 Git 引用恢复的 PR 补丁均已生成。
