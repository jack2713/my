import os
import re
import requests
from collections import defaultdict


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


def fetch_m3u_channels_and_save(urls, output_file_path,
                                group_filter_keywords=None,
                                line_filter_keywords=None):
    group_filter_keywords = group_filter_keywords or []
    line_filter_keywords = line_filter_keywords or []

    all_channels = defaultdict(list)
    seen = set()

    for url in urls:
        try:
            print(f"正在获取: {url}")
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

            # 组过滤
            if any(k in group for k in group_filter_keywords):
                i = j + 1
                continue

            # 行过滤：四个位置一起查
            haystack = '|'.join([tvg_name, display, line, channel_url])
            if any(k in haystack for k in line_filter_keywords):
                i = j + 1
                continue

            key = (name, channel_url)
            if key not in seen:
                seen.add(key)
                all_channels[group].append(key)

            i = j + 1

    out_dir = os.path.dirname(output_file_path)
    if out_dir:
        os.makedirs(out_dir, exist_ok=True)

    with open(output_file_path, "w", encoding="utf-8") as f:
        f.write("mytv,#genre#\n")
        for group, channels in all_channels.items():
            for name, channel_url in channels:
                f.write(f"{name},{channel_url}\n")

    total = sum(len(v) for v in all_channels.values())
    print("\n完成！")
    print(f"共 {len(all_channels)} 个分组，{total} 个频道")
    print(f"保存到: {output_file_path}")
    for group, channels in all_channels.items():
        print(f"  {group}: {len(channels)}")
    if group_filter_keywords:
        print(f"组过滤关键词: {group_filter_keywords}")
    if line_filter_keywords:
        print(f"行过滤关键词: {line_filter_keywords}")


if __name__ == "__main__":
    urls = [
        # 'https://raw.githubusercontent.com/judy-gotv/iptv/refs/heads/main/litv.m3u',
        # 'https://tv123.cc.cd/tv.m3u',
        "https://iptv.445569.xyz/live.m3u",
    ]

    output_file_path = "TMP/TMP.txt"

    # 组过滤：group-title 命中这些词的整组丢弃
    GROUP_FILTER_KEYWORDS = ["节点", "免費", "四季", "TG", "梯", "内网", "赛事", "移动"]

    # 行过滤：tvg-name / 显示名 / EXTINF 整行 / URL 任一命中即丢弃
    LINE_FILTER_KEYWORDS = ["更新", "yshipin", "baheyi"]

    fetch_m3u_channels_and_save(
        urls,
        output_file_path,
        group_filter_keywords=GROUP_FILTER_KEYWORDS,
        line_filter_keywords=LINE_FILTER_KEYWORDS
    )
