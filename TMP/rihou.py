#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
直播源聚合处理工具

流程：抓取 → 段级排除 → 内容行过滤 → 多维去重 → 输出（原始段名|频道名,地址）

输出格式：每行 `原始段名|频道名,地址`
  例：卫视|重庆卫视,http://38.75.136.137:98/gslb/dsdqca/cqwshd.m3u8?auth=test20251009
  段名 = 源文件里该行所属的 `#genre#` 分段名（如 卫视 / 央视 / 地方）
  当源文件没有任何 `#genre#` 分段时，段名回退为配置里该 URL 对应的组名
  （配置组名此时仅作来源标识，不进入正常输出行的前缀）

去重维度（可自由组合）：
  by_line        整行完全相同，只保留第一次            默认开
  by_url         播放地址相同，只保留第一次            默认开
  by_name        频道名相同，只保留第一次              默认关
配合：
  normalize_url  地址规范化后再比较
  cross_genre    跨段共享去重集合（同一地址全局只出现一次）  默认开
"""

import os
import re
import sys
from collections import OrderedDict
from typing import Dict, List, Optional, Sequence, Set, Tuple
from urllib.parse import urlsplit, urlunsplit

import requests

GENRE = "#genre#"

# 输出目录与文件名
TMP_DIR = "TMP"
OUTPUT_NAME = "rihou.txt"

# 全局排除关键词定义（用于分类排除）
EXCLUDE_KEYWORDS = [
    "轮播", "测试", "移动", "赛事", "内网", "限", "歌曲", "移动",
    "联通", "私密", "少儿", "体育", "记录", "听书", "老年", "解说", "监控",
    "DJ", "加入", "(内)", "韩剧", "专用", "动漫", "非诚", "向前冲", "百分百",
    "集结号", "好野", "行不行", "更新", "国际影院", "专用", "上海综合", "江西综合",
    "虎牙", "斗鱼", "电台", "定制", "综艺", "电视剧", "广场舞", "戏曲", "风景",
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

# ==================== 规则集定义 ====================
RULE_SETS: Dict[str, Dict] = {
    "1": {
        "name": "严格（全量关键词）",
        "exclude_sections": EXCLUDE_KEYWORDS,
        "exclude_lines": CONTENT_FILTER_KEYWORDS,
    },
    "2": {
        "name": "轻度（不做段排除，只清推广行）",
        "exclude_sections": ["轮播","明星","移动","联通","内网",],
        "exclude_lines": [
            "盗源", "打赏", "购买", "shorturl", "更新", "group", "合集",
            "huya", "douyu", "catvod", "iill.top", "cfss.cc",
        ],
    },
}

DEFAULT_RULE_SET = "1"

URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
SCHEME_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.\-]*://")


def split_channel(line: str) -> Tuple[str, str]:
    """把 `频道名,地址` 拆成 (频道名, 地址)，没有逗号时地址为空"""
    idx = line.find(",")
    if idx < 0:
        return line.strip(), ""
    return line[:idx].strip(), line[idx + 1:].strip()


def extract_url(line: str) -> str:
    """从一行里提取播放地址，取不到返回空串"""
    name, rest = split_channel(line)
    if rest and SCHEME_RE.match(rest):
        return rest
    m = URL_RE.search(line)
    return m.group(0).rstrip(",;") if m else ""


def normalize_url(url: str, ignore_query: bool = False) -> str:
    """地址规范化，让写法不同但实际同一个源能被识别"""
    url = url.strip()
    if not url:
        return url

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


def extract_genre_name(line: str) -> str:
    """从 `段名,#genre#` 这样的标记行中提取段名"""
    name = line.replace(GENRE, "").strip()
    name = name.strip(",").strip()
    return name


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
        # 统一存储：每项 (原始段名, 频道行) —— 频道行是 `频道名,地址`
        self.all_lines: List[Tuple[str, str]] = []
        self.total_raw_lines = 0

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
    def parse_urls_config(self, urls_config: Sequence) -> List[Tuple[str, str, str]]:
        """支持三种写法，返回 [(url, 兜底组名, 规则集ID), ...]"""
        pairs: List[Tuple[str, str, str]] = []
        i = 0
        n = len(urls_config)

        while i < n:
            item = urls_config[i]

            if isinstance(item, (tuple, list)):
                url = str(item[0])
                genre = str(item[1]) if len(item) > 1 else "default"
                rule = str(item[2]) if len(item) > 2 else DEFAULT_RULE_SET
                i += 1
                pairs.append((url, genre, rule))
                continue

            url = str(item)
            i += 1
            genre = "default"
            rule = DEFAULT_RULE_SET

            if i < n and isinstance(urls_config[i], str):
                nxt = urls_config[i]
                if not nxt.startswith("http") and nxt not in RULE_SETS:
                    genre = nxt
                    i += 1

            if i < n and isinstance(urls_config[i], str) and urls_config[i] in RULE_SETS:
                rule = urls_config[i]
                i += 1

            pairs.append((url, genre, rule))

        self.url_genre_pairs = pairs
        print(f"URL配置解析: {len(pairs)} 个源")
        for url, genre, rule in pairs:
            name = RULE_SETS.get(rule, {}).get("name", "未定义")
            print(f"  [{genre}] 规则集{rule}({name})  {url}")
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
        raw = resp.content
        for enc in ("utf-8", resp.apparent_encoding, "gb18030"):
            if not enc:
                continue
            try:
                return raw.decode(enc)
            except (UnicodeDecodeError, LookupError):
                continue
        return raw.decode("utf-8", errors="replace")

    def _get_rule_set(self, rule_id: str) -> Dict:
        rule_set = RULE_SETS.get(rule_id)
        if rule_set is None:
            print(f"  警告: 规则集 {rule_id} 未定义，回退到规则集 {DEFAULT_RULE_SET}")
            rule_set = RULE_SETS[DEFAULT_RULE_SET]
        return rule_set

    def fetch_multiple_urls(self, urls_config: Sequence) -> bool:
        pairs = self.parse_urls_config(urls_config)
        total_raw = 0
        total_kept = 0

        for url, fallback_group, rule in pairs:
            lines = self.fetch_url_content(url)
            if not lines:
                continue

            raw_count = len(lines)
            rule_set = self._get_rule_set(rule)

            # 1) 段过滤 + 提取每行的原始段名（元组形式）
            items = self.remove_excluded_sections(
                lines, rule_set["exclude_sections"], fallback_group
            )
            after_section = len(items)

            # 2) 行内容过滤（保留段名标签）
            items = self.filter_content_lines(items, rule_set["exclude_lines"])

            print(f"  规则集{rule}: {raw_count} 行 → 段排除后 {after_section} 行 "
                  f"→ 行过滤后 {len(items)} 行")

            if not items:
                print("  过滤后无内容，跳过该源")
                continue

            self.all_lines.extend(items)
            total_raw += raw_count
            total_kept += len(items)

        self.total_raw_lines = total_raw
        groups = {g for g, _ in self.all_lines}
        print(f"总计: 原始 {total_raw} 行 → 规则过滤后 {total_kept} 行, "
              f"{len(groups)} 个段")
        return total_kept > 0

    # ---------------- 过滤（由规则集驱动，保留段名元信息） ----------------
    def remove_excluded_sections(self,
                                 lines: List[str],
                                 exclude_words: Sequence[str],
                                 fallback_group: str) -> List[Tuple[str, str]]:
        """
        段过滤 + 段名提取。
        返回 [(段名, 频道行), ...]：
          - 遇到 `段名,#genre#` 行时更新当前段名（并判断整段是否被排除）
          - 被排除的段：段名标记行与段内所有行一起丢弃
          - 未排除的段：只输出频道行，段名标记行本身不再输出（段名作为元信息携带）
          - 若源文件开头就没有 #genre#（纯 URL 列表），全部使用 fallback_group 作为段名
        exclude_words 为空时不做段排除，但仍会正确提取段名。
        """
        if not lines:
            return []

        result: List[Tuple[str, str]] = []
        excluded = False
        current_group = fallback_group
        exclude_lower = [kw.lower() for kw in exclude_words] if exclude_words else []

        for line in lines:
            if GENRE in line:
                # 段标记行：更新段名 + 判断是否整段排除
                current_group = extract_genre_name(line) or fallback_group
                excluded = any(kw.lower() in line.lower() for kw in exclude_lower)
                continue

            if excluded:
                continue

            result.append((current_group, line))

        return result

    def filter_content_lines(self,
                             items: List[Tuple[str, str]],
                             exclude_words: Sequence[str]) -> List[Tuple[str, str]]:
        """行过滤：对频道行匹配关键词，命中丢弃；段名标签保持不变"""
        if not items:
            return []
        if not exclude_words:
            return list(items)

        lowered = [kw.lower() for kw in exclude_words]
        return [
            (group, ln) for group, ln in items
            if not any(kw in ln.lower() for kw in lowered)
        ]

    # ---------------- 去重 + 拼输出行 ----------------
    def process_lines(self) -> List[str]:
        """
        对 self.all_lines 去重，返回最终输出行列表。
        每行格式：`段名|频道名,地址`
        去重范围由 cross_genre_dedup 决定：
          True  → 跨段全局去重（同一地址只保留第一次出现的那一行）
          False → 按段独立去重（每段内部单独维护去重集合）
        """
        if not self.all_lines:
            return []

        results: List[str] = []

        if self.cross_genre_dedup:
            print(f"\n全局去重（跨段）: {len(self.all_lines)} 行")
            dup = 0
            for group, line in self.all_lines:
                if self.dedup.is_duplicate(line):
                    dup += 1
                    continue
                results.append(f"{group}|{line}")
            print(f"  去重 {dup} 行 | 保留 {len(results)} 行")
        else:
            grouped: "OrderedDict[str, List[str]]" = OrderedDict()
            for group, line in self.all_lines:
                grouped.setdefault(group, []).append(line)

            for group, lines in grouped.items():
                self.dedup.reset()
                print(f"\n处理段: {group} ({len(lines)} 行)")
                dup = 0
                for line in lines:
                    if self.dedup.is_duplicate(line):
                        dup += 1
                        continue
                    results.append(f"{group}|{line}")
                print(f"  去重 {dup} 行 | 保留 {len(lines) - dup} 行")

        return results

    # ---------------- 输出 ----------------
    def save_to_file(self, lines: List[str], filename: str) -> bool:
        """每行格式：段名|频道名,地址；不再有 #genre# 分段"""
        try:
            out_dir = os.path.dirname(filename)
            if out_dir:
                os.makedirs(out_dir, exist_ok=True)

            with open(filename, "w", encoding="utf-8") as f:
                f.write("\n".join(lines) + "\n")

            file_size = os.path.getsize(filename)
            print(f"\n保存: {os.path.abspath(filename)} "
                  f"({len(lines)}行, {file_size}字节)")

            group_count: Dict[str, int] = {}
            for line in lines:
                group = line.split("|", 1)[0]
                group_count[group] = group_count.get(group, 0) + 1
            for g, c in group_count.items():
                print(f"  [{g}] {c} 个频道")

            return True
        except Exception as exc:  # noqa: BLE001
            print(f"保存失败: {exc}")
            return False

    # ---------------- 主流程 ----------------
    def process(self) -> bool:
        print("开始处理直播源")

        # (URL, 兜底组名, 规则集ID)
        # 注：兜底组名仅当该源文件内部没有 #genre# 分段时，用作输出前缀；
        #     有 #genre# 分段时，输出前缀一律使用原始段名。
        urls = [
            ("http://wangziduoqing.com/yuan/zb.txt", "yuan", "2"),
            # ("http://rihou.cc:555/gggg.nzk", "rihou", "1"),
            ("https://raw.githubusercontent.com/fafa002/yf2025/refs/heads/main/yiyifafa.txt", "test", "1"),
            # ("https://raw.githubusercontent.com/zxmlxw520/5566/refs/heads/main/cjdszb.txt", "test", "1"),
            ("http://206.187.210.30/sf/yt.php?getlist=proxy", "YTDS", "2"),
            ("http://62.210.89.250:24696/?list=txt", "rh", "2"),
            ("https://raw.githubusercontent.com/jack2713/mynew/refs/heads/main/TMP/temp.txt", "yuchen", "1"),
            ("https://raw.githubusercontent.com/swhtv/1/refs/heads/main/swtvlive", "swtv", "1"),
            ("https://raw.githubusercontent.com/pattry/iptv-action/refs/heads/master/output/ipv4/result.txt", "PT", "1"),
        ]

        print(f"源URL: {len(urls)}个配置项")

        if not self.fetch_multiple_urls(urls):
            print("无内容可处理")
            return False

        raw_total = self.total_raw_lines or len(self.all_lines)
        processed = self.process_lines()
        if not processed:
            print("处理后无内容")
            return False

        final_total = len(processed)

        print("\n" + "=" * 50)
        print(f"原始 {raw_total} 行 → 最终 {final_total} 行")
        print(f"去重明细：{self.dedup.summary()}（共 {self.dedup.total()} 行）")
        print(f"去重范围：{'跨段全局' if self.cross_genre_dedup else '每段独立'}")
        print("=" * 50)

        return self.save_to_file(processed, os.path.join(TMP_DIR, OUTPUT_NAME))


def main() -> None:
    processor = TVSourceProcessor(
        by_line=True,
        by_url=True,
        by_name=False,
        normalize_url_flag=True,
        ignore_query=False,
        cross_genre_dedup=True,
    )

    output_path = os.path.join(TMP_DIR, OUTPUT_NAME)

    if processor.process() and os.path.exists(output_path):
        print(f"文件位置: {os.path.abspath(output_path)}")
        sys.exit(0)

    print("处理失败")
    sys.exit(1)


if __name__ == "__main__":
    main()
