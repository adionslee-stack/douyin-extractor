"""
抖音文案提取工具 - 后端服务 v6
核心功能：SSR页面解析 + 视频下载 + SenseVoice AI 语音识别(口播文案)
"""
import re
import json
import os
import hashlib
import random
import copy
import tempfile
import subprocess
import time
from datetime import datetime
from urllib.parse import urljoin, parse_qs, urlparse
from flask import Flask, request, jsonify, render_template
import requests

app = Flask(__name__)

DATA_DIR = os.path.join(os.path.dirname(__file__), "data")
TEMP_DIR = os.path.join(DATA_DIR, "temp")
HISTORY_FILE = os.path.join(DATA_DIR, "history.json")
MAX_HISTORY = 50

os.makedirs(DATA_DIR, exist_ok=True)
os.makedirs(TEMP_DIR, exist_ok=True)

UA_POOL = [
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.5 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_4_1 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.4.1 Mobile/15E148 Safari/604.1",
    "Mozilla/5.0 (Linux; Android 14; Pixel 8 Pro) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.6422.165 Mobile Safari/537.36",
    "Mozilla/5.0 (Linux; Android 14; SM-S9280) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.6422.165 Mobile Safari/537.36",
]

# ======== SiliconFlow SenseVoiceSmall API ========
SILICONFLOW_API_KEY = os.environ.get(
    "SILICONFLOW_API_KEY",
    "sk-ehznwmgtzzmfzirfdiuzuktzozalajiqvvltuibincbaoler"
)
SILICONFLOW_TRANSCRIBE_URL = "https://api.siliconflow.cn/v1/audio/transcriptions"
SILICONFLOW_CHAT_URL = "https://api.siliconflow.cn/v1/chat/completions"
QWEN_MODEL = "Qwen/Qwen2.5-7B-Instruct"

def get_ffmpeg():
    """获取 ffmpeg 可执行文件路径，优先使用系统安装的 ffmpeg"""
    # 优先尝试系统 ffmpeg（Docker 部署时使用）
    try:
        result = subprocess.run(["ffmpeg", "-version"], capture_output=True, text=True, timeout=5)
        if result.returncode == 0:
            return "ffmpeg"
    except Exception:
        pass
    # 回退到 imageio-ffmpeg 自带的 ffmpeg
    import imageio_ffmpeg
    return imageio_ffmpeg.get_ffmpeg_exe()


# ======== 辅助函数 ========

def get_headers(referer=None):
    return {
        "User-Agent": random.choice(UA_POOL),
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Accept-Encoding": "gzip, deflate",
        "Cache-Control": "no-cache",
        "Sec-Fetch-Dest": "document",
        "Sec-Fetch-Mode": "navigate",
        "Sec-Fetch-Site": "none" if not referer else "cross-site",
        "Upgrade-Insecure-Requests": "1",
        **({"Referer": referer} if referer else {}),
    }


def load_history():
    if not os.path.exists(HISTORY_FILE):
        return []
    try:
        with open(HISTORY_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return []


def save_history(history):
    with open(HISTORY_FILE, "w", encoding="utf-8") as f:
        json.dump(history, f, ensure_ascii=False, indent=2)


# ======== URL处理 ========

def clean_url(raw):
    raw = raw.strip()
    urls = re.findall(r"https?://[^\s\u4e00-\u9fff\uff0c\u3002\uff01\uff1f\u3001\uff1b\uff1a\u201c\u201d\u2018\u2019\uff08\uff09\u3010\u3011\u300a\u300b\u2026]+", raw)
    if urls:
        url = urls[0].rstrip("，。！？、；：")
        if "douyin.com" in url or "iesdouyin.com" in url:
            return url
    if "douyin.com" in raw or "iesdouyin.com" in raw:
        m = re.search(r"(https?://[^\s]+)", raw.replace("\u200b", ""))
        if m:
            return m.group(1)
    return None


def extract_video_id(url):
    patterns = [
        r"/video/(\d+)",
        r"/note/(\d+)",
        r"/share/video/(\d+)",
        r"/share/note/(\d+)",
    ]
    for p in patterns:
        m = re.search(p, url)
        if m:
            return m.group(1)
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)
    if "modal_id" in qs:
        return qs["modal_id"][0]
    m = re.search(r"/video/(\d+)[/?#&]", url)
    if m:
        return m.group(1)
    return None


# ======== 文本清洗 ========

def strip_hashtags(text):
    if not text:
        return text
    text = re.sub(r'[#\uff03][^\s#\uff03]+', '', text)
    text = re.sub(r'\s+', ' ', text).strip()
    return text


def extract_core_message(text):
    """从描述中提取核心文案（去掉标签后的精炼版本）"""
    if not text:
        return text
    clean = strip_hashtags(text)
    clean = re.sub(r'[@\uff20]\S+', '', clean)
    clean = re.sub(r'\s+', ' ', clean).strip()
    clean = re.sub(r'(?:点击|戳|链接|下单|购买|咨询).*$', '', clean, flags=re.IGNORECASE)
    return clean


# ======== 视频下载 & SenseVoice 识别 ========

