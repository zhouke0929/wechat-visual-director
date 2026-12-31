# 渲染器维护：改一个组件，应该从哪里改？

本文描述开发分支的组件接入，不是 v1 主题包协议，也不代表已经上线。14 项基础角色和 12 类语义组件是**内容**的分类；26 套官方主题是同一份内容的不同**外观**。

语义由 Agent 结合上下文选择，程序检查内容绑定，主题只负责呈现。装饰标签不得代替作者添加立场、通信身份、章节位置或固定案例序号。并排不等于辩论，提问也不一定在开篇。修正主题标签时不替换原文中的同名文字，也不重写已冻结的交付物。

### 增加组件时，哪些清单能动？

- **旧包格式不动。** [v1 文件契约](../../contracts/theme-pack-v1.schema.json)对应 [theme_pack_v1.py](src/visual_director/theme_pack_v1.py)。`component_contract.coverage` 固定为有序的 12 项，独立布局可声明的角色有 21 个。局部布局仍能继承，报告分别写明已声明与未声明；没有布局的换色包不必补齐。文件校验、交付检查、离线评审都按该版本判断。
- **运行时可以扩展。** 先为新增能力提供共用渲染和编辑、复制、交付测试，再调整 `component_catalog.CORE_THEME_COMPONENTS` 的样本册顺序。样本册从 `theme_gallery` 已登记用途说明和示例绑定的组件生成；未登记的新组件不计入样本数。更改展示顺序不要求重排旧文件。新增主题声明字段或可用布局角色需要单独设计新版协议，不靠扩大 v1 白名单实现。
- **验证方式。** 运行 `test_theme_v1_contract.py`、`test_theme_v1_journey.py`，对照原清单、模拟增项与换序，并用旧定稿和可编辑稿验证。不要为适配程序变更重写旧主题或视觉基准。

### 新主题继承和旧文章重放

- 自定义包的 `base_theme` 只能来自 `component_catalog.VISUAL_SYSTEM_ORDER`，不含用户包。内置 JSON 的父主题限于 `LEGACY_VISUAL_SYSTEM_ORDER`，避免多层递归。保留一个标识并不授予继承资格。
- 下架时从在架目录移除，将标识保留在 `theme_packs.RETIRED_OFFICIAL_THEME_IDS`。保留旧稿需要的渲染分支。已有子包若引用下架来源，保留文件并标记不可用，不以其他主题替代。重新导入修正后的包不会重写旧文章。
- **选择外观。** `brief_compiler.apply_visual_system` 为新选择生成 `configuration`，并选取各槽位变体。包内 `design_system` 以 `generated_design_system` 保存；`style_recipe` 对应 `render_theme_roles`。仅在架官方主题再按需保存内部的 `reading_overrides` 与 `component_recipes`。自定义包继承外观基础，不继承这两张内部登记表。
- **重放旧稿。** 正文编辑和显式刷新渲染使用已存配置，`theme_history.undo_theme_appearance` 还原原外观、保留当前正文及独立修改的变体。重新导入同 ID 包不会改写已有快照。刷新渲染使用当前程序，不是重新选主题；快照没有封存整套程序。已冻结版本读定稿，不从当前主题重建。
- **验证。** 用 `test_theme_inheritance.py` 验证所有在架父主题，`test_retired_theme_journey.py` 和 `test_theme_replace_journey.py` 验证重启、替换、撤回、旧稿重放和定稿交付。

```text
已解析文章 + 已保存的排版计划（切换外观不重新做 AI 规划）
   ├─ 标题、正文、原图等 → FoundationRenderer：基础角色与原文位置
   └─ 步骤、前后对照等   → SemanticSource：计划字段与原文位置
                        ↓
         用同一份字段 + 阅读规则绘制所选主题
            原生样式 / Python 套件 / 声明式 JSON
                        ↓
           正文 HTML（保留编辑定位及图片占位）
              工作台预览 / 样张 / 冻结与交付
```

