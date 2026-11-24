#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
mihoyo-images.wiki — 米哈游角色图片资源统计生成器

扫描 mihoyo-images/normal-character 下的角色目录，统计图片数量与占用大小；角色 ID、
中文 / 英文名称、属性 / 命途等信息来自 gi.nanoka.cc 与 hsr.nanoka.cc，详情页链接按
游戏分开生成。输出文件全部平铺在 wiki 仓库根目录（GitHub wiki 页面名不能含 "/"）。

输出文件（自动生成，请勿手动编辑）：
  米哈游角色图片资源统计.md  总览：概览、分类占比、Top 10、待补齐提醒
  统计-全部角色.md            两款游戏全部角色明细
  统计-原神角色.md            原神角色明细
  统计-星铁角色.md            星穹铁道角色明细
  统计-待补齐角色.md          图片数少于阈值的角色
  统计-未匹配目录.md          nanoka 索引里找不到对应 ID 的目录
  角色名称与ID对照表.md       两个站点角色索引的自动快照

用法：
    python scripts/update_stats.py --source ../mihoyo-images --wiki .
    python scripts/update_stats.py --source ... --wiki . --repo anyliew/mihoyo-images
    python scripts/update_stats.py --source ... --wiki . --low-threshold 5
    python scripts/update_stats.py --source ... --wiki . --override "昔链=hsr:1415"

设计说明：
  - 仅标准库，GitHub Actions 无需 pip install；
  - 「最后更新」时间戳不参与变更判定，内容无变化时不写盘；
  - 目录名即角色名（不同于 ww_resources 的数字 ID），以规范化中文名匹配索引；
  - 目录名与索引中文名不一致时用 ALIASES / --override 指定，不自动模糊猜测；
  - 同名目录映射同一角色 ID 时，每个目录都单独计数（例如「昔涟」「昔链」）。
