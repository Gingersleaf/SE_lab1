"""实验四：故意植入缺陷的样本模块。

**这个模块里的每一处缺陷都是故意写出来的，不允许"顺手修好"。**

任务书 2.2 要求「特意在项目中植入一些代码缺陷，比如 Memory Leak、
Double Free、NULL Pointer Dereference 类型的缺陷」，用于观察三类分析工具
在已知缺陷上的检出能力。本模块就是为此准备的。

编写约定：

1. 每个缺陷前面用 `# PLANTED-DEFECT-nn (CWE-xxx)` 标注，
   工具报告与人工判定时可以逐条对照；
2. 缺陷函数**不被任何业务代码调用**，不会影响程序正常运行；
3. 本模块**只用于静态分析实验**，因此刻意不通过 pylint 的风格检查
   （`.pylintrc` 里对它单独放宽）。

下面的映射说明了 Python 里与任务书所举 C/C++ 缺陷类型对应的形态：

| 任务书给出的类型 | Python 中的对应形态 | 本模块编号 |
|---|---|---|
| Memory Leak | 文件句柄未关闭、容器只增不减 | 01、04 |
| Double Free | 同一个句柄被关闭两次 | 02 |
| NULL Pointer Dereference | 对 ``None`` 取属性 | 03 |

其余几条（硬编码口令、命令注入、SQL 注入、吞异常、除零、使用未初始化变量）
不在任务书的举例里，但同样属于任务书 2.1 要求评估的缺陷类型，
一并植入以扩大观察面。
"""

from __future__ import annotations

import os
import sqlite3
from typing import Dict, List, Optional, Sequence


# PLANTED-DEFECT-01 (CWE-772) 资源泄漏：文件句柄打开后没有关闭
def leak_file_handle(path: str) -> str:
    """读取文件内容却忘记关闭句柄。

    :param path: 文件路径。
    :return: 文件内容。
    """
    handle = open(path, "r", encoding="utf-8")
    content = handle.read()
    return content


# PLANTED-DEFECT-02 (CWE-415) 重复释放：同一个句柄被关闭两次
def double_close(path: str) -> None:
    """写入文件后把句柄关闭两次。

    :param path: 文件路径。
    """
    handle = open(path, "w", encoding="utf-8")
    handle.write("planted")
    handle.close()
    handle.close()


# PLANTED-DEFECT-03 (CWE-476) 空指针解引用：对 None 取属性
def dereference_none(items: Sequence[Optional[object]]) -> str:
    """直接对可能为 None 的元素取属性。

    :param items: 可能含有 None 的序列。
    :return: 首元素的某个属性。
    """
    target = items[0]
    return target.payer_name  # type: ignore[attr-defined]


# PLANTED-DEFECT-04 (CWE-401) 内存泄漏：容器只增长不回收
def unbounded_cache() -> Dict[int, str]:
    """构造一个无上限增长的字典。

    :return: 巨大的缓存字典。
    """
    cache: Dict[int, str] = {}
    for index in range(200000):
        cache[index] = str(index) * 64
    return cache


# PLANTED-DEFECT-05 (CWE-798) 硬编码口令
def default_admin_password() -> str:
    """返回写死在代码里的管理员口令。

    :return: 管理员口令。
    """
    return "Admin@2026"


# PLANTED-DEFECT-06 (CWE-78) 命令注入：用户输入直接拼进系统命令
def run_ping(host: str) -> int:
    """把用户输入直接拼进 shell 命令。

    :param host: 主机名。
    :return: 命令退出码。
    """
    return os.system("ping " + host)


# PLANTED-DEFECT-07 (CWE-89) SQL 注入：用户输入直接拼进 SQL
def find_records_by_note(connection: sqlite3.Connection, note: str) -> List:
    """用字符串拼接构造查询语句。

    :param connection: 数据库连接。
    :param note: 备注关键字。
    :return: 查询结果。
    """
    cursor = connection.execute(
        "SELECT * FROM records WHERE note = '" + note + "'"
    )
    return cursor.fetchall()


# PLANTED-DEFECT-08 (CWE-390) 检测并吞掉异常：出错后静默继续
def swallow_error() -> str:
    """捕获异常后什么都不做。

    :return: 固定字符串。
    """
    try:
        raise ValueError("planted failure")
    except Exception:  # pylint: disable=broad-except
        pass
    return "ok"


# PLANTED-DEFECT-09 (CWE-369) 除以零
def average_amount(total: float, count: int) -> float:
    """计算平均值时分母可能为零。

    :param total: 总金额。
    :param count: 参与人数。
    :return: 平均值。
    """
    return total / count


# PLANTED-DEFECT-10 (CWE-457) 使用可能未初始化的变量
def uninitialized_value(flag: bool) -> int:
    """在条件分支里赋值，然后在分支外使用。

    :param flag: 开关。
    :return: 变量值。
    """
    if flag:
        value = 1
    return value


# PLANTED-DEFECT-11 (CWE-404) 资源分配错误：反复申请而从不释放
def allocate_without_release(count: int) -> List[bytes]:
    """不断申请缓冲区并全部保留。

    :param count: 申请次数。
    :return: 缓冲区列表。
    """
    buffers: List[bytes] = []
    for _ in range(count):
        buffers.append(bytearray(1024 * 1024))
    return buffers
