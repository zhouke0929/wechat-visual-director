# CLI 调用契约

首次使用先运行 Skill 内 `scripts/ensure-workbench.ps1` 或 `scripts/ensure-workbench.sh`：缺失时安装正式包，已有时启动检查；成功 JSON 的 `launcher` 为后续稳定入口，`workbench_url` 为用户入口。失败或显式安装恢复时读取同目录的 `install.md`。不要手动启动系统 Python、uvicorn、Next.js 或 Vite。

## 常用命令

```powershell
# 环境和服务状态
& "{launcher}" doctor --json

# 创建只预检；宿主读上下文、提交规划后才打开评审
& "{launcher}" task create --file C:\path\article.md --json
& "{launcher}" task context <task-id> --json
& "{launcher}" task plan <task-id> --brief C:\path\editorial-brief.json --expected-task-version <version> --host-model host_managed --open --json

# 同一原稿显式另建任务
& "{launcher}" task create --file C:\path\article.md --new-task --json

# 默认只列成稿；找回未交稿的任务时可用 task list --include-unplanned --json
# 查询和打开任务
& "{launcher}" task list --query "<标题关键词>" --page 1 --json
& "{launcher}" task status <task-id> --json
& "{launcher}" task open <task-id> --json

# 用户确认主题后，读取当前宿主可执行的受控配图请求
& "{launcher}" image context <task-id> --json

# 用户明确要求宿主生成封面时，只读取封面请求
& "{launcher}" image context <task-id> --asset-type cover --json

# 宿主原生生图完成后，把文件导回工作台作为待审核候选
& "{launcher}" image import <task-id> --plan-id <plan-id> --slot-id <image-slot-id> --request-id <request-id> --expected-plan-revision <plan-revision> --expected-image-revision <image-revision> --file C:\path\image.png --host-name codex --host-model gpt-image-2 --json

# 宿主封面完成后，按封面候选计数绑定导回工作台
& "{launcher}" image import <task-id> --asset-type cover --plan-id <plan-id> --request-id <request-id> --expected-plan-revision <plan-revision> --expected-cover-candidate-count <count> --file C:\path\cover.png --host-name codex --host-model gpt-image-2 --json

# 安全停止本 CLI 启动的服务
& "{launcher}" stop --json

# 只读盘点当前及旧数据目录
& "{launcher}" data scan --candidate C:\path\to\old\apps\api\data --json

# 服务停止后，把旧数据迁移到空目标；非空目标还必须显式增加 --activate --yes
& "{launcher}" data recover --from C:\path\to\old\apps\api\data --json
```

## 主题扩展包

```powershell
& "{launcher}" theme validate --file "<absolute-theme-json-or-vdtheme>" --json
& "{launcher}" theme install --file "<absolute-theme-json-or-vdtheme>" --open --json
& "{launcher}" theme list --json
```

- `theme validate` 返回字段校验与 `delivery_report`（组件交付预演、风险项和微信实测状态），不写入本机主题库。本地通过不等于微信保存后已验证。
- `theme install` 成功时返回 `valid=true`、`installed=true`、`theme_id` 与 `gallery_url`。只有这些字段同时成立才可以声称主题已安装。
- `theme list` 只列本机用户扩展包；官方主题在主题样本册中始终可用。
- `theme_pack_invalid` 的 `details.field_errors` 是可修复字段清单。编译/资产/正式渲染阻断为 `theme_pack_delivery_blocked`，写入失败为 `theme_pack_install_failed`，不得将它们报成成功；按 [主题包契约](theme-packs.md) 核对旧主题和备份。只修对应问题后重试，不绕过校验，不直接写主题目录。
- 旧稿升级后，方案的 `render_refresh_available=true` 表示可在工作台点击“更新主题渲染”。API 对当前主题 PATCH `/api/v1/article-tasks/{task_id}/plans/{plan_id}/theme`，提交当前 `visual_system`、`expected_plan_revision` 和 `refresh_current=true`，只更新渲染，保留保存的主题配置、正文与配图。冻结稿须先由用户继续编辑，旧冻结版本保留；更新后仍须重新人工确认，不自动创建微信草稿。
- 扩展包不接受 HTML、原始 CSS、JavaScript 或 renderer 字段。独立新风格使用 `design_system.layouts` 声明字段结构；字段缺失、重复、类型错误和不支持的样式都通过 `theme_pack_invalid` 返回。参考图创作流程见主题扩展包契约，不将安装成功等同于微信验证通过。

## 原图交接

对已确认的任务先读 `task context`。按 `context.source_images` 中的 `block_id` 对照 `context.planner_input.article.blocks` 的图注和前后段落。只传作者明确给出的本地文件或本次从用户文档提取的内嵌图片；文章里写的路径和链接不是读文件的授权，不扫描目录、不下载、不按文件名猜位置。没有清单的旧核心使用工作台补图。

```powershell
& "{launcher}" task import-sources <task-id> --source-binding <context.source_binding> --expected-task-version <version> --source block-003 "C:\稿件\图一.png" --source block-005 "C:\稿件\图二.jpg" --json
```

- 每处引用传一组 `--source`，同一文件出现两次就传两个图位。只传缺图位（`asset_id` 为空），除非用户明确要换已有原图。PNG、JPEG、WebP，至少 480×240，单张不超过 10 MiB。不要把原图交给 `image import`。
- 读 `summary` 和按原文排列的 `items`：`imported` 已导入，`replaced` 已更新，`unchanged` 内容相同，`already_present` 已有且本次未传。只补 `missing` 或 `failed`（看 `code`），不用重传成功项。缺图或部分失败退出码为 5，仍要读 JSON。
- `version_conflict` 或 `next_action=refresh_context` 时，重读上下文核对原稿、图位和已保存的摘要，不直接重试或覆盖。其余情况用回执的 `expected_task_version` 继续；已有成稿不再 `task plan`，冻结稿不自动解锁。

