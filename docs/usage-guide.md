# 安装、配置与日常维护

[返回产品介绍](../README.md) · [Agent 完整安装协议](../INSTALL_FOR_AGENT.md)

这份指南面向已经准备使用公众号视觉主编的用户。第一次接触产品，建议先复制 README 中的安装提示词，把安装和启动交给 Agent；这里保留手动命令、配置说明与排障方法。

## 手动安装与升级

普通安装下载包含 Python、依赖和工作台的自包含 Release 包，不需要克隆源码或额外安装 Node.js、Git、Homebrew。

下面两个入口都从 `main/VERSION` 读取目标版本，再下载对应已发布资产并校验 SHA-256，不把版本写在命令中。只打开已有工作台时不必重装；明确升级时重新执行安装入口。若下载或校验失败，应停止并报告，不改装历史版本。只有用户明确指定版本时才使用 `-Version`（Windows）或 `--version`（macOS）。

### Windows x64

在 PowerShell 中执行：

```powershell
$installer = Join-Path $env:TEMP "wechat-visual-director-install.ps1"
Invoke-WebRequest "https://raw.githubusercontent.com/zhouke0929/wechat-visual-director/main/scripts/install-release.ps1" -OutFile $installer
powershell -NoProfile -ExecutionPolicy Bypass -File $installer
```

安装成功后，用稳定入口检查状态，再在浏览器打开安装结果返回的 `workbench_url`：

```powershell
$launcher = Join-Path $env:LOCALAPPDATA "wechat-visual-director\visual-director.ps1"
powershell -NoProfile -ExecutionPolicy Bypass -File $launcher doctor --json
```

### macOS：Apple Silicon / Intel

macOS 自包含包目前为 Technical Preview。

```bash
installer="$(mktemp -t wechat-visual-director-install.XXXXXX)"
curl -fsSL "https://raw.githubusercontent.com/zhouke0929/wechat-visual-director/main/scripts/install-release.sh" -o "$installer"
bash "$installer"
```

安装成功后检查状态，再在浏览器打开安装结果返回的 `workbench_url`：

```bash
launcher="$HOME/Library/Application Support/wechat-visual-director/visual-director"
"$launcher" doctor --json
```

