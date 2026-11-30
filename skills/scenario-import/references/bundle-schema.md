# 剧本包字段说明（format_version 1）

站点 `backend/trpg_server/scenario_bundle.py` 与外部 Skill 共用这份契约。
字段名不可改写；未知字段会被保留但不参与展示。

```json
{
  "format": "the-veil-scenario-bundle",
  "format_version": 1,
  "scenario": {
    "title": "剧本名",
    "author": "作者",
    "playerCount": 2,
    "notes": "给 KP 的说明",
    "global_summary": "一句话概要"
  },
  "modules": [],
  "narrative": {},
  "triggers": [],
  "preset_characters": [],
  "exclusions": [],
  "worldbook": []
}
```

## scenario

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `title` | string | 是 | 剧本标题；缺省时用文件名 |
| `author` | string | 否 | 作者/整理者 |
| `creator_username` | string | 否 | 站点导入时会用当前登录用户覆盖 |
| `playerCount` | number | 否 | 推荐人数，默认 1 |
| `notes` | string | 否 | 导入页说明 |
| `global_summary` | string | 否 | 全局概要（≤ 1000 字） |

> **归属必须先确认**：每份素材（含地图）都要问用户「只给 KP」还是「可以给玩家」，
> 只有文件名自带 `kponly` / `仅KP` / `带标注` / `答案` 这类明确字样时才可直接判定。

## preset_characters[]

剧本的**预设角色卡**：开房时玩家可以挑一张开跑的完整角色卡。来源通常是素材包里的
`.xlsx` / `.xlsm` 人物卡；它们在 `build_package.py` 里被写进包内 `scenario.json` 的
**顶层** `preset_characters[]`（与 `modules` 同级），站内导入后落到剧本记录的同一个字段。

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `name` | string | 是 | 卡名（≤ 80 字）。**没有 name 的卡会被丢弃**：选卡列表按它显示 |
| `id` | string | 建议 | 稳定唯一 id，建议 `preset_01`、`preset_02`…。缺省时脚本与站内都按位置补 `preset_XX`；**重复 id 报 ERROR 并丢弃后出现的卡**（房间按 id 绑定，两张同号卡会混成一张） |
| `rulesetId` | string | 否 | 规则集 id，CoC7 卡为 `coc7` |
| `playerName` / `era` / `gender` / `age` / `occupationName` / `residence` / `birthplace` | 各种 | 否 | 信封字段，照 xlsx 原样填 |
| `attributes` | object | 否 | 大写属性键：`STR` `DEX` `POW` `CON` `APP` `EDU` `SIZ` `INT` `LUC` `AGE`（1/5 值、半值由站内派生，不必写） |
| `maxHp` / `currentHp` / `maxSan` / `initialSan` / `currentSan` / `maxMp` / `currentMp` / `magicPoints` | number | 否 | 生命 / 理智 / 魔法值，照 xlsx |
| `mov` / `build` / `damageBonus` / `armor` | number \| string | 否 | 派生战斗值 |
| `creditRating` | number | 否 | 信用评级（其余资产在 `assets` 里） |
| `skills` | object[] | 否 | `[{"name": "侦查", "value": 50}]` |
| `weapons` / `equipment` | object[] | 否 | 武器（含命中/伤害）/ 随身物品 `{"name", "quantity", "weight", "notes"}`，照 xlsx |
| `assets` | object | 否 | 财产：`{"cash": 0, "spendingLevel": 10, "assetsText": "其他资产/生活水平的一句话"}` |
| `background` | object | 否 | 长文本字段：`story`（背景故事）/ `appearance` / `ideology` / `significantPeople` / `meaningfulLocations` / `treasuredPossessions` / `traits` / `injuriesScars` / `phobiasManias`（另有 `arcaneTomes` / `spells` / `encounters`，留空即可） |
| `unparsed` | boolean | 否 | 打包环境没有 xlsx 解析器时用：整张卡只有 `{"name": "<文件名>", "unparsed": true}`，导入后需人工补卡面，**不要因此丢掉这份材料** |

字段口径以站内 CoC7 解析器为准：
`backend/trpg_server/ruleset/coc7/xlsx_import.py::parse_coc7_xlsx`（它直接返回站内角色卡
的运行时形状，上表就是它的字段）。有解析环境就照它读数；没有就写
`{"name": "<文件名>", "unparsed": true}`——只写文件名是**可接受的降级**，静默丢弃不是。