def get_video_download_url(item):
    """从 item 数据中提取视频下载URL"""
    video = item.get("video", {})
    if not video:
        return None

    # 优先无水印地址
    for key in ["download_addr", "download_addr_h264", "play_addr", "play_addr_h264"]:
        addr = video.get(key, {}) or {}
        url_list = addr.get("url_list", [])
        if url_list:
            return url_list[0]

    # 尝试通过 uri 拼接
    for key in ["download_addr", "play_addr"]:
        addr = video.get(key, {}) or {}
        uri = addr.get("uri", "")
        url_list = addr.get("url_list", [])
        if uri:
            if url_list:
                return url_list[0]
            # 尝试拼接
            base = "https://www.douyin.com/aweme/v1/play/"
            return base + "?" + uri if "?" in uri else base + "?" + uri

    return None


def download_video(url, output_path):
    """下载视频到本地临时文件"""
    headers = {
        "User-Agent": random.choice(UA_POOL),
        "Referer": "https://www.douyin.com/",
        "Accept": "*/*",
    }
    resp = requests.get(url, headers=headers, stream=True, timeout=120)
    resp.raise_for_status()

    total_size = int(resp.headers.get("content-length", 0))
    downloaded = 0
    with open(output_path, "wb") as f:
        for chunk in resp.iter_content(chunk_size=65536):
            if chunk:
                f.write(chunk)
                downloaded += len(chunk)

    # 验证下载完整
    file_size = os.path.getsize(output_path)
    if file_size < 1024:
        raise Exception(f"下载的视频文件过小 ({file_size} bytes)，可能链接已失效")

    return output_path


# ---- 智能段落切分（供口播文案和相似口播共用） ----

def _smart_split(text):
    """智能分段：句号/感叹号/问号 > 逗号语义分组 > 关键词切分 > 长度切分"""
    if not text or len(text) <= 30:
        return [text]

    # ---- 策略A：按句末标点（。！？）分段 ----
    if any(c in text for c in '。！？'):
        parts = re.findall(r'[^。！？]+[。！？]', text)
        remaining = re.sub(r'[^。！？]+[。！？]', '', text)
        result = [p.strip() for p in parts if p.strip()]
        if remaining.strip():
            result.append(remaining.strip())

        # 如果分段太少（≤2段）且文本很长（>60字），进一步按逗号细分
        if len(result) <= 2 and len(text) > 60:
            comma_count = text.count('，') + text.count(',')
            if comma_count >= 2:
                # 按逗号进一步切分，但合并短句保持语义完整
                refined = []
                for para in result:
                    sub_parts = _split_by_commas(para)
                    refined.extend(sub_parts)
                if len(refined) > len(result):
                    result = refined

        return result

    # ---- 策略B：无句末标点但有逗号，按逗号语义分组 ----
    comma_count = text.count('，') + text.count(',')
    if comma_count >= 2:
        return _split_by_commas(text)

    # ---- 策略C：无标点，按语义切换关键词分段 ----
    semantic_patterns = [
        r'(?:这双|这款|这双鞋|这款鞋|这个|这一双)',
        r'(?:鞋面|鞋底|鞋身|材质|面料|做工|透气|网眼|出汗|干爽|不粘|不闷)',
        r'(?:脚感|软弹|柔软|弹性|踩屎感|Q弹|轻盈|轻便|包裹|支撑|缓震|回弹)',
        r'(?:走路|跑步|运动|站久|走久|久站|久走|穿一天|走一天|日常|通勤|逛街|爬山)',
        r'(?:而且|还有|更关键的是|最重要的是|最关键的是|核心|说白了|就是|其实|说实话|讲真)',
        r'(?:你要是|如果|假如|只要|不信|不服|不吹|不黑|保证|承诺|我发誓)',
        r'(?:价格|才|块钱|元|贵|便宜|划算|值得|性价比|清仓|福利|活动|限量|现货|抢)',
        r'(?:舒服|舒适|爽|根本|完全|不想脱|脱不下来|闭眼|直接|必须|一定|真的|太[舒服爽了])',
    ]

    positions = []
    for pat in semantic_patterns:
        for m in re.finditer(pat, text):
            pos = m.start()
            if pos > 15:
                positions.append(pos)

    positions = sorted(set(positions))
    filtered = []
    last = -12
    for pos in positions:
        if pos - last >= 12:
            filtered.append(pos)
            last = pos

    if len(filtered) >= 2:
        segs = []
        start = 0
        for pos in filtered:
            segs.append(text[start:pos])
            start = pos
        segs.append(text[start:])
        merged = []
        for s in segs:
            s = s.strip()
            if not s:
                continue
            if merged and len(s) < 10:
                merged[-1] += s
            else:
                merged.append(s)
        return merged

    # ---- 策略D：兜底，按长度切分 ----
    segs = []
    remaining = text
    while len(remaining) > 40:
        cut = 40
        for i in range(40, 20, -1):
            if i < len(remaining) and remaining[i] in '的了呢吧':
                cut = i + 1
                break
        segs.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        segs.append(remaining)
    return segs