| 想改什么 | 修改入口 | 边界 |
| --- | --- | --- |
| 普通内容属于哪个角色 | `foundation_content.bind_foundation_block` | 新方案以 Agent 交付的 `basic_roles` 为准，空映射也表示没有指定导读。只有缺少该字段的历史方案才保留旧推断。顶部标题、品牌页尾是文章级输入。 |
| 一个基础角色如何画 | `foundation_renderer` 的分派及对应的 `foundation_*` 模块 | 复用其文本角色，不按主题在文章主循环里开分支。 |
| 语义组件引用哪段原文、哪一项、传给外观什么字段 | `semantic_content.SemanticSource`、`BoundSemanticContent` | 不从渲染后的 HTML 猜标题，不让单独的主题再查文章。新增语义类型还应登记规划/校验协议、默认外观和样张；渲染器内部注册并不会自动扩大旧 v1 包的公开能力。 |
| 正文字号、字重、行距、字距 | `reading_rules` 的阅读角色、`reading_theme_overrides` 的受限覆盖 | 普通来源文字与装饰标签分开；只有拥有实际文本容器的布局才调整其内外间距，不能在每处文字外强加边框或间距。暂不提供用户设置界面。 |
| 卡片上下或左右、表格外观、图框装饰 | 相应的主题配方或受控布局节点 | “共用内容规则”不等于把时间线、表格等做成一种外形。复制、API 不单独设计第二套组件。 |
| 图片确定后才展示的原稿图注 | `foundation_media` 快照 → `image_caption_render` → `publication` | 只记录明确覆盖的有限数值；无覆盖不新增属性。装配旧占位时不去查询今天的主题设置。 |

**兼容策略。** 接入统一接口、开启编辑定位，都不构成改字号、字重或间距的理由。阅读配置里的参考值不是要覆盖主题的 CSS；只有显式声明的属性才覆盖，其余沿用主题自己的配方。官方主题选择时保存的 `reading_overrides_version=1` 不依赖阅读试验开关；无版本的旧试验数据默认不启用。分层显示标题和说明也是单独的可选能力。

**验收方法。** [外观回归](tests/test_renderer_catalog_parity.py)固定输入和计划，以 v1.0.0 发布提交 `10e5661` 为起点，按测试中已获批准的差异单独对照（如理性网格、步骤排版、校园证据卡）。跑默认、回退、结构、阅读四种模式，每套主题检查 26 项样张、整篇和长步骤；只有列表和步骤的编辑定位属性从视觉比较中剔除。不要用工作树重录基线。原稿、解析或所选组件不同的两篇文章不能直接用来归因样式变化。

在仓库根目录使用项目 Python 环境执行：

```console
python -m pytest apps/api/tests/test_renderer_catalog_parity.py apps/api/tests/test_foundation_contract.py apps/api/tests/test_semantic_content_contract.py apps/api/tests/test_authored_reading.py
python apps/api/tests/renderer_mobile_probe.py
python apps/api/tests/render_catalog_review.py
```

第二条是可选的历史像素诊断：需要 Chromium 和基线提交，直接比较旧版与当前版在 320/390px 下的整篇和压力稿，不应用上述已批准差异，因而可能报告已知变化。第三条生成可离线打开的 `artifacts/render-component-contracts-review/index.html`，不更新官网。做可编辑工作台的浏览器验收时，`VISUAL_DIRECTOR_WEB_DIST` 必须指向与源码配套的前端构建，并启用 `WVD_REQUIRE_PILOT_BROWSER=1`、`WVD_REQUIRE_LIST_PILOT_BROWSER=1`，不能以缺少浏览器时的跳过作为通过。

### 三种实际改法

