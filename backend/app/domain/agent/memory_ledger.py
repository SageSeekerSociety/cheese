"""项目记忆整理（dream）的巡检入口。

`agent/periodic.py` 的 `memory dream` 巡检是整理唯一的入口：它叫
`ChatService.sweep_memory_dreams`，那一行委托到这里。整理读项目里的会话记录，
从中提取、并进记录所在的那一个作用域，写入走记忆的写入边界
（`memory.files_store`）。读会话记录的整理还没有接上，所以这一圈巡检不整理任何
项目，什么都不写。
"""


async def sweep_dreams() -> dict:
    """巡检一圈：这一圈不整理任何项目（见模块开头）。"""
    return {"dreams": 0, "failed": 0}