硬规则：

- **不进 `modules`**：预设卡不是剧本正文，不产模块、不进知识块、不生成触发器。一旦混进
  正文，AI KP 在任何检索路径上都能看到玩家的角色卡（剧透 + 数值污染）。
- **只能靠 zip 交付**：`.veil-scenario.json` 直接导入时站内会重建 scenario 字段，这条
  字段会被丢掉；`build_package.py` 打 zip 时才会把它写进包内 `scenario.json`。
- 模板留空的格子保持空 / 0，不要为了「卡看起来完整」按 POW 或随机数补幸运。

## modules[]

每个模块就是一条世界书/知识库条目。`scene`、`ending` 模块还会对应图谱地点节点。

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | 稳定唯一 id；建议英文/拼音；场景模块的 id 直接作为图谱地点 id |
| `title` | string | 是 | 模块标题 |
| `module_type` | string | 是 | `scene` / `ending` / `background` / `npc` / `item` / `clue` / `handout` / `custom` |
| `content` | string | 是 | 原文正文（不要改写） |
| `summary` | string | 是 | 30–120 字客观摘要 |
| `visibility` | string | 否 | `public` / `hidden` / `kp_only`，默认 `public` |
| `keywords` | string[] | 是 | 2–8 个专名触发词 |
| `secondary_keywords` | string[] | 否 | 需要同时命中的第二组词 |
| `secondary_logic` | string | 否 | `and_any` / `and_all` / `not_any` / `not_all`，默认 `and_any` |
| `is_constant` | boolean | 否 | 世界观/背景常驻条目为 `true` |
| `tier` | string | 否 | `core` / `background` / `archived` |
| `probability` | number | 否 | 0–100，默认 100 |
| `group` | string | 否 | 检索分组 |
| `trigger_chunks` | boolean | 否 | 是否参与关键词触发，默认有 `keywords` 时为 `true` |
| `source_ref` | object | 否 | `{"line_start": 12, "line_end": 30}` 便于回溯原文 |
| `triggers` | object[] | 否 | 场景模块上的触发器（运行时触发器目录读这里）。手写剧本包时**不要**填这个字段，写在顶层 `triggers[]` 里，由脚本投影 |

`worldbook` 是 `modules` 的另一种写法，适合不属于任何场景的纯设定条目；
导入时会自动追加到 `modules`，`module_type` 默认 `background`。

## narrative

```json
{
  "topology": "linear | hub | sandbox | hybrid",
  "start": {"location_id": "hall"},
  "nodes": [],
  "edges": [],
  "meta": {}
}
```

### nodes[]

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 是 | 唯一 id；场景模块复用模块 id |
| `kind` | string | 是 | `act` / `area` / `location` / `ending` / `npc` / `item` / `clue` / `concept` / `flag` / `clock` |
| `title` | string | 是 | 展示名 |
| `parent` | string \| null | 否 | 上级地点/区域/幕；只能指向树节点 |
| `summary` | string | 否 | KP 可读摘要 |
| `body` | string | 否 | 补充正文；长文建议放模块 |
| `visibility` | string | 否 | `public` / `hidden` / `kp_only` |
| `keywords` | string[] | 否 | 触发词 |
| `aliases` | string[] | 否 | 别名 |
| `scene_role` | string | 否 | 结局节点写 `ending` |
| `access` | string | 否 | `free` / `locked` / `hidden` 等 |
| `repeatable` | boolean | 否 | 是否可重复进入 |
| `spoiler_level` | number | 否 | 剧透等级 |

`contains` / `inhabits` 边会推导资产节点的 `parent`；资产有 `parent` 却没有边时，
程序会补一条 `地点 contains 资产`，保证「物品在哪个地点」可检索。

### edges[]

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `from` | string | 是 | 起点节点 id |
| `to` | string | 是 | 终点节点 id |
| `type` | string | 是 | 见 SKILL.md 边类型表 |
| `hard` | boolean | 否 | 是否强制移动/不可绕过 |
| `condition` | object \| null | 否 | 与运行时条件表达式一致，如 `{"item": "key"}` |
| `label` | string | 否 | 展示标签；`relationship` 写「父子/敌对/雇佣」 |
| `visibility` | string | 否 | `public` / `hidden` / `kp_only` |
| `evidence` | object | 否 | `{"quote": "原文依据"}` |

