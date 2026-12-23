# 存储与恢复

脚本 `scripts/session_return.py` 需要 Python 3.9+ 标准库。以下命令从 Skill 根目录运行。可将 `$INPUT` 替换为本次脱敏 JSON 的绝对路径，或省略 `--input` 从标准输入传入。不要把原始会话、密钥、未审核数据写进示例或命令行参数。只读预览不需要临时文件。

```sh
python3 scripts/session_return.py preview --input "$INPUT"
python3 scripts/session_return.py save --input "$INPUT"
python3 scripts/session_return.py validate --report "$REPORT"
python3 scripts/session_return.py rebuild
```

前两条可加 `--project "/绝对路径/项目"`。明确归属且安全时才传入。所有命令可加 `--root`，其优先级高于 `SESSION_RETURN_HOME`，再回退到 `~/Session-Return`。沿用用户已选根目录，不要混用。目录在正式写入时创建。任何写入前确认用户未指定只预览。预览的新 UUID、路径和时间仅供示意，使用正式保存返回的值。

## 输入

参照 [完整示例](../assets/example.json)，用当前会话内容替换全部示例值。禁止直接保存示例到用户库。`body` 写模板生成的 Markdown，省略一级标题和页首摘要。输出字段由 [报告规范](../assets/session.schema.json) 和 [索引规范](../assets/index.schema.json) 限定。输入与输出有以下差异。

- 必填 `title`、`summary`、`body`、`status`、`disposition`、`disposition_reason`、`value`、`value_reason` 和 `sanitized`。必须完成实际脱敏检查后才传 `true`。脚本仅额外拦截常见凭据格式，无法识别所有隐私。`privacy` 默认 `private`，`restricted` 会隐藏索引中的标题、摘要、分类和标签，新文件名也会隐藏标题。原文、来源标识、路径仍应放在可信的私有位置。
- `source` 包含 `agent`、`instance`（账号范围的非敏感别名）、`session_id`、`model`、`url` 和 `completeness`（`full / partial / summary_only / unknown`）。无可靠原生标识时留空。更新时沿用完整来源，或者传入已知的报告 `id`。两者均无时会创建独立记录。来源有多个匹配时先核实。不可凭空编造会话 ID。
- `outputs` 是七类产出的英文标识数组。`candidates` 是值得加工的方向数组，脚本生成 `processing`。参考评估规则。提交 `content_potential`、`has_open_tasks` 和 `new_session`。只给确实安全的低价值会话建议删除，要求来源完整、没有候选和遗留事项。建议不会改变原会话。
- 可选 `started_at`、`ended_at`（带时区的 ISO 8601）、`category`、`tags`、`related_projects`（注册表 ID）、`classification_pending`、`cost`（duration_seconds、input_tokens、output_tokens、cached_tokens、amount、currency，缺失数据用 null）、`extensions`（扩展对象）。`project_id`、版本、哈希、写入时间由脚本填写，勿将整份输出直接作为输入。重复更新提交完整的新正文，保留仍有效的旧决策、人工内容及候选，除非有用户明确指示。

## 数据与异常

- 私有项目写 `<项目>/.sessions/`。不存在或不可写的项目暂存到全局 `inbox/YYYY/MM/`，标记待分类并保留 `extensions.intended_project`。共享项目待确认时主动省略 `--project`，将目标写入该扩展字段并设 `classification_pending: true`。不自动迁移既有报告。
- `index/projects.json` 保存项目注册表，移动项目后应先核对并更新注册表中的根目录，再重建。`index/sessions.jsonl` 每行一条，按 ID 更新。原始报告是权威数据。保留注册表的独立备份。多个 Agent 共享同一根目录及锁。只在同一台机器的本地文件系统内保证协作写入。
- 报告使用 YAML 1.2 子集，顶层每键一行，值使用 JSON 写法。后续处理器修改 `processing` 或 `processing_history` 要保持该格式并重建索引。手改正文或外部变更会触发冲突保护，禁止强制覆盖，先与用户核对。按版本核对后续加工成果，已有处理状态不会因再次收尾自动清零。
- `rebuild` 仅用于用户要求重建或修复丢失的索引。会扫描已登记项目与全局报告，原子替换索引。离线项目保留旧记录并报告 `partial`。UUID 冲突或无法校验的正文会阻止重建。仅在确认根目录与注册表正确且完整时执行。只读环境输出 `export_only`，提供可导入 JSON 和阅读版，所有未确定的身份及位置仅作占位，后续以 `save` 结果为准。