1. **只调一个组件，不改整套主题。** 例如只改折扇时间线第一段正文的字号和整组的外距，在 `official_component_recipes.OFFICIAL_COMPONENT_RECIPES` 中追加下面这项，不替换其他主题登记。它不改第二段、字重、行高比例或卡片内边距；这里的 left/right 是内容字段（之前/之后），即使纵排也不交换。以下数字只用于验收。

   ```python
   {"folded_fan_detail": {"before_after_timeline": {
       "field_sizes_px": {"left": 19.5}, "outer_before_px": 13, "outer_after_px": 31,
   }}}
   ```

2. **只换现有构图，不改原文绑定。** 在同一项加 `"layout": "split_page_flip"` 表示左右翻页，`"stacked_before_after"` 表示上下对照。不填则保留原主题画法。它们复用同一份时间线实现，而不是让三个后端分别重画。维护者只指定布局；系统在选择主题时记录该组件的默认变体，若稿件用的是其他变体，不用主题默认布局把它盖回去。

3. **改步骤如何分层，不在每套主题里猜一遍。** 逻辑路径在绑定原文时通过 `step_content.interpret_step` 得到原文和可选标题/说明。只有首行完全加粗、已有换行且后面有非空说明时才识别；不把空格或行内强调变成标题。是否分层由字段 `format: step_hierarchy` 或专门的步骤标题、说明阅读参数决定。共用编辑定位在 `BoundSemanticContent.step_fields` 分配，不依赖外观是否分层。

**选择范围。** 要改一套官方主题的一类文字角色（如波普步骤正文的字重），用 [阅读覆盖表](src/visual_director/reading_theme_overrides.py)。组件级配方另受 [component_presentation](src/visual_director/component_presentation.py) 校验：时间线允许两个文字字段、外距和上述两种布局；逻辑路径的首行对齐布局，青春校园用 `first_line_ticket`，未来科技、商业画报用 `first_line_marker`。默认变体由采集程序写入，不能手填。新增参数须先明确实际文字字段、容器和对应渲染分支，不直接接受任意 CSS。

**只加深某处文字。** 温暖人文的 `paragraph.emphasis_ink` 只作用于 `story_chapter` 普通段落中已有的行内强调，不影响导读、引用和列表。未来科技的 `before_after_timeline.before_label_ink` 只作用于原生 `vector_shift` 的「变化前」标签，不改变「变化后」或其他时间线变体。两者只接受 `#RRGGBB`，随组件配方存入快照，不改主题色板。旧快照缺少该字段时沿用原色。

电影叙事在[官方配方](src/visual_director/official_component_recipes.py)中为有序、无序列表和编号观点、逻辑路径、行动清单、阶段小结选择 `storyboard_track`。`field_sizes_px.item` 只控制各项内容（当前 15px），不改文章正文、标签和编号。[分镜排版](src/visual_director/cinema_lists.py)复用原有列表与步骤绑定；普通列表按有序性区分，语义组件只在命中快照中的默认变体时使用该布局。旧快照没有这项配方时仍走原样式。

**改动范围演练。** [同稿回归](tests/test_render_change_scope.py)固定三个步骤，其中两项文字相同。只在测试中让第三项不输出编辑标记，检查原生主题、Python 套件、内置 JSON、实际安装的 v1 包都只改变对应属性，再核对移除编辑标记后全文一致。反过来，只改波普步骤字重，新选波普才变化；同名旧快照、其他主题以及继承波普的用户包都不变。[单组件间距测试](tests/test_component_spacing_contract.py)还会比较所有官方主题的全部部件。

维护演练（不修改主题配置或创建工作台任务）：

```console
python -m pytest apps/api/tests/test_render_change_scope.py apps/api/tests/test_component_spacing_contract.py apps/api/tests/test_timeline_recipe_contract.py apps/api/tests/test_official_recipe_snapshot.py apps/api/tests/test_official_step_hierarchy.py
python apps/api/tests/test_timeline_recipe_contract.py
```

第二条需项目 Python 导入路径含 `apps/api/src`、本机已安装 Playwright Chromium；实际检查两种手机宽度的方向、长文换行与横向溢出，不只是对照 HTML 字符串。