程序会丢弃端点不存在、类型未知、指向自身的边；`relationship` 只保留 NPC ↔ NPC。

## triggers[]

触发器是**线索素材的交付载体**：一张要给玩家看的图、一份要给玩家看的文件。
触发器的存在意义是「把包里的素材交到玩家手里」，**不是从剧本文本里提炼线索**。

判定规则（站内导入按此执行）：

- 有带 `asset` 的 handout / clue / item 素材 → 每个素材生成一条触发器，`content_mode` 为 `image` 或 `file`；
- 纯文本内容、KP 侧资料、气氛描写、剧本正文 → **一律不生成触发器**，KP 直接在叙事里讲；
- 没有素材的剧本就是 0 条触发器，这是正常状态，不是缺陷。

外部剧本包仍可自带 `triggers[]`（如上一条的纯文本触发器），站内会照常归一化；但**不要为了凑数从正文编触发器**。

纯文本触发器（`content_mode: "text"`）：

```json
{
  "id": "trg_cellar_letter",
  "scene_id": "cellar",
  "display_name": "地窖里的信",
  "condition": {"kind": "enter", "location": "cellar"},
  "content_mode": "text",
  "content": "信中写着：灯灭之后不要回头。",
  "audience": "player",
  "once": true,
  "spoiler_level": 0,
  "template": "letter-1920"
}
```

图片/文件型触发器（`content_mode: "image"` / `"file"`，附件必须真的在包里）：

```json
{
  "id": "trg_cellar_photo",
  "scene_id": "cellar",
  "display_name": "地窖墙上的合影",
  "condition": {"kind": "manual", "note": "调查员点亮地窖的灯后，KP 交付这张照片"},
  "content_mode": "image",
  "asset": "assets/cellar-photo.png",
  "audience": "player",
  "once": true,
  "spoiler_level": 1
}
```

| 字段 | 类型 | 必填 | 说明 |
| --- | --- | --- | --- |
| `id` | string | 建议 | 全剧本唯一；建议 `trg_<场景>_<内容>`。缺省时用 `display_name` 生成 `trg_<序号>`；**重复 id 报错并丢弃该条** |
| `scene_id` | string | 二选一 | 所属**场景**模块 id（`module_type: "scene"`）；与 `module_id` 同时给时以 `scene_id` 为准 |
| `module_id` | string | 二选一 | 模块 id 的别名。挂在 `clue`/`handout`/`item` 模块上时会被改挂到场景（先看 `condition.location`，再退回第一个场景）并告警 |
| `display_name` | string | 建议 | 玩家/KP 看到的名字；缺省用 `id`。**同名条目（忽略大小写）只保留第一条**并告警 |
| `condition` | object | 否 | 见下方条件表；缺省按 `manual` |
| `content_mode` | string | 否 | `text`（默认）/ `image` / `file`。省略时：有 `asset` 且无 `content` → `image`，否则 `text` |
| `content` | string | text 必填 | 要发给玩家的正文（原文，可截取，不要改写）。`text` 模式缺正文报错；`image`/`file` 模式下 `content` 只作说明，不进消息 |
| `asset` | string | image/file 必填 | 包内相对路径，如 `assets/letter.png`；该文件**必须在 `--assets` 目录里**，发布时复制进 `trigger-content/`。绝对路径或含 `..` 报错 |
| `audience` | string | 否 | `player`（默认，落盘 `player_visible`）/ `kp_only`。亦接受别名 `public`/`player_visible`/`kp`/`gm_only` |
| `once` | boolean | 否 | 是否一次性交付，默认 `true`；也接受 `"true"/"false"/1/0`，其它值按 `true` 并告警 |
| `spoiler_level` | number | 否 | 0–5，默认 0；超出范围按上下限截断 |
| `template` | string \| object | 否 | 道具模板声明。字符串写法是模板 id，也可写对象 `{"template_id"\|"id": ..., "title": ..., "fields": {...}}`。模板 id 参考站内道具模板：`newspaper` / `letter-1920` / `diary-page` / `note` / `telegram` / `invitation` / `dossier` / `evidence-tag` / `ticket-stub` / `receipt` / `photo` / `contract`；未启用的模板会回退成纯文本消息 |
| `keyword` | string | 否 | 模块投影里的触发器关键词，不能为空（站内 `normalize_trigger` 会丢弃空 keyword 的条目）。省略时按条件自动生成（`item` 用物品名、`check` 用技能名，其余用 `display_name`） |

