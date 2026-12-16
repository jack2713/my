#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
JSON URL解析器 - 从配置的URL获取JSON，提取1080p质量的条目并保存为txt
"""

import json
import os
import re
import sys
from pathlib import Path
from urllib.request import urlopen, Request
from urllib.error import URLError, HTTPError
import time


# ==================== URL配置 ====================
# 在这里添加或修改JSON数据源的URL
URLS = [
    "https://raw.githubusercontent.com/thihazawsatellite/iptv_validated_list/refs/heads/main/validated_streams.json",
    #"https://raw.githubusercontent.com/thihazawsatellite/iptv_validated_list/refs/heads/main/validated_streams12.json",
    # 在这里继续添加更多URL...
    # "https://example.com/another.json",
]
# ================================================

# 默认配置
# 输出固定到「脚本所在仓库」的 TMP/jsontxt.txt，不受当前工作目录影响：
#   脚本在 TMP/ 下   -> 仓库根目录 = 上一级
#   脚本在仓库根目录 -> 仓库根目录 = 脚本所在目录
SCRIPT_DIR = Path(__file__).resolve().parent
BASE_DIR = SCRIPT_DIR.parent if SCRIPT_DIR.name == "TMP" else SCRIPT_DIR
DEFAULT_OUTPUT = str(BASE_DIR / "TMP" / "jsontxt.txt")
DEFAULT_QUALITY = "1080p"


def candidate_urls(url):
    """给 GitHub raw 地址追加 jsDelivr 镜像备用地址，raw 连不上时自动切换"""
    urls = [url]
    m = re.match(
        r"https://raw\.githubusercontent\.com/([^/]+)/([^/]+)"
        r"/(?:refs/heads/)?([^/]+)/(.+)", url)
    if m:
        owner, repo, branch, path = m.groups()
        urls.append(f"https://cdn.jsdelivr.net/gh/{owner}/{repo}@{branch}/{path}")
    return urls


def fetch_json_from_url(url, timeout=60, retries=3):
    """
    从URL获取JSON数据
    
    Args:
        url: JSON数据的URL地址
        timeout: 请求超时时间（秒）
        retries: 失败后的重试次数
    
    Returns:
        解析后的JSON数据（列表）
    """
    for candidate in candidate_urls(url):
        print(f"  正在获取: {candidate[:80]}...")
        request = Request(candidate, headers={'User-Agent': 'Mozilla/5.0'})
        for attempt in range(1, retries + 1):
            try:
                with urlopen(request, timeout=timeout) as response:
                    data = json.loads(response.read().decode('utf-8'))
                    return data if isinstance(data, list) else [data]
            except HTTPError as e:
                print(f"    HTTP错误 {e.code}: {e.reason}")
            except URLError as e:
                print(f"    URL错误: {e.reason}")
            except json.JSONDecodeError as e:
                print(f"    JSON解析错误: {e}")
            except Exception as e:
                print(f"    未知错误: {e}")
            if attempt < retries:
                wait = 3 * attempt
                print(f"    第 {attempt}/{retries} 次获取失败，{wait} 秒后重试...")
                time.sleep(wait)
    return []


def parse_json_to_txt(urls, output_path, quality_filter='1080p'):
    """
    从多个URL获取JSON并解析为txt格式
    
    Args:
        urls: URL列表
        output_path: 输出txt文件路径
        quality_filter: 质量过滤条件（默认1080p）
    
    Returns:
        过滤后的条目数和总条目数
    """
    all_items = []
    
    # 确保输出目录存在
    output_dir = Path(output_path).parent
    output_dir.mkdir(parents=True, exist_ok=True)
    
    # 从每个URL获取数据
    for i, url in enumerate(urls, 1):
        print(f"[{i}/{len(urls)}] 获取JSON数据...")
        data = fetch_json_from_url(url)
        if data:
            all_items.extend(data)
            print(f"    成功获取 {len(data)} 条")
        time.sleep(0.3)  # 避免请求过快
    
    print(f"\n总共获取 {len(all_items)} 条数据，开始过滤 {quality_filter}...")

    if not all_items:
        raise RuntimeError("所有数据源均未获取到数据，保留原有输出文件不变")

    # 先过滤到内存，确认有结果后再写入，避免网络失败时把旧文件覆盖成空文件
    lines = ["未整理,#genre#\n"]
    count = 0
    for item in all_items:
        title = item.get('title', '')
        url = item.get('url', '')
        quality = item.get('quality', '')
        if quality == quality_filter and title and url:
            lines.append(f"{title},{url}\n")
            count += 1

    if count == 0:
        print(f"没有符合质量 {quality_filter} 的条目，保留原有输出文件不变")
        return 0, len(all_items)

    # 原子写入：先写临时文件再替换，避免中途失败留下不完整文件
    tmp_path = Path(str(output_path) + ".tmp")
    with open(tmp_path, 'w', encoding='utf-8') as f:
        f.writelines(lines)
    os.replace(tmp_path, output_path)

    return count, len(all_items)


def main():
    """主函数"""
    import argparse
    
    parser = argparse.ArgumentParser(description='从配置URL获取JSON并解析为txt（仅保留1080p）')
    parser.add_argument('-o', '--output', default=DEFAULT_OUTPUT, help=f'输出txt文件路径（默认: {DEFAULT_OUTPUT}）')
    parser.add_argument('-q', '--quality', default=DEFAULT_QUALITY, help=f'质量过滤条件（默认: {DEFAULT_QUALITY}）')
    
    args = parser.parse_args()
    
    urls = URLS
    
    if not urls:
        print("错误：URL列表为空，请在代码中的 URLS 列表添加数据源")
        return
    
    print(f"\n" + "="*60)
    print(f"JSON URL解析器")
    print(f"="*60)
    print(f"URL数量: {len(urls)}")
    print(f"输出文件: {args.output}")
    print(f"质量过滤: {args.quality}")
    print(f"="*60 + "\n")
    
    try:
        count, total = parse_json_to_txt(urls, args.output, args.quality)
        print(f"\n" + "="*60)
        print(f"解析完成！")
        print(f"  - 总获取数据: {total} 条")
        print(f"  - {args.quality} 条目数: {count} 条")
        print(f"  - 输出文件: {args.output}")
        print(f"="*60)
    except Exception as e:
        print(f"\n错误：{e}")
        import traceback
        traceback.print_exc()
        sys.exit(1)
if __name__ == '__main__':
    main()
