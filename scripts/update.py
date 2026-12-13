#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
TVBox 全融合自动更新脚本 v2
============================
只读一个配置文件 config.json，所有设置（更新时间、源列表、API 列表）都在里面。

用法：
  python scripts/update.py           # 全部更新（点播+直播+vodtv）
  python scripts/update.py --vod    # 仅点播
  python scripts/update.py --live   # 仅直播
  python scripts/update.py --vodtv  # 仅 vodtv API
  python scripts/update.py --gen   # 根据 config.json 生成 workflow YAML
"""

import argparse
import datetime
import json
import os
import re
import subprocess
import sys
import time
import urllib.parse
import urllib.request

try:
    import requests
except ImportError:
    requests = None

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CONFIG_FILE = os.path.join(ROOT, "config.json")
OUTPUT_DIR = os.path.join(ROOT, "output")

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
TIMEOUT = 20
MAX_RETRIES = 2
RAW_PROXY = "https://gh-proxy.org/https://raw.githubusercontent.com"

TVBOX_KEYS = ("sites", "spiders", "lives", "store", "exts", "parses", "flags")
README_PATH = os.path.join(ROOT, "README.md")
STATUS_START = "<!-- STATUS_START -->"
STATUS_END = "<!-- STATUS_END -->"

# ========== 配置加载 ==========

def load_config():
    with open(CONFIG_FILE, encoding="utf-8") as f:
        return json.load(f)

# ========== 工具函数 ==========

def detect_repo():
    env = os.environ.get("GITHUB_REPOSITORY") or os.environ.get("REPO")
    if env:
        return env
    try:
        out = subprocess.check_output(
            ["git", "-C", ROOT, "remote", "get-url", "origin"],
            stderr=subprocess.DEVNULL, text=True, timeout=5,
        ).strip()
        m = re.search(r"github\.com[:/]([^/]+)/([^/.]+?)(?:\.git)?$", out)
        if m:
            return f"{m.group(1)}/{m.group(2)}"
    except Exception:
        pass
    return "YOUR_USERNAME/my-tvbox"


def idn_encode(url):
    parsed = urllib.parse.urlsplit(url)
    host = parsed.hostname or ""
    try:
        host = host.encode("idna").decode("ascii")
    except Exception:
        pass
    netloc = host
    if parsed.port:
        netloc = f"{host}:{parsed.port}"
    return urllib.parse.urlunsplit(
        (parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment)
    )


def fetch_url(url, timeout=TIMEOUT, retry=MAX_RETRIES):
    last_err = None
    target = idn_encode(url)
    candidates = [target]
    if "raw.githubusercontent.com" in url or "github.com" in url:
        candidates.append(RAW_PROXY + "/" + url)
    for u in candidates:
        for attempt in range(1, retry + 1):
            try:
                if requests:
                    r = requests.get(u, headers={"User-Agent": USER_AGENT}, timeout=timeout)
                    r.raise_for_status()
                    return r.text.lstrip("\ufeff")
                else:
                    req = urllib.request.Request(u, headers={"User-Agent": USER_AGENT})
                    with urllib.request.urlopen(req, timeout=timeout) as resp:
                        return resp.read().decode("utf-8", "replace").lstrip("\ufeff")
            except Exception as e:
                last_err = e
                if attempt < retry:
                    time.sleep(2 * attempt)
    raise last_err


def parse_json_lenient(text):
    text = text.lstrip("\ufeff").strip()
    text = "\n".join(ln for ln in text.split("\n") if not ln.lstrip().startswith("//"))
    try:
        return json.loads(text, strict=False)
    except json.JSONDecodeError:
        decoder = json.JSONDecoder(strict=False)
        obj, _ = decoder.raw_decode(text)
        return obj


def is_valid_tvbox_config(data):
    if not isinstance(data, dict):
        return False
    if any(k in data for k in TVBOX_KEYS):
        return True
    if "urls" in data and isinstance(data.get("urls"), list) and data["urls"]:
        return True
    return False


def strip_comments(text):
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    lines = [ln for ln in text.splitlines() if not re.match(r"^\s*//", ln)]
    return "\n".join(lines)


def extract_first_json(text):
    t = strip_comments(text)
    start = t.find("{")
    if start < 0:
        return None
    depth, instr, esc = 0, False, False
    for i in range(start, len(t)):
        c = t[i]
        if instr:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                instr = False
        else:
            if c == '"':
                instr = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return t[start:i + 1]
    return None


def rewrite_github(u):
    m = re.match(r"^https://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)$", u)
    if m:
        return f"https://gcore.jsdelivr.net/gh/{m.group(1)}/{m.group(2)}@{m.group(3)}/{m.group(4)}"
    return u


def resolve_rel(u, base):
    if u and not u.startswith(("http://", "https://")):
        u = urllib.parse.urljoin(base, u)
    return rewrite_github(u)


def clean_vod(raw_text, base_url):
    obj = extract_first_json(raw_text)
    if obj is None:
        return None
    try:
        cfg = parse_json_lenient(obj)
    except Exception:
        return None
    if not isinstance(cfg, dict) or not isinstance(cfg.get("sites"), list):
        return None
    if cfg.get("spider"):
        cfg["spider"] = resolve_rel(cfg["spider"], base_url)
    for site in cfg.get("sites", []):
        if not isinstance(site, dict):
            continue
        if site.get("api") and not site["api"].startswith(("http://", "https://", "csp_", "drpy")):
            site["api"] = resolve_rel(site["api"], base_url)
        for f in ("ext", "jar"):
            v = site.get(f)
            if isinstance(v, str) and v.startswith((".", "/")):
                site[f] = resolve_rel(v, base_url)
    return cfg


# ========== 1. 点播配置更新 ==========

def update_vod(cfg, repo, status):
    print("\n" + "=" * 60)
    print("  [1/3] 点播配置更新")
    print("=" * 60)

    sources = cfg.get("vod_sources", [])
    oversea_keywords = cfg.get("vod_oversea_keywords", [])
    raw_base = f"{RAW_PROXY}/{repo}/main/output"
    fetched = []
    subscriptions = []
    ok_count = 0

    for src in sources:
        name = src.get("name", "未知")
        sid = src.get("id", name)
        urls = src.get("urls", [])
        entry = {"id": sid, "name": name, "ok": False, "used_url": None, "error": None}
        saved = False

        for url in urls:
            try:
                raw = fetch_url(url)
                data = clean_vod(raw, url)
                if data is None or not is_valid_tvbox_config(data):
                    raise ValueError("解析失败或不是合法 TVBox 配置")
                usable = [s for s in data.get("sites", []) if isinstance(s, dict) and s.get("api")]
                if len(usable) < 3:
                    raise ValueError("可用站点 < 3")
                out_path = os.path.join(OUTPUT_DIR, f"{sid}.json")
                with open(out_path, "w", encoding="utf-8") as f:
                    json.dump(data, f, ensure_ascii=False, indent=2)
                entry["ok"] = True
                entry["used_url"] = url
                subscriptions.append({"name": name, "url": f"{raw_base}/{sid}.json"})
                fetched.append((sid, name, data))
                ok_count += 1
                saved = True
                print(f"  [OK] {name} <- {url} ({len(usable)} usable sites)")
                break
            except Exception as e:
                print(f"  [FAIL] {name} {url} -> {e}")
                entry["error"] = str(e)
                time.sleep(1)

        if not saved:
            cache_path = os.path.join(OUTPUT_DIR, f"{sid}.json")
            if os.path.exists(cache_path):
                try:
                    with open(cache_path, encoding="utf-8") as f:
                        cached = json.load(f)
                    if is_valid_tvbox_config(cached):
                        subscriptions.append({"name": name, "url": f"{raw_base}/{sid}.json"})
                        fetched.append((sid, name, cached))
                        entry["ok"] = True
                        entry["cached"] = True
                        entry["used_url"] = "(缓存)"
                        ok_count += 1
                        print(f"  [CACHE] {name} 使用上次缓存")
                        saved = True
                except Exception:
                    pass
        if not saved:
            entry["error"] = entry["error"] or "所有地址均失败"
        status["vod_sources"].append(entry)
        time.sleep(1)

    sub_path = os.path.join(OUTPUT_DIR, "多仓订阅.json")
    with open(sub_path, "w", encoding="utf-8") as f:
        json.dump({"urls": subscriptions}, f, ensure_ascii=False, indent=2)

    merged = merge_configs(fetched, oversea_keywords)
    if merged:
        merged_path = os.path.join(OUTPUT_DIR, "单仓聚合.json")
        with open(merged_path, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, indent=2)
        print(f"  聚合单仓：{len(merged.get('sites', []))} 个站点")
        import shutil
        shutil.copy(merged_path, os.path.join(OUTPUT_DIR, "tvbox.json"))

    status["vod_ok"] = ok_count
    status["vod_total"] = len(sources)
    return merged


def merge_configs(fetched, oversea_keywords):
    if not fetched:
        return None
    base_sid, base_name, base = fetched[0]
    merged = {}
    skip = {"sites", "lives", "parses", "doh", "rules", "flags", "exts", "ads"}
    for k, v in base.items():
        if k not in skip:
            merged[k] = v
    merged["warningText"] = f"本配置由 {len(fetched)} 个公开源自动聚合，仅供学习交流，请勿商用"

    seen_keys = set()
    sites = []
    for sid, _name, data in fetched:
        for s in data.get("sites", []) or []:
            if not isinstance(s, dict):
                continue
            key = s.get("key")
            if key is None:
                key = json.dumps(s, ensure_ascii=False, sort_keys=True)
            new_key = key if key not in seen_keys else f"{sid}_{key}"
            if new_key in seen_keys:
                continue
            seen_keys.add(new_key)
            if new_key != key:
                s = dict(s)
                s["key"] = new_key
            sites.append(s)
    merged["sites"] = sites

    for field in ("lives", "parses", "doh", "rules", "flags", "exts"):
        merged[field] = _merge_list(fetched, field)

    if oversea_keywords:
        for kw in oversea_keywords:
            for sid, _name, data in fetched:
                hit = next((s for s in data.get("sites", []) if isinstance(s, dict) and kw in str(s.get("name", ""))), None)
                if hit:
                    new_key = f"oversea_{kw}"
                    if new_key not in seen_keys:
                        seen_keys.add(new_key)
                        ns = dict(hit)
                        ns["key"] = new_key
                        sites.append(ns)
                        print(f"  [oversea] 找到 {kw} -> {hit.get('name')}")

    return merged


def _merge_list(fetched, field):
    seen = set()
    out = []
    for _sid, _name, data in fetched:
        for item in data.get(field, []) or []:
            if isinstance(item, dict):
                ident = item.get("name") or item.get("url") or json.dumps(item, ensure_ascii=False, sort_keys=True)
            else:
                ident = str(item)
            if ident not in seen:
                seen.add(ident)
                out.append(item)
    return out


# ========== 2. vodtv API 集成 ==========

def update_vodtv(cfg, repo, status):
    print("\n" + "=" * 60)
    print("  [2/3] vodtv API 检测与转换")
    print("=" * 60)

    vodtv_cfg = cfg.get("vodtv", {})
    if not vodtv_cfg.get("enabled", True):
        print("  [SKIP] vodtv 已禁用")
        return []

    apis = vodtv_cfg.get("apis", [])
    max_sites = vodtv_cfg.get("max_sites", 30)
    print(f"  检测 {len(apis)} 个 API 端点...")

    working_sites = []
    for api in apis:
        key = api["key"]
        name = api["name"]
        url = api["api"]
        try:
            text = fetch_url(url, timeout=15, retry=1)
            data = parse_json_lenient(text)
            if isinstance(data, dict) and data.get("code") == 1 and isinstance(data.get("list"), list):
                site = {
                    "key": f"vodtv_{key}",
                    "name": name,
                    "api": url,
                    "jar": "",
                    "ext": None,
                }
                working_sites.append(site)
                print(f"  [OK] {name} -> {len(data['list'])} 条数据")
            else:
                print(f"  [FAIL] {name} -> 返回格式异常")
        except Exception as e:
            print(f"  [FAIL] {name} -> {e}")
        time.sleep(0.5)

    working_sites = working_sites[:max_sites]
    print(f"  可用 API: {len(working_sites)}/{len(apis)}")
    status["vodtv_ok"] = len(working_sites)
    status["vodtv_total"] = len(apis)
    return working_sites


# ========== 3. 直播源更新 ==========

def normalize_channel(name):
    name = re.sub(r"\s+", "", (name or "").strip())
    name = re.sub(r"[（(](?:1080p?|720p?|4k|2160p|高清|HD|超清|蓝光|线路\d*)[）)]", "", name, flags=re.I)
    name = re.sub(r"(?:HD|1080P?|720P?|4K)$", "", name, flags=re.I)
    aliases = {
        "CCTV1综合": "CCTV1", "CCTV-1": "CCTV1", "央视一套": "CCTV1",
        "CCTV2财经": "CCTV2", "CCTV-2": "CCTV2",
        "CCTV3综艺": "CCTV3", "CCTV-3": "CCTV3",
        "CCTV4中文国际": "CCTV4", "CCTV-4": "CCTV4",
        "CCTV5体育": "CCTV5", "CCTV-5": "CCTV5",
        "CCTV5+体育赛事": "CCTV5+", "CCTV-5+": "CCTV5+",
        "CCTV6电影": "CCTV6", "CCTV-6": "CCTV6",
        "CCTV7国防军事": "CCTV7", "CCTV-7": "CCTV7",
        "CCTV8电视剧": "CCTV8", "CCTV-8": "CCTV8",
        "CCTV9纪录": "CCTV9", "CCTV-9": "CCTV9",
        "CCTV10科教": "CCTV10", "CCTV-10": "CCTV10",
        "CCTV11戏曲": "CCTV11", "CCTV-11": "CCTV11",
        "CCTV12社会与法": "CCTV12", "CCTV-12": "CCTV12",
        "CCTV13新闻": "CCTV13", "CCTV-13": "CCTV13",
        "CCTV14少儿": "CCTV14", "CCTV-14": "CCTV14",
        "CCTV15音乐": "CCTV15", "CCTV-15": "CCTV15",
        "CCTV16奥林匹克": "CCTV16", "CCTV-16": "CCTV16",
        "CCTV17农业农村": "CCTV17", "CCTV-17": "CCTV17",
    }
    name = aliases.get(name, name)
    m = re.fullmatch(r"CCTV-?(\d+\+?)", name, re.I)
    if m:
        name = "CCTV" + m.group(1)
    return name


def normalize_group(name):
    name = (name or "").strip()
    name = re.sub(r"^[^\w\u4e00-\u9fff]+", "", name)
    if re.search(r"央视|CCTV", name, re.I):
        return "央视频道"
    if re.search(r"卫视", name):
        return "卫视频道"
    if re.search(r"港|澳|台", name):
        return "港澳台"
    if re.search(r"其他|轮播|电影|剧场", name):
        return "其他频道"
    return name or "其他频道"


def valid_url(url):
    url = (url or "").strip()
    if not re.match(r"^(http|https|rtmp|rtsp)://", url, re.I):
        return False
    if re.search(r"127\.0\.0\.1|localhost|0\.0\.0\.0|示例|example\.com", url, re.I):
        return False
    return True


def parse_txt(text):
    result = {}
    group = "其他频道"
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if "#genre#" in line:
            g = line.split("#genre#")[0].strip().rstrip(",，")
            group = normalize_group(g)
            continue
        if "," not in line:
            continue
        parts = line.split(",", 1)
        ch = normalize_channel(parts[0])
        url = parts[1].strip()
        if not ch or not valid_url(url):
            continue
        result.setdefault((group, ch), [])
        if url not in result[(group, ch)]:
            result[(group, ch)].append(url)
    return result


def parse_m3u(text):
    result = {}
    cur_name = None
    cur_group = "其他频道"
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith("#EXTINF"):
            gm = re.search(r'group-title="([^"]*)"', line)
            cur_group = normalize_group(gm.group(1)) if gm else "其他频道"
            if "," in line:
                cur_name = normalize_channel(line.rsplit(",", 1)[1].strip())
            else:
                nm = re.search(r'tvg-name="([^"]*)"', line)
                cur_name = normalize_channel(nm.group(1)) if nm else None
        elif line and not line.startswith("#") and cur_name:
            if valid_url(line):
                result.setdefault((cur_group, cur_name), [])
                if line not in result[(cur_group, cur_name)]:
                    result[(cur_group, cur_name)].append(line)
            cur_name = None
    return result


def update_live(cfg, repo, status):
    print("\n" + "=" * 60)
    print("  [3/3] 直播源更新")
    print("=" * 60)

    sources = cfg.get("live_sources", [])
    channels = {}
    ok_count = 0

    for src in sources:
        name = src.get("name", "未知")
        url = src.get("url", "")
        try:
            text = fetch_url(url, timeout=20)
            if "#EXTM3U" in text or "#EXTINF" in text:
                parsed = parse_m3u(text)
            elif "#genre#" in text:
                parsed = parse_txt(text)
            else:
                raise ValueError("无法识别的直播源格式")
            if not parsed:
                raise ValueError("解析到 0 个频道")
            for key, urls in parsed.items():
                channels.setdefault(key, [])
                for u in urls:
                    if u not in channels[key]:
                        channels[key].append(u)
            ok_count += 1
            print(f"  [OK] {name} -> {len(parsed)} 个频道")
        except Exception as e:
            print(f"  [FAIL] {name} -> {e}")
        time.sleep(1)

    if channels:
        MAX_LINES = 6
        live_txt = os.path.join(OUTPUT_DIR, "live.txt")
        groups = {}
        for (group, ch), urls in channels.items():
            groups.setdefault(group, []).append((ch, urls))
        priority = {"央视频道": 0, "卫视频道": 1, "港澳台": 2, "其他频道": 9}
        lines = ["🕘️更新时间,#genre#"]
        tz = datetime.timezone(datetime.timedelta(hours=8))
        lines.append(f"{datetime.datetime.now(tz).strftime('%Y-%m-%d %H:%M:%S')},https://github.com")
        for group in sorted(groups.keys(), key=lambda g: (priority.get(g, 5), g)):
            lines.append(f"📺{group},#genre#")
            for ch, urls in sorted(groups[group], key=lambda x: x[0]):
                for u in urls[:MAX_LINES]:
                    lines.append(f"{ch},{u}")
        with open(live_txt, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")

        live_m3u = os.path.join(OUTPUT_DIR, "live.m3u")
        m3u_lines = ["#EXTM3U"]
        for (group, ch), urls in sorted(channels.items()):
            for u in urls[:MAX_LINES]:
                m3u_lines.append(f'#EXTINF:-1 tvg-name="{ch}" group-title="{group}",{ch}')
                m3u_lines.append(u)
        with open(live_m3u, "w", encoding="utf-8") as f:
            f.write("\n".join(m3u_lines) + "\n")

        print(f"  生成 live.txt：{len(channels)} 个频道")
    else:
        print("  [WARN] 本次未抓到任何频道")

    status["live_ok"] = ok_count
    status["live_total"] = len(sources)
    status["live_channels"] = len(channels)


# ========== README 更新 ==========

def update_readme(status, repo):
    if not os.path.exists(README_PATH):
        return
    with open(README_PATH, "r", encoding="utf-8") as f:
        readme = f.read()
    if STATUS_START not in readme or STATUS_END not in readme:
        return

    tz = datetime.timezone(datetime.timedelta(hours=8))
    now_str = datetime.datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S")
    lines = [f"> 🔄 最近更新：{now_str}（北京时间）", ""]

    lines.append(f"### 点播源（{status.get('vod_ok', 0)}/{status.get('vod_total', 0)} 成功）")
    lines.append("")
    lines.append("| 配置源 | 状态 | 使用地址 |")
    lines.append("| --- | --- | --- |")
    for s in status.get("vod_sources", []):
        if s.get("cached"):
            lines.append(f"| {s['name']} | 📦 缓存 | 上次成功配置 |")
        elif s["ok"]:
            lines.append(f"| {s['name']} | ✅ 成功 | `{s.get('used_url', '')}` |")
        else:
            err = (s.get("error") or "").replace("|", "/")
            if len(err) > 60:
                err = err[:57] + "..."
            lines.append(f"| {s['name']} | ❌ 失败 | {err} |")
    lines.append("")

    lines.append(f"### vodtv API（{status.get('vodtv_ok', 0)}/{status.get('vodtv_total', 0)} 可用）")
    lines.append("")
    lines.append("可用 API 源已自动转为 TVBox site 条目合并进 tvbox.json。")
    lines.append("")

    lines.append(f"### 直播源（{status.get('live_ok', 0)}/{status.get('live_total', 0)} 成功，{status.get('live_channels', 0)} 频道）")
    lines.append("")

    block = "\n".join(lines)
    prefix = readme.split(STATUS_START, 1)[0]
    suffix = readme.split(STATUS_END, 1)[1]
    new_readme = f"{prefix}{STATUS_START}\n{block}\n{STATUS_END}{suffix}"
    with open(README_PATH, "w", encoding="utf-8") as f:
        f.write(new_readme)


# ========== 生成 workflow YAML ==========

def gen_workflow(cfg):
    schedule = cfg.get("update", {}).get("schedule", "0 2 * * *")
    yml = f"""name: 每日自动更新

