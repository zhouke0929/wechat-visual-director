# 工作台 UI 规范

适用于本地工作台。文章预览里的排版属于作者选择的主题，官网有独立的展示风格。两者都不决定工作台的按钮、导航和弹窗长什么样。

## 动手前：先找相同用途的界面

先看现有页面的实际效果。新增页面对照「最近任务」和「本地设置」；编辑器内的操作对照相邻页签。先按下面的入口复用，缺少一种状态时优先扩展现有组件。样式值以代码为准，不要从截图取色另建一套。

| 需要什么 | 从哪里复用 |
| --- | --- |
| 页头、导航和当前页 | [WorkbenchHeader](src/components/workbench-header.tsx)，编辑器保留专用的稿件操作栏 |
| 页面标题、说明和右侧动作 | [WorkspacePageIntro](src/components/workspace-page.tsx) |
| 颜色、字体、间距、焦点和按钮 | [globals.css](src/app/globals.css) 的 `:root`、`.workspace-button` 等 |
| 图标 | [icons.tsx](src/components/icons.tsx)，线框、跟随文字颜色，配文字时隐藏图标的读屏语义 |
| 图片候选、审核和裁切 | [MediaCandidate、MediaDialog](src/components/media-review.tsx) 和 [media-review.css](src/app/media-review.css) |
| 给 Agent 发送配图或封面指令 | [HostImageEntry](src/components/host-image-entry.tsx)，保留任务绑定、复制和手动选择 |
| 局部读取失败 | [PanelRetry](src/components/panel-retry.tsx)，在出错处提供「重新加载…」，只重读该项，不重复生成、采用或创建草稿 |

## 同一种操作，给同一种信号

- **层级。** 纸色背景、浅色内容面、墨色正文、细分隔线。标题用 `--workspace-heading-font`，操作和说明沿用界面字体。青绿表示可操作或选中，橙色用于编号和提醒。选中、错误、已采用还要有文字或标记，不只换颜色。
- **先分清动作。** 保存、采用等明确的确认动作用深色 `.workspace-button-primary`；同组的其他操作用基础按钮。标题旁的辅助入口用青绿文字。图片来源选择组用 `.media-primary` 突出一个可用入口。相同的动作不因首次访问、已有文章或入口位置不同而无故换色。
- **按钮说结果。** 默认单行，图标可选。点击后会直接生效的结果要写出来，例如「上传并采用」。会打开对话框的操作，把详细步骤放在对话框里。会改变决定的提醒保留在对应区域，不塞进按钮第二行，也不只靠悬停才能看到。
- **先换布局，再考虑减字。** 操作区用 `--workspace-control-height`（默认最小 44px）；相邻动作至少留 8px。空间不够先让按钮组换行，不缩小点击区，不截断关键文字。放大字体时允许内容自然撑开。例：封面有两项则并排，窄屏三项则主操作占一行、其余两项并排。
- **状态与能力。** 未配置时只展示可用路径；执行中防重复，失败后保留输入并给出下一步。候选不等于已采用，关闭、返回、切换页签不能代替用户确认。弹窗支持键盘，Esc 关闭后焦点回到入口，保存中防误关。

## 交付前：把新旧界面放在一起看

1. 同一份隔离数据，对比修改前后及相邻页签。至少看桌面与 375px 窄屏；涉及断点时看断点两侧。检查标题对齐、文字可读、按钮不挤压、无意外横向滚动。
2. 按改动覆盖有无数据、有无配置、进行中与失败、已采用与待选择等适用状态。用键盘实际走一遍主操作，检查焦点、取消和返回。用测试数据模拟外部服务。
3. 在 `apps/web` 运行 `npm run build` 和 `npm test`，再从仓库根目录跑对应浏览器测试。图片工作区示例（使用装好项目依赖、Playwright 和 Chromium 的环境）：

   ```sh
   python -m pytest -q -rs apps/api/tests/test_cover_workspace_browser.py apps/api/tests/test_image_source_browser.py
   ```

   上述用例可设置环境变量 `WVD_REQUIRE_PILOT_BROWSER=1`，让缺少构建或浏览器直接报错。跳过不算验收。布局测试检查实际尺寸与排列，视觉取舍仍要看实图。

同类问题再次出现时，先改共用实现并补回归。确有例外时写清用途和范围，不把某个页面的布局强加给所有页面。
