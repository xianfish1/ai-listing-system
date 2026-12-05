"""商品文件夹里操作员自己写好的标题文件（``标题.txt`` / ``title.txt`` / ``英文产品标题.txt``…）。

导入商品时如果商品目录里有这个文件，就直接用文件内容当商品标题，不再让 AI
另写一个。约定：

- 只认放商品目录根下的 ``.txt``：名字里带「标题」，或者去空白/下划线/连字符后
  是 ``title`` / ``titles`` / ``product_title`` / ``english_title`` 这类英文名
  （大小写不敏感）。其它 ``.txt`` 一律忽略，防止把备注、素材清单误当标题。
- 文件里可能写了多个候选标题（例如「选项1 / 选项2」+ 中文说明）：只挑像英文
  标题的行，第一条当默认标题，其余留给维护弹窗里点选。没有像样英文标题行时
  退回老规则——取第一条非空行。
- 编码先按 UTF-8（带不带 BOM 都行）读，失败再按 Windows 记事本默认的
  GBK/GB18030 读。
"""
from __future__ import annotations

import re
from pathlib import Path


TITLE_FILE_NAMES = ("标题.txt", "title.txt")
_TITLE_ENGLISH_STEMS = {
    "title",
    "titles",
    "producttitle",
    "englishtitle",
    "englishtitles",
    "listingtitle",
}
# 「选项1（88字符）」「方案 2」「Option 3」这类行是候选标题的序号，不是标题本身。
_OPTION_MARKER = re.compile(r"^(选项|方案|标题|option|title)\s*[0-9０-９一二三四五六七八九十]", re.IGNORECASE)
# 「中文：…」「英文: …」「备注：…」是说明行，不参与标题候选。
_LABEL_LINE = re.compile(r"^(中文|英文|说明|备注|摘要|描述|cn|en|zh|desc|note)\s*[:：]", re.IGNORECASE)


def is_title_file_name(value: str) -> bool:
    """文件名的最后一段是不是标题文件（大小写不敏感）。"""
    name = Path(str(value or "")).name.strip()
    if not name.casefold().endswith(".txt"):
        return False
    stem = Path(name).stem.strip()
    if not stem:
        return False
    if "标题" in stem:
        return True
    return re.sub(r"[\s_\-]+", "", stem).casefold() in _TITLE_ENGLISH_STEMS


def find_title_file(root: str | Path) -> Path | None:
    folder = Path(str(root or ""))
    if not folder.is_dir():
        return None
    try:
        entries = sorted(folder.iterdir(), key=lambda item: item.name)
    except OSError:
        return None
    candidates: list[Path] = []
    for entry in entries:
        try:
            if entry.is_file() and is_title_file_name(entry.name):
                candidates.append(entry)
        except OSError:
            continue
    if not candidates:
        return None
    # 同时存在多个标题文件时优先约定名（标题.txt / title.txt），其次按文件名序。
    candidates.sort(key=lambda item: (item.name.casefold() not in {name.casefold() for name in TITLE_FILE_NAMES}, item.name))
    return candidates[0]


def read_title_file(root: str | Path) -> str:
    """返回商品目录里标题文件的默认标题；没有文件或读不到内容时返回 ``""``。"""
    titles = read_title_candidates(root)
    return titles[0] if titles else ""


def read_title_candidates(root: str | Path) -> list[str]:
    """返回标题文件里的全部候选标题（第一条是默认标题），去重保序。"""
    path = find_title_file(root)
    if path is None:
        return []
    try:
        raw = path.read_bytes()
    except OSError:
        return []
    lines = [" ".join(line.split()) for line in _decode(raw).splitlines()]
    titles: list[str] = []
    seen: set[str] = set()
    for line in lines:
        title = _title_like_line(line)
        if not title or title.casefold() in seen:
            continue
        seen.add(title.casefold())
        titles.append(title)
    if titles:
        return titles
    # 没有英文标题行（例如操作员直接写了中文标题）：沿用老规则取第一条非空行。
    for line in lines:
        if line:
            return [line]
    return []


def _title_like_line(line: str) -> str:
    """看起来像英文商品标题的行才算候选；序号/说明/商品名标题行都跳过。"""
    if len(line) < 8 or _OPTION_MARKER.match(line) or _LABEL_LINE.match(line):
        return ""
    letters = sum(1 for char in line if "a" <= char.casefold() <= "z")
    if letters < 5:
        return ""
    ascii_ratio = sum(1 for char in line if 32 <= ord(char) < 127) / len(line)
    if ascii_ratio < 0.85:
        # 「ND00016 时透无一郎」这类商品名/中文说明不参与候选。
        return ""
    return line


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8-sig", "gb18030"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", errors="replace")