"""
from __future__ import annotations

import argparse
import json
import os
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path

SITES = {
    "原神": {
        "key": "gi",
        "site": "https://gi.nanoka.cc/character",
        "base": "https://static.nanoka.cc/gi",
        "detail": "https://gi.nanoka.cc/character/{id}",
    },
    "星铁": {
        "key": "hsr",
        "site": "https://hsr.nanoka.cc/character",
        "base": "https://static.nanoka.cc/hsr",
        "detail": "https://hsr.nanoka.cc/character/{id}",
    },
}
GAME_ORDER = list(SITES)

IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp"}

OUT_OVERVIEW = "米哈游角色图片资源统计.md"
OUT_ALL = "统计-全部角色.md"
OUT_GI = "统计-原神角色.md"
OUT_HSR = "统计-星铁角色.md"
OUT_LOW = "统计-待补齐角色.md"
OUT_UNMATCHED = "统计-未匹配目录.md"
OUT_CATALOG = "角色名称与ID对照表.md"
OUT_HOME = "Home.md"
OUT_SIDEBAR = "_Sidebar.md"

LEGACY_FILES = ["角色资源统计.md", "图片资源统计.md"]

MANAGED_PAGES = [
    OUT_OVERVIEW, OUT_ALL, OUT_GI, OUT_HSR, OUT_LOW, OUT_UNMATCHED,
    OUT_CATALOG, OUT_HOME, OUT_SIDEBAR,
]

DEFAULT_LOW_THRESHOLD = 5

# 目录名与索引名不一致时的显式映射。用户给的两个链接也固定写在这里兜底：
#   薇斯纳 -> gi/10000143   长夜月 -> hsr/1413
ALIASES = {
    "薇斯纳": ("原神", "10000143"),
    "长夜月": ("星铁", "1413"),
    "昔链": ("星铁", "1415"),       # 旧名 / 误写，对应「昔涟」
    "穹": ("星铁", "8001"),         # 星铁主角（男）
    "星": ("星铁", "8002"),         # 星铁主角（女）
    "空": ("原神", "10000134"),     # 原神旅行者（男）
    "荧": ("原神", "10000135"),     # 原神旅行者（女）
}

ELEMENT_ZH = {
    "Anemo": "风", "Pyro": "火", "Hydro": "水", "Electro": "雷",
    "Cryo": "冰", "Geo": "岩", "Dendro": "草",
}
WEAPON_ZH = {
    "WEAPON_SWORD_ONE_HAND": "单手剑", "WEAPON_CLAYMORE": "大剑",
    "WEAPON_BOW": "弓", "WEAPON_CROSSBOW": "弓", "WEAPON_CATALYST": "法器",
    "WEAPON_POLE": "长柄武器",
}
PATH_ZH = {
    "Knight": "骑士", "Rogue": "巡猎", "Mage": "法师", "Priest": "丰饶",
    "Warrior": "毁灭", "Warlock": "虚无", "Shaman": "同谐",
    "Memory": "记忆", "Eidolon": "记忆", "Elation": "欢愉",
}
DAMAGE_ZH = {
    "Physical": "物理", "Fire": "火", "Ice": "冰", "Lightning": "雷", "Thunder": "雷",
    "Wind": "风", "Imaginary": "虚数", "Quantum": "量子",
}

UA = "mihoyo-images-wiki-bot/1.0 (+https://github.com/anyliew/mihoyo-images)"
SGT = timezone(timedelta(hours=8))
DASH = "—"

if os.getenv("MIHOYO_WIKI_INSECURE") == "1":
    SSL_CTX = ssl._create_unverified_context()
else:
    SSL_CTX = ssl.create_default_context()


# ---------------------------------------------------------------------------
# 网络
# ---------------------------------------------------------------------------
def http_get(url: str, timeout: int = 30, retries: int = 4) -> bytes:
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(url, headers={
                "User-Agent": "Mozilla/5.0 (compatible; " + UA + ")",
                "Accept": "*/*",
            })
            with urllib.request.urlopen(req, timeout=timeout, context=SSL_CTX) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            last = e
            if e.code == 404:
                raise
        except Exception as e:  # noqa: BLE001
            last = e
        if i < retries - 1:
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"请求失败 {url}: {last}")


def get_json(url: str):
    return json.loads(http_get(url).decode("utf-8"))


def detect_versions() -> dict[str, str]:
    versions = {}
    for game, site in SITES.items():
        html = http_get(site["site"]).decode("utf-8", "replace")
        m = re.search(
            r"static\.nanoka\.cc/" + site["key"] + r"/([0-9]+(?:\.[0-9]+)+)/character\.json",
            html,
        )
        if not m:
            raise RuntimeError(f"无法从 {site['site']} 解析数据版本")
        versions[game] = m.group(1)
    return versions


def load_catalogs(versions: dict[str, str]) -> dict[str, dict[str, dict]]:
    out = {}
    for game, site in SITES.items():
        data = get_json(f"{site['base']}/{versions[game]}/character.json")
        if not isinstance(data, dict):
            raise RuntimeError(f"{game} character.json 结构异常")
        out[game] = data
    return out


# ---------------------------------------------------------------------------
# 名称 / 本地扫描
# ---------------------------------------------------------------------------
def clean(text) -> str:
    s = str(text or "")
    s = re.sub(r"<[^>]+>", "", s)
    s = re.sub(r"\{RUBY_[BE]#[^}]*\}", "", s)
    s = s.replace("\\n", " ").replace("\n", " ")
    return re.sub(r"\s+", " ", s).strip()


def norm(text) -> str:
    s = clean(text).casefold()
    return re.sub(r"[\s•·・・\-_.()（）\[\]【】「」'’\"“”]+", "", s)


def dir_image_stats(folder: Path) -> tuple[int, int]:
    count = size = 0
    if not folder.is_dir():
        return count, size
    for p in folder.rglob("*"):
        if p.is_file() and p.suffix.lower() in IMAGE_EXTS:
            try:
                count += 1
                size += p.stat().st_size
            except OSError:
                pass
    return count, size


def trait(game: str, meta: dict) -> str:
    if game == "原神":
        parts = []
        el = ELEMENT_ZH.get(meta.get("element"), clean(meta.get("element")) or DASH)
        weapon = WEAPON_ZH.get(meta.get("weapon"), clean(meta.get("weapon")) or DASH)
        if el and el != DASH:
            parts.append(el)
        if weapon and weapon != DASH:
            parts.append(weapon)
        return " / ".join(parts) or DASH
    parts = []
    dmg = DAMAGE_ZH.get(meta.get("damageType"), clean(meta.get("damageType")) or DASH)
    path = PATH_ZH.get(meta.get("baseType"), clean(meta.get("baseType")) or DASH)
    if dmg and dmg != DASH:
        parts.append(dmg)
    if path and path != DASH:
        parts.append(path)
    return " / ".join(parts) or DASH


def id_sort_key(cid):
    parts = re.split(r"[-.]", str(cid))
    return (0, int(parts[0])) if parts[0].isdigit() else (1, str(cid))


def build_index(catalogs: dict[str, dict[str, dict]]) -> dict[str, dict[str, str]]:
    """规范化中文名 -> {game: id}，同名形态取 ID 最小的基础角色"""
    index: dict[str, dict[str, str]] = {}
    for game, catalog in catalogs.items():
        for cid, meta in catalog.items():
            n = norm(meta.get("zh"))
            if not n:
                continue
            bucket = index.setdefault(n, {})
            current = bucket.get(game)
            if current is None or id_sort_key(cid) < id_sort_key(current):
                bucket[game] = str(cid)
    return index


def collect_rows(source: Path, catalogs: dict, index: dict, overrides: dict) -> list[dict]:
    pile = source / "normal-character"
    if not pile.is_dir():
        raise RuntimeError(f"未找到图片目录: {pile}")

    all_overrides = dict(ALIASES)
    all_overrides.update(overrides)

    rows = []
    for folder in sorted(pile.iterdir(), key=lambda p: p.name):
        if not folder.is_dir():
            continue
        name = folder.name
        count, size = dir_image_stats(folder)
        game = cid = None
        override = all_overrides.get(name)
        if override:
            game, cid = override
        else:
            candidates = index.get(norm(name), {})
            if candidates:
                game = GAME_ORDER[0] if GAME_ORDER[0] in candidates else next(iter(candidates))
                cid = candidates[game]
        meta = (catalogs.get(game, {}).get(cid) if game and cid else None) or {}
        rows.append({
            "dir": name,
            "name": name,
            "game": game,
            "id": str(cid) if cid else "",
            "en": clean(meta.get("en")) or DASH,
            "zh_index": clean(meta.get("zh")) or DASH,
            "trait": trait(game, meta) if game else DASH,
            "count": count,
            "size": size,
        })
    return rows


# ---------------------------------------------------------------------------
# Markdown
# ---------------------------------------------------------------------------
def fmt_size(n: int) -> str:
    if n >= 1024 ** 3:
        return f"{n / 1024 ** 3:.2f} GB"
    if n >= 1024 ** 2:
        return f"{n / 1024 ** 2:.2f} MB"
    if n >= 1024:
        return f"{n / 1024:.0f} KB"
    return f"{n} B"


def cell(text) -> str:
    return clean(text).replace("|", "\\|")


class Ctx:
    def __init__(self, versions: dict[str, str], now: str, repo: str, branch: str):
        self.versions = versions
        self.now = now
        self.repo = repo
        self.branch = branch
        self.wiki = f"https://github.com/{repo}/wiki"
        self.images = f"https://github.com/{repo}/tree/{branch}/normal-character"

    def url(self, page: str) -> str:
        # GitHub wiki 页面地址不带 .md 后缀
        return f"{self.wiki}/{re.sub(r'\.md$', '', page)}"

    def detail(self, row: dict) -> str:
        if not row["game"] or not row["id"]:
            return DASH
        site = SITES[row["game"]]
        return site["detail"].format(id=row["id"])

    def image_url(self, row: dict) -> str:
        return self.images + "/" + urllib.parse.quote(row["dir"], safe="")

    def nav(self) -> str:
        return (
            f"🏠 [首页]({self.url('Home')}) ｜ "
            f"📊 [统计总览]({self.url(OUT_OVERVIEW)}) ｜ "
            f"🔖 [角色对照]({self.url(OUT_CATALOG)}) ｜ "
            f"📦 [主仓库](https://github.com/{self.repo})"
        )

    def version_text(self) -> str:
        return " ｜ ".join(
            f"{game} `{ver}`（[{SITES[game]['site']}]({SITES[game]['site']})）"
            for game, ver in self.versions.items()
        )

    def header(self, title: str, subtitle: str = "") -> str:
        parts = [
            f"# {title}",
            "",
            "> 🤖 本页由 GitHub Actions 自动生成。",
            ">",
            f"> 最后更新：{self.now} (SGT) ｜ {self.version_text()} ｜ 统计目录：`normal-character`",
            "",
            self.nav(),
        ]
        if subtitle:
            parts += ["", subtitle]
        return "\n".join(parts) + "\n"

    def footer(self, extra: list[str] | None = None) -> str:
        bullets = [
            "- 统计口径：`normal-character/<角色名>/` 下所有图片（jpg / jpeg / png / webp / gif / bmp），**递归**统计子目录。",
            "- 角色 ID、中文 / 英文名与属性 / 命途来自 "
            "[gi.nanoka.cc](https://gi.nanoka.cc/character) 和 "
            "[hsr.nanoka.cc](https://hsr.nanoka.cc/character)；目录名与索引名不一致时使用显式映射。",
            "- 排序：原神在前、星铁在后，同游戏按角色 ID 升序（「待补齐」页按图片数量升序）。",
            "- 本页每次 `normal-character/` 变更后由 GitHub Actions 自动重建。",
        ]
        if extra:
            bullets = extra + bullets
        return "\n---\n\n## 说明\n\n" + "\n".join(bullets) + "\n"


def table(rows: list[dict], ctx: Ctx, low_threshold: int | None = None) -> str:
    head = (
        "| # | 角色 | 角色 ID | 游戏 | 属性 / 命途 | 图片数量 | 图片大小 | 角色详情 | 图片链接 |"
    )
    align = "| ---: | --- | --- | :-: | --- | ---: | ---: | :-: | :-: |"
    if low_threshold is not None:
        head += " 还需补足 |"
        align += " ---: |"
    lines = [head, align]
    total_count = total_size = 0
    for i, r in enumerate(rows, 1):
        total_count += r["count"]
        total_size += r["size"]
        # detail 列需要条件渲染，避免给未匹配目录凑一个假链接
        detail = f"[查看]({ctx.detail(r)})" if r["id"] else DASH
        line = (
            f"| {i} | {cell(r['name'])} | {r['id'] or DASH} | {r['game'] or DASH} "
            f"| {cell(r['trait'])} | {r['count']} | {fmt_size(r['size'])} "
            f"| {detail} | [查看]({ctx.image_url(r)}) |"
        )
        if low_threshold is not None:
            line += f" {max(0, low_threshold - r['count'])} |"
        lines.append(line)
    footer = (
        f"| | **合计（{len(rows)} 个目录）** | | | | **{total_count}** "
        f"| **{fmt_size(total_size)}** | | |"
    )
    if low_threshold is not None:
        footer += " |"
    lines.append(footer)
    return "\n".join(lines)


def section(title: str, rows: list[dict], ctx: Ctx, note: str = "",
            low_threshold: int | None = None) -> str:
    if not rows:
        return f"## {title}\n\n暂无数据。\n"
    cnt = sum(r["count"] for r in rows)
    size = sum(r["size"] for r in rows)
    head = f"## {title}\n\n"
    if note:
        head += f"> {note}\n\n"
    head += f"共 **{len(rows)}** 个目录，**{cnt}** 张图片，占用 **{fmt_size(size)}**。\n\n"
    return head + table(rows, ctx, low_threshold) + "\n"


def _render(parts: list[str]) -> str:
    return re.sub(r"\n{3,}", "\n\n", "\n".join(parts)).rstrip("\n") + "\n"


# ---------------------------------------------------------------------------
# 页面
# ---------------------------------------------------------------------------
def build_overview(rows: list[dict], ctx: Ctx, low_threshold: int) -> str:
    gi = [r for r in rows if r["game"] == "原神"]
    hsr = [r for r in rows if r["game"] == "星铁"]
    unmatched = [r for r in rows if not r["game"]]
    low = sorted([r for r in rows if r["count"] < low_threshold],
                 key=lambda r: (r["count"], r["dir"]))
    total_count = sum(r["count"] for r in rows)
    total_size = sum(r["size"] for r in rows)

    def pct(part: int) -> str:
        return f"{part / total_count * 100:.1f}%" if total_count else DASH

    def link(page: str, text: str) -> str:
        return f"[{text}]({ctx.url(page)})"

    out = [ctx.header(
        "米哈游角色图片资源统计",
        "本仓库 `normal-character/` 收录的原神 / 星穹铁道角色图片数量与体积盘点，"
        "按游戏分类列出，并标注需要补齐的目录。",
    )]
    out.append("## 概览\n")
    out.append("| 项目 | 数值 |")
    out.append("| --- | ---: |")
    out.append(f"| 角色目录总数 | {len(rows)} 个 |")
    out.append(f"| 原神角色 | {len(gi)} 位 |")
    out.append(f"| 星铁角色 | {len(hsr)} 位 |")
    out.append(f"| 未匹配目录 | {len(unmatched)} 个 |")
    out.append(f"| 图片总数 | {total_count} 张 |")
    out.append(f"| 图片总大小 | {fmt_size(total_size)} |")
    out.append(f"| 平均每目录 | {total_count / len(rows) if rows else 0:.1f} 张 |")
    out.append(f"| 待补齐目录（< {low_threshold} 张） | {len(low)} 个 |")
    out.append("")

    out.append("## 分类统计\n")
    out.append("| 分类 | 目录数 | 图片数量 | 图片大小 | 图片占比 | 明细 |")
    out.append("| --- | ---: | ---: | ---: | ---: | --- |")
    groups = [
        ("全部角色", OUT_ALL, rows),
        ("原神角色", OUT_GI, gi),
        ("星铁角色", OUT_HSR, hsr),
        (f"待补齐（< {low_threshold} 张）", OUT_LOW, low),
        ("未匹配目录", OUT_UNMATCHED, unmatched),
    ]
    for title, page, items in groups:
        cnt = sum(r["count"] for r in items)
        size = sum(r["size"] for r in items)
        out.append(
            f"| {title} | {len(items)} | {cnt} | {fmt_size(size)} | {pct(cnt)} "
            f"| {link(page, '查看')} |"
        )
    out.append("")

    top = sorted(rows, key=lambda r: (-r["count"], r["dir"]))[:10]
    out.append("## 图片数量 Top 10\n")
    out.append("| 排名 | 角色 | 角色 ID | 游戏 | 图片数量 | 图片大小 | 图片链接 |")
    out.append("| ---: | --- | --- | :-: | ---: | ---: | :-: |")
    for i, r in enumerate(top, 1):
        out.append(
            f"| {i} | {cell(r['name'])} | {r['id'] or DASH} | {r['game'] or DASH} "
            f"| {r['count']} | {fmt_size(r['size'])} | [查看]({ctx.image_url(r)}) |"
        )
    out.append("")

    out.append(f"## 待补齐提醒（< {low_threshold} 张）\n")
    if low:
        names = "、".join(f"{r['name']}（{r['count']} 张）" for r in low[:8])
        more = f" 等 **{len(low)}** 个目录" if len(low) > 8 else ""
        out.append(f"以下角色图片数量偏少，欢迎补充：{names}{more}。\n")
        out.append(f"完整清单见 {link(OUT_LOW, '待补齐目录')}。\n")
    else:
        out.append(f"当前所有目录图片数均 ≥ {low_threshold} 张，暂无需要补齐的角色。\n")

    if unmatched:
        names = "、".join(r["name"] for r in unmatched[:8])
        more = f" 等 **{len(unmatched)}** 个" if len(unmatched) > 8 else ""
        out.append(f"\n## 未匹配目录\n\n{names}{more} 未在 nanoka 角色索引中找到对应 ID；详见 {link(OUT_UNMATCHED, '未匹配目录')}。\n")

    out.append(ctx.footer())
    return _render(out)


def build_group_page(title: str, rows: list[dict], ctx: Ctx, intro: str) -> str:
    out = [ctx.header(title, intro), section(title, rows, ctx), ctx.footer()]
    return _render(out)


def build_low_page(rows: list[dict], ctx: Ctx, low_threshold: int) -> str:
    out = [ctx.header(
        "待补齐角色",
        f"图片数量少于 **{low_threshold}** 张的角色目录清单，按数量升序排列。"
        "「还需补足」列 = 达到阈值还差的张数。",
    )]
    if not rows:
        out.append(f"## 暂无待补齐角色\n\n当前所有目录图片数均已 ≥ {low_threshold} 张。\n")
    else:
        cnt = sum(r["count"] for r in rows)
        need = sum(max(0, low_threshold - r["count"]) for r in rows)
        out.append("## 待补齐清单\n")
        out.append(
            f"共 **{len(rows)}** 个目录，现有 **{cnt}** 张图片，"
            f"全部补齐到 {low_threshold} 张还需 **{need}** 张。\n"
        )
        out.append(table(rows, ctx, low_threshold))
        out.append("")
    out.append(ctx.footer([
        f"- 补齐方式：把图片放进 `normal-character/<角色名>/` 下，推送后本页自动更新。",
    ]))
    return _render(out)


def build_unmatched_page(rows: list[dict], ctx: Ctx) -> str:
    out = [ctx.header(
        "未匹配目录",
        "以下目录名在 gi.nanoka.cc / hsr.nanoka.cc 的角色索引中找不到对应中文名，"
        "因此没有角色 ID 与详情页链接；图片仍计入总统计。"
        "如果是别名或错字，可在 `scripts/update_stats.py` 的 `ALIASES` 中补充。",
    )]
    if rows:
        out.append("| 角色目录 | 图片数量 | 图片大小 | 图片链接 |")
        out.append("| --- | ---: | ---: | :-: |")
        for r in rows:
            out.append(
                f"| {cell(r['name'])} | {r['count']} | {fmt_size(r['size'])} "
                f"| [查看]({ctx.image_url(r)}) |"
            )
        out.append("")
    else:
        out.append("## 全部目录均已匹配\n")
    out.append(ctx.footer())
    return _render(out)


def build_catalog_page(catalogs: dict, rows: list[dict], ctx: Ctx) -> str:
    have: dict[tuple[str, str], int] = {}
    for r in rows:
        if r["game"] and r["id"]:
            key = (r["game"], r["id"])
            have[key] = have.get(key, 0) + r["count"]
    out = [ctx.header(
        "角色名称与 ID 对照表",
        "角色 ID 与中 / 英文名称以 [gi.nanoka.cc](https://gi.nanoka.cc/character) 和 "
        "[hsr.nanoka.cc](https://hsr.nanoka.cc/character) 为准，本页只是自动快照。",
    )]
    out.append("## 数据来源\n")
    for game, site in SITES.items():
        out.append(
            f"- {game}：索引 `{site['base']}/<数据版本>/character.json`，"
            f"当前 `{ctx.versions[game]}`，共 **{len(catalogs[game])}** 条"
        )
    out.append("")
    out.append("> 「本仓库图片数」列中 `—` 表示没有对应目录。\n")
    out.append("## 原神角色\n")
    out.append("| 角色 ID | 中文名 | 英文名 | 属性 / 武器 | 本仓库图片数 | 角色详情 |")
    out.append("| ---: | --- | --- | --- | ---: | :-: |")
    for cid, meta in sorted(catalogs["原神"].items(), key=lambda kv: kv[0]):
        n = have.get(("原神", str(cid)))
        detail = SITES["原神"]["detail"].format(id=cid)
        out.append(
            f"| {cid} | {cell(clean(meta.get('zh')))} | {cell(meta.get('en'))} "
            f"| {cell(trait('原神', meta))} | {n if n is not None else DASH} "
            f"| [查看]({detail}) |"
        )
    out.append("")
    out.append("## 星铁角色\n")
    out.append("| 角色 ID | 中文名 | 英文名 | 属性 / 命途 | 本仓库图片数 | 角色详情 |")
    out.append("| ---: | --- | --- | --- | ---: | :-: |")
    def hsr_key(item):
        cid = item[0]
        return (0, int(cid)) if str(cid).isdigit() else (1, str(cid))
    for cid, meta in sorted(catalogs["星铁"].items(), key=hsr_key):
        n = have.get(("星铁", str(cid)))
        detail = SITES["星铁"]["detail"].format(id=cid)
        out.append(
            f"| {cid} | {cell(clean(meta.get('zh')))} | {cell(meta.get('en'))} "
            f"| {cell(trait('星铁', meta))} | {n if n is not None else DASH} "
            f"| [查看]({detail}) |"
        )
    out.append("")
    out.append(ctx.footer())
    return _render(out)


def build_home(ctx: Ctx) -> str:
    out = [ctx.header(
        "米哈游资源库 · Wiki",
        "这里整理 **原神** 与 **星穹铁道** 角色图片素材的使用说明与资源统计。",
    )]
    out.append("## 🧭 分区\n")
    out.append("| 分区 | 你会在这里找到 |")
    out.append("| --- | --- |")
    out.append(f"| 📊 [资源统计]({ctx.url(OUT_OVERVIEW)}) | 角色图片数量与体积盘点、待补齐清单（每次更新自动刷新） |")
    out.append(f"| 📖 [全部角色]({ctx.url(OUT_ALL)}) | 两款游戏的角色目录、ID、属性 / 命途与图片链接 |")
    out.append(f"| 🔖 [角色对照]({ctx.url(OUT_CATALOG)}) | 角色 ID 与中 / 英文名称、属性对照 |")
    out.append("")
    out.append("## 📦 仓库里有什么\n")
    out.append("| 目录 | 内容 |")
    out.append("| --- | --- |")
    out.append(f"| [`normal-character/`]({ctx.images}) | 按角色名归档的原神 / 星铁角色面板图 |")
    out.append("")
    out.append("> 目录名就是角色名。角色 ID 与名字的对应关系见 "
               f"[角色名称与 ID 对照表]({ctx.url(OUT_CATALOG)})。\n")
    out.append("## 🤝 想补充素材？\n")
    out.append(f"1. 在 `normal-character/<角色名>/` 下放入图片；\n2. 提交 Pull Request；\n"
               f"3. 合并后 GitHub Actions 会自动重算统计页，[待补齐角色]({ctx.url(OUT_LOW)}) 同步更新。\n")
    out.append("## ⚠️ 声明\n")
    out.append("- 禁止将本仓库资源用于任何**商业用途**；\n"
               "- 素材版权归米哈游所有，如有侵权请通过 Issues 联系删除。\n")
    out.append(ctx.footer())
    return _render(out)


def build_sidebar(ctx: Ctx) -> str:
    return f"""### mihoyo-images

