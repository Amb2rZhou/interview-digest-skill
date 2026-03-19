#!/usr/bin/env python3
"""
interview-digest: extract.py
字幕/转录提取脚本，支持 YouTube / Bilibili / Apple Podcasts / Spotify / 小宇宙

用法:
  python3 extract.py "<url>" [options]
  python3 extract.py --batch <urls_file> [options]

选项:
  --out <dir>               输出目录（默认 ./transcripts）
  --groq-key <key>          Groq API Key，用于无字幕内容音频转写
                            也可设环境变量 GROQ_API_KEY
  --bili-sessdata <cookie>  Bilibili SESSDATA，用于获取 B站 AI 字幕
                            也可设环境变量 BILI_SESSDATA
  --youtube-proxy <url>     YouTube 专用 HTTP 代理（如 http://host:port）
                            也可设环境变量 YOUTUBE_PROXY

输出文件（每个 URL 生成三个）:
  <out>/<id>_transcript.txt     纯文本（适合搜索/问答分析）
  <out>/<id>_timestamped.txt    带时间戳 [H:MM:SS]（适合整理文字稿）
  <out>/<id>_metadata.json      标题/作者/平台/时长等元信息

stdout: JSON 数组，每项含 status/title/error/files 等字段
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path


# ───────────────────── 平台识别 ─────────────────────

def detect_platform(url: str) -> str:
    u = url.lower()
    if "youtube.com" in u or "youtu.be" in u:
        return "youtube"
    if "bilibili.com" in u:
        return "bilibili"
    if "podcasts.apple.com" in u:
        return "apple_podcasts"
    if "open.spotify.com" in u:
        return "spotify"
    if "xiaoyuzhoufm.com" in u:
        return "xiaoyuzhou"
    return "generic"


def url_to_id(url: str) -> str:
    return hashlib.md5(url.encode()).hexdigest()[:12]


# ───────────────────── YouTube ─────────────────────

def extract_youtube_video_id(url: str):
    patterns = [
        r"youtube\.com/watch\?v=([A-Za-z0-9_-]{11})",
        r"youtu\.be/([A-Za-z0-9_-]{11})",
        r"youtube\.com/embed/([A-Za-z0-9_-]{11})",
        r"youtube\.com/shorts/([A-Za-z0-9_-]{11})",
    ]
    for p in patterns:
        m = re.search(p, url)
        if m:
            return m.group(1)
    return None


def fetch_youtube(url: str, proxy: str = None, groq_key: str = None):
    vid = extract_youtube_video_id(url)
    if not vid:
        return None, "无法解析 YouTube 视频 ID，请检查链接格式。"

    # ── 方案1: youtube-transcript-api（子进程 + 超时）──────
    result = _youtube_transcript_subprocess(vid, proxy=proxy, timeout=12)
    if result.get("ok") and result.get("segments"):
        meta = {
            "title": result.get("title", f"YouTube video {vid}"),
            "source": "youtube",
            "url": url,
            "video_id": vid,
            "transcript_lang": result.get("lang", "unknown"),
            "method": "youtube-transcript-api",
        }
        return {"segments": result["segments"], "meta": meta}, None

    err_str = result.get("error", "")
    if "timeout" in err_str:
        return None, _youtube_blocked_msg(vid, proxy)

    # ── 方案2: yt-dlp（带超时 subprocess）─────────────────
    result2, err = fetch_via_ytdlp(url, groq_key=groq_key, extra_proxy=proxy)
    if result2:
        return result2, None

    return None, _youtube_blocked_msg(vid, proxy)


def _youtube_transcript_subprocess(vid: str, proxy: str = None, timeout: int = 12) -> dict:
    """在独立子进程中运行 youtube-transcript-api，支持强制超时 kill"""
    proxy_esc = (proxy or "").replace("'", "\\'")
    code = f"""
import json, sys
try:
    from youtube_transcript_api import YouTubeTranscriptApi
    from youtube_transcript_api.proxies import GenericProxyConfig
    kwargs = {{}}
    if '{proxy_esc}':
        kwargs["proxy_config"] = GenericProxyConfig(http_url='{proxy_esc}', https_url='{proxy_esc}')
    api = YouTubeTranscriptApi(**kwargs)
    tlist = api.list('{vid}')
    preferred = ['zh','zh-Hans','zh-Hant','zh-CN','zh-TW','en']
    chosen = None
    for lang in preferred:
        try:
            chosen = tlist.find_manually_created_transcript([lang]); break
        except: pass
    if not chosen:
        for lang in preferred:
            try:
                chosen = tlist.find_generated_transcript([lang]); break
            except: pass
    if not chosen:
        for t in tlist:
            chosen = t; break
    if chosen:
        fetched = chosen.fetch()
        segs = []
        for s in fetched:
            if hasattr(s,'text'): segs.append({{'start':float(s.start),'text':s.text}})
            elif isinstance(s,dict): segs.append({{'start':float(s.get('start',0)),'text':s.get('text','')}})
        print(json.dumps({{'ok':True,'segments':segs,'lang':getattr(chosen,'language_code','?')}}))
    else:
        print(json.dumps({{'ok':False,'error':'no subtitles available'}}))
except ImportError:
    print(json.dumps({{'ok':False,'error':'youtube-transcript-api not installed'}}))
except Exception as e:
    print(json.dumps({{'ok':False,'error':str(e)}}))
