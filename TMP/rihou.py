#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
直播源聚合处理工具

流程：抓取 → 段级排除 → 内容行过滤 → 多维去重 → 按段输出

去重维度（可自由组合）：
  by_line        整行完全相同，只保留第一次            默认开
  by_url         播放地址相同，只保留第一次            默认开
  by_name        频道名相同，只保留第一次              默认关
配合：
  normalize_url  地址规范化后再比较（scheme/host 小写、去尾部斜杠、去 fragment）
  cross_genre    跨段共享去重集合（同一地址全局只出现一次）  默认开
"""

import os
import re
import sys
from typing import Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlsplit, urlunsplit

import requests

GENRE = "#genre#"

# 全局排除关键词定义（用于分类排除）
EXCLUDE_KEYWORDS = [
    "轮播", "测试", "赛事", "内网", "限", "歌曲", "移动",
    "联通", "私密", "少儿", "体育", "记录", "听书", "老年", "解说", "监控",
    "DJ", "加入", "(内)", "韩剧", "专用", "动漫", "非诚", "向前冲", "百分百",
    "集结号", "好野", "行不行", "更新", "国际影院", "专用", "上海综合", "江西综合",
    "电台", "定制", "综艺", "电视剧", "广场舞", "戏曲", "风景",
    "游戏", "梯", "TG", "三网2", "NBA", "直播", "四季", "内网", "测试", "更新",
    "點播",
]

# 行内容过滤关键词
CONTENT_FILTER_KEYWORDS = [
    "盗源", "DJ", "p3p", "shorturl", "更新", "group", "颜人中", "打赏", "购买",
    "河南网", "阜阳", "野草", "少儿", "广东体育", "\\", "iill.top", "凡人修仙传",
    "woshinibaba", "cfss.cc", "75.127.89.169", "ottiptv", "P2p", "111.56.90.5",
    "47.92.252.72", "合集", "huya", "douyu", "iptv.852851.xyz", "catvod",
]

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://")


def split_channel(line: str) -> Tuple[str, str]:
    """把 `频道名,地址` 拆成 (频道名, 地址)，没有逗号时地址为空"""
    idx = line.find(",")
    if idx < 0:
        return line.strip(), ""
    return line[:idx].strip(), line[idx + 1:].strip()


def extract_url(line: str) -> str:
    """
    从一行里提取播放地址，取不到返回空串。
    优先把逗号后的完整内容当地址（保留 rtmp://、webview:// 等协议，
    避免 webview://http://x 被误判成和 http://x 是同一个源）。
    """
    name, rest = split_channel(line)
    if rest and SCHEME_RE.match(rest):
        return rest
    m = URL_RE.search(line)
    return m.group(0).rstrip(",;") if m else ""


def normalize_url(url: str, ignore_query: bool = False) -> str:
    """
    地址规范化，让「写法不同但实际同一个源」能被识别：
      HTTP://A.COM/x/  ==  http://a.com/x  ==  http://a.com/x#frag
    """
    url = url.strip()
    if not url:
        return url

    # 一个频道挂多个地址（用 # 分隔）时逐段规范化
    if url.count("://") > 1 and "#" in url:
        return "#".join(normalize_url(u, ignore_query) for u in url.split("#"))

    try:
        parts = urlsplit(url)
    except ValueError:
        return url.lower()

    if not parts.scheme or not parts.netloc:
        return url.lower()

    return urlunsplit((
        parts.scheme.lower(),
        parts.netloc.lower(),
        parts.path.rstrip("/"),
        "" if ignore_query else parts.query,
        "",  # fragment 不参与比较
    ))


class Deduplicator:
    """多维去重器，保持首次出现顺序"""

    def __init__(self,
                 by_line: bool = True,
                 by_url: bool = True,
                 by_name: bool = False,
                 normalize: bool = True,
                 ignore_query: bool = False):
        self.by_line = by_line
        self.by_url = by_url
        self.by_name = by_name
        self.normalize = normalize
        self.ignore_query = ignore_query

        self._seen_line: Set[str] = set()
        self._seen_url: Set[str] = set()
        self._seen_name: Set[str] = set()
        self.stats = {"line": 0, "url": 0, "name": 0}

    def reset(self) -> None:
        self._seen_line.clear()
        self._seen_url.clear()
        self._seen_name.clear()

    def total(self) -> int:
        return sum(self.stats.values())

    def summary(self) -> str:
        parts = []
        if self.stats["line"]:
            parts.append(f"整行重复 {self.stats['line']}")
        if self.stats["url"]:
            parts.append(f"地址重复 {self.stats['url']}")
        if self.stats["name"]:
            parts.append(f"频道名重复 {self.stats['name']}")
        return "、".join(parts) if parts else "无重复"

    def is_duplicate(self, line: str) -> Optional[str]:
        """命中重复返回维度名，否则登记各维度 key 并返回 None"""
        name, url = split_channel(line)
        if not SCHEME_RE.match(url):
            # 兼容 `名称 地址` 空格分隔、或整行就是地址的写法
            url = extract_url(line)

        candidates: List[Tuple[str, str]] = []
        if self.by_line:
            candidates.append(("line", line))
        if self.by_url and url:
            key = normalize_url(url, self.ignore_query) if self.normalize else url
            candidates.append(("url", key))
        if self.by_name and name:
            candidates.append(("name", name))

        for kind, key in candidates:
            if key in getattr(self, f"_seen_{kind}"):
                self.stats[kind] += 1
                return kind

        for kind, key in candidates:
            getattr(self, f"_seen_{kind}").add(key)
        return None


class TVSourceProcessor:
    def __init__(self,
                 by_line: bool = True,
                 by_url: bool = True,
                 by_name: bool = False,
                 normalize_url_flag: bool = True,
                 ignore_query: bool = False,
                 cross_genre_dedup: bool = True,
                 timeout: int = 30,
                 retries: int = 2):
        # 按 (url, genre_name) 对存储
        self.url_genre_pairs: List[Tuple[str, str]] = []
        # 按 genre 分组存储原始行
        self.genre_lines: Dict[str, List[str]] = {}

        self.session = requests.Session()
        self.session.headers.update({
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                          "AppleWebKit/537.36 (KHTML, like Gecko) "
                          "Chrome/120.0.0.0 Safari/537.36"
        })

        self.timeout = timeout
        self.retries = retries
        self.cross_genre_dedup = cross_genre_dedup
        self.dedup = Deduplicator(
            by_line=by_line,
            by_url=by_url,
            by_name=by_name,
            normalize=normalize_url_flag,
            ignore_query=ignore_query,
        )

    # ---------------- 配置解析 ----------------
    def parse_urls_config(self, urls_config: Sequence[str]) -> List[Tuple[str, str]]:
        """
        支持两种格式：
          1. 旧格式: ["url1", "url2", ...]
          2. 新格式: ["url1", "段名1", "url2", "段名2", ...]
        """
        pairs: List[Tuple[str, str]] = []
        i = 0
        while i < len(urls_config):
            url = urls_config[i]
            if i + 1 < len(urls_config) and not urls_config[i + 1].startswith("http"):
                genre = urls_config[i + 1]
                i += 2
            else:
                genre = "default"
                i += 1
            pairs.append((url, genre))

        self.url_genre_pairs = pairs
        print(f"URL配置解析: {len(pairs)}个源")
        for url, genre in pairs:
            print(f"  [{genre}] {url}")
        return pairs

    # ---------------- 抓取 ----------------
    def fetch_url_content(self, url: str) -> List[str]:
        last_err: Optional[Exception] = None
        for attempt in range(1, self.retries + 2):
            try:
                print(f"获取: {url}")
                resp = self.session.get(url, timeout=self.timeout)
                resp.raise_for_status()
                lines = [ln.strip() for ln in self._decode(resp).splitlines() if ln.strip()]
                print(f"  成功: {len(lines)} 行")
                return lines
            except Exception as exc:  # noqa: BLE001
                last_err = exc
                print(f"  第 {attempt} 次失败: {exc}")
        print(f"  最终失败: {last_err}")
        return []

    @staticmethod
    def _decode(resp: requests.Response) -> str:
        """优先按 UTF-8 严格解码，失败再依次尝试探测编码与 GB18030"""
        raw = resp.content
        for enc in ("utf-8", resp.apparent_encoding, "gb18030"):
            if not enc:
                continue
            try:
                return raw.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return raw.decode("utf-8", errors="replace")

    def fetch_multiple_urls(self, urls_config: Sequence[str]) -> bool:
        pairs = self.parse_urls_config(urls_config)
        total_lines = 0

        for url, genre in pairs:
            lines = self.fetch_url_content(url)
            if not lines:
                continue
            self.genre_lines.setdefault(genre, []).extend(lines)
            total_lines += len(lines)

        print(f"总计: {total_lines} 行, {len(self.genre_lines)} 个段")
        return total_lines > 0

    # ---------------- 段级排除 ----------------
    def remove_excluded_sections(self, lines: List[str]) -> List[str]:
        """整段丢弃：段名命中 EXCLUDE_KEYWORDS 的段，连标记行一起删除"""
        if not lines:
            return []

        result: List[str] = []
        excluded = False

        for line in lines:
            if GENRE in line:
                excluded = any(kw in line for kw in EXCLUDE_KEYWORDS)
                if excluded:
                    continue          # 被排除段的标记行也不保留
                result.append(line)
                continue

            if not excluded:
                result.append(line)

        return result

    # ---------------- 行过滤 + 去重 ----------------
    def remove_genre_lines_and_deduplicate(self, lines: List[str]) -> List[str]:
        """删除 genre 行 → 内容关键词过滤 → 多维去重"""
        result: List[str] = []
        filtered = 0
        duplicated = 0

        for line in lines:
            if GENRE in line:
                continue
            if not line.strip():
                continue

            lower = line.lower()
            if any(kw.lower() in lower for kw in CONTENT_FILTER_KEYWORDS):
                filtered += 1
                continue

            if self.dedup.is_duplicate(line):
                duplicated += 1
                continue

            result.append(line)

        print(f"  内容过滤 {filtered} 行 | 去重 {duplicated} 行 | 保留 {len(result)} 行")
        return result

    def process_genre_lines(self) -> Dict[str, List[str]]:
        processed: Dict[str, List[str]] = {}

        for genre, lines in self.genre_lines.items():
            print(f"\n处理段: {genre} ({len(lines)} 行)")

            # 每段独立去重时，先清空集合
            if not self.cross_genre_dedup:
                self.dedup.reset()

            filtered = self.remove_excluded_sections(lines)
            if not filtered:
                print("  排除后无内容")
                continue

            final = self.remove_genre_lines_and_deduplicate(filtered)
            if final:
                processed[genre] = final

        return processed

    # ---------------- 输出 ----------------
    def save_to_file(self, genre_lines: Dict[str, List[str]], filename: str) -> bool:
        """每个段以 `段名,#genre#` 开头，段间空一行"""
        try:
            content: List[str] = []
            for genre, lines in genre_lines.items():
                content.append(f"{genre},{GENRE}")
                content.extend(lines)
                content.append("")

            while content and content[-1] == "":
                content.pop()

            out_dir = os.path.dirname(filename)
            if out_dir:
                os.makedirs(out_dir, exist_ok=True)

            with open(filename, "w", encoding="utf-8") as f:
                f.write("\n".join(content) + "\n")

            file_size = os.path.getsize(filename)
            print(f"\n保存: {filename} ({len(content)}行, {file_size}字节)")
            for genre, lines in genre_lines.items():
                print(f"  [{genre}] {len(lines)} 个频道")
            return True
        except Exception as exc:  # noqa: BLE001
            print(f"保存失败: {exc}")
            return False

    # ---------------- 主流程 ----------------
    def process(self, output_file_path: str) -> bool:
        print("开始处理直播源")

        # URL配置：url, 段名 交替排列
        urls = [
            "https://raw.githubusercontent.com/WangMCweijia/m3u-auto/refs/heads/main/out/live.txt","hycg",
            "https://raw.githubusercontent.com/bj123sd/hycg/refs/heads/main/tv.txt","hycg",
            "http://wangziduoqing.com/yuan/zb.txt", "yuan",
            # "http://rihou.cc:555/gggg.nzk", "rihou",
            "https://raw.githubusercontent.com/fafa002/yf2025/refs/heads/main/yiyifafa.txt", "test",
            # "https://raw.githubusercontent.com/zxmlxw520/5566/refs/heads/main/cjdszb.txt", "test",
            "http://206.187.210.30/sf/yt.php?getlist=proxy", "YTDS",
            "http://62.210.89.250:24696/?list=txt", "rh",
            #"https://raw.githubusercontent.com/jack2713/mynew/refs/heads/main/TMP/temp.txt", "yuchen",
            "https://raw.githubusercontent.com/swhtv/1/refs/heads/main/swtvlive", "swtv",
            "https://raw.githubusercontent.com/pattry/iptv-action/refs/heads/master/output/ipv4/result.txt", "PT",
            "https://raw.githubusercontent.com/niefeng712/iptv-lunbo-auto/refs/heads/main/dist/all.txt","AUTO",
            "http://nas.jqcykj.com:88","jqcy",
            "https://raw.githubusercontent.com/q1017673817/iptvz/refs/heads/main/zubo_all.txt","组播",
        ]

        print(f"源URL: {len(urls)}个配置项")

        if not self.fetch_multiple_urls(urls):
            print("无内容可处理")
            return False

        raw_total = sum(len(v) for v in self.genre_lines.values())
        processed = self.process_genre_lines()
        if not processed:
            print("处理后无内容")
            return False

        final_total = sum(len(v) for v in processed.values())

        print("\n" + "=" * 50)
        print(f"原始 {raw_total} 行 → 最终 {final_total} 行")
        print(f"去重明细：{self.dedup.summary()}（共 {self.dedup.total()} 行）")
        print(f"去重范围：{'跨段全局' if self.cross_genre_dedup else '每段独立'}")
        print("=" * 50)

        return self.save_to_file(processed, output_file_path)


def main() -> None:
    output_file_path = "TMP/rihou.txt"

    processor = TVSourceProcessor(
        by_line=True,            # 整行完全相同 → 只留第一次
        by_url=True,             # 播放地址相同 → 只留第一次
        by_name=False,           # 频道名相同 → 只留第一次（需要就改 True）
        normalize_url_flag=True,  # 地址规范化后再比，避免 http://A.com/x/ 与 http://a.com/x 被当成两个
        ignore_query=False,      # True 则忽略 ?a=1 这类参数差异
        cross_genre_dedup=True,  # 同一地址在所有段中只出现一次
    )

    if processor.process(output_file_path) and os.path.exists(output_file_path):
        print(f"文件位置: {os.path.abspath(output_file_path)}")
        sys.exit(0)

    print("处理失败")
    sys.exit(1)


if __name__ == "__main__":
    main()
