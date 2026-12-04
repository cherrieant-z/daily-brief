# 每日调查简报 · Daily Brief

每天早上 6:00（北京时间）自动检索、生成、配音、发布的一份调查简报。手机打开网页即可收听，支持倍速、锁屏后台播放与历史期切换；同时输出标准播客 RSS，可导入任意播客 App。

## 每天产出什么

`docs/` 目录即站点根目录，构建后包含：

| 文件 | 说明 |
|---|---|
| `index.html` | 最新一期（播放器 + 全文 + 来源链接） |
| `d/YYYY-MM-DD.html` | 历史期固定链接 |
| `audio/brief-YYYY-MM-DD.mp3` | 当日语音（edge-tts，云希音色） |
| `feed.xml` | 播客 RSS（含 enclosure 与时长） |
| `data/brief-YYYY-MM-DD.json` | 结构化原始数据，供二次加工 |
| `manifest.json` / `sw.js` | PWA，可"添加到主屏幕" |

## 六个固定模块

1. 每日励志金句（附一句解读）
2. 主打报道 2 篇（AI / 国际经济，含动态演变与长期影响）
3. 宏观大势与权威要闻
4. 一人公司（OPC）案例拆解
5. GitHub 热点项目 2–3 个
6. 简讯速览（OPC / 工业互联、YouTube、X、TikTok）

## 工作流

```
采集（Google News 定向检索 + 权威 RSS + GitHub Trending + HN + X 趋势）
  → 与近 14 天已播内容去重
  → DeepSeek 输出严格 JSON（只能引用素材编号，不能造链接）
  → 同一份 JSON 渲染网页 / RSS / 播音稿
  → edge-tts 合成 MP3
  → 提交 docs/ 并部署 GitHub Pages
```

**防编造**：模型返回的是素材编号（`source_ids`），真实 URL 由本地映射回填。素材里没有的事，模型写不出来。

**防重复**：近 14 天的标题、案例、GitHub 仓库会注入提示词，同时按 URL 与标题做程序化过滤。

**防口语化**：提示词禁用"小伙伴们 / 简单来说 / 让我们一起"等表达，命中后自动剔除并记录。

## 本地运行

```bash
python -m venv .venv
.venv/Scripts/python.exe -m pip install -r requirements.txt   # Windows
# source .venv/bin/activate && pip install -r requirements.txt  # macOS / Linux

cp .env.example .env        # 填入 LLM_API_KEY
python tools/make_icons.py  # 首次生成图标

python -m src.build --date 2026-12-04 --fixture   # 样例数据，只验证渲染与配音
python -m src.build                                # 真实抓取 + 生成
python -m http.server 8765 --directory docs        # 手机同 Wi-Fi 打开 http://<电脑IP>:8765
```

常用参数：`--date` 指定日期、`--force` 覆盖同日、`--skip-if-exists` 已存在则跳过、`--no-tts` 复用已有音频只重渲染。

## 部署到 GitHub Pages

1. 新建公开仓库（如 `daily-brief`），推上去；
2. `Settings → Secrets and variables → Actions` 添加：
   - `LLM_API_KEY`（必填，DeepSeek）
   - `LLM_BASE_URL`、`LLM_MODEL`（可选，默认 `https://api.deepseek.com`、`deepseek-chat`）
3. `Settings → Pages → Build and deployment → Source` 选 **GitHub Actions**；
4. `Actions → 每日调查简报 → Run workflow` 手动跑一次，确认成功；
5. 访问 `https://<用户名>.github.io/daily-brief/`。

定时：`.github/workflows/daily.yml` 里 `0 22 * * *`（UTC）= 北京时间 06:00，另有 06:40 兜底一次，已有当日产物会自动跳过。

## 订阅播客

站点地址 + `/feed.xml`，例如 `https://<用户名>.github.io/daily-brief/feed.xml`。
小宇宙、Apple Podcasts、Overcast 等选择"通过 URL 添加"即可。RSS 里的音频必须是绝对地址，工作流会自动从仓库名推导 `SITE_URL`；自定义域名时在仓库 Variables 里设置 `SITE_URL`。

## 关于免费信源的边界

当前方案不使用付费搜索 API，因此：

- **AI / 国际经济 / 宏观**：Google News 定向检索 + TechCrunch、The Verge、OpenAI、DeepMind、CNBC、FT、36氪、机器之心等 RSS，覆盖稳定。
- **GitHub**：直接解析 Trending 页，数据准确。
- **X / TikTok / YouTube**：没有免费官方接口。X 趋势来自 trends24 且只保留科技类关键词；三者内容主要来自新闻检索。抓不到可靠报道时，简报会明确写"今日无可核实热点"，不会编造。

如果希望这三个频道更饱满，后续可加一个 Tavily 或 Serper 的 key（每天 8–10 次查询即可），在 `fetch.py` 里加一个检索函数就行，其余链路不用改。

## 成本

- DeepSeek：约 2 万输入 token + 6 千输出 token / 天，约 ¥0.1–0.3 / 天。
- edge-tts、GitHub Actions、GitHub Pages：公开仓库免费。

## 常见问题

**edge-tts 合成失败**：微软接口偶发限流，脚本会自动重试 3 次；连续失败时检查网络或换 `TTS_VOICE`。

**Pages 打开 404**：确认 Pages 的 Source 选的是 GitHub Actions，而不是分支目录。

**播客 App 无法播放**：多半是 `SITE_URL` 为空导致 enclosure 是相对地址。设置仓库 Variable `SITE_URL` 后重跑。

**当日内容重复**：检查 `docs/data/` 下的历史 JSON 是否完整，去重依赖这些记录。
