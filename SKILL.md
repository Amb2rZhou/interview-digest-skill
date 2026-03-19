---
name: interview-digest
description: "从播客、YouTube、Bilibili、小宇宙等平台的访谈/对话链接中提取字幕或转录文本，并按格式整理为文字稿、按主题归类、或以问答形式回答特定问题。当用户提到以下场景时触发此 skill：提供视频/播客链接要求整理内容、批量放入多个访谈链接进行主题搜索、从访谈中查找某个话题或问题的相关讨论、生成访谈摘要或文字稿。也适用于用户说「帮我整理这个播客」「这几个视频里有没有提到XX」「把这个访谈转成文字」等类似请求。支持平台：YouTube（有字幕直接提取，无字幕需转写）、Bilibili（CC字幕或配 SESSDATA + FunASR 转写）、Apple Podcasts（FunASR 转写）、Spotify（自动反查 Apple Podcasts RSS）、小宇宙（自动提取音频直链）、以及任何 yt-dlp 支持的平台。即使用户只是丢了一个视频链接说「帮我看看这个讲了什么」，也应触发此 skill。"
---

# Interview Digest — 访谈内容提取与分析

## ⚙️ 初始化（每次加载时检查）

```
检查 skills/interview-digest/.state.json 是否存在：
- 不存在 → 执行「首次安装流程」，然后创建 .state.json
- 存在 → 跳过介绍，直接进入「被召唤时的流程」
```

---

## 🎉 首次安装流程

**仅在 `.state.json` 不存在时执行一次。**

向用户发送以下介绍（原文输出，不要改写）：

---

👋 你好！我是 **Interview Digest**，专门处理播客和视频访谈内容。

给我一个链接，我来帮你：

- 📝 **整理文字稿**：带时间戳、说话人标注，适合存档和引用
- 🔍 **批量搜索**：多期内容里找某个话题有没有被提到
- 💬 **内容问答**：基于访谈内容回答你的具体问题
- 📋 **结构化摘要**：按主题拆解，提炼关键观点

**支持的平台：**
- YouTube、Bilibili、Apple Podcasts
- Spotify（自动映射到 RSS 音频源）
- 小宇宙（自动提取音频直链，无需登录）
- 任何可以直接访问的 mp3/m4a 链接

**使用前需要配置一件事：**
> 阿里云 FunASR API Key（用于语音转写）
> 获取地址：https://bailian.console.aliyun.com → 创建 API Key（sk- 开头）
> 免费额度：36000 秒（约 10 小时），中英文均可，支持说话人分离

以后直接把链接发给我，说「帮我整理一下」就能召唤我。

---

**如果用户是带着链接触发的，介绍完直接衔接处理流程，不要等用户再开口。**

执行完介绍后，创建 `.state.json`：
```json
{ "introduced": true }
```
文件路径：`skills/interview-digest/.state.json`

---

## 📞 被召唤时的流程

### Step 0：识别意图与配置检查

**识别用户意图：**

| 用户说的 | 模式 |
|---------|------|
| 一个链接 + "整理/文字稿/讲了什么" | **文字稿** |
| 多个链接 + "搜/找/有没有提到" | **批量搜索** |
| 链接 + 具体问题 | **问答** |

**配置检查（按平台判断）：**

详见 `references/setup-guide.md`。核心原则：**缺什么问什么，一次只问一个问题。**

**两条强制规则：**

1. **SESSDATA 获取引导**：当 Bilibili 视频需要 SESSDATA 时，必须先读取 `references/setup-guide.md`，根据用户的系统（Mac/Windows）和浏览器（Chrome/Safari/Firefox）给出对应的具体步骤，不要只给通用说明。

2. **配置持久化**：用户提供 FunASR Key、SESSDATA 等凭证后，**必须询问是否保存**：
   > 要把这个配置保存下来吗？下次使用就不用再填了。
   
   用户同意后，写入 `skills/interview-digest/user_config.json` 对应字段：
   - FunASR Key → `funasr_api_key`
   - SESSDATA → `bili_sessdata`
   - YouTube 代理 → `youtube_proxy`
   
   写入后告知用户：`✅ 已保存，下次直接用无需重新提供。`

