#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
DSZB / DIYP 直播源抓取脚本（GitHub Actions 版）
流程：
  1. 请求配置分发地址，解析服务器 host
  2. POST /data.php?tm 获取加密文本
  3. 按 NativeCrypto.decryptData 规则拆分 key / 密文 / IV
  4. AES-128-CBC 解密 + 去 PKCS7 填充（纯 Python 实现，无需第三方加密库）
  5. 还原换行，清理 #genre# 行的下划线后缀
  6. 解析频道分类与频道地址，校验后写入 TMP/dszb.txt
输出：仅 TMP/dszb.txt（IPTV 分类格式）
用法：
  python dszb_fetch.py              # 正常抓取
  python dszb_fetch.py --check      # 只检查服务端数据版本
  python dszb_fetch.py -o 目录      # 自定义输出目录
"""

import argparse
import collections
import json
import os
import re
import sys
import tempfile
import time
from datetime import datetime
from urllib.parse import urlparse

import requests

# ============================ 配置区 ============================
CONFIG = {
    # 配置分发地址，返回纯文本服务器地址
    "config_url": "https://baidu69.oss-cn-shanghai.aliyuncs.com/baidu10.properties",
    # 兜底服务器地址（配置地址不可用时使用）
    "fallback_host": "http://120.220.76.78:2206",
    # 接口路径
    "data_path": "/data.php?tm",
    "version_path": "/getdataver.php",
    # 请求体固定字段
    "request_payload": {
        "region": "",
        "mac": "02:00:00:00:00:00",
        "androidid": "0123456789abcdef",
        "model": "Pixel",
        "nettype": "wifi",
        "rand": "8b14ecf6ae028f9b6d25fa547eabad85",
    },
    "user_agent": "okhttp/3.12.0",
    "timeout": 25,
    "retries": 3,
    # 输出：仓库根目录下的 TMP/dszb.txt（相对路径以仓库根为准，不是脚本所在目录）
    "output_dir": "TMP",
    "output_name": "dszb.txt",
    # #genre# 行段名含下划线时，去掉下划线及其后内容（我的收藏_7212 -> 我的收藏）
    "strip_genre_underscore": True,
    # 校验下限
    "min_channels": 50,
    "required_categories": ["央视频道"],
}
# ================================================================

SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))


def resolve_project_root():
    """
    定位仓库根目录，保证 TMP 始终是仓库根的 TMP：
      1. GitHub Actions 下直接用 GITHUB_WORKSPACE
      2. 本地向上查找包含 .git 的目录
      3. 脚本不在 TMP 里就用脚本目录，否则退回上一级
    """
    ws = os.environ.get("GITHUB_WORKSPACE")
    if ws and os.path.isdir(ws):
        return os.path.abspath(ws)

    cur = SCRIPT_DIR
    for _ in range(5):
        if os.path.exists(os.path.join(cur, ".git")):
            return cur
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent

    if os.path.basename(SCRIPT_DIR).upper() == "TMP":
        return os.path.dirname(SCRIPT_DIR)
    return SCRIPT_DIR


PROJECT_ROOT = resolve_project_root()


def log(msg):
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


# ============================ AES-128 解密（纯 Python） ============================
_SBOX = bytes.fromhex(
    "637c777bf26b6fc53001672bfed7ab76ca82c97dfa5947f0add4a2af9ca472c0"
    "b7fd9326363ff7cc34a5e5f171d8311504c723c31896059a071280e2eb27b275"
    "09832c1a1b6e5aa0523bd6b329e32f8453d100ed20fcb15b6acbbe394a4c58cf"
    "d0efaafb434d338545f9027f503c9fa851a3408f929d38f5bcb6da2110fff3d2"
    "cd0c13ec5f974417c4a77e3d645d197360814fdc222a908846eeb814de5e0bdb"
    "e0323a0a4906245cc2d3ac629195e479e7c8376d8dd54ea96c56f4ea657aae08"
    "ba78252e1ca6b4c6e8dd741f4bbd8b8a703eb5664803f60e613557b986c11d9e"
    "e1f8981169d98e949b1e87e9ce5528df8ca1890dbfe6426841992d0fb054bb16"
)
_INV_SBOX = bytearray(256)
for _i, _v in enumerate(_SBOX):
    _INV_SBOX[_v] = _i
_INV_SBOX = bytes(_INV_SBOX)

_RCON = [0x01, 0x02, 0x04, 0x08, 0x10, 0x20, 0x40, 0x80, 0x1B, 0x36]


def _xtime(a):
    a <<= 1
    if a & 0x100:
        a = (a ^ 0x1B) & 0xFF
    return a


def _gmul(a, b):
    p = 0
    for _ in range(8):
        if b & 1:
            p ^= a
        hi = a & 0x80
        a = (a << 1) & 0xFF
        if hi:
            a ^= 0x1B
        b >>= 1
    return p


_MUL9 = [_gmul(i, 9) for i in range(256)]
_MUL11 = [_gmul(i, 11) for i in range(256)]
_MUL13 = [_gmul(i, 13) for i in range(256)]
_MUL14 = [_gmul(i, 14) for i in range(256)]


def _key_expansion(key):
    """AES-128 密钥扩展，返回 11 组轮密钥，每组 16 字节。"""
    w = [list(key[i * 4:i * 4 + 4]) for i in range(4)]
    for i in range(4, 44):
        temp = list(w[i - 1])
        if i % 4 == 0:
            temp = temp[1:] + temp[:1]
            temp = [_SBOX[b] for b in temp]
            temp[0] ^= _RCON[i // 4 - 1]
        w.append([w[i - 4][j] ^ temp[j] for j in range(4)])
    return [bytes(sum(w[r * 4:r * 4 + 4], [])) for r in range(11)]


def _inv_shift_rows(s):
    # 状态按列优先存放：index = row + 4 * col，行 r 右移 r 位
    for r in range(1, 4):
        row = [s[r + 4 * c] for c in range(4)]
        row = row[-r:] + row[:-r]
        for c in range(4):
            s[r + 4 * c] = row[c]


def _inv_mix_columns(s):
    for c in range(4):
        i = 4 * c
        a0, a1, a2, a3 = s[i], s[i + 1], s[i + 2], s[i + 3]
        s[i] = _MUL14[a0] ^ _MUL11[a1] ^ _MUL13[a2] ^ _MUL9[a3]
        s[i + 1] = _MUL9[a0] ^ _MUL14[a1] ^ _MUL11[a2] ^ _MUL13[a3]
        s[i + 2] = _MUL13[a0] ^ _MUL9[a1] ^ _MUL14[a2] ^ _MUL11[a3]
        s[i + 3] = _MUL11[a0] ^ _MUL13[a1] ^ _MUL9[a2] ^ _MUL14[a3]


def _add_round_key(s, rk):
    for i in range(16):
        s[i] ^= rk[i]


def _inv_cipher(block, round_keys):
    s = list(block)
    _add_round_key(s, round_keys[10])
    for rnd in range(9, 0, -1):
        _inv_shift_rows(s)
        s = [_INV_SBOX[b] for b in s]
        _add_round_key(s, round_keys[rnd])
        _inv_mix_columns(s)
    _inv_shift_rows(s)
    s = [_INV_SBOX[b] for b in s]
    _add_round_key(s, round_keys[0])
    return bytes(s)


def aes128_cbc_decrypt(key, iv, data):
    if len(key) != 16 or len(iv) != 16:
        raise ValueError("AES-128 要求 key 和 IV 均为 16 字节")
    if len(data) % 16:
        raise ValueError(f"密文长度不是 16 的整数倍：{len(data)}")
    rk = _key_expansion(key)
    out = bytearray()
    prev = iv
    for i in range(0, len(data), 16):
        blk = data[i:i + 16]
        dec = _inv_cipher(blk, rk)
        out.extend(a ^ b for a, b in zip(dec, prev))
        prev = blk
    return bytes(out)


def pkcs7_unpad(data):
    if not data:
        raise ValueError("解密结果为空")
    pad = data[-1]
    if not 1 <= pad <= 16 or data[-pad:] != bytes([pad]) * pad:
        raise ValueError(f"PKCS7 填充校验失败（pad={pad}）")
    return data[:-pad]


# ============================ 抓取流程 ============================
def resolve_host(session):
    """请求配置地址，取第一行 http(s) 地址作为 host，失败则回退。"""
    for attempt in range(1, CONFIG["retries"] + 1):
        try:
            r = session.get(CONFIG["config_url"], timeout=CONFIG["timeout"])
            if r.status_code == 200:
                for line in (x.strip() for x in r.text.splitlines()):
                    if line.startswith(("http://", "https://")):
                        log(f"配置地址解析到 host：{line}")
                        return line.rstrip("/")
            log(f"配置地址返回异常（HTTP {r.status_code}），第 {attempt} 次")
        except Exception as e:
            log(f"配置地址请求失败（{e}），第 {attempt} 次")
        time.sleep(attempt * 2)
    log(f"配置地址不可用，使用兜底 host：{CONFIG['fallback_host']}")
    return CONFIG["fallback_host"].rstrip("/")


def fetch_version(session, host):
    try:
        r = session.get(host + CONFIG["version_path"], timeout=CONFIG["timeout"])
        r.raise_for_status()
        return r.text.strip()
    except Exception as e:
        log(f"版本检查失败（{e}）")
        return None


def fetch_encrypted(session, host):
    url = host + CONFIG["data_path"]
    form = {"data": json.dumps(CONFIG["request_payload"], separators=(",", ":"))}
    last_err = None
    for attempt in range(1, CONFIG["retries"] + 1):
        try:
            r = session.post(url, data=form, timeout=CONFIG["timeout"])
            r.raise_for_status()
            text = r.text.strip().lstrip("\ufeff")
            if len(text) < 200:
                raise ValueError(f"返回内容过短（{len(text)} 字节）：{text[:120]}")
            if not re.fullmatch(r"[0-9a-fA-F]+", text[0x27:-0x20]):
                raise ValueError(f"返回内容不符合密文格式：{text[:80]}")
            log(f"抓取成功：{len(text)} 字节")
            return text
        except Exception as e:
            last_err = e
            log(f"抓取失败（{e}），第 {attempt} 次")
            time.sleep(attempt * 2)
    raise RuntimeError(f"抓取直播源数据失败：{last_err}")


def decrypt_payload(text):
    """
    还原 NativeCrypto.decryptData：
      key  = text[0x14:0x24]（16 字节 ASCII）
      密文 = hex(text[0x27 : -0x20])
      IV   = hex(text[-0x20:])
      AES-128-CBC + PKCS7
    """
    n = len(text)
    if n < 0x67:
        raise ValueError(f"密文长度不足：{n}")
    if (n - 0x47) % 2 != 0:
        raise ValueError(f"密文长度结构异常：{n}")

    key = text[0x14:0x24].encode("ascii")
    iv = bytes.fromhex(text[-0x20:])
    ct = bytes.fromhex(text[0x27:-0x20])

    raw = pkcs7_unpad(aes128_cbc_decrypt(key, iv, ct))
    plain = raw.decode("utf-8", "replace")
    # 服务器把换行转义成了字面量 \r\n
    plain = plain.replace("\\r\\n", "\n").replace("\\n", "\n")
    plain = plain.replace("\r\n", "\n").replace("\r", "\n")
    log(f"解密成功：{len(raw)} 字节明文")
    return plain


def clean_genre_lines(plain):
    """
    #genre# 行如果段名带下划线后缀（如 我的收藏_7212、会员频道1_7212），
    去掉下划线及其后的内容，只保留下划线前的段名。
    其他行原样保留，行序不变。
    """
    if not CONFIG["strip_genre_underscore"]:
        return plain

    out = []
    changed = 0
    for line in plain.split("\n"):
        if "#genre#" not in line:
            out.append(line)
            continue

        body, _, tail = line.partition("#genre#")
        name = body.strip().rstrip(",").strip()
        raw_name = name
        if "_" in name:
            candidate = name.split("_", 1)[0].strip()
            # 下划线前为空时保留原名，避免产生空分类
            if candidate:
                name = candidate
                changed += 1
        if name != raw_name:
            log(f"分类名去后缀：{raw_name} -> {name}")
        out.append(f"{name},#genre#{tail}")

    if changed:
        log(f"共清理 {changed} 个含下划线的分类名")
    return "\n".join(out)


def parse_channels(plain):
    """解析 IPTV 文本。段名只取 #genre# 之前的部分，忽略其后的附加参数。"""
    categories = []
    rows = []
    cur = None
    for line in plain.split("\n"):
        line = line.strip()
        if not line:
            continue
        if "#genre#" in line:
            cur = line.split("#genre#", 1)[0].strip().rstrip(",").strip()
            categories.append([cur, 0])
            continue
        if cur is None or "," not in line:
            continue
        name, url = line.split(",", 1)
        name, url = name.strip(), url.strip()
        if not name or "://" not in url:
            continue
        rows.append((cur, name, url))
        categories[-1][1] += 1
    log(f"解析完成：{len(categories)} 个分类，{len(rows)} 条直播源")
    return categories, rows


