# 每日早间情报简报

每天早上 06:00 在云端自动检索、生成、配音的调查型情报简报。手机上打开网页（或播客 App）直接听，支持倍速、锁屏后台播放与历史回听。

> 名称说明：本刊没有一手采访，本质是**公开信源的聚合与判断**。文中标注「本刊判断」的为编辑部推断，其余事实句均挂可点击来源。

## 一、内容结构

| 模块 | 内容 | 归因规则 |
|---|---|---|
| 01 金句 | 1 句判断 + 1 句解读 | — |
| 02 主打报道 ×2 | AI、国际经济各 1 篇，含动态演变与背景影响 | 事实句逐条挂来源角标，判断句标「本刊判断」 |
| 03 宏观大势 | 3 条趋势 + 4–6 条权威要闻 | 趋势为判断；要闻逐条挂来源 |
| 04 一人公司 | 真实案例的获客/交付/变现拆解 | 整篇挂案例来源 |
| 05 GitHub 热点 | 2–3 个 Trending 项目 | 链接强制校验为真实仓库 |
| 06 简讯速览 | OPC·工业互联 / YouTube / X / TikTok | 每条挂来源；无源则写「今日无可核实热点」 |

三条硬规则：

1. **按叙述去重，不按事件去重**：同一事件可连续跟进，但只写过去 24 小时的新增事实，不复述旧背景。生成后会与近 14 天叙述做 5-gram 重合检测，超过 45% 触发重写。
2. **淡日允许降级**：当日无量级足够的事件时，第二篇降为「次要报道」并在页面与音频中明确标注，宁可短不注水。
3. **事实与判断分离**：判断句不挂来源（避免假归因），事实句必须有来源编号，否则校验失败重试。

## 二、架构

```
采集（Google News RSS / 权威 RSS / GitHub Trending / HN / Tavily）
  → 两段式 LLM 生成（主打+金句 ／ 宏观+OPC+GitHub+简讯）
  → 校验（结构、字数、来源编号、截断、叙述重复）
  → 一份 JSON 同时驱动 网页 / 播音稿 / RSS
  → edge-tts 合成 → 上传 GitHub Release → 部署 Pages
```

- **两段调用**：六模块一次写完会顶到输出上限，截断一次整份 JSON 作废。拆成两段各自留足预算，也能只重跑失败那段。
- **来源编号回填**：模型只能填 `s012` 这类素材编号，真实 URL 由本地映射写入，从结构上杜绝编造链接。
- **一份 JSON 两种输出**：网页正文与播音稿同源，保证「念的就是写的」。

## 三、听觉适配

送进 TTS 前做四项轻量处理，**只改表达不改内容**：

1. 括号改逗号（`（前值 3.2%）` → `，前值百分之3.2，`）；
2. 超过 40 字的长句在安全位置断开，且不会切出「。却还在等」这类残句；
3. 数字补中文读法（`%`→百分之、`x`→倍、`Q3`→第三季度、区间→「至」）；
4. 英文缩写首次出现附中文（`API，即应用程序接口`）。

网页正文保持原样，适配只作用于音频。

## 四、定时策略

GitHub Actions 的定时任务普遍延迟 5–30 分钟，高负载时可能跳过，因此三档：

| 时间（北京） | 动作 | 说明 |
|---|---|---|
| 06:00 | 完整生成 | 主任务，以昨夜今晨的国际盘为主 |
| 06:40 | 兜底 | 06:00 已成功则自动跳过 |
| 07:30 | 晨间增量 | 只重写宏观模块，补 7 点前后国内要闻 |

关闭 07:30 增量：仓库 Settings → Variables 设 `MORNING_REFRESH=off`。
习惯 6 点多收听、不需要增量的话，这个开关就是为你留的。

## 五、需要配置的密钥

### 必需

| 名称 | 用途 | 获取方式 |
|---|---|---|
| `LLM_API_KEY` | 大模型生成（DeepSeek 或任意 OpenAI 兼容） | https://platform.deepseek.com/api_keys 创建，`sk-` 开头 |
| `TAVILY_API_KEY` | 检索 X / TikTok / YouTube 真实条目 | https://app.tavily.com 注册后在 API Keys 页复制，`tvly-` 开头，免费额度 1000 次/月，本流水线月耗约 120–240 次 |

