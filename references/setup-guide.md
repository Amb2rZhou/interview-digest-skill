# 首次配置引导

这个文件定义了当用户**首次使用**某平台时，如何引导他们完成必要配置。

---

## 何时触发配置引导

在调用 `extract.py` 之前，判断用户的链接类型：

- **YouTube 链接** → 检查是否有 `YOUTUBE_PROXY` 或 `GROQ_API_KEY` / `FUNASR_API_KEY`
- **Bilibili 链接** → 先尝试直接提取；失败后询问凭证
- **Apple Podcasts / 音频链接** → 检查是否有转写 key
- **Spotify** → 自动反查 Apple Podcasts RSS，仍需转写 key
- **小宇宙** → 自动提取音频直链，仍需转写 key

如果缺少必要配置，**在运行脚本之前先询问用户**，避免运行失败再解释。

---

## 各平台配置引导话术

### YouTube

```
要提取 YouTube 字幕，需要以下之一：

A. 代理地址（如果你有可以访问 YouTube 的代理）
   格式：http://host:port 或 socks5://host:port

B. 阿里云 FunASR API Key（推荐，中文识别好）
   注册：https://bailian.console.aliyun.com → 获取 API Key（sk- 开头）
   免费额度：36000 秒

C. Groq API Key（免费，用于直接转写音频）
   注册：https://console.groq.com → 创建 API Key（gsk_ 开头）
   每天免费额度：约 7200 秒（~2小时）

请选择一种方式，或直接粘贴字幕/文字内容给我。
```

### Bilibili（需要 SESSDATA）

B站 AI 字幕需要登录态，获取 SESSDATA 的步骤因浏览器和系统不同：

#### Mac + Chrome / Edge
```
1. 浏览器登录 bilibili.com
2. 按 Command + Option + I 打开开发者工具
3. 点顶部「Application」标签
4. 左侧展开「Cookies」→ 点「https://www.bilibili.com」
5. 在右侧列表找「SESSDATA」，点击后复制底部「Value」字段的值
```

#### Mac + Safari
```
1. 先开启开发菜单：Safari → 偏好设置（或「设置」）→ 高级 → 勾选「在菜单栏中显示"开发"菜单」
2. 浏览器登录 bilibili.com
3. 菜单栏「开发」→「显示 JavaScript 控制台」（或直接 Command + Option + I）
4. 切到「存储」标签 → 「Cookies」→「https://www.bilibili.com」
5. 找「SESSDATA」，复制 Value 值
```

#### Mac + Firefox
```
1. 浏览器登录 bilibili.com
2. 按 Command + Option + I 打开开发者工具
3. 点顶部「存储」标签
4. 展开「Cookie」→ 点「https://www.bilibili.com」
5. 找「SESSDATA」，双击 Value 列复制
```

#### Windows + Chrome / Edge
```
1. 浏览器登录 bilibili.com
2. 按 F12（或右键页面 → 检查）打开开发者工具
3. 点顶部「Application」标签
4. 左侧展开「Cookies」→ 点「https://www.bilibili.com」
5. 在右侧列表找「SESSDATA」，点击后复制底部「Value」字段的值
```

#### Windows + Firefox
```
1. 浏览器登录 bilibili.com
2. 按 F12 打开开发者工具
3. 点顶部「存储」标签
4. 展开「Cookie」→ 点「https://www.bilibili.com」
5. 找「SESSDATA」，双击 Value 列复制
```

**注：** SESSDATA 只用于获取字幕/音频，不会进行任何其他操作。没有字幕时，还需要提供 FunASR 或 Groq Key 进行转写。

---

### Apple Podcasts / 小宇宙 / Spotify / 音频链接

```
需要阿里云 FunASR API Key 进行语音转写。

获取步骤：
1. 访问 https://bailian.console.aliyun.com
2. 注册/登录阿里云账号
3. 左侧「API Key 管理」→「创建 API Key」
4. 复制生成的 Key（sk- 开头）

免费额度：36000 秒（约 10 小时），用完后 ¥0.004/秒 按量付费
```

> 如果暂时没有 FunASR Key，也可以用 Groq（注册地址 https://console.groq.com，每天 7200 秒免费，参数 `--groq-key gsk_xxx`），但额度有限，不作为主要推荐。

---

### Spotify

Spotify 会自动反查节目的 Apple Podcasts RSS 源，找到对应集的 mp3 直链。
无需额外配置，但仍需要转写 API（同 Apple Podcasts 引导）。

如果自动反查失败（Spotify 页面被防爬），引导话术：
```
Spotify 页面无法自动识别，请直接提供：
1. 该节目的 Apple Podcasts 链接
2. 节目的 RSS 订阅地址
3. 音频直链（mp3）
```

---

### 小宇宙

小宇宙 episode 页面会自动解析，提取 `media.xyzcdn.net` 的 m4a 直链，**无需登录**。
仍需要转写 API（同 Apple Podcasts 引导）。

支持两种链接格式：
- 单集：`https://www.xiaoyuzhoufm.com/episode/<id>`（推荐）
- 节目主页：`https://www.xiaoyuzhoufm.com/podcast/<id>`（自动取最新一集）

---

## 转写 API

统一使用**阿里云 FunASR**，中英文均可，说话人分离效果好，36000 秒免费额度覆盖大多数日常使用场景。

---

## 配置存储建议

如果用户提供了凭证，询问是否保存到环境变量（避免每次重新输入）：

```
要把这些配置保存到环境变量吗？这样以后使用时不需要每次重新提供。

Mac/Linux 保存方法（在 ~/.bashrc 或 ~/.zshrc 中添加）：
  export FUNASR_API_KEY=sk-xxx
  export GROQ_API_KEY=gsk_xxx
  export BILI_SESSDATA=xxx
  export YOUTUBE_PROXY=http://host:port

Windows 保存方法（PowerShell，永久生效）：
  [System.Environment]::SetEnvironmentVariable("FUNASR_API_KEY","sk-xxx","User")
  [System.Environment]::SetEnvironmentVariable("BILI_SESSDATA","xxx","User")

或者告诉我你用哪种系统，我帮你写入。
```

---

## 依赖检查

首次使用时运行：

```bash
python3 -c "
missing = []
try: import yt_dlp
except: missing.append('yt-dlp')
try: import youtube_transcript_api
except: missing.append('youtube-transcript-api')
try: import dashscope
except: missing.append('dashscope')
try: import oss2
except: missing.append('oss2 (仅 B站转写需要)')
if missing:
    print('缺少依赖：', ', '.join(missing))
    print('安装：pip install', ' '.join(m for m in missing if 'oss2' not in m))
else:
    print('依赖检查通过')
"
```