def validate(categories, rows):
    errors = []
    if len(rows) < CONFIG["min_channels"]:
        errors.append(f"条目 {len(rows)} 少于下限 {CONFIG['min_channels']}")
    names = [c for c, _ in categories]
    for need in CONFIG["required_categories"]:
        if need not in names:
            errors.append(f"缺少关键分类：{need}")
    bad = [u for _, _, u in rows
           if not re.match(r"^(https?|rtmp|rtmps|rtsp|udp|rtp)://", u, re.I)]
    if len(bad) > len(rows) * 0.05:
        errors.append(f"非法协议地址过多：{len(bad)} 条")
    if errors:
        raise ValueError("数据校验未通过：" + "；".join(errors))
    log("数据校验通过")


def atomic_write(path, content):
    d = os.path.dirname(path) or "."
    os.makedirs(d, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=d, suffix=".tmp")
    os.close(fd)
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            f.write(content)
        os.replace(tmp, path)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


def write_txt(plain):
    out_dir = CONFIG["output_dir"]
    if not os.path.isabs(out_dir):
        out_dir = os.path.join(PROJECT_ROOT, out_dir)
    path = os.path.abspath(os.path.join(out_dir, CONFIG["output_name"]))
    atomic_write(path, plain.strip() + "\n")
    size = os.path.getsize(path)
    log(f"仓库根目录：{PROJECT_ROOT}")
    log(f"已写入 {path}（{size} 字节）")
    return path, size