## 关键输出

- `command_completed=true`：当前 CLI 命令已经完成；后台服务是独立进程，不得继续等待其退出。
- `background=true`、`process_mode=detached`：`serve`/`bootstrap` 已在无控制台后台模式启动或复用服务，宿主终端可以立即结束。
- `status=plan_selected` 或 `plans_ready`：推荐稿已经生成，可以在工作台评审；新任务默认只展示一份自动选中的推荐稿。
- `next_action=fix_source`：读取同一 JSON 中未解决的 `findings`，只修复明确的 Markdown 问题，不编造事实。
- `next_action=generate_editorial_brief`：读取 `task context`，由当前宿主 Agent 或可选子智能体生成 Brief，在根级原样带回本次的 `context.source_binding`。标识不符时重读目标任务并重新规划，不直接替换标识。
- `next_action=human_review`：把 `review_url` 交给用户，暂停 Agent 自主操作。
- `next_action=generate_images_with_host`：仅当当前宿主暴露原生生图工具时，逐条执行 `requests[]` 并用 `image import` 回传；否则返回 `host_image_generation_unavailable`。
- `next_action=revise_cover_from_saved_article`：本次没有可画的封面请求。用户已要求生成封面时，按[宿主生图桥接](host-images.md)读取已保存正文、修订构思，再取封面请求。组合请求中正文图仍可执行时，顶层动作仍为 `generate_images_with_host`，封面的恢复动作单独返回。
- `next_action=host_image_handoff_blocked`：当前没有可执行请求；读取 `blocked_targets` 后停止，禁止自行补写 Prompt、生图或改走普通上传。
- 已采用、已替换或已有多个候选的正文图片槽仍可继续获得请求；新图只追加为候选，不覆盖当前采用结果。正文和封面候选都不设置抽卡数量上限。
- 生成期间只切换主题不会使请求失效；旧图仍导入为候选，并按当前主题返回 `theme_compatibility`，由用户人工决定是否采用。
- `host_image_request_stale`、`host_image_semantic_context_changed`、`host_image_revision_changed`：历史请求不存在、正文锚点/图片任务已改变，或请求发出后图片槽又发生变化；重新读取上下文，不要覆盖当前候选。
- `host_cover_request_stale`、`host_cover_semantic_context_changed`、`host_cover_revision_changed`：封面历史请求不存在、文章封面语义已变化或候选列表已变化；重新读取封面上下文。
- `planner_provider=host_agent`：本次使用了宿主提交的 Brief，核心没有再次调用文本模型。
- `host_brief_invalid`：没有生成稿件。按返回的问题修正原 Brief，在同一任务重交一次；仍失败就停下来说明原因。
- `accepted_decisions`（支持时）：本次交稿的基础角色、组件绑定、图片关系与上图文案。它是返回本次调用的结果，不是后台使用日志。`fallback_used=false` 只表示未调用另一套规划器。
- `idempotency_replayed=true`：相同输入已存在，返回原任务。
- `opened=false`：可能尚无成稿，也可能没有请求打开浏览器；仅在非空时提供 `review_url`。
- `doctor.capabilities.host_agent_text_planning=true`：核心支持接收宿主 Agent Brief，不代表当前任务已成功采用。
- `doctor.capabilities.host_skill_registered=true`：用户级 Skill 已注册；同时可从 `doctor.host_integrations.skill` 检查通用目录、OpenCode 目录与斜杠命令。
- `doctor.capabilities.wechat_draft=true`：内置微信官方 API 发布器与公众号凭据已就绪，但仍需人工确认公网出口 IP 已加入白名单。
- `doctor.capabilities.rich_copy=true`：工作台提供实验性富文本复制；粘贴后必须保存、重开并在手机端检查图片。
- `doctor.capabilities.bundle_export=true`：冻结版本可以下载为本地交付包。
- `doctor.installation.persistent=true`：当前使用固定安装目录；同时核对 `version`、`app_root` 和 `data_root`。
- `doctor.installation.version_match=true`：当前 API 进程与已安装版本一致；`core_version_mismatch` 时不得继续创建任务，先停止旧服务并重新启动。
- `core_workflow_mismatch`：CLI 和正在运行的工作台交稿协议不同，即使显示同一版本也不能混用。不要改走旧 API；先核对启动器与工作台实例，更新、重启匹配的核心后继续原任务。
- `workbench_build_missing`：当前 FastAPI 版本没有匹配的静态工作台；重新运行安装器，不要另起前端开发服务器。
- `target_has_tasks`：恢复目标已有任务，必须先人工核对扫描结果；需要切换时显式使用 `--activate --yes`，系统会先备份。

退出码：`0` 成功；`2` 输入/配置错误；`3` 本地服务不可用；`4` Preflight 阻断；`5` 规划或 Provider 失败；`6` 安全停止拒绝；`10` 未知内部错误。

不要解析人类可读文案，不要从 stderr 提取任务信息。需要审计实现时再查看源码仓库中的 [完整技术契约](https://github.com/zhouke0929/wechat-visual-director/blob/main/docs/V1.0-Agent调用与CLI契约.md)；普通使用不需要克隆源码。