### 可选

| 名称 | 默认 | 说明 |
|---|---|---|
| `LLM_BASE_URL` | `https://api.deepseek.com` | 换服务商时改这里 |
| `LLM_MODEL` | `deepseek-chat` | |
| `SITE_URL`（变量） | 自动推导 | 自定义域名时填 |
| `TTS_VOICE`（变量） | `zh-CN-YunxiNeural` | 女声可换 `zh-CN-XiaoxiaoNeural` |
| `MORNING_REFRESH`（变量） | `on` | `off` 关闭 7:30 增量 |

### 填写位置

**本地调试**：复制 `.env.example` 为 `.env`，填入 `LLM_API_KEY` 与 `TAVILY_API_KEY`。`.env` 已在 `.gitignore` 中，不会提交。

**GitHub Actions**：仓库 → Settings → Secrets and variables → Actions

- `Secrets` 标签页 → New repository secret：`LLM_API_KEY`、`TAVILY_API_KEY`
- `Variables` 标签页 → New repository variable：`SITE_URL`、`TTS_VOICE`、`MORNING_REFRESH`（都可留空）

`GH_TOKEN` 不需要手动配，工作流直接使用内置 `secrets.GITHUB_TOKEN` 上传音频。

## 六、本地运行

```bash
python -m venv .venv
.venv/Scripts/pip install -r requirements.txt      # Windows
# source .venv/bin/activate && pip install -r requirements.txt   # macOS/Linux

# 样例数据跑通渲染与语音（不花钱，不需要 key）
python -m src.build --date 2026-11-30 --fixture --force

# 真实生成
python -m src.build --date today --force

# 只刷新宏观模块
python -m src.build --incremental

# 改了播音规则或页面样式：只重跑语音与渲染，不重新调模型
python -m src.build --date today --rerender

# 预览
python -m http.server 8765 --directory docs
```

离线自检（不调 API）：

```bash
python -m tests.test_pipeline
```

## 七、音频存储

mp3 不进 git 历史：一天约 2–5MB，一年 1–2GB，会把仓库撑爆。

- 音频上传到 `audio` 标签的 GitHub Release，网页与 RSS 指向 Release 下载地址；
- 本地 `docs/audio/*.mp3` 已在 `.gitignore` 中，仅作为 Pages 部署产物与本地预览；
- 超过 `KEEP_DAYS`（默认 14 天）的音频资产与页面会被自动清理。

未配置 `GH_TOKEN` 时自动退化为相对路径，本地预览照常可用。

## 八、已知边界

- **Google News 主通道会整体不可达**。国内网络下 `news.google.com` 依赖代理，节点异常时 22 个查询会全部失败。此时采集层自动切 Tavily 备用检索（8 次/天），并在构建日志里写明「已切备用通道」，不会静默变薄。GitHub Actions 在美国网络下通常直连可用，失败源为 0。
- **社媒数据依赖 Tavily**。X / TikTok / YouTube 没有免费官方接口，未配 `TAVILY_API_KEY` 时这三个频道会频繁出现「今日无可核实热点」，这是如实标注，不是故障。
- **一人公司案例按周检索**。案例库（Starter Story / Indie Hackers）不是每天都有新拆解，用 30 天窗口 + 定向域名检索；找不到有收入数字的案例就写「今日无可核实案例」，不硬凑。
- **GitHub Actions 定时不准**。06:00 是触发时间，实际生成常在 06:05–06:40 之间。
- **6:00 抓中文媒体偏早**。国内晨间要闻多在 7–9 点发布，06:00 那版以国际盘为主，国内增量由 07:30 补。
- **不做通俗化改写**。保持调查简报书面体，听觉适配只处理断句、数字与缩写。语音里的来源只念媒体名，不念文章标题——英文长标题用中文 TTS 念出来既难听也听不懂，完整标题保留在网页引用列表。

## 九、旧项目

本仓库取代 `AI早间新闻播报`（FastAPI 本地调度版）。旧项目内容依赖模板与内置案例库，不具备每日真实检索与去重能力，已停止维护。