on:
  schedule:
    - cron: "{schedule}"
  workflow_dispatch:

permissions:
  contents: write

jobs:
  update:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.11"
      - name: 安装依赖
        run: pip install requests
      - name: 运行全融合更新脚本
        run: python scripts/update.py
      - name: 提交并推送
        run: |
          git config user.name "github-actions[bot]"
          git config user.email "41898282+github-actions[bot]@users.noreply.github.com"
          git add -A
          git diff --cached --quiet || git commit -m "chore: 每日自动更新 $(date -u +%Y-%m-%d)"
          git push
"""
    wf_path = os.path.join(ROOT, ".github", "workflows", "update.yml")
    os.makedirs(os.path.dirname(wf_path), exist_ok=True)
    with open(wf_path, "w", encoding="utf-8") as f:
        f.write(yml)
    print(f"  workflow YAML 已生成: {wf_path}")
    print(f"  定时: {schedule}")


# ========== 主函数 ==========

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--vod", action="store_true", help="仅更新点播")
    parser.add_argument("--live", action="store_true", help="仅更新直播")
    parser.add_argument("--vodtv", action="store_true", help="仅更新 vodtv API")
    parser.add_argument("--gen", action="store_true", help="根据 config.json 生成 workflow YAML")
    args = parser.parse_args()

    if args.gen:
        cfg = load_config()
        gen_workflow(cfg)
        return

    os.makedirs(OUTPUT_DIR, exist_ok=True)
    cfg = load_config()
    repo = detect_repo()
    print(f"仓库：{repo}")

    status = {
        "updated_at": datetime.datetime.now(
            datetime.timezone(datetime.timedelta(hours=8))
        ).strftime("%Y-%m-%d %H:%M:%S"),
        "repo": repo,
        "vod_sources": [],
        "vod_ok": 0,
        "vod_total": 0,
        "vodtv_ok": 0,
        "vodtv_total": 0,
        "live_ok": 0,
        "live_total": 0,
        "live_channels": 0,
    }

    merged = None
    vodtv_sites = []

    if not args.live and not args.vodtv:
        merged = update_vod(cfg, repo, status)
        vodtv_sites = update_vodtv(cfg, repo, status)
        update_live(cfg, repo, status)
    else:
        if not args.live:
            merged = update_vod(cfg, repo, status)
        if not args.vodtv:
            vodtv_sites = update_vodtv(cfg, repo, status)
        if not args.vod:
            update_live(cfg, repo, status)

    if vodtv_sites and merged is not None:
        merged.setdefault("sites", []).extend(vodtv_sites)
        tvbox_path = os.path.join(OUTPUT_DIR, "tvbox.json")
        with open(tvbox_path, "w", encoding="utf-8") as f:
            json.dump(merged, f, ensure_ascii=False, separators=(",", ":"))
        print(f"\n  tvbox.json 已合并 vodtv API 源（共 {len(merged['sites'])} 个站点）")

    status_path = os.path.join(OUTPUT_DIR, "status.json")
    with open(status_path, "w", encoding="utf-8") as f:
        json.dump(status, f, ensure_ascii=False, indent=2)

    update_readme(status, repo)

    print("\n" + "=" * 60)
    print(f"  更新完成！")
    print(f"  点播：{status['vod_ok']}/{status['vod_total']} | "
          f"vodtv API：{status['vodtv_ok']}/{status['vodtv_total']} | "
          f"直播：{status['live_ok']}/{status['live_total']} ({status['live_channels']} 频道)")
    print(f"  输出目录：{OUTPUT_DIR}")
    print("=" * 60)


if __name__ == "__main__":
    main()