**📊 资源统计**（自动更新）

- [米哈游角色图片资源统计]({ctx.url(OUT_OVERVIEW)})
- [全部角色]({ctx.url(OUT_ALL)})
- [原神角色]({ctx.url(OUT_GI)})
- [星铁角色]({ctx.url(OUT_HSR)})
- [待补齐角色]({ctx.url(OUT_LOW)})
- [未匹配目录]({ctx.url(OUT_UNMATCHED)})

**🔖 参考**

- [角色名称与 ID 对照表]({ctx.url(OUT_CATALOG)})

---

[🏠 首页]({ctx.url('Home')}) ｜ [📦 主仓库](https://github.com/{ctx.repo})
"""


def build_all(rows: list[dict], catalogs: dict, ctx: Ctx, low_threshold: int) -> dict[str, str]:
    gi = [r for r in rows if r["game"] == "原神"]
    hsr = [r for r in rows if r["game"] == "星铁"]
    low = sorted([r for r in rows if r["count"] < low_threshold],
                 key=lambda r: (r["count"], r["dir"]))
    unmatched = [r for r in rows if not r["game"]]
    return {
        OUT_OVERVIEW: build_overview(rows, ctx, low_threshold),
        OUT_ALL: build_group_page(
            "全部角色", rows, ctx,
            f"`normal-character/` 下全部 {len(rows)} 个目录的图片数量与体积。",
        ),
        OUT_GI: build_group_page(
            "原神角色", gi, ctx, f"原神角色共 {len(gi)} 个目录。",
        ),
        OUT_HSR: build_group_page(
            "星铁角色", hsr, ctx, f"星穹铁道角色共 {len(hsr)} 个目录。",
        ),
        OUT_LOW: build_low_page(low, ctx, low_threshold),
        OUT_UNMATCHED: build_unmatched_page(unmatched, ctx),
        OUT_CATALOG: build_catalog_page(catalogs, rows, ctx),
        OUT_HOME: build_home(ctx),
        OUT_SIDEBAR: build_sidebar(ctx),
    }


# ---------------------------------------------------------------------------
def strip_time(text: str) -> str:
    return re.sub(r"最后更新：[^｜\n]*", "最后更新：", text)


def main() -> int:
    ap = argparse.ArgumentParser(description="生成 mihoyo-images wiki 统计页")
    ap.add_argument("--source", type=Path, required=True, help="mihoyo-images 仓库根目录")
    ap.add_argument("--wiki", type=Path, required=True, help="wiki 仓库根目录")
    ap.add_argument("--repo", default="anyliew/mihoyo-images", help="owner/repo")
    ap.add_argument("--branch", default="main", help="资源仓库分支，用于生成图片链接")
    ap.add_argument("--low-threshold", type=int, default=DEFAULT_LOW_THRESHOLD,
                    help=f"待补齐阈值（默认 {DEFAULT_LOW_THRESHOLD} 张）")
    ap.add_argument("--override", action="append", default=[], metavar="目录名=游戏:ID",
                    help="人工指定目录映射，如 '昔链=星铁:1415'")
    args = ap.parse_args()

    overrides = {}
    for item in args.override:
        if "=" not in item or ":" not in item:
            print(f"[警告] 忽略无效 --override: {item}", file=sys.stderr)
            continue
        name, target = item.split("=", 1)
        game, cid = target.split(":", 1)
        game, cid = game.strip(), cid.strip()
        if game in ("gi", "原神"):
            game = "原神"
        elif game in ("hsr", "星铁", "星穹铁道"):
            game = "星铁"
        if game not in SITES or not cid:
            print(f"[警告] 忽略无效 --override: {item}", file=sys.stderr)
            continue
        overrides[name.strip()] = (game, cid)

    versions = detect_versions()
    print("[信息] 数据版本: " + ", ".join(f"{k}={v}" for k, v in versions.items()))
    catalogs = load_catalogs(versions)
    print("[信息] 角色索引: " + ", ".join(f"{k}={len(v)}" for k, v in catalogs.items()))

    index = build_index(catalogs)
    rows = collect_rows(args.source, catalogs, index, overrides)
    matched = sum(1 for r in rows if r["game"])
    print(f"[信息] 角色目录: {len(rows)}，已匹配 {matched}，未匹配 {len(rows) - matched}")

    now = datetime.now(SGT).strftime("%Y-%m-%d %H:%M")
    ctx = Ctx(versions, now, args.repo, args.branch)
    pages = build_all(rows, catalogs, ctx, args.low_threshold)

    changed = []
    for rel, content in pages.items():
        out = args.wiki / rel
        out.parent.mkdir(parents=True, exist_ok=True)
        old = out.read_text(encoding="utf-8") if out.exists() else None
        if old is not None and strip_time(old) == strip_time(content):
            print(f"[跳过] 无变化: {rel}")
            continue
        out.write_text(content, encoding="utf-8", newline="\n")
        changed.append(rel)
        print(f"[写入] {rel}")

    for rel in MANAGED_PAGES:
        if rel in pages:
            continue
        p = args.wiki / rel
        if p.exists():
            p.unlink()
            changed.append(f"(删除) {rel}")
            print(f"[删除] 本次未生成 {rel}")

    for legacy in LEGACY_FILES:
        p = args.wiki / legacy
        if p.exists():
            p.unlink()
            changed.append(f"(删除) {legacy}")
            print(f"[删除] 旧文件 {legacy}")

    total_count = sum(r["count"] for r in rows)
    total_size = sum(r["size"] for r in rows)
    print(f"[统计] 目录 {len(rows)} 个 ｜ 图片 {total_count} 张 ｜ 占用 {fmt_size(total_size)}")
    print(f"[结果] {'更新 %d 个文件' % len(changed) if changed else '全部页面均无变化'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