"""
    proc = subprocess.Popen(
        [sys.executable, "-c", code],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE
    )
    try:
        stdout, _ = proc.communicate(timeout=timeout)
        return json.loads(stdout.decode().strip())
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
        return {"ok": False, "error": f"timeout after {timeout}s"}
    except Exception as e:
        return {"ok": False, "error": str(e)}


def _youtube_blocked_msg(vid: str, proxy: str) -> str:
    if proxy:
        return (
            f"YouTube 字幕获取失败（代理 {proxy} 可能无法访问 YouTube）。\n"
            "解决方案：\n"
            "  1. 确认代理地址可以访问 YouTube，然后重试\n"
            "  2. 如果没有可用代理，提供阿里云 FunASR API Key 直接转写音频\n"
            "     → https://bailian.console.aliyun.com（--funasr-key sk-xxx）\n"
            "  3. 手动复制字幕/文字内容粘贴给我"
        )
    return (
        f"YouTube 字幕获取失败（YouTube 在当前网络环境可能无法访问）。\n"
        "解决方案：\n"
        "  1. 提供可访问 YouTube 的代理地址（--youtube-proxy http://host:port）\n"
        "     或设置环境变量：export YOUTUBE_PROXY=http://host:port\n"
        "  2. 提供阿里云 FunASR API Key 转写音频\n"
        "     → https://bailian.console.aliyun.com（--funasr-key sk-xxx）\n"
        "  3. 手动复制字幕/文字内容粘贴给我"
    )


# ───────────────────── Bilibili ─────────────────────

def extract_bili_bvid(url: str):
    m = re.search(r"bilibili\.com/video/(BV[A-Za-z0-9]+)", url)
    if m:
        return m.group(1)
    m = re.search(r"/(BV[A-Za-z0-9]+)", url)
    if m:
        return m.group(1)
    return None


def _bili_req(path: str, params: dict = None, sessdata: str = None) -> dict:
    url = "https://api.bilibili.com" + path
    if params:
        url += "?" + urllib.parse.urlencode(params)
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
                      "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
        "Referer": "https://www.bilibili.com",
    }
    if sessdata:
        headers["Cookie"] = f"SESSDATA={sessdata}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=15) as r:
        return json.loads(r.read().decode())


def fetch_bilibili(url: str, sessdata: str = None, groq_key: str = None,
                   funasr_key: str = None, oss_cfg: dict = None):
    bvid = extract_bili_bvid(url)
    if not bvid:
        return None, "无法解析 Bilibili BV 号，请检查链接格式。"

    # ── 获取基础元数据 ──────────────────────────────────
    try:
        info = _bili_req("/x/web-interface/view", {"bvid": bvid})
        if info.get("code") != 0:
            return None, f"Bilibili API 返回错误：{info.get('message', '未知错误')}"
        data = info["data"]
        title   = data.get("title", bvid)
        cid     = str(data.get("cid", ""))
        aid     = str(data.get("aid", ""))
        duration = data.get("duration", 0)
        author  = data.get("owner", {}).get("name", "")
        pages   = data.get("pages", [])
    except Exception as e:
        return None, f"Bilibili 元数据获取失败：{e}"

    meta = {
        "title": title,
        "source": "bilibili",
        "url": url,
        "bvid": bvid,
        "cid": cid,
        "author": author,
        "duration": duration,
    }

    # ── 方案1: CC/AI 字幕（需 SESSDATA 才能获取 AI 字幕）──
    if cid and aid:
        try:
            sub_data = _bili_req(
                "/x/player/wbi/v2",
                {"aid": aid, "cid": cid},
                sessdata=sessdata
            )
            subtitles = (sub_data.get("data", {})
                         .get("subtitle", {})
                         .get("subtitles", []))
            if subtitles:
                sub_info = subtitles[0]
                sub_url = sub_info.get("subtitle_url", "")
                if sub_url.startswith("//"):
                    sub_url = "https:" + sub_url
                headers = {
                    "User-Agent": "Mozilla/5.0",
                    "Referer": "https://www.bilibili.com",
                }
                req = urllib.request.Request(sub_url, headers=headers)
                with urllib.request.urlopen(req, timeout=15) as r:
                    sub_json = json.loads(r.read().decode())
                segments = [
                    {"start": item.get("from", 0), "text": item.get("content", "")}
                    for item in sub_json.get("body", [])
                    if item.get("content", "").strip()
                ]
                if segments:
                    meta["method"] = f"bilibili-subtitle ({sub_info.get('lan_doc', '')})"
                    return {"segments": segments, "meta": meta}, None
        except Exception:
            pass

    # ── 方案2: yt-dlp（部分视频有字幕）─────────────────────
    result, _ = fetch_via_ytdlp(url, groq_key=groq_key, funasr_key=funasr_key,
                                 oss_cfg=oss_cfg, extra_meta=meta)
    if result:
        return result, None

    # ── 方案3: 没有字幕 → FunASR/Groq 转写（需下载音频 → OSS）──
    # 有转写 key 时自动走转写路径
    if funasr_key or groq_key:
        result, err = _bili_transcribe(
            bvid=bvid, sessdata=sessdata, meta=meta,
            funasr_key=funasr_key, groq_key=groq_key, oss_cfg=oss_cfg
        )
        if result:
            return result, None
        # 转写失败，附上错误原因
        return None, err or f"B站视频「{title}」转写失败。"

    # 无任何 key
    hints = []
    if not sessdata:
        hints.append(
            "  A. 提供 Bilibili SESSDATA（获取 AI 字幕，最快）\n"
            "     → 浏览器登录 bilibili.com，开发者工具 → Application → Cookies → 复制 SESSDATA 值\n"
            "     → 用法：--bili-sessdata <值>，或环境变量 BILI_SESSDATA"
        )
    hints += [
        "  B. 提供阿里云 FunASR API Key（中文识别质量好，自动下载 + OSS 上传转写）\n"
        "     → 注册：https://bailian.console.aliyun.com（36000 秒免费）\n"
        "     → 用法：--funasr-key sk-xxx，或环境变量 FUNASR_API_KEY",
        "  C. 手动把文字内容粘贴给我来整理",
    ]
    return None, (
        f"B站视频「{title}」没有可用字幕（未开启 AI 字幕或未登录）。\n\n"
        "解决方案（任选其一）：\n" + "\n\n".join(hints)
    )


def _bili_transcribe(bvid: str, sessdata: str, meta: dict,
                     funasr_key: str = None, groq_key: str = None,
                     oss_cfg: dict = None):
    """B站无字幕时：通过 B站 API 获取音频直链 → 下载 → OSS → FunASR/Groq"""
    title = meta.get("title", bvid)

    # ── 获取音频直链（需要 SESSDATA + B站 API）──
    if not sessdata:
        return None, (
            f"B站视频「{title}」没有字幕，需要 SESSDATA 才能获取音频流进行转写。\n"
            "请提供 SESSDATA（--bili-sessdata <值>）后重试。"
        )

    try:
        cid = meta.get("cid", "")
        req = urllib.request.Request(
            f"https://api.bilibili.com/x/player/wbi/playurl?bvid={bvid}&cid={cid}&fnval=16",
            headers={
                "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                              "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36",
                "Referer":    f"https://www.bilibili.com/video/{bvid}/",
                "Cookie":     f"SESSDATA={sessdata}",
            }
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            pd = json.loads(r.read().decode())
        dash   = pd.get("data", {}).get("dash", {})
        audios = dash.get("audio", [])
        if not audios:
            return None, f"B站视频「{title}」无法获取音频流（可能需要大会员）。"
        audio_url = audios[0]["baseUrl"]
    except Exception as e:
        return None, f"B站音频流获取失败：{e}"

    duration = meta.get("duration", 0)
    file_size_est = duration * 87135 // 8 // 1024  # 估算 KB（87135bps）
    print(f"[bilibili] 获取到音频直链，时长 {duration//60}分钟，"
          f"预计 {file_size_est//1024}MB", file=sys.stderr)

    # ── FunASR：需要 OSS 上传（B站音频有 Referer 限制，FunASR 无法直接拉） ──
    if funasr_key:
        if not oss_cfg:
            return None, (
                f"B站视频「{title}」需要通过 OSS 中转给 FunASR（B站音频有防盗链）。\n"
                "请配置 OSS：\n"
                "  → 设置 OSS_CONFIG_PATH 指向包含 access_key_id/secret/endpoint/bucket_name 的 JSON 文件\n"
                "  → 或将 OSS 配置写入 transcript-writer-v2/user_config.json 中的 oss 字段"
            )
        # 下载到本地
        local_path = os.path.join(tempfile.gettempdir(),
                                  f"bili_{bvid}_{int(time.time())}.m4a")
        print(f"[bilibili] 下载音频（{file_size_est//1024}MB）…", file=sys.stderr)
        try:
            req2 = urllib.request.Request(audio_url, headers={
                "User-Agent": "Mozilla/5.0",
                "Referer":    f"https://www.bilibili.com/video/{bvid}/",
                "Cookie":     f"SESSDATA={sessdata}",
            })
            with urllib.request.urlopen(req2, timeout=120) as r:
                with open(local_path, "wb") as f:
                    while True:
                        chunk = r.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
        except Exception as e:
            return None, f"B站音频下载失败：{e}"

        result, err = _funasr_transcribe_file(local_path, funasr_key, oss_cfg, meta)
        # 清理临时文件
        try:
            os.unlink(local_path)
        except Exception:
            pass
        return result, err

    # ── Groq：下载后直接转写（不需要 OSS）──
    if groq_key:
        local_path = os.path.join(tempfile.gettempdir(),
                                  f"bili_{bvid}_{int(time.time())}.m4a")
        print(f"[bilibili] 下载音频用于 Groq 转写…", file=sys.stderr)
        try:
            req2 = urllib.request.Request(audio_url, headers={
                "User-Agent": "Mozilla/5.0",
                "Referer":    f"https://www.bilibili.com/video/{bvid}/",
                "Cookie":     f"SESSDATA={sessdata}",
            })
            with urllib.request.urlopen(req2, timeout=120) as r:
                with open(local_path, "wb") as f:
                    while True:
                        chunk = r.read(1024 * 1024)
                        if not chunk:
                            break
                        f.write(chunk)
        except Exception as e:
            return None, f"B站音频下载失败：{e}"

        result, err = _groq_transcribe_file(local_path, groq_key, meta)
        try:
            os.unlink(local_path)
        except Exception:
            pass
        return result, err

    return None, (
        "需要提供阿里云 FunASR API Key 进行转写。\n"
        "注册：https://bailian.console.aliyun.com（--funasr-key sk-xxx）"
    )


# ───────────────────── Apple Podcasts ─────────────────────

def fetch_apple_podcasts(url: str, groq_key: str = None,
                          funasr_key: str = None, oss_cfg: dict = None):
    ytdlp = _find_ytdlp()
    if not ytdlp:
        return None, "需要安装 yt-dlp：pip install yt-dlp"

    try:
        r = subprocess.run(
            [ytdlp, "--dump-json", "--no-download", url],
            capture_output=True, text=True, timeout=30
        )
        if r.returncode != 0 or not r.stdout.strip():
            raise RuntimeError(r.stderr[:200])
        info = json.loads(r.stdout.strip())
    except Exception as e:
        return None, f"Apple Podcasts 元数据获取失败：{e}"

    title     = info.get("title", url)
    audio_url = info.get("url", "")
    duration  = info.get("duration", 0)
    dur_min   = int(duration // 60) if duration else "?"

    meta = {
        "title": title, "source": "apple_podcasts", "url": url,
        "series": info.get("series", ""), "duration": duration,
        "audio_url": audio_url,
    }

    # FunASR：音频直链是公网可访问的，直接提交（无需 OSS）
    if funasr_key and audio_url:
        return _funasr_transcribe_url(audio_url, funasr_key, meta)

    # Groq：需要先下载音频
    if groq_key:
        return _groq_transcribe_url(audio_url, groq_key, meta)

    return None, (
        f"Apple Podcasts「{title}」（{dur_min} 分钟）已获取音频链接，需要阿里云 FunASR API Key 进行转写。\n\n"
        "获取方式：\n"
        "  → 访问 https://bailian.console.aliyun.com\n"
        "  → 创建 API Key（sk- 开头），有 36000 秒免费额度\n"
        "  → 提供给我：--funasr-key sk-xxx，或环境变量 FUNASR_API_KEY"
    )


# ───────────────────── Spotify ─────────────────────

def fetch_spotify(url: str, groq_key: str = None,
                  funasr_key: str = None, oss_cfg: dict = None):
    """
    Spotify → Apple Podcasts 自动映射策略：
    1. 从 Spotify 页面抓节目名 + 集标题（og: meta）
    2. 用 Apple Podcasts Search API 反查节目 RSS
    3. 从 RSS 里匹配同名那一集，拿 mp3 直链
    4. 有转写 key 则直接转写，否则返回已找到的 mp3 URL
    """
    import xml.etree.ElementTree as ET

    # ── Step 1: 从 Spotify 页面拿 og:title / og:description ──
    ep_title = ""
    show_name = ""
    try:
        req = urllib.request.Request(url, headers={
            "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
            "Accept-Language": "en-US,en;q=0.9",
        })
        with urllib.request.urlopen(req, timeout=15) as r:
            html = r.read().decode("utf-8", errors="ignore")
        og_title = re.search(r'<meta property="og:title" content="([^"]+)"', html)
        og_desc  = re.search(r'<meta property="og:description" content="([^"]+)"', html)
        if og_title:
            # og:title 通常格式是 "Episode Title | Podcast Name"
            parts = og_title.group(1).split(" | ")
            ep_title  = parts[0].strip() if parts else og_title.group(1)
            show_name = parts[1].strip() if len(parts) > 1 else ""
        if not show_name and og_desc:
            show_name = og_desc.group(1).split("·")[0].strip()
    except Exception:
        pass  # Spotify 可能被防爬，继续走备选

    if not show_name and not ep_title:
        return None, (
            "Spotify 页面无法访问（被防爬或网络限制）。\n\n"
            "解决方案：\n"
            "  1. 找该节目的 Apple Podcasts 链接，粘贴给我\n"
            "  2. 提供节目的 RSS feed URL\n"
            "  3. 手动提供音频直链（mp3）"
        )

    # ── Step 2: Apple Podcasts Search API 反查 RSS ──
    query_term = show_name or ep_title
    rss_url = ""
    feed_title = ""
    try:
        search_url = (
            "https://itunes.apple.com/search?term="
            + urllib.parse.quote(query_term)
            + "&entity=podcast&limit=5"
        )
        req2 = urllib.request.Request(search_url,
                                      headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req2, timeout=15) as r:
            results = json.loads(r.read().decode()).get("results", [])
        for item in results:
            name = item.get("collectionName", "")
            feed = item.get("feedUrl", "")
            # 模糊匹配节目名
            if feed and (
                show_name.lower() in name.lower()
                or name.lower() in show_name.lower()
                or (len(show_name) > 4 and show_name[:6].lower() in name.lower())
            ):
                rss_url    = feed
                feed_title = name
                break
        if not rss_url and results:
            rss_url    = results[0].get("feedUrl", "")
            feed_title = results[0].get("collectionName", "")
    except Exception as e:
        return None, (
            f"找到节目「{show_name or ep_title}」但 Apple Podcasts 搜索失败：{e}\n\n"
            "请直接提供该节目的 Apple Podcasts 链接或 RSS URL"
        )

    if not rss_url:
        return None, (
            f"Spotify 节目「{show_name or ep_title}」在 Apple Podcasts 未找到对应节目。\n\n"
            "解决方案：\n"
            "  1. 直接提供该节目的 Apple Podcasts 链接\n"
            "  2. 提供节目的 RSS feed URL\n"
            "  3. 提供音频直链（mp3）"
        )

    # ── Step 3: 从 RSS 找匹配的集，拿 mp3 直链 ──
    audio_url = ""
    matched_title = ""
    episode_duration = 0
    try:
        req3 = urllib.request.Request(rss_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req3, timeout=15) as r:
            rss_content = r.read().decode("utf-8", errors="replace")
        root = ET.fromstring(rss_content)
        channel = root.find("channel") or root
        items = channel.findall("item")

        # RSS 解析：用 regex 提取（比 ET.fromstring 更能处理 CDATA 等非标准内容）
        raw_items = re.findall(r'<item>(.*?)</item>', rss_content, re.DOTALL)

        def _rss_field(item_str, tag):
            m = re.search(
                rf'<{tag}[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{tag}>',
                item_str, re.DOTALL
            )
            return (m.group(1) if m else "").strip()

        def title_sim(a, b):
            a, b = a.lower(), b.lower()
            words = set(re.findall(r'\w+', a))
            return sum(1 for w in words if w in b) / max(len(words), 1)

        best_score  = 0
        best_raw    = raw_items[0] if raw_items else None
        for raw in raw_items[:30]:
            item_title = _rss_field(raw, "title")
            score = title_sim(ep_title, item_title) if ep_title else 0
            if score > best_score:
                best_score = score
                best_raw   = raw

        if best_raw is not None:
            enc_m = re.search(r'<enclosure[^>]+url="([^"]+)"', best_raw)
            audio_url     = enc_m.group(1) if enc_m else ""
            matched_title = _rss_field(best_raw, "title")
            dur_tag       = _rss_field(best_raw, "itunes:duration")
            try:
                episode_duration = int(dur_tag) if dur_tag.isdigit() else 0
            except Exception:
                pass
    except Exception as e:
        return None, (
            f"找到 RSS（{feed_title}）但解析失败：{e}\n\n"
            f"RSS 地址：{rss_url}\n"
            "可直接提供给我继续处理"
        )

    if not audio_url:
        return None, (
            f"RSS 解析成功（{feed_title}）但未找到音频链接。\n"
            f"RSS 地址：{rss_url}"
        )

    meta = {
        "title":    matched_title or ep_title or show_name,
        "source":   "spotify→apple_podcasts",
        "url":      url,
        "rss_url":  rss_url,
        "audio_url": audio_url,
        "duration": episode_duration,
        "show":     feed_title,
    }

    print(f"[spotify] 映射成功：{matched_title[:60]} → {audio_url[:60]}…",
          file=sys.stderr)

    # ── Step 4: 转写 ──
    if funasr_key:
        return _funasr_transcribe_url(audio_url, funasr_key, meta)
    if groq_key:
        return _groq_transcribe_url(audio_url, groq_key, meta)

    dur_min = episode_duration // 60 if episode_duration else "?"
    return None, (
        f"已找到 Spotify 节目的音频源：\n"
        f"  节目：{feed_title}\n"
        f"  集数：{matched_title}\n"
        f"  时长：{dur_min} 分钟\n"
        f"  来源：Apple Podcasts RSS\n\n"
        "需要阿里云 FunASR API Key 进行转写：\n"
        "  → https://bailian.console.aliyun.com（36000 秒免费）\n"
        "  → 用法：--funasr-key sk-xxx，或环境变量 FUNASR_API_KEY"
    )


# ───────────────────── 小宇宙 ─────────────────────

def fetch_xiaoyuzhou(url: str, groq_key: str = None,
                     funasr_key: str = None, oss_cfg: dict = None):
    """
    小宇宙 episode 页面使用 Next.js SSR，__NEXT_DATA__ 里含完整 episode 信息
    enclosure.url = media.xyzcdn.net 的 m4a 直链，无需登录，可直接下载
    """
    # ── 从 URL 提取 episode ID ──
    ep_match  = re.search(r"xiaoyuzhoufm\.com/episode/([a-f0-9]{24})", url)
    pod_match = re.search(r"xiaoyuzhoufm\.com/podcast/([a-f0-9]{24})", url)

    episode_id  = ep_match.group(1)  if ep_match  else None
    podcast_id  = pod_match.group(1) if pod_match else None

    if not episode_id and not podcast_id:
        return None, (
            "无法解析小宇宙链接格式。\n"
            "支持的格式：\n"
            "  https://www.xiaoyuzhoufm.com/episode/<id>   （单集）\n"
            "  https://www.xiaoyuzhoufm.com/podcast/<id>   （节目主页，取最新一集）"
        )

    # ── 如果是 podcast 主页，先取第一集 episode_id ──
    if not episode_id and podcast_id:
        try:
            req = urllib.request.Request(
                f"https://www.xiaoyuzhoufm.com/podcast/{podcast_id}",
                headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                       "AppleWebKit/537.36 (KHTML, like Gecko) "
                                       "Chrome/120.0.0.0 Safari/537.36"}
            )
            with urllib.request.urlopen(req, timeout=15) as r:
                html = r.read().decode("utf-8", errors="ignore")
            nd = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.+?)</script>',
                           html, re.DOTALL)
            if nd:
                d = json.loads(nd.group(1))
                def _find_episodes(obj, depth=0):
                    if depth > 6: return []
                    if isinstance(obj, list) and obj and isinstance(obj[0], dict) and "eid" in obj[0]:
                        return obj
                    if isinstance(obj, dict):
                        for v in obj.values():
                            r = _find_episodes(v, depth + 1)
                            if r: return r
                    return []
                eps = _find_episodes(d)
                if eps:
                    episode_id = eps[0].get("eid", "")
        except Exception as e:
            return None, f"小宇宙节目主页获取失败：{e}"

    if not episode_id:
        return None, "无法从小宇宙节目主页获取集数，请提供具体单集链接。"

    # ── 获取 episode 页面，解析 __NEXT_DATA__ ──
    ep_url = f"https://www.xiaoyuzhoufm.com/episode/{episode_id}"
    try:
        req = urllib.request.Request(
            ep_url,
            headers={"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                                   "Chrome/120.0.0.0 Safari/537.36",
                     "Accept-Language": "zh-CN,zh;q=0.9"}
        )
        with urllib.request.urlopen(req, timeout=15) as r:
            html = r.read().decode("utf-8", errors="ignore")
    except Exception as e:
        return None, f"小宇宙 episode 页面获取失败：{e}"

    nd = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.+?)</script>',
                   html, re.DOTALL)
    if not nd:
        return None, (
            "小宇宙页面结构变化，无法解析。\n"
            "请尝试：提供该节目的 Apple Podcasts 链接，或复制文字内容给我。"
        )

    try:
        d     = json.loads(nd.group(1))
        ep    = d.get("props", {}).get("pageProps", {}).get("episode", {})
        title = ep.get("title", episode_id)
        enc   = ep.get("enclosure", {})
        audio_url    = enc.get("url", "")
        duration_sec = ep.get("duration", 0)
        show_title   = ep.get("podcast", {}).get("title", "") if isinstance(ep.get("podcast"), dict) else ""
    except Exception as e:
        return None, f"小宇宙 episode 数据解析失败：{e}"

    if not audio_url:
        return None, (
            f"小宇宙「{title}」找到了 episode 信息，但未能提取音频链接。\n"
            "可能是该集为付费内容或页面结构变化。\n"
            "请在小宇宙 App 长按分享 → 复制音频链接，然后提供给我。"
        )

    meta = {
        "title":    title,
        "source":   "xiaoyuzhou",
        "url":      url,
        "show":     show_title,
        "audio_url": audio_url,
        "duration": duration_sec,
    }

    dur_min = duration_sec // 60 if duration_sec else "?"
    print(f"[xiaoyuzhou] 「{title}」{dur_min}分钟，音频：{audio_url[:60]}…",
          file=sys.stderr)

    # ── 转写 ──
    # 小宇宙音频是 media.xyzcdn.net，公网直链，FunASR 可直接提交
    if funasr_key:
        return _funasr_transcribe_url(audio_url, funasr_key, meta)
    if groq_key:
        return _groq_transcribe_url(audio_url, groq_key, meta)

    return None, (
        f"小宇宙「{title}」（{dur_min} 分钟）已找到音频链接，需要转写 API。\n\n"
        "解决方案（任选其一）：\n"
        "  → 阿里云 FunASR API Key：--funasr-key sk-xxx\n"
        "  → 注册：https://bailian.console.aliyun.com（36000 秒免费）"
    )


# ───────────────────── RSS 音频链接 ─────────────────────

def fetch_rss_or_audio(url: str, groq_key: str = None,
                       funasr_key: str = None, oss_cfg: dict = None):
    """处理直接的 RSS feed URL 或 mp3 音频直链"""
    u = url.lower()

    # 直接音频文件
    if any(u.endswith(ext) or ext + "?" in u for ext in [".mp3", ".m4a", ".ogg", ".wav", ".aac"]):
        meta = {"title": os.path.basename(url.split("?")[0]), "source": "direct_audio", "url": url}
        if funasr_key:
            return _funasr_transcribe_url(url, funasr_key, meta)
        if groq_key:
            return _groq_transcribe_url(url, groq_key, meta)
        return None, (
            "检测到音频文件链接，需要阿里云 FunASR API Key 进行转写。\n"
            "注册地址：https://bailian.console.aliyun.com（36000 秒免费）\n"
            "用法：--funasr-key sk-xxx，或环境变量 FUNASR_API_KEY"
        )

    # RSS feed
    if "rss" in u or "feed" in u or url.endswith(".xml"):
        return _handle_rss_feed(url, groq_key=groq_key, funasr_key=funasr_key)

    return None, "未识别的链接格式"


def _handle_rss_feed(rss_url: str, groq_key: str = None):
    """从 RSS feed 提取节目列表"""
    try:
        req = urllib.request.Request(rss_url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=15) as r:
            content = r.read().decode("utf-8", errors="replace")
    except Exception as e:
        return None, f"RSS 获取失败：{e}"

    try:
        # 用 regex 解析（比 ET 更能处理 CDATA 等非标准 RSS）
        raw_items = re.findall(r'<item>(.*?)</item>', content, re.DOTALL)

        def _rss_field(s, tag):
            m = re.search(
                rf'<{re.escape(tag)}[^>]*>(?:<!\[CDATA\[)?(.*?)(?:\]\]>)?</{re.escape(tag)}>',
                s, re.DOTALL
            )
            return (m.group(1) if m else "").strip()

        episodes = []
        for raw in raw_items[:20]:
            title     = _rss_field(raw, "title")
            enc_m     = re.search(r'<enclosure[^>]+url="([^"]+)"', raw)
            audio_url = enc_m.group(1) if enc_m else ""
            pub_date  = _rss_field(raw, "pubDate")
            episodes.append({"title": title, "audio_url": audio_url, "pub_date": pub_date})

        if not episodes:
            return None, "RSS 解析成功但未找到节目"

        # 返回节目列表供用户选择
        ep_list = "\n".join(
            f"  {i+1}. {ep['title']} ({ep['pub_date'][:16] if ep['pub_date'] else ''})"
            for i, ep in enumerate(episodes[:10])
        )
        return None, (
            f"RSS 订阅解析成功，找到 {len(episodes)} 期节目（最新 10 期）：\n\n"
            f"{ep_list}\n\n"
            "请告诉我你想转写哪一期（序号或标题），或提供具体一期的音频直链。"
        )
    except Exception as e:
        return None, f"RSS 解析失败：{e}"


# ───────────────────── yt-dlp 通用提取 ─────────────────────

def fetch_via_ytdlp(url: str, groq_key: str = None, funasr_key: str = None,
                    oss_cfg: dict = None, extra_meta: dict = None,
                    extra_proxy: str = None):
    ytdlp = _find_ytdlp()
    if not ytdlp:
        return None, "yt-dlp 未安装，运行：pip install yt-dlp"

    with tempfile.TemporaryDirectory() as tmpdir:
        # 获取元数据
        try:
            r = subprocess.run(
                [ytdlp, "--dump-json", "--no-download", url],
                capture_output=True, text=True, timeout=30
            )
            info = json.loads(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else {}
        except Exception:
            info = {}

        title    = info.get("title", url)
        duration = info.get("duration", 0)
        meta = extra_meta or {
            "title": title, "source": info.get("extractor", "generic"),
            "url": url, "author": info.get("uploader", ""), "duration": duration,
        }

        # 尝试下载字幕
        try:
            subprocess.run(
                [ytdlp,
                 "--write-sub", "--write-auto-sub",
                 "--sub-lang", "zh,zh-Hans,zh-Hant,zh-CN,zh-TW,en",
                 "--sub-format", "json3/srv3/vtt/best",
                 "--skip-download",
                 "-o", os.path.join(tmpdir, "sub"),
                 url],
                capture_output=True, text=True, timeout=30
            )
        except Exception:
            pass

        for fname in os.listdir(tmpdir):
            fpath = os.path.join(tmpdir, fname)
            if fname.endswith((".vtt", ".json3", ".srv3", ".srt")):
                segs = _parse_subtitle_file(fpath)
                if segs:
                    meta["method"] = f"yt-dlp ({fname.rsplit('.',1)[-1]})"
                    return {"segments": segs, "meta": meta}, None

        # 无字幕 → 转写
        audio_url = info.get("url", "")

        # FunASR 优先（音频直链可直接提交，无需 OSS）
        if funasr_key and audio_url:
            result, err = _funasr_transcribe_url(audio_url, funasr_key, meta)
            if result:
                return result, None

        # Groq 备选
        if groq_key and audio_url:
            result, err = _groq_transcribe_url(audio_url, groq_key, meta)
            if result:
                return result, None

    return None, None


def _groq_via_ytdlp(url: str, groq_key: str, meta: dict):
    """用 yt-dlp 下载音频后 Groq 转写"""
    ytdlp = _find_ytdlp()
    if not ytdlp:
        return None, "yt-dlp 未安装"
    with tempfile.TemporaryDirectory() as tmpdir:
        audio_path = os.path.join(tmpdir, "audio.%(ext)s")
        r = subprocess.run(
            [ytdlp, "--format", "bestaudio", "--extract-audio",
             "--audio-format", "mp3", "--audio-quality", "5",
             "-o", audio_path, url],
            capture_output=True, text=True, timeout=300
        )
        # 找输出文件
        for f in os.listdir(tmpdir):
            if f.startswith("audio."):
                return _groq_transcribe_file(os.path.join(tmpdir, f), groq_key, meta)
    return None, "音频下载失败"


def _find_ytdlp() -> str:
    candidates = [
        os.path.expanduser("~/.local/bin/yt-dlp"),
        "/usr/local/bin/yt-dlp",
        "/usr/bin/yt-dlp",
    ]
    for p in candidates:
        if os.path.isfile(p):
            return p
    try:
        r = subprocess.run(["which", "yt-dlp"], capture_output=True, text=True)
        if r.returncode == 0:
            return r.stdout.strip()
    except Exception:
        pass
    return ""


# ───────────────────── 字幕文件解析 ─────────────────────

def _parse_subtitle_file(path: str) -> list:
    ext = path.rsplit(".", 1)[-1].lower()
    if ext == "json3":
        return _parse_json3(path)
    if ext in ("vtt", "webvtt"):
        return _parse_vtt(path)
    if ext == "srt":
        return _parse_srt(path)
    return []


def _parse_json3(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        data = json.load(f)
    out = []
    for event in data.get("events", []):
        start = event.get("tStartMs", 0) / 1000.0
        text = "".join(s.get("utf8", "") for s in event.get("segs", [])).strip()
        if text and text != "\n":
            out.append({"start": start, "text": text})
    return out


def _vtt_time_to_sec(t: str) -> float:
    parts = t.replace(",", ".").split(":")
    if len(parts) == 3:
        return int(parts[0]) * 3600 + int(parts[1]) * 60 + float(parts[2])
    if len(parts) == 2:
        return int(parts[0]) * 60 + float(parts[1])
    return float(parts[0])


def _parse_vtt(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        content = f.read()
    out = []
    for block in re.split(r"\n{2,}", content):
        lines = block.strip().splitlines()
        time_line = next((l for l in lines if "-->" in l), None)
        if not time_line:
            continue
        start_str = time_line.split("-->")[0].strip()
        try:
            start = _vtt_time_to_sec(start_str)
        except Exception:
            continue
        text_lines = [
            re.sub(r"<[^>]+>", "", l).strip()
            for l in lines
            if "-->" not in l and l.strip() and not l.strip().isdigit()
               and not l.startswith("NOTE") and not l.startswith("WEBVTT")
        ]
        text = " ".join(text_lines).strip()
        if text:
            out.append({"start": start, "text": text})
    return out


def _parse_srt(path: str) -> list:
    with open(path, encoding="utf-8") as f:
        content = f.read()
    out = []
    for block in re.split(r"\n{2,}", content):
        lines = block.strip().splitlines()
        if len(lines) < 3:
            continue
        time_line = next((l for l in lines if "-->" in l), None)
        if not time_line:
            continue
        start_str = time_line.split("-->")[0].strip()
        try:
            start = _vtt_time_to_sec(start_str)
        except Exception:
            continue
        text = " ".join(
            l for l in lines
            if "-->" not in l and l.strip() and not l.strip().isdigit()
        ).strip()
        if text:
            out.append({"start": start, "text": text})
    return out


# ───────────────────── Groq Whisper 转写 ─────────────────────

# ───────────────────── 阿里云 FunASR 转写 ─────────────────────

def _funasr_transcribe_url(public_url: str, api_key: str, meta: dict):
    """调用阿里云百炼 FunASR 异步接口转写（输入必须是公网 URL）"""
    try:
        import dashscope
        from dashscope.audio.asr import Transcription
        from http import HTTPStatus
        import urllib.request as _ureq
    except ImportError:
        return None, "需要安装 dashscope：pip install dashscope"

    dashscope.api_key = api_key
    dashscope.base_http_api_url = "https://dashscope.aliyuncs.com/api/v1"

    print(f"[funasr] 提交转写任务：{public_url[:80]}…", file=sys.stderr)
    task_resp = Transcription.async_call(
        model="fun-asr",
        file_urls=[public_url],
        language_hints=["zh", "en"],
        diarization_enabled=True,
    )
    task_id = task_resp.output.task_id
    print(f"[funasr] 任务 ID：{task_id}，等待完成（约 1–5 分钟）…", file=sys.stderr)

    result_resp = Transcription.wait(task=task_id)
    if result_resp.status_code != HTTPStatus.OK:
        return None, f"FunASR 任务失败：{result_resp.output.get('message', '')}"

    results = result_resp.output.get("results", [])
    for item in results:
        if item.get("subtask_status") == "SUCCEEDED":
            trans_url = item["transcription_url"]
            data = json.loads(_ureq.urlopen(trans_url).read().decode())
            segments = _parse_funasr_result(data)
            if segments:
                meta["method"] = "funasr-fun-asr"
                return {"segments": segments, "meta": meta}, None

    return None, "FunASR 转写结果为空"


def _funasr_transcribe_file(local_path: str, api_key: str,
                             oss_cfg: dict, meta: dict):
    """本地文件 → OSS → FunASR（需要 OSS 配置）"""
    # 上传到 OSS 拿公网 URL
    public_url = _oss_upload(local_path, oss_cfg)
    if not public_url:
        return None, "OSS 上传失败，无法获取公网 URL"
    return _funasr_transcribe_url(public_url, api_key, meta)


def _oss_upload(local_path: str, oss_cfg: dict) -> str:
    """上传到 OSS，返回预签名 URL（有效期 2 小时）"""
    try:
        import oss2
    except ImportError:
        print("[error] 需要安装 oss2：pip install oss2", file=sys.stderr)
        return ""

    auth = oss2.Auth(oss_cfg["access_key_id"], oss_cfg["access_key_secret"])
    bucket = oss2.Bucket(auth, oss_cfg["endpoint"], oss_cfg["bucket_name"])

    prefix = oss_cfg.get("folder_prefix", "interview-digest/")
    object_name = prefix + Path(local_path).name

    print(f"[oss] 上传 {Path(local_path).name}…", file=sys.stderr)
    bucket.put_object_from_file(object_name, local_path)
    url = bucket.sign_url("GET", object_name, 7200, slash_safe=True)
    print(f"[oss] 上传完成，预签名 URL 有效期 2 小时", file=sys.stderr)
    return url


def _parse_funasr_result(data: dict) -> list:
    """解析 FunASR 返回的 transcripts 结构"""
    transcripts = data.get("transcripts", [])
    if not transcripts:
        return []
    sentences = transcripts[0].get("sentences", [])
    if sentences:
        segs = []
        for s in sentences:
            start_ms = s.get("begin_time", 0)
            text = s.get("text", "").strip()
            speaker = s.get("speaker_id")
            if text:
                entry = {"start": start_ms / 1000.0, "text": text}
                if speaker is not None:
                    entry["speaker"] = f"Speaker {speaker}"
                segs.append(entry)
        return segs
    # fallback：整段文本
    text = transcripts[0].get("transcript", "").strip()
    return [{"start": 0.0, "text": text}] if text else []


def _groq_transcribe_url(audio_url: str, api_key: str, meta: dict):
    """下载音频 URL 到临时文件，再用 Groq 转写"""
    with tempfile.TemporaryDirectory() as tmpdir:
        audio_path = os.path.join(tmpdir, "audio.mp3")
        try:
            # 先用 yt-dlp 下（格式最好），否则直接 HTTP 下载
            ytdlp = _find_ytdlp()
            downloaded = False
            if ytdlp and not audio_url.endswith(".mp3"):
                r = subprocess.run(
                    [ytdlp, "--format", "bestaudio", "--extract-audio",
                     "--audio-format", "mp3", "--audio-quality", "5",
                     "-o", audio_path, audio_url],
                    capture_output=True, timeout=300
                )
                if os.path.exists(audio_path):
                    downloaded = True

            if not downloaded:
                req = urllib.request.Request(
                    audio_url,
                    headers={"User-Agent": "Mozilla/5.0",
                             "Referer": meta.get("url", "")}
                )
                with urllib.request.urlopen(req, timeout=60) as r:
                    with open(audio_path, "wb") as f:
                        f.write(r.read())
                downloaded = True
        except Exception as e:
            return None, f"音频下载失败：{e}"

        if not os.path.exists(audio_path):
            return None, "音频下载失败"

        return _groq_transcribe_file(audio_path, api_key, meta)


def _groq_transcribe_file(audio_path: str, api_key: str, meta: dict):
    """调用 Groq Whisper API 转写本地音频文件（自动分片处理 >25MB）"""
    MAX_BYTES = 24 * 1024 * 1024  # 24MB

    file_size = os.path.getsize(audio_path)
    segments_all = []

    if file_size <= MAX_BYTES:
        segs = _groq_call(audio_path, api_key, offset_sec=0)
        if segs is None:
            return None, "Groq 转写失败，请检查 API Key 是否有效"
        segments_all = segs
    else:
        # 分片：每片约 20 分钟（大约 20MB）
        chunk_sec = 1200
        total_sec = meta.get("duration", 0) or int(file_size / (128 * 1024 / 8))
        offset = 0
        chunk_idx = 0
        with tempfile.TemporaryDirectory() as tmpdir:
            while offset < total_sec:
                chunk_path = os.path.join(tmpdir, f"chunk_{chunk_idx}.mp3")
                r = subprocess.run(
                    ["ffmpeg", "-i", audio_path,
                     "-ss", str(offset), "-t", str(chunk_sec),
                     "-c", "copy", chunk_path, "-y"],
                    capture_output=True, timeout=60
                )
                if not os.path.exists(chunk_path) or os.path.getsize(chunk_path) < 1000:
                    break
                segs = _groq_call(chunk_path, api_key, offset_sec=offset)
                if segs:
                    segments_all.extend(segs)
                offset += chunk_sec
                chunk_idx += 1

    if not segments_all:
        return None, "Groq 转写返回空结果"

    meta["method"] = "groq-whisper-large-v3"
    return {"segments": segments_all, "meta": meta}, None


def _groq_call(audio_path: str, api_key: str, offset_sec: float = 0):
    """单次 Groq API 调用"""
    boundary = "----Boundary" + hashlib.md5(str(time.time()).encode()).hexdigest()[:12]
    with open(audio_path, "rb") as f:
        audio_data = f.read()
    body = (
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="model"\r\n\r\n'
        f"whisper-large-v3\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="response_format"\r\n\r\n'
        f"verbose_json\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="timestamp_granularities[]"\r\n\r\n'
        f"segment\r\n"
        f"--{boundary}\r\n"
        f'Content-Disposition: form-data; name="file"; filename="audio.mp3"\r\n'
        f"Content-Type: audio/mpeg\r\n\r\n"
    ).encode() + audio_data + f"\r\n--{boundary}--\r\n".encode()

    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/audio/transcriptions",
        data=body,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": f"multipart/form-data; boundary={boundary}",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            result = json.loads(r.read().decode())
        segs = result.get("segments", [])
        if segs:
            return [
                {"start": s.get("start", 0) + offset_sec,
                 "text": s.get("text", "").strip()}
                for s in segs if s.get("text", "").strip()
            ]
        # fallback: 无时间戳段
        text = result.get("text", "").strip()
        if text:
            return [{"start": offset_sec, "text": text}]
        return []
    except Exception as e:
        print(f"[groq error] {e}", file=sys.stderr)
        return None


# ───────────────────── 输出格式化 ─────────────────────

def _fmt_time(secs: float) -> str:
    secs = int(secs)
    h, rem = divmod(secs, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


def segments_to_plain(segments: list) -> str:
    """合并为自然段落（按停顿分段）"""
    if not segments:
        return ""
    paras = []
    buf = []
    prev_end = 0.0
    for seg in segments:
        start = float(seg.get("start", 0))
        text = seg.get("text", "").strip()
        if not text:
            continue
        # 停顿 > 2 秒 → 新段落
        if buf and (start - prev_end) > 2.0:
            paras.append(" ".join(buf))
            buf = []
        buf.append(text)
        prev_end = start + max(len(text) * 0.15, 2.0)  # 估算结束时间
    if buf:
        paras.append(" ".join(buf))
    return "\n\n".join(paras)


def segments_to_timestamped(segments: list) -> str:
    """每段带时间戳"""
    return "\n".join(
        f"[{_fmt_time(seg['start'])}] {seg['text'].strip()}"
        for seg in segments if seg.get("text", "").strip()
    )


# ───────────────────── 主流程 ─────────────────────

def process_url(url: str, out_dir: str,
                groq_key: str = None, funasr_key: str = None,
                oss_cfg: dict = None, bili_sessdata: str = None,
                youtube_proxy: str = None) -> dict:
    uid = url_to_id(url)
    platform = detect_platform(url)
    print(f"[info] {platform}: {url}", file=sys.stderr)

    # 路由
    if platform == "youtube":
        result, err = fetch_youtube(url, proxy=youtube_proxy, groq_key=groq_key)
    elif platform == "bilibili":
        result, err = fetch_bilibili(url, sessdata=bili_sessdata,
                                     groq_key=groq_key, funasr_key=funasr_key,
                                     oss_cfg=oss_cfg)
    elif platform == "apple_podcasts":
        result, err = fetch_apple_podcasts(url, groq_key=groq_key,
                                           funasr_key=funasr_key, oss_cfg=oss_cfg)
    elif platform == "spotify":
        result, err = fetch_spotify(url, groq_key=groq_key,
                                    funasr_key=funasr_key, oss_cfg=oss_cfg)
    elif platform == "xiaoyuzhou":
        result, err = fetch_xiaoyuzhou(url, groq_key=groq_key,
                                       funasr_key=funasr_key, oss_cfg=oss_cfg)
    else:
        result, err = fetch_via_ytdlp(url, groq_key=groq_key,
                                       funasr_key=funasr_key, oss_cfg=oss_cfg)
        if not result and not err:
            result, err = fetch_rss_or_audio(url, groq_key=groq_key)

    if not result:
        return {
            "url": url, "id": uid, "platform": platform,
            "status": "failed",
            "error": err or "未知错误",
        }

    # 写文件
    os.makedirs(out_dir, exist_ok=True)
    segs = result["segments"]
    meta = result["meta"]
    meta["id"] = uid

    plain      = segments_to_plain(segs)
    timestamped = segments_to_timestamped(segs)

    def _write(name, content):
        path = os.path.join(out_dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)
        return name

    files = {
        "transcript":  _write(f"{uid}_transcript.txt",  plain),
        "timestamped": _write(f"{uid}_timestamped.txt", timestamped),
        "metadata":    _write(f"{uid}_metadata.json",
                              json.dumps(meta, ensure_ascii=False, indent=2)),
    }

    return {
        "url": url, "id": uid, "platform": platform,
        "status": "ok",
        "title": meta.get("title", ""),
        "method": meta.get("method", ""),
        "segments": len(segs),
        "chars": len(plain),
        "duration": meta.get("duration", 0),
        "files": files,
    }


def main():
    p = argparse.ArgumentParser(
        description="Interview Digest — 字幕/转录提取工具",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    p.add_argument("url", nargs="?", help="要处理的 URL")
    p.add_argument("--batch", metavar="FILE", help="批量处理：每行一个 URL 的文件")
    p.add_argument("--out", default="./transcripts", metavar="DIR", help="输出目录")
    p.add_argument("--funasr-key",    default=os.environ.get("FUNASR_API_KEY"),
                   help="阿里云 DashScope API Key（用于 FunASR 音频转写，推荐中文内容）")
    p.add_argument("--groq-key",      default=os.environ.get("GROQ_API_KEY"),
                   help="Groq API Key（用于 Whisper 音频转写）")
    p.add_argument("--bili-sessdata", default=os.environ.get("BILI_SESSDATA"),
                   help="Bilibili SESSDATA Cookie（用于获取 AI 字幕）")
    p.add_argument("--youtube-proxy", default=os.environ.get("YOUTUBE_PROXY"),
                   help="YouTube 专用代理（http://host:port）")
    p.add_argument("--oss-config",    default=None,
                   help="OSS 配置文件路径（JSON，含 access_key_id/secret/endpoint/bucket_name）")
    args = p.parse_args()

    # ── 读取 user_config.json（优先级：命令行参数 > 环境变量 > user_config.json）──
    user_cfg = {}
    skill_dir = Path(__file__).parent.parent  # interview-digest/
    user_cfg_path = skill_dir / "user_config.json"
    if user_cfg_path.exists():
        try:
            with open(user_cfg_path, encoding="utf-8") as f:
                user_cfg = json.load(f)
        except Exception:
            pass

    def _cfg(key, arg_val):
        """命令行 > 环境变量 > user_config.json，空字符串视为未配置"""
        if arg_val:
            return arg_val
        v = user_cfg.get(key, "")
        return v if v else None

    funasr_key    = _cfg("funasr_api_key", args.funasr_key)
    groq_key      = _cfg("groq_key",       args.groq_key)
    bili_sessdata = _cfg("bili_sessdata",  args.bili_sessdata)
    youtube_proxy = _cfg("youtube_proxy",  args.youtube_proxy)

    # ── 读取 OSS 配置 ──────────────────────────────────────────────────────────
    oss_cfg = None
    oss_cfg_path = args.oss_config or os.environ.get("OSS_CONFIG_PATH")

    # 优先从 interview-digest/user_config.json 的 oss 字段读取
    if not oss_cfg_path:
        oss_raw = user_cfg.get("oss", {})
        if oss_raw.get("access_key_id") and not oss_raw["access_key_id"].startswith("YOUR_"):
            oss_cfg = oss_raw

    # 兜底：复用 transcript-writer-v2 的 user_config.json（如果已配置）
    if not oss_cfg and not oss_cfg_path:
        fallback = Path(__file__).parent.parent.parent / "transcript-writer-v2" / "user_config.json"
        if fallback.exists():
            oss_cfg_path = str(fallback)
    if not oss_cfg and oss_cfg_path and Path(oss_cfg_path).exists():
        try:
            with open(oss_cfg_path, encoding="utf-8") as f:
                cfg_data = json.load(f)
            oss_raw = cfg_data.get("oss", cfg_data)
            if oss_raw.get("access_key_id") and not str(oss_raw["access_key_id"]).startswith("YOUR_"):
                oss_cfg = oss_raw
        except Exception:
            pass

    urls = []
    if args.url:
        urls.append(args.url)
    if args.batch:
        with open(args.batch, encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#"):
                    urls.append(line)

    if not urls:
        p.print_help()
        sys.exit(1)

    results = []
    for url in urls:
        r = process_url(
            url, args.out,
            groq_key=groq_key,
            funasr_key=funasr_key,
            oss_cfg=oss_cfg,
            bili_sessdata=bili_sessdata,
            youtube_proxy=youtube_proxy,
        )
        results.append(r)

    print(json.dumps(results, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