def _split_by_commas(text):
    """按逗号切分，以 2-3 个短句为一组形成自然阅读段落（≈20-45字）"""
    if not text:
        return []

    # 先清理结尾多余标点
    text = re.sub(r'[。！？,，]+$', '', text).strip()

    fragments = re.split(r'[，,]', text)
    fragments = [f.strip() for f in fragments if f.strip()]

    if len(fragments) <= 2:
        return [text + '。']

    # 按 2-3 个逗号片段分一组，确保每组 15-45 字，读起来自然
    paragraphs = []
    buf = []
    buf_len = 0

    for frag in fragments:
        flen = len(frag)
        # 如果已有 2 个片段且累积达到 20 字，形成段落
        # 或者已有 3 个片段，强制形成段落
        if buf and ((len(buf) >= 2 and buf_len >= 20) or len(buf) >= 3):
            paragraphs.append('，'.join(buf) + '。')
            buf = []
            buf_len = 0
        buf.append(frag)
        buf_len += flen

    if buf:
        paragraphs.append('，'.join(buf) + '。')

    return paragraphs


# ======== SenseVoiceSmall 语音识别（SiliconFlow API）========

def transcribe_audio(video_path):
    """从视频提取音频，通过 SiliconFlow SenseVoiceSmall API 语音识别，结果按标点智能分段"""
    ffmpeg_exe = get_ffmpeg()
    audio_wav = video_path + ".wav"

    # Step 1: 提取音频（16kHz 单声道 wav）
    result = subprocess.run(
        [ffmpeg_exe, "-i", video_path, "-vn", "-acodec", "pcm_s16le",
         "-ar", "16000", "-ac", "1", audio_wav, "-y"],
        capture_output=True, text=True, timeout=120,
    )

    if not os.path.exists(audio_wav) or os.path.getsize(audio_wav) == 0:
        err_msg = result.stderr[-300:] if result.stderr else "未知错误"
        raise Exception(f"音频提取失败: {err_msg}")

    try:
        # Step 2: 调用 SiliconFlow SenseVoiceSmall API
        # SenseVoiceSmall 专为中文口语优化，自带标点，准确率高
        headers = {
            "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
        }

        # 读取音频文件大小用于日志
        audio_size = os.path.getsize(audio_wav)

        with open(audio_wav, "rb") as f:
            files = {
                "file": ("audio.wav", f, "audio/wav"),
                "model": (None, "FunAudioLLM/SenseVoiceSmall"),
            }
            resp = requests.post(
                SILICONFLOW_TRANSCRIBE_URL,
                headers=headers,
                files=files,
                timeout=120,
            )

        if resp.status_code != 200:
            error_detail = resp.text[:500]
            print(f"[SenseVoice] API error {resp.status_code}: {error_detail}")
            raise Exception(f"语音识别 API 调用失败 ({resp.status_code})")

        data = resp.json()
        raw_text = data.get("text", "").strip()

        if not raw_text:
            raise Exception("SenseVoice 未识别到语音内容，视频可能静音或为纯音乐")

        # Step 3: 清洗识别文本
        # SenseVoiceSmall 可能因音频噪音产生 emoji/特殊符号，清理掉
        raw_text = re.sub(r'[\U0001F000-\U0001FFFF]', '', raw_text)  # 移除 emoji
        raw_text = re.sub(r'[\u2600-\u27BF]', '', raw_text)          # 杂项符号
        raw_text = re.sub(r'\s+', '', raw_text)                       # 移除空格
        # 移除末尾多余的"抖音。"等平台水印识别
        raw_text = re.sub(r'[抖微快][音信手][。，]?$', '', raw_text)
        raw_text = raw_text.strip()

        if not raw_text:
            raise Exception("SenseVoice 未识别到语音内容")

        print(f"[SenseVoice] 清洗后文本 ({len(raw_text)}字): {raw_text[:120]}...")

        # Step 3: 智能分段
        # SenseVoiceSmall 输出自带标点（。！？），直接用标点分段
        paragraphs = _smart_split(raw_text)
        if not paragraphs:
            paragraphs = [raw_text]

        # 合并过短段落（< 8字）
        merged = []
        for p in paragraphs:
            if merged and len(p) < 8:
                merged[-1] += p
            else:
                merged.append(p)
        paragraphs = merged

        # 段落之间用两个换行分隔
        transcript = "\n\n".join(paragraphs)

        # 最终清洗
        transcript = re.sub(r'[。！？]{2,}', '。', transcript)  # 合并重复标点
        transcript = transcript.strip()

        if not transcript:
            raise Exception("SenseVoice 未识别到语音内容")

        return transcript

    except requests.exceptions.RequestException as e:
        raise Exception(f"SenseVoice API 网络请求失败: {str(e)}")

    finally:
        # 清理音频文件
        try:
            os.remove(audio_wav)
        except Exception:
            pass


# ======== SSR页面提取 ========

def fetch_ssr_page(video_id):
    session = requests.Session()
    ssr_url = f"https://www.iesdouyin.com/share/video/{video_id}/"

    try:
        resp = session.get(ssr_url, headers=get_headers(), allow_redirects=True, timeout=15)
        if resp.status_code == 200:
            return resp.text, resp.url
    except requests.RequestException:
        pass

    try:
        resp = session.get(
            f"https://www.douyin.com/video/{video_id}",
            headers=get_headers(referer="https://www.douyin.com/"),
            allow_redirects=True,
            timeout=15,
        )
        if resp.status_code == 200:
            return resp.text, resp.url
    except requests.RequestException:
        pass

    return None, None