Agent 应核对实际安装版本与本次目标版本相同，再检查最终结果中的 `ok=true`、`installation.persistent=true`、`installation.version_match=true`、`installation.runtime_match=true` 和 `capabilities.host_skill_registered=true`，不能只因文件已复制或端口可访问就报告成功。完整协议见 [INSTALL_FOR_AGENT.md](../INSTALL_FOR_AGENT.md#version-selection-do-not-inherit-a-stale-documentation-pin)。

安装后如果宿主未自动打开工作台，直接告诉它“打开公众号工作台”；若宿主确实只在启动时发现 Skill，再重启宿主或新开对话，无需重复下载源码。

## 第一次打开后做什么

首页默认选中“已有文章”。点“复制给 Agent 的指令”，把指令和原文或文档一起发给 Agent。只有选题时选“有一个选题”，想设计自己的排版风格时选“创作新主题”。复制不会自动发送。

Agent 交稿后，切回首页或“最近任务”就能看到新稿。首页从最近更新的四篇稿件里优先展示可继续编辑的一篇。更早的文章可以在“最近任务”按标题搜索，也可以让 Agent 帮你找。打开文章再返回列表，原来的搜索、页码和阅读位置会保留。

Agent 传回新图后，切回编辑页点“查看配图”或“查看封面”即可定位候选，是否采用由你决定。有还没保存的修改时，工作台会保留你的输入，提示你另开窗口查看新版。

工作台负责原文编辑、主题切换、配图与封面审核，以及预览和交付，不提供绕过 Agent 规划的手动 Markdown 上传入口。内容校对自动保存；手机预览用于检查修改后的阅读效果。

原稿在后台检查。只有标题、没有分章的文章也能直接排版，不需要确认结构。有原图时把文件和原稿一起交给 Agent。少了一张也可以先看排版，之后把缺的图发给 Agent 补到原稿，或在配图区域上传，不用重新排版。封面在封面区域选择。

不知道选什么风格，可以先看[在线主题样本册](https://zhouke0929.github.io/wechat-visual-director/#themes)：按风格切换同一篇文章，也可以单看表格、引用或图文。想把喜欢的组件转成自己的整套主题，把截图交给 Agent，随后在本地工作台的「我的主题」查看和复用。

本地设置属于这台电脑，不属于某个对话，不必在每个 Agent 窗口中重新填写。

## 图片与封面

### 三种使用方式

- **上传自己的图片：** 无需图片 Key。可以人工上传、替换或复用图片，不需要配图的位置可以跳过。
- **宿主 Agent 原生生图：** 宿主必须有可调用的原生生图工具。确认主题后，在配图审核点「让 Agent 配图」，或在封面区域点「让 Agent 生成」；把指令发回对话，再回工作台审核候选。未连接图片模型仍可使用支持生图的 Agent，不会静默调用收费 API。
- **工作台图片 API：** 在本地设置打开「排版 + 生图」，填写服务商提供的完整 Endpoint、模型 ID 和 API Key，选择图片清晰度后保存。未配置时仍能排版、上传自己的图片或沿用原图。服务支持与适配边界见[图片 Provider 协议](../skills/wechat-visual-director/references/image-providers.md)，不要只凭模型品牌名判断任意接口都兼容。

未连接图片模型时，工作台不会生成占位候选。可继续在支持生图的 Agent 对话中生成，或手动上传。旧配置中遗留的 `Mock` 按人工模式处理；Mock 仅供显式启动的自动化测试使用，不作为发布素材。若设置显示“当前由启动环境管理”，请检查启动方式。

### 图片不会随换主题自动重画

新生成的正文图片与封面使用文章级视觉方向。切换主题会保留已有候选与采用图片，不自动再次计费；需要新风格时再主动生成。图片生成可能出现文字或事实错误，尤其是结构信息图，采用前必须逐项核对。

打开“文章封面”，最上方的“当前封面”就是已采用的图片。即使只上传过一张图、没有候选，也能看到横版和方形的居中预览。两种预览来自同一张图，实际裁切请在微信里核对。

点“上传并采用”选好图片，或点“直接使用主题封面”，都会立即更换当前封面。“让 Agent 生成”和“用 API 生成”得到的图片、从正文挑选的图片先放入候选，不会替换当前封面。只有配置图片 API 后才会显示“用 API 生成”。点候选图下的“采用”可以直接使用，或点“调整封面显示区”移动、缩放取景框，再点“保存显示区并采用”。候选原图会保留。

## 复制图文：不必先配置微信 API

编辑页和最终交付区都能复制图文，把当前正文、原稿图片、已采用的配图和主题装饰一起放进剪贴板。不需要先配置 AppID / AppSecret，也不依赖公众号后台访问本机图片地址。

1. 在编辑页点「复制图文」。不用选封面、保存最终版本或逐个跳过未采用的配图；缺失的原稿图片需要先补传。
2. 粘贴到公众号后台正文编辑区，等待图片处理完成。公众号封面、标题等发布信息仍需在后台设置。
3. 保存草稿、重新打开，并检查手机预览；粘贴瞬间正常不代表保存后的效果一定一致。

浏览器需支持富文本剪贴板并允许复制。当前本地保护上限为单张图片 8 MiB、最终剪贴板 HTML 24 MiB、100 处图片（含主题装饰）；这是本产品的保护阈值，不是微信官方额度，编码后的大小也不等于原图片文件大小。图片较多时可能变慢，超过上限会提示未复制；可压缩图片或减少图片后重试，也可下载交付包。配置了微信连接时也可选择 API 交付。

## 保存到微信公众号草稿箱

没有微信连接也能复制全文、下载交付包。需要直接创建草稿时，在本地设置中选择“完整交付”，按页面引导：

1. 确认公众号具有所需接口权限，准备 AppID 与 AppSecret。
2. 检测当前公网出口 IP，并将其加入微信后台的开发接口 IP 白名单。不要填写 `192.168.x.x` 等局域网地址。
3. 仅在本地设置页填写凭据，不粘贴进 Agent 对话。
4. 保存并点击“检测连接（不建草稿）”。
5. 连接通过后，完成文章、图片与封面的确认，在最终交付页主动创建草稿。

如果「保存最终版本」或「创建公众号草稿」显示待处理，点击即可查看原因，并跳到对应区域处理。作者、摘要和原文链接收在「可选：公众号草稿信息」，留空不影响交付，也不会随正文复制。

内置发布器直接连接微信官方 API，不需要额外安装 Wenyan 或全局 npm 发布工具。只有返回真实 Media ID 才表示已创建草稿，最终群发仍需在微信中操作。

如果结果为“未知”，**先检查公众号草稿箱，不要立即重试**。后台找到草稿就按页面确认；确认没有后再解除锁定重试，以免重复创建。复制全文与下载交付包不会再次调用微信创建草稿。

## 遇到问题时

先让 Agent 使用正式安装目录的稳定启动器运行 `doctor --json`。不要手工同时启动多个 API / Web 服务，也不要用源码测试服务冒充正式安装。

| 现象 | 优先检查 |
|---|---|
| 只回复“Skill 已安装”，没有工作台 | 让 Agent 读取已安装 Skill，接续首次使用准备入口；返回真实工作台链接与检查结果 |
| 安装了旧版 | 核对实际版本、`main/VERSION` 和对应 Release；不要复用旧安装脚本或历史说明中的固定链接 |
| 工作台打不开 | 查看 doctor 的错误与下一步操作，核对端口是否被其他程序或源码服务占用 |
| `core_runtime_mismatch` | 占用端口的服务不属于当前正式运行环境，先查明来源；不要把测试库识别成正式库 |
| 图片 API 设置不可编辑 | 查看是否被启动环境变量管理，以及页面给出的锁定原因 |
| `publishers.wechat.ready=false` | 检查本地凭据、账号权限和连接检测结果 |
| 微信连接检测提示 IP 错误 | 重新检测公网出口 IP，检查微信白名单；网络变化可能改变出口 |
| 复制提示不支持或被拒绝 | 使用支持富文本剪贴板的浏览器并允许复制；不要把普通文字复制当作图文复制成功 |
| 复制后缺图或处理缓慢 | 等待微信处理图片，再保存并重开检查；核对最终版本是否已采用图片，必要时压缩图片后重试或下载交付包 |

提交反馈时提供实际版本、错误代码、主题名、复现步骤和脱敏截图。不要附原始私密配置、凭据或完整任务数据库。

## 升级卸载与数据保留

打开支持更新提醒的工作台时，只有确认当前平台有可安装的正式新版，「本地设置」入口才会出现小红点。点进去可以查看该版本的 GitHub 发布说明，也可以点「复制升级指令」，把指令发给 Agent。复制本身不会安装软件或中断当前任务。

不打算升级，点「忽略此版本」即可：更新栏和小红点都会消失，之后的新版仍可提醒。没有提示也可以直接让 Agent 升级；未包含提醒功能的旧版同样适用。

### 数据存在哪里

Windows 程序默认位于 `%LOCALAPPDATA%\wechat-visual-director`（部分宿主会重定向这个目录），但升级后的正式安装把共享历史固定放在 `%USERPROFILE%\.wechat-visual-director`。换 Agent 时优先打开共享登记中的工作台，不再各建一份历史。macOS 仍使用 `~/Library/Application Support/wechat-visual-director`。

Windows 程序目录中的 `versions/` 保存程序与内置运行环境；共享用户目录保存以下内容（macOS 仍在原安装目录内）：

```text
data/        任务、正文图片、交付资产与自定义主题
config/      本机私有配置
backups/     数据恢复前的备份
runtime/     进程信息与运行日志
profile.json 共享历史与当前程序的登记（Windows）
```

正常升级保留任务、图片与私有配置。Windows 从旧版升级时，会核验并复制选定旧安装的数据到共享目录，原来源保留；有两份不同历史则先确认，不自动合并。登记过的数据库缺失会停止，不悄悄新建空库。正式安装不自动导入源码测试库；源码与正式数据分离。日常再次打开复用现有安装，只有明确升级才下载新版。

### 卸载

默认卸载保留任务、图片与本机配置，方便以后继续。它会移除程序及宿主 Skill 注册，不删除你自己的开发仓库。

Windows：

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File "$env:LOCALAPPDATA\wechat-visual-director\uninstall.ps1"
```

macOS：

```bash
bash "$HOME/Library/Application Support/wechat-visual-director/uninstall.sh"
```

只有明确要永久删除任务、图片、配置与安装内备份时，才在 Windows 命令末尾加 `-Purge`，或 macOS 命令末尾加 `--purge`。这适用于模拟完全首次安装，但数据不可继续使用；执行前先确认是否另有需要保留的备份。

### 重装后找不到旧任务

不要只复制 SQLite 文件。先停止服务，用 `data scan --json` 只读扫描；知道旧位置时加 `--candidate <旧数据根目录>`。数据集包含数据库、`image-assets`、`publication-assets` 与 `theme-packs`，需要一起核对。

需要恢复时，由用户确认来源与目标后，再执行 `data recover --from <数据根目录> --activate --yes`。程序会先做备份；不要把源码测试数据误恢复到正式库。

本地存储不代表数据不会离开电脑：交给宿主 Agent、图片服务或微信的内容，仍会发送到对应服务。只发送完成任务所需的信息，凭据始终留在本地设置中。