def write_step_summary(categories, rows, size):
    """在 GitHub Actions 里输出任务摘要，本地运行自动跳过。"""
    summary_file = os.environ.get("GITHUB_STEP_SUMMARY")
    if not summary_file:
        return
    lines = [
        "## 直播源抓取结果",
        "",
        f"- 抓取时间：{datetime.now():%Y-%m-%d %H:%M:%S}",
        f"- 分类数：{len(categories)}",
        f"- 直播源条目：{len(rows)}",
        f"- 文件大小：{size} 字节",
        "",
        "| 频道分类 | 条数 |",
        "|---|---:|",
    ]
    for c, n in categories:
        lines.append(f"| {c} | {n} |")
    try:
        with open(summary_file, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
    except Exception as e:
        log(f"写入 step summary 失败（{e}）")


def main():
    ap = argparse.ArgumentParser(description="抓取 DSZB 直播源列表")
    ap.add_argument("--check", action="store_true", help="只检查服务端数据版本")
    ap.add_argument("-o", "--output-dir", help="输出目录，默认 TMP")
    args = ap.parse_args()

    if args.output_dir:
        CONFIG["output_dir"] = args.output_dir

    session = requests.Session()
    session.headers.update({
        "User-Agent": CONFIG["user_agent"],
        "Accept": "*/*",
        "Content-Type": "application/x-www-form-urlencoded",
    })

    host = resolve_host(session)
    ver = fetch_version(session, host)
    if ver:
        log(f"服务端数据版本：{ver[:200]}")
    if args.check:
        log("仅检查模式，结束")
        return 0

    text = fetch_encrypted(session, host)
    plain = decrypt_payload(text)
    plain = clean_genre_lines(plain)
    categories, rows = parse_channels(plain)
    validate(categories, rows)
    path, size = write_txt(plain)
    write_step_summary(categories, rows, size)
    log("完成")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as e:
        log(f"失败：{e}")
        sys.exit(1)