def extract_json_from_html(html):
    result = {}

    m = re.search(r"window\._ROUTER_DATA\s*=\s*(.+?)\s*</script>", html, re.DOTALL)
    if m:
        try:
            result["router_data"] = json.loads(m.group(1))
        except json.JSONDecodeError:
            pass

    m = re.search(r"window\._SSR_DATA\s*=\s*(.+?)\s*</script>", html, re.DOTALL)
    if m:
        try:
            result["ssr_data"] = json.loads(m.group(1))
        except json.JSONDecodeError:
            pass

    m = re.search(r'<script[^>]*id="RENDER_DATA"[^>]*type="application/json"[^>]*>(.*?)</script>', html, re.DOTALL)
    if m:
        try:
            from urllib.parse import unquote
            result["render_data"] = json.loads(unquote(m.group(1)))
        except Exception:
            pass

    return result


def parse_video_from_router_data(router_data):
    """从 _ROUTER_DATA 解析视频信息，同时提取视频下载URL"""
    result = {}
    loader = router_data.get("loaderData", {})
    video_page = loader.get("video_(id)/page", {})
    if not video_page:
        video_page = loader.get("video_(id)\\u002Fpage", {})

    video_info_res = video_page.get("videoInfoRes", {})
    if not video_info_res:
        return result

    status = video_info_res.get("status_code")
    if status not in (0, None) or not video_info_res.get("item_list"):
        return result

    items = video_info_res.get("item_list", [])
    if not items:
        return result

    item = items[0]
    author = item.get("author", {})
    stats = item.get("statistics", {})

    # --- 基础信息 ---
    result["video_id"] = str(item.get("aweme_id", ""))
    raw_desc = item.get("desc", "")

    # 视频标题 = 去标签的纯文案
    result["title"] = extract_core_message(raw_desc) or raw_desc

    # 视频简介/描述 = 完整的描述文案（去标签）
    clean_desc = strip_hashtags(raw_desc)
    result["description"] = clean_desc if clean_desc else raw_desc

    result["author"] = author.get("nickname", "") or author.get("unique_id", "")
    result["author_avatar"] = (author.get("avatar_thumb", {}) or {}).get("url_list", [""])[0] or ""
    result["author_id"] = author.get("unique_id", "") or author.get("short_id", "")
    result["author_signature"] = author.get("signature", "") or ""

    # --- 发布时间 ---
    create_time = item.get("create_time", 0)
    if create_time:
        try:
            result["publish_time"] = datetime.fromtimestamp(create_time).strftime("%Y-%m-%d %H:%M")
        except (OSError, ValueError):
            pass

    # --- 互动数据（不含播放量） ---
    result["digg_count"] = stats.get("digg_count", 0) or 0
    result["comment_count"] = stats.get("comment_count", 0) or 0
    result["share_count"] = stats.get("share_count", 0) or 0
    result["collect_count"] = stats.get("collect_count", 0) or 0

    # --- 视频信息 ---
    video_info = item.get("video", {})
    result["duration"] = video_info.get("duration", 0) or 0
    result["cover_url"] = (video_info.get("cover", {}) or {}).get("url_list", [""])[0] or ""

    # --- 视频下载URL（供SenseVoice使用） ---
    result["_video_download_url"] = get_video_download_url(item)

    # --- 话题标签 ---
    text_extra = item.get("text_extra", [])
    hashtags = []
    for te in text_extra:
        if isinstance(te, dict):
            tag = te.get("hashtag_name", "")
            if tag:
                hashtags.append(tag)
    result["hashtags"] = hashtags

    # --- 原始描述 ---
    result["raw_desc"] = raw_desc

    return result


def parse_video_from_ssr_data(ssr_data):
    result = {}
    data_section = ssr_data.get("data", {}) or ssr_data

    def _search(obj):
        nonlocal result
        if isinstance(obj, dict):
            if obj.get("aweme_id") and obj.get("desc"):
                raw_desc = obj.get("desc", "")
                result["video_id"] = str(obj["aweme_id"])
                result["title"] = extract_core_message(raw_desc) or raw_desc
                result["description"] = strip_hashtags(raw_desc) or raw_desc
                result["raw_desc"] = raw_desc

                # hashtags
                text_extra = obj.get("text_extra", [])
                hashtags = []
                for te in text_extra if isinstance(text_extra, list) else []:
                    if isinstance(te, dict):
                        tag = te.get("hashtag_name", "")
                        if tag:
                            hashtags.append(tag)
                if not hashtags and raw_desc:
                    for m in re.finditer(r'#([^\s#\uff03]+)', raw_desc):
                        hashtags.append(m.group(1))
                result["hashtags"] = hashtags

                author = obj.get("author", {})
                result["author"] = author.get("nickname", "") if isinstance(author, dict) else ""
                result["author_id"] = author.get("unique_id", "") if isinstance(author, dict) else ""
                result["author_signature"] = author.get("signature", "") if isinstance(author, dict) else ""
                stats = obj.get("statistics", {})
                result["digg_count"] = stats.get("digg_count", 0) or 0
                result["comment_count"] = stats.get("comment_count", 0) or 0
                result["share_count"] = stats.get("share_count", 0) or 0
                result["collect_count"] = stats.get("collect_count", 0) or 0
                ct = obj.get("create_time", 0)
                if ct:
                    try:
                        result["publish_time"] = datetime.fromtimestamp(ct).strftime("%Y-%m-%d %H:%M")
                    except Exception:
                        pass
                video_info = obj.get("video", {})
                result["_video_download_url"] = get_video_download_url(obj)
                return
            for v in obj.values():
                _search(v)
        elif isinstance(obj, list):
            for item in obj:
                _search(item)

    _search(data_section)
    return result