### condition

`condition.kind` 只认四个值；**只有与 `kind` 对应的字段会被读取，其余字段忽略**。

| 字段 | 说明 |
| --- | --- |
| `kind` | `enter`（进入地点）/ `item`（拿到物品）/ `check`（检定成功）/ `manual`（其余全部） |
| `location` | `enter` 用，写地点节点 id；缺省取 `scene_id`（也认 `location_id` / `scene_id` 键） |
| `item` | `item` 用，写物品名 |
| `check` | `check` 用，`{"skill": "侦查", "result": "success"}`；`result` 缺省 `success`，也接受 `hard`/`extreme`/`fail` |
| `note` | 用原文写清「什么时候该揭示」；`manual` 与所有降级情形都用它。不写时模块里显示「KP 判断条件成立时揭示」 |

只有 `enter` / `item` / `check` 会被服务端自动判定（进入地点、拿到物品、检定成功
时自动发给玩家）；抽不出这三类时一律用 `manual` 并把条件写进 `note`，由 KP 判断。
把抽不准的条件硬塞进前三类，后果是「一进场景就把不该说的真相说出去」。

降级规则（全部只告警、不丢条目）：`kind` 无法识别 → `manual`；`enter` 没地点但
`scene_id` 有值 → 用 `scene_id`；`item` 没物品名、`check` 没技能名 → `manual`。

### 校验与落盘

- 落盘位置是 `scenario.json` 的 `modules[<scene>].triggers[]`（运行时触发器目录与
  `trigger.request` 读的就是这里），同时投影成 `narrative.json` 的 `triggers[]`
  （自动揭示读这里），两处 id 一致。图片/文件型只投影到模块——自动揭示要把正文塞进消息，
  而站内附件地址要等发布铺完文件才有。
- **zip 包里只有模块**，站内包导入不读顶层 `triggers`。所以打包前必须投影一次：
  `validate_bundle.py` 与 `build_package.py` 都会做（规则与
  `backend/trpg_server/scenario_triggers.py` 一致），不要绕开脚本手写包。
- 校验严格度：外部剧本包（`.veil-scenario.json`/zip）导入时，触发器 ERROR 直接让导入报错
  （**不会静默丢**）；站内 AI 导入那条链路宽松，丢掉该条并记 warning。能用脚本先跑一遍
  `validate_bundle.py` 就不要依赖导入端兜底。
- 上限：一个剧本最多 200 条触发器，超出部分截断并告警。
- 包内 `asset` 在发布时复制进 `trigger-content/` 并写 `asset_path`（触发器附件独立于插图，
  删改插图不会带走它）。**已知坑**：站内包导入会把「包里真实存在的资源相对路径」
  （如 `assets/x.png`）整段重写成站内地址，触发器 `asset` 因此变成绝对路径、复制失败、
  附件丢失；`build_package.py` 写包时会给图片/文件型触发器的 `asset` 加一个 `./` 前缀避开
  这条重写（源 JSON 里照旧写 `assets/x.png`）。

## exclusions[]

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `prefix` | string | 被剔除段落开头 8–20 字 |
| `line_start` | number | 原文起始行（1 开始） |
| `line_end` | number | 原文结束行 |
| `category` | string | `author_note` / `play_experience` / `meta` / `toc` / `ad` / `duplicate` / `format` / `other` |
| `reason` | string | 剔除理由 |

## 最小可用示例