---

## 依赖安装

```bash
pip install yt-dlp youtube-transcript-api dashscope oss2
```

## 配置（首次使用）

**在处理任何链接之前，先做一次配置检查**（见 `references/setup-guide.md`）。
根据用户要处理的平台，询问必要的凭证。

各平台需要的配置：

| 平台 | 无需配置 | 需要配置 |
|------|---------|---------|
| YouTube（有字幕） | ✓ 无需配置 | — |
| YouTube（无字幕） | ✗ | FunASR API Key |
| Bilibili（有 CC 字幕） | ✓ 无需配置 | — |
| Bilibili（无 CC 字幕） | ✗ | `BILI_SESSDATA` + FunASR API Key |
| Apple Podcasts | ✗ 需转写 | FunASR API Key |
| Spotify | ✗ 自动反查 RSS | FunASR API Key |
| 小宇宙 | ✗ 自动提取直链 | FunASR API Key |
| mp3/音频直链 | ✗ 需转写 | FunASR API Key |

**转写 API：**

| 方案 | 参数/环境变量 | 特点 |
|------|-------------|------|
| 阿里云 FunASR | `--funasr-key` / `FUNASR_API_KEY` | **主力引擎**，中英文均可，说话人分离，36000秒免费 |
| Groq Whisper | `--groq-key` / `GROQ_API_KEY` | 备选，每天7200秒免费（额度有限） |

注：有 FunASR Key 时自动优先使用。引导用户配置时，**只推荐 FunASR**，不主动提 Groq。

## 工作流程

### Step 1：识别意图

| 用户说的 | 模式 |
|---------|------|
| 一个链接 + "整理/文字稿/讲了什么" | **文字稿** |
| 多个链接 + "搜/找/有没有提到" | **批量搜索** |
| 链接 + 具体问题 | **问答** |

### Step 2：提取内容

调用 `scripts/extract.py`（路径 = 本 SKILL.md 所在目录 + `/scripts/extract.py`）：

```bash
# 单链接
python3 <skill_dir>/scripts/extract.py "<url>" --out /tmp/transcripts \
  [--groq-key <key>] [--bili-sessdata <val>] [--youtube-proxy <url>]

# 批量（urls.txt 每行一个）
python3 <skill_dir>/scripts/extract.py --batch urls.txt --out /tmp/transcripts \
  [--groq-key <key>] [--bili-sessdata <val>] [--youtube-proxy <url>]
```

也可用环境变量代替参数：`GROQ_API_KEY` / `BILI_SESSDATA` / `YOUTUBE_PROXY`

**stdout 输出 JSON 数组**，每项字段：
- `status`: `"ok"` 或 `"failed"`
- `title`: 内容标题
- `method`: 用了什么方式提取
- `chars`: 文本字符数
- `files.transcript`: 纯文本文件名（适合搜索/问答）
- `files.timestamped`: 带时间戳文件名（适合整理文字稿）
- `error`: 失败时的说明和解决方案（**直接展示给用户，不要改写**）

**提取失败时**：把 `error` 字段原文展示给用户，里面已经包含了平台限制说明和具体解决步骤。

### Step 3：读取并处理内容

```bash
# 文字稿模式 → 读 timestamped（有时间锚点）
cat /tmp/transcripts/<id>_timestamped.txt

# 搜索/问答模式 → 读 transcript（纯文本方便分析）
cat /tmp/transcripts/<id>_transcript.txt

# 元数据
cat /tmp/transcripts/<id>_metadata.json
```

内容超过 5 万字时分块读取（每次 2 万字），逐块分析后综合。

### Step 4：按模式生成输出

输出格式详见 `references/output-formats.md`。

## 重要注意事项

- **字幕质量**：自动字幕有识别错误很正常，修正明显问题，不确定处标 `[?]`
- **来源标注**：所有输出必须带原始链接，方便用户溯源
- **批量处理**：≥4 个链接时，先全部提取完再统一分析，避免反复等待
- **长内容**：超 2 小时的视频分块读取，不要一次全部塞进上下文