def fallback_parse(html, url):
    result = {"video_id": extract_video_id(url) or ""}

    for pattern, field in [
        (r'<meta[^>]*property="og:title"[^>]*content="([^"]*)"', "title"),
        (r'<meta[^>]*name="description"[^>]*content="([^"]*)"', "description"),
    ]:
        m = re.search(pattern, html)
        if m and m.group(1) and not result.get(field):
            result[field] = m.group(1).strip()

    if not result.get("title"):
        m = re.search(r"<title[^>]*>([^<]+)</title>", html)
        if m:
            t = m.group(1).strip()
            if "抖音" not in t:
                result["title"] = t

    patterns = {
        "title": [r'"desc"\s*:\s*"([^"]{3,})"'],
        "author": [r'"nickname"\s*:\s*"([^"]+)"'],
        "video_id": [r'"aweme_id"\s*:\s*"(\d+)"'],
    }
    for field, pats in patterns.items():
        if not result.get(field):
            for p in pats:
                m = re.search(p, html)
                if m:
                    result[field] = m.group(1)
                    break

    m = re.search(r'"create_time"\s*:\s*(\d{10})', html)
    if m:
        try:
            result["publish_time"] = datetime.fromtimestamp(int(m.group(1))).strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass

    raw_desc = result.get("description") or result.get("title", "")
    result["title"] = extract_core_message(raw_desc) or raw_desc
    result["description"] = strip_hashtags(raw_desc) or raw_desc
    result["raw_desc"] = raw_desc
    hashtags = []
    for m in re.finditer(r'#([^\s#\uff03]+)', raw_desc):
        hashtags.append(m.group(1))
    result["hashtags"] = hashtags
    result.setdefault("digg_count", 0)
    result.setdefault("comment_count", 0)
    result.setdefault("share_count", 0)
    result.setdefault("collect_count", 0)

    return result


# ======== 主流程 ========

