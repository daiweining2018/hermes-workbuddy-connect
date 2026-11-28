"""生成媒体的临时文件清理（对应上游 `temp-files.ts`）。

## 为什么需要它

生成图片/视频只会 `mkdir + 写文件`，**从来没人删过**：目录每用一次多一个几 MB 的
文件，界面里没有任何地方提到它，升级或卸载也不清理。

## 为什么挂在"写入"上而不是启动时

宿主可能连续几天不重启，而那正是目录长大的时期。只在启动时扫一遍，等于在
"什么都没生成"的时段运行、在"真正需要"的时段缺席。所以清理挂在**刚刚创建了
一个新文件**的那次写入上：目录每次要变大之前先被削一次。

## 为什么所有失败都吞掉

这是家务，不是功能。只读目录、文件被别的进程占着、清理器正在扫——这些都不能把
一次**已经成功**的生成变成错误，因为调用方此刻手里已经有可用的文件了。
所以整个流程尽力而为，返回删除数量给测试用，不抛。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Iterable

#: 每个临时目录保留多少个最新文件。
TEMP_MEDIA_KEEP = 20

#: 只清理这些扩展名——目录里可能有别的东西，不该被顺手删掉。
DEFAULT_EXTENSIONS = (".png", ".mp4")


def media_dir() -> Path:
    root = os.environ.get("WORKBUDDY_STATE_DIR")
    base = Path(root) if root else Path.home() / ".workbuddy2api"
    return base / "media"


def prune(directory: Path | str | None = None, *, keep: int = TEMP_MEDIA_KEEP,
          extensions: Iterable[str] = DEFAULT_EXTENSIONS) -> int:
    """删掉 `directory` 里最旧的文件，保留最新的 `keep` 个。返回删除数量。

    排序用 **mtime** 而不是文件名：图片名里带 ISO 时间戳、视频名还带 URL 尾巴，
    一旦有第二个生成器写进同一目录，字符串排序就不可靠了。
    """
    path = Path(directory) if directory else media_dir()
    exts = tuple(extensions)
    try:
        names = [name for name in os.listdir(path) if name.endswith(exts)]
    except OSError:
        return 0  # 不存在或读不了：没什么可清，也不是错误
    if len(names) <= keep:
        return 0

    dated: list[tuple[float, Path]] = []
    for name in names:
        target = path / name
        try:
            dated.append((target.stat().st_mtime, target))
        except OSError:
            # 在 listdir 与 stat 之间消失，或根本 stat 不了：当作最旧的先删
            dated.append((0.0, target))
    dated.sort(key=lambda item: item[0], reverse=True)

    removed = 0
    for _mtime, target in dated[max(0, keep):]:
        try:
            target.unlink()
            removed += 1
        except OSError:
            continue  # 被占用或没权限：留给下一次写入再试
    return removed


def prune_after_write(written: Path | str | None = None, *, keep: int = TEMP_MEDIA_KEEP) -> int:
    """一次写入之后顺手清理它所在目录（`written` 为空则用默认媒体目录）。"""
    directory = Path(written).parent if written else media_dir()
    return prune(directory, keep=keep)