```json
{
  "format": "the-veil-scenario-bundle",
  "format_version": 1,
  "scenario": {"title": "旧宅", "playerCount": 2},
  "modules": [
    {
      "id": "hall",
      "title": "旧宅大厅",
      "module_type": "scene",
      "content": "调查员进入大厅，管家迎接，壁炉上放着黄铜钥匙。",
      "summary": "大厅是旧宅的入口，管家在此迎接调查员。",
      "visibility": "public",
      "keywords": ["旧宅", "大厅", "管家", "黄铜钥匙"],
      "tier": "background"
    },
    {
      "id": "ending",
      "title": "结局",
      "module_type": "ending",
      "content": "仪式被阻止，调查员离开旧宅。",
      "summary": "调查员阻止仪式并离开。",
      "visibility": "public",
      "keywords": ["仪式", "结局"],
      "tier": "core"
    }
  ],
  "narrative": {
    "topology": "hub",
    "start": {"location_id": "hall"},
    "nodes": [
      {"id": "hall", "kind": "location", "title": "旧宅大厅", "summary": "旧宅入口"},
      {"id": "ending", "kind": "ending", "title": "结局", "scene_role": "ending"},
      {"id": "gm", "kind": "npc", "title": "管家", "parent": "hall"},
      {"id": "key", "kind": "item", "title": "黄铜钥匙","parent": "hall"}
    ],
    "edges": [
      {"from": "hall", "to": "gm", "type": "inhabits"},
      {"from": "hall", "to": "key", "type": "contains"},
      {"from": "hall", "to": "ending", "type": "adjacent"}
    ]
  },
  "exclusions": [
    {"prefix": "作者吐槽：这剧本", "line_start": 1, "line_end": 1, "category": "author_note", "reason": "作者个人吐槽，与剧情无关"}
  ]
}
```

> 带触发器的可运行样例：同目录的 `example-bundle-triggers.json`（两个场景 + 结局 + KP 资料，
> 一条 `enter`、一条 `item`、一条 `manual`），可以直接跑
> `validate_bundle.py` 与 `build_package.py` 验证整条链路。

---

## 剧本包 zip 布局（最终交付物）

上面的 JSON 是**中间产物**；最终交付的是一个 zip，包内布局与站内「导出剧本包」一致，
用 `scripts/build_package.py` 生成、`scripts/validate_package.py` 自检：

```
manifest.json   # {"format":"veil-scenario-package","version":1,"exported_at":...,"app_version":...}
scenario.json   # 剧本本体：标题/作者/人数/模块（含正文、可见性、关键词、模块上的 triggers[]）
                # 以及顶层 preset_characters[]（预设角色卡；没有就是没有，不要写空壳卡）
narrative.json  # 世界树 + 图谱：nodes[] + edges[]（schema_version 1–2），以及自动揭示用 triggers[]
assets/...      # 封面、插图、地图与触发器附件，路径相对剧本目录
README.md       # 可选的人类可读说明
```

硬约束：

- `manifest.format` 必须是 `veil-scenario-package`，`version` 不高于 1；
- `scenario.json` 必须有 `title` 与至少 1 个模块；
- `narrative.json` 建议存在，且至少有地点节点与 1 条边（空图导入后建不出地图）；
- 触发器必须在**模块**的 `triggers[]` 上（顶层 `triggers` 不进包）；图片/文件型触发器的
  `asset` 指向的文件必须在包内；
- 预设角色卡必须在 `scenario.json` 的**顶层** `preset_characters[]`（不是模块、不是顶层
  `triggers`）；每张卡有 `name`、`id` 唯一，Excel 人物卡解析不了就用
  `{"name": "<文件名>", "unparsed": true}` 占位；
- 资源引用一律写包内相对路径（如 `assets/cover.png`），**不要**写 `/assets/scenarios/...`
  站内地址；站内导出时会把站内地址改写成相对路径，导入时再映射回新剧本目录；
- 不要把 `versions/`、`knowledge-index/` 或运行时房间数据打进包。

### ZIP 里为什么不写顶层 `triggers`

zip 包是站内「导出剧本包」的格式，`scenario.json` 里存的是**落盘形态**：触发器挂在
`modules[<scene>].triggers[]` 上，自动揭示规格挂在 `narrative.json` 的 `triggers[]` 上。
顶层 `triggers[]` 是**导入契约**，只在 `.veil-scenario.json` 里生效。
`build_package.py` 因此会先把顶层 `triggers[]` 投影进模块再写包；照着本文件手写 zip
就必须自己做这一步，否则导入后触发器和它承载的线索会整份消失。