def process_douyin_link(url, transcribe=False):
    """处理抖音链接，解析数据。transcribe=True 时进行 SenseVoice 语音识别"""
    session = requests.Session()
    final_url = url
    html = ""

    # --- Step 1: 短链接重定向 ---
    if "v.douyin.com" in url:
        try:
            resp = session.get(url, headers=get_headers(), allow_redirects=False, timeout=15)
            redirect_count = 0
            while resp.status_code in (301, 302, 303, 307, 308) and redirect_count < 10:
                loc = resp.headers.get("Location", "")
                if not loc:
                    break
                if loc.startswith("/"):
                    loc = urljoin(resp.url, loc)
                final_url = loc
                redirect_count += 1
                resp = session.get(loc, headers=get_headers(referer=resp.url), allow_redirects=False, timeout=15)
            if resp.status_code == 200:
                final_url = resp.url
                html = resp.text
        except requests.RequestException:
            try:
                resp = session.get(url, headers=get_headers(), allow_redirects=True, timeout=20)
                final_url = resp.url
                html = resp.text
            except requests.RequestException as e:
                return {"error": f"请求链接失败: {str(e)}"}

    # --- Step 2: 提取视频ID ---
    video_id = extract_video_id(final_url)
    if not video_id:
        video_id = extract_video_id(url)

    # --- Step 3: 请求SSR页面 ---
    if video_id and (not html or not any(kw in html for kw in ["_ROUTER_DATA", "_SSR_DATA", "og:title"])):
        html, resolved_ssr_url = fetch_ssr_page(video_id)
        if resolved_ssr_url:
            final_url = resolved_ssr_url

    if not html and "douyin.com/video/" in final_url:
        try:
            resp = session.get(final_url, headers=get_headers(referer="https://www.douyin.com/"), timeout=15)
            html = resp.text
        except requests.RequestException:
            pass

    if not html and video_id:
        html, resolved_ssr_url = fetch_ssr_page(video_id)
        if resolved_ssr_url:
            final_url = resolved_ssr_url

    if not html:
        return {"error": "无法获取页面内容，请检查链接是否有效或稍后重试"}

    # --- Step 4: 解析JSON数据 ---
    json_data = extract_json_from_html(html)
    info = {}
    video_download_url = None

    # 策略1: _ROUTER_DATA
    if "router_data" in json_data:
        info = parse_video_from_router_data(json_data["router_data"])
        video_download_url = info.pop("_video_download_url", None)

        # 检查是否被过滤
        loader = json_data["router_data"].get("loaderData", {})
        vp = loader.get("video_(id)/page", {}) or loader.get("video_(id)\\u002Fpage", {})
        vres = vp.get("videoInfoRes", {})
        filters = vres.get("filter_list", [])
        if filters:
            reason = filters[0].get("filter_reason", "")
            reason_map = {
                "SYSTEM_ITEM_NOT_EXIST": "该视频不存在或已被删除",
                "PRIVATE_USER": "该视频为私密视频，无法查看",
                "USER_RISK": "该账号存在风险，无法查看",
                "CONTENT_RISK": "该内容存在风险，无法查看",
            }
            if reason and not info:
                return {"error": reason_map.get(reason, f"视频不可访问（{reason}）")}

    # 策略2: _SSR_DATA
    if not info and "ssr_data" in json_data:
        info = parse_video_from_ssr_data(json_data["ssr_data"])
        video_download_url = info.pop("_video_download_url", None)

    # 策略3: render_data
    if not info and "render_data" in json_data:
        info = parse_video_from_ssr_data(json_data["render_data"])
        video_download_url = info.pop("_video_download_url", None)

    # 策略4: fallback
    if not info:
        info = fallback_parse(html, final_url)

    # --- Step 5: 补充信息 ---
    info["source_url"] = url
    info["resolved_url"] = final_url
    info["extract_time"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    info.setdefault("title", "")
    info.setdefault("description", "")
    info.setdefault("author", "")
    info.setdefault("author_id", "")
    info.setdefault("author_signature", "")
    info.setdefault("author_avatar", "")
    info.setdefault("publish_time", "")
    info.setdefault("video_id", video_id or "")
    info.setdefault("digg_count", 0)
    info.setdefault("comment_count", 0)
    info.setdefault("share_count", 0)
    info.setdefault("collect_count", 0)
    info.setdefault("duration", 0)
    info.setdefault("hashtags", [])
    info.setdefault("raw_desc", "")
    info.setdefault("cover_url", "")

    if not any([info["title"], info["description"], info["author"]]):
        return {"error": "未能从页面提取到有效信息。该视频可能已删除、私密，或需要登录才能查看。"}

    # --- Step 6: SenseVoice 语音识别（口播文案） ---
    info["transcript"] = ""
    info["transcript_source"] = "none"
    info["transcript_error"] = ""

    if transcribe and video_download_url:
        try:
            # 生成临时文件路径
            tmp_name = f"dy_{video_id or 'unknown'}_{int(time.time())}"
            tmp_video = os.path.join(TEMP_DIR, f"{tmp_name}.mp4")

            print(f"[TRANSCRIBE] 开始下载视频: {video_download_url[:80]}...")
            download_video(video_download_url, tmp_video)
            print(f"[TRANSCRIBE] 视频已下载: {os.path.getsize(tmp_video)} bytes")

            print(f"[TRANSCRIBE] 开始 SenseVoice 语音识别...")
            transcript = transcribe_audio(tmp_video)
            print(f"[TRANSCRIBE] 识别完成: {len(transcript)} chars")

            info["transcript"] = transcript
            info["transcript_source"] = "whisper"

            # 清理临时视频
            try:
                os.remove(tmp_video)
            except Exception:
                pass

        except Exception as e:
            print(f"[TRANSCRIBE] 语音识别失败: {e}")
            info["transcript_error"] = str(e)
            # 回退到描述文案
            info["transcript"] = info.get("description", "") or info.get("title", "")
            info["transcript_source"] = "description"

            # 清理可能的残留文件
            try:
                for f in os.listdir(TEMP_DIR):
                    if f.startswith("dy_"):
                        os.remove(os.path.join(TEMP_DIR, f))
            except Exception:
                pass
    else:
        # 不使用 SenseVoice，直接用描述作为口播文案
        info["transcript"] = info.get("description", "") or info.get("title", "")
        info["transcript_source"] = "description"

    return info


# ======== AI 相似口播生成 ========

STYLE_TEMPLATES = {
    "question": {
        "label": "好奇提问风",
        "hooks": [
            "你有没有想过，", "为什么有些人", "有没有发现一个现象：", "你知道为什么",
        ],
        "transitions": [
            "其实答案很简单——", "今天我来告诉你真相。",
            "背后有个你可能忽略的逻辑。", "我研究了很久才搞明白。",
        ],
    },
    "story": {
        "label": "故事场景风",
        "hooks": [
            "前两天有个朋友问我，", "记得我刚发现它的时候，",
            "有一次我亲身体验了，", "说实话，我一开始也不太信，",
        ],
        "transitions": [
            "当时我就明白了，", "从那以后我才意识到，",
            "这个经历让我悟出一个道理：", "说真的，这件事改变了我。",
        ],
    },
    "value": {
        "label": "直接干货风",
        "hooks": [
            "说个你可能不知道的，", "今天给你们分享一个",
            "这条视频建议收藏，因为", "别再踩坑了！",
        ],
        "transitions": [
            "核心就一句话——", "总结下来就是：",
            "你只需要记住这个：", "直接上干货：",
        ],
    },
}


# ======== Qwen API 调用（AI 相似口播）========

def call_qwen_similar_scripts(original, title=""):
    """调用 SiliconFlow Qwen API 生成 3 条相似口播文案"""
    if not original or len(original) < 10:
        return None

    topic = title[:20] if title else "这个产品"
    prompt = (
        f"你是一个抖音口播文案创作专家。请基于以下原始口播文案，"
        f"用 3 种完全不同的风格各写出一条相似的口播文案。\n\n"
        f"原始口播文案：\n{original}\n\n"
        f"风格要求：\n"
        f"1. 好奇提问风：以疑问句或痛点开头，引发好奇心，逐步展开卖点\n"
        f"2. 故事场景风：用第一人称场景叙事，有代入感和故事性\n"
        f"3. 直接干货风：开门见山列出核心卖点，结论收尾\n\n"
        f"要求：\n"
        f"- 每条 80-150 字，语言口语化，适合抖音短视频\n"
        f"- 不要直接复制原文，要重新组织语言，但保持核心信息一致\n"
        f"- 每条风格要明显不同\n"
        f"- 使用自然的段落分隔\n\n"
        f"请严格按以下格式输出（不要加额外说明）：\n"
        f"【好奇提问风】\n...\n\n"
        f"【故事场景风】\n...\n\n"
        f"【直接干货风】\n..."
    )

    headers = {
        "Authorization": f"Bearer {SILICONFLOW_API_KEY}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": QWEN_MODEL,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.7,
        "max_tokens": 800,
    }

    try:
        resp = requests.post(
            SILICONFLOW_CHAT_URL,
            headers=headers,
            json=payload,
            timeout=60,
        )
        if resp.status_code != 200:
            print(f"[Qwen] API 错误: {resp.status_code} {resp.text[:200]}")
            return None

        data = resp.json()
        content = data.get("choices", [{}])[0].get("message", {}).get("content", "")
        if not content:
            return None

        # 解析三种风格
        results = []
        for style_key in ["question", "story", "value"]:
            label = STYLE_TEMPLATES[style_key]["label"]
            pattern = rf"【{label}】\n(.*?)(?=\n\n【|$)"
            match = re.search(pattern, content, re.DOTALL)
            if match:
                text = match.group(1).strip()
                if text and len(text) > 10:
                    results.append({"style": label, "text": text})

        if len(results) == 3:
            print(f"[Qwen] 成功生成 3 条相似口播")
            return results
        elif results:
            # 缺条数，回退到本地生成补足
            print(f"[Qwen] API 返回不完整，仅解析到 {len(results)} 条，补足剩余")
            return results

        return None

    except Exception as e:
        print(f"[Qwen] API 调用失败: {e}")
        return None


# ======== 本地 Fallback 生成（API 失败时使用）========

def extract_key_points(text):
    """从原文中提取关键信息点（去重、过滤、排序）"""
    if not text:
        return []

    # 按中文标点分割
    delimiters = r'[。！？\n；]'
    sentences = re.split(delimiters, text)
    sentences = [s.strip().replace(' ', '') for s in sentences if len(s.strip().replace(' ', '')) > 4]

    if sentences:
        # 过滤重复和包含关系
        unique = []
        for s in sentences:
            if not any(s in u or u in s for u in unique):
                unique.append(s)
        return unique[:6]

    # 无标点：使用语义切分提取多个信息点
    # 按常见语义模式切分，提取短句作为信息点
    parts = _smart_split(text)  # 使用同样的智能切分
    # 过滤太短的，保留长度适中的片段
    return [p for p in parts if len(p) > 8][:6]


def _build_question(points, hook, transition, topic):
    """好奇提问风：以痛点/好奇引入，逐步展开卖点"""
    lines = [f"{hook}关于「{topic}」，你有没有这样的困扰？"]

    if points:
        # 第一个点作为共鸣痛点
        lines.append(f"比如{points[0]}。")

    lines.append(f"{transition}")

    # 其余点作为解答/方案展开
    connectors = [
        "首先，", "更关键的是，", "最让我惊喜的是，",
        "还有一点你可能不知道，", "而且，"
    ]
    for i, p in enumerate(points[1:5], 1):
        conn = connectors[(i - 1) % len(connectors)]
        lines.append(f"{conn}{p}。")

    if len(points) >= 3:
        lines.append(f"这就是为什么越来越多人选择它的原因。")

    return "\n".join(lines)


def _build_story(points, hook, transition, topic):
    """故事场景风：用第一人称体验叙述，场景代入"""
    lines = [f"{hook}关于「{topic}」的事，"]
    lines.append(f"{transition}")

    story_flow = [
        ("一开始，", "后来我发现，"),
        ("最让我震撼的是，", "更惊喜的是，"),
        ("而且，", "说实话，"),
    ]

    for i, p in enumerate(points[:5]):
        if i < len(story_flow):
            prefix = story_flow[i][0] if i % 2 == 0 else story_flow[i][1]
        else:
            prefix = "还有，"
        lines.append(f"{prefix}{p}。")

    if len(points) >= 3:
        lines.append(f"现在它已经成为我离不开的选择。")

    return "\n".join(lines)


def _build_value(points, hook, transition, topic):
    """直接干货风：开门见山，罗列核心卖点，结论收尾"""
    lines = [f"{hook}关于「{topic}」的真相，"]
    lines.append(f"{transition}")

    for i, p in enumerate(points[:5], 1):
        lines.append(f"{i}. {p}")

    if len(points) >= 3:
        lines.append(f"以上这几点，足够你做出正确选择了。")

    return "\n".join(lines)


def generate_one_script(original, style_key, title=""):
    """基于原文关键信息点，按风格重新组织生成相似口播文案"""
    if not original or len(original) < 10:
        return ""

    points = extract_key_points(original)
    if not points:
        return ""

    style = STYLE_TEMPLATES[style_key]
    hook = random.choice(style["hooks"])
    transition = random.choice(style["transitions"])
    topic = title[:15] if title else "这个"

    if style_key == "question":
        return _build_question(points, hook, transition, topic)
    elif style_key == "story":
        return _build_story(points, hook, transition, topic)
    elif style_key == "value":
        return _build_value(points, hook, transition, topic)

    return ""


def generate_similar_scripts(transcript, title=""):
    """生成 AI 相似口播：优先调用 Qwen API，失败则回退到本地模板"""
    if not transcript:
        return []

    # 优先尝试 Qwen API 生成
    api_results = call_qwen_similar_scripts(transcript, title)
    if api_results and len(api_results) == 3:
        return api_results

    # API 返回不完整或失败，用本地模板补足
    results = api_results or []
    existing_styles = {r["style"] for r in results}

    for style_key in ["question", "story", "value"]:
        label = STYLE_TEMPLATES[style_key]["label"]
        if label in existing_styles:
            continue
        text = generate_one_script(transcript, style_key, title)
        if text:
            results.append({"style": label, "text": text})

    while len(results) < 3 and results:
        results.append(copy.deepcopy(results[0]))
        results[-1]["style"] = results[-1]["style"] + "（变体）"

    return results


def add_to_history(item):
    history = load_history()
    url_hash = hashlib.md5(item.get("source_url", "").encode()).hexdigest()[:10]
    item["id"] = url_hash
    item["saved_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    for i, h in enumerate(history):
        if h.get("id") == url_hash:
            history[i] = item
            save_history(history)
            return item

    history.insert(0, item)
    history = history[:MAX_HISTORY]
    save_history(history)
    return item


# ============ Routes ============

@app.route("/")
def index():
    return render_template("index.html")


@app.route("/api/extract", methods=["POST"])
def extract():
    data = request.get_json()
    if not data:
        return jsonify({"error": "请提供JSON数据"}), 400

    raw = data.get("url", "").strip()
    if not raw:
        return jsonify({"error": "请输入抖音分享链接"}), 400

    url = clean_url(raw)
    if not url:
        return jsonify({"error": "未识别到有效的抖音视频分享链接"}), 400

    # transcribe 参数控制是否进行 SenseVoice 语音识别
    transcribe = data.get("transcribe", False)

    info = process_douyin_link(url, transcribe=transcribe)

    if "error" in info:
        return jsonify(info), 500

    # 生成AI相似口播
    transcript_for_similar = info.get("transcript", "") or info.get("description", "")
    info["similar_scripts"] = generate_similar_scripts(
        transcript_for_similar,
        info.get("title", ""),
    )

    saved = add_to_history(info)
    return jsonify(saved)


@app.route("/api/transcribe", methods=["POST"])
def transcribe_video():
    """独立接口：对已提取的视频进行 SenseVoice 语音识别"""
    data = request.get_json()
    if not data:
        return jsonify({"error": "请提供JSON数据"}), 400

    raw = data.get("url", "").strip()
    if not raw:
        return jsonify({"error": "请输入抖音分享链接"}), 400

    url = clean_url(raw)
    if not url:
        return jsonify({"error": "未识别到有效的抖音视频分享链接"}), 400

    info = process_douyin_link(url, transcribe=True)

    if "error" in info:
        return jsonify(info), 500

    # 更新历史记录
    transcript_for_similar = info.get("transcript", "") or info.get("description", "")
    info["similar_scripts"] = generate_similar_scripts(
        transcript_for_similar,
        info.get("title", ""),
    )

    saved = add_to_history(info)
    return jsonify(saved)


@app.route("/api/similar", methods=["POST"])
def similar():
    data = request.get_json()
    if not data:
        return jsonify({"error": "请提供口播文案"}), 400

    transcript = data.get("transcript", "").strip()
    title = data.get("title", "").strip()

    if not transcript:
        return jsonify({"error": "口播文案不能为空"}), 400

    scripts = generate_similar_scripts(transcript, title)
    return jsonify({"scripts": scripts})


@app.route("/api/history", methods=["GET"])
def get_history():
    history = load_history()
    stripped = []
    for h in history:
        h_copy = {k: v for k, v in h.items() if k != "similar_scripts"}
        stripped.append(h_copy)
    return jsonify(stripped)


@app.route("/api/history/<item_id>", methods=["DELETE"])
def delete_history(item_id):
    history = load_history()
    history = [h for h in history if h.get("id") != item_id]
    save_history(history)
    return jsonify({"success": True})


@app.route("/api/history", methods=["DELETE"])
def clear_history():
    save_history([])
    return jsonify({"success": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5188))
    host = os.environ.get("HOST", "0.0.0.0")
    app.run(host=host, port=port, debug=False)
