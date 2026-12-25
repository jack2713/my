#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
M3U 频道抓取与合并工具（多源分段版）
- urls 用 (地址, 分段名) 元组，每个源输出一段 {分段名},#genre#
- 组过滤：源内 group-title 命中关键词的整组丢弃
- 行过滤：tvg-name / 显示名 / EXTINF 整行 / URL 任一命中即丢弃
- 支持 #EXTVLCOPT、#KODIPROP 等中间标签
- (分段名, 频道名, URL) 去重
"""

import os
import re
import requests
from collections import OrderedDict


def split_extinf_title(line):
    """从 #EXTINF 行里取逗号后的显示名，跳过引号内的逗号"""
    in_quote = False
    for idx in range(len(line) - 1, -1, -1):
        ch = line[idx]
        if ch == '"':
            in_quote = not in_quote
        elif ch == ',' and not in_quote:
            return line[idx + 1:].strip()
    return ''


def normalize_sources(urls):
    """兼容两种写法：
       ["http://a.m3u", ...]            -> 分段名默认 mytv
       [("http://a.m3u", "iptv"), ...]  -> 按给定分段名
    """
    result = []
    for item in urls:
        if isinstance(item, (tuple, list)) and len(item) >= 2:
            url, section = item[0], str(item[1])
        else:
            url, section = item, "mytv"
        result.append((url, section.strip() or "mytv"))
    return result


def fetch_m3u_channels_and_save(urls, output_file_path,
                                group_filter_keywords=None,
                                line_filter_keywords=None):
    group_filter_keywords = group_filter_keywords or []
    line_filter_keywords = line_filter_keywords or []

    # 分段名 -> [(频道名, URL), ...]，保持 urls 里的顺序
    sections = OrderedDict()
    seen = set()

    for url, section in normalize_sources(urls):
        try:
            print(f"正在获取: {url}  ->  [{section}]")
            response = requests.get(url, timeout=30,
                                    headers={'User-Agent': 'Mozilla/5.0'})
            response.raise_for_status()
            if (not response.encoding
                    or response.encoding.lower() in ('iso-8859-1', 'ascii')):
                response.encoding = response.apparent_encoding or 'utf-8'
            lines = response.text.splitlines()
        except Exception as e:
            print(f"获取 {url} 失败: {e}")
            continue

        sections.setdefault(section, [])

        i = 0
        while i < len(lines):
            line = lines[i].strip()
            if not line.startswith('#EXTINF'):
                i += 1
                continue

            # 向下找真正的 URL，跳过 #EXTVLCOPT / #KODIPROP / 空行
            j = i + 1
            while j < len(lines):
                nxt = lines[j].strip()
                if nxt.startswith(('http://', 'https://')):
                    break
                if nxt.startswith('#EXTINF'):
                    j = -1
                    break
                j += 1

            if j < 0 or j >= len(lines):
                i += 1
                continue

            channel_url = lines[j].strip()

            group_match = re.search(r'group-title="([^"]*)"', line)
            group = group_match.group(1).strip() if group_match else "未分组"

            name_match = re.search(r'tvg-name="([^"]*)"', line)
            tvg_name = name_match.group(1).strip() if name_match else ''
            display = split_extinf_title(line)
            name = tvg_name or display

            if not name:
                i = j + 1
                continue

            # 组过滤（按源内 group-title）
            if any(k in group for k in group_filter_keywords):
                i = j + 1
                continue

            # 行过滤：四个位置一起查
            haystack = '|'.join([tvg_name, display, line, channel_url])
            if any(k in haystack for k in line_filter_keywords):
                i = j + 1
                continue

            key = (section, name, channel_url)
            if key not in seen:
                seen.add(key)
                sections[section].append((name, channel_url))

            i = j + 1

    out_dir = os.path.dirname(output_file_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    with open(output_file_path, "w", encoding="utf-8") as f:
        for section, channels in sections.items():
            if not channels:
                continue
            f.write(f"{section},#genre#\n")
            for name, channel_url in channels:
                f.write(f"{name},{channel_url}\n")

    print("\n完成！")
    total = 0
    for section, channels in sections.items():
        print(f"  [{section}] {len(channels)} 个频道")
        total += len(channels)
    print(f"合计 {total} 个频道")
    print(f"保存到: {output_file_path}")
    if group_filter_keywords:
        print(f"组过滤关键词: {group_filter_keywords}")
    if line_filter_keywords:
        print(f"行过滤关键词: {line_filter_keywords}")


if __name__ == "__main__":
    # (地址, 分段名)
    urls = [
        ("https://iptv.445569.xyz/live.m3u", "iptv4"),
        ("https://tv.ygo233.top/", "tvgo"),
        ("https://raw.githubusercontent.com/patshin/cn-world-iptv/refs/heads/main/docs/live.m3u","杂乱"),
        ("https://raw.githubusercontent.com/jamsluuuuu/iptv/refs/heads/main/china-hk-mo-tw-live.m3u","CHT"),
        ("https://raw.githubusercontent.com/patshin/cn-world-iptv/main/docs/live.m3u","CWI"),
        ("https://raw.githubusercontent.com/zilong7728/Collect-IPTV/refs/heads/main/best_sorted.m3u","测试"),
        ("https://raw.githubusercontent.com/YueChan/Live/refs/heads/main/GNTV.m3u","测试"),
        ("https://paste.rs/IALXI","IALXI"),
        ("https://raw.githubusercontent.com/allanaaaaa111/fongmi-live-hd/refs/heads/main/live_hd.m3u","HD"),
        ("http://39.108.121.82:7004/","YSP"),
        ("https://raw.githubusercontent.com/dickens0904/crab-tv-live/refs/heads/main/merged.m3u","蟹老板TV"),
    ]

    output_file_path = "TMP/m3utotxt.txt"

    # 组过滤：源内 group-title 命中这些词的整组丢弃
    GROUP_FILTER_KEYWORDS = ["节点", "免費", "四季", "TG", "梯", "内网", "赛事", "移动", "直播","日本","收藏","公告","体育","iPanda","景观","风景"]

    # 行过滤：tvg-name / 显示名 / EXTINF 整行 / URL 任一命中即丢弃
    LINE_FILTER_KEYWORDS = ["更新", "yshipin", "baheyi","jdshipin","mursor.ottiptv.cc","24/7"]

    fetch_m3u_channels_and_save(
        urls,
        output_file_path,
        group_filter_keywords=GROUP_FILTER_KEYWORDS,
        line_filter_keywords=LINE_FILTER_KEYWORDS
    )
