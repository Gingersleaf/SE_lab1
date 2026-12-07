"""金额与日期的格式化、解析工具。

这个模块原先放在 ``shared_ledger/ui/widgets.py`` 里，但那一层依赖
``tkinter``，导致「纯逻辑」没法在没有图形环境的机器上测试——
例如 GitHub Actions 的 Linux 运行器上 ``actions/setup-python``
装出来的解释器并不带 tkinter。

因此把这一组**与界面无关**的纯函数单独拆出来：

- 界面层从本模块导入（``ui/widgets.py`` 也重新导出，老代码不受影响）；
- 单元测试可以直接 ``from shared_ledger.support.formatting import parse_amount``，
  不需要图形环境。

拆分的依据是任务书 2.2.1 的要求：单元测试要能在任意环境下执行。
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from typing import List, Optional, Tuple


def format_money(value: Decimal) -> str:
    """把金额格式化为带货币符号的字符串。

    :param value: 金额。
    :return: 形如 ``¥1,234.56`` 的字符串。
    """
    return f"¥{Decimal(str(value)):,.2f}"


def format_amount(value: Decimal) -> str:
    """把金额格式化为不带货币符号的字符串。

    :param value: 金额。
    :return: 形如 ``1,234.56`` 的字符串。
    """
    return f"{Decimal(str(value)):,.2f}"


def format_signed(value: Decimal) -> str:
    """把带符号的金额格式化为字符串。

    :param value: 金额，正数带 ``+`` 号。
    :return: 形如 ``+1,234.56`` 的字符串。
    """
    number = Decimal(str(value))
    prefix = "+" if number > 0 else ""
    return f"{prefix}{number:,.2f}"


def parse_amount(text: str) -> Optional[Decimal]:
    """解析用户输入的金额。

    ``Decimal`` 能把 ``NaN``、``Infinity`` 也解析成功，但它们不是有效金额：
    ``NaN`` 与零比较会抛 ``decimal.InvalidOperation``，``Infinity`` 的
    指数是字符串、在做精度判断时会抛 ``TypeError``。因此这里显式拒绝
    一切非有限值，交由调用方按「输入非法」处理。

    :param text: 输入文本。
    :return: 解析成功返回金额，否则返回 ``None``。
    """
    cleaned = (text or "").strip().replace(",", "")
    if not cleaned:
        return None
    try:
        value = Decimal(cleaned)
    except (InvalidOperation, ValueError):
        return None
    if not value.is_finite():
        return None
    return value


def parse_date(text: str) -> Optional[date]:
    """解析用户输入的日期。

    :param text: 输入文本，格式为 ``YYYY-MM-DD``。
    :return: 解析成功返回日期，否则返回 ``None``。
    """
    cleaned = (text or "").strip()
    if not cleaned:
        return None
    try:
        return datetime.strptime(cleaned, "%Y-%m-%d").date()
    except ValueError:
        return None


def month_range(back: int, end: Optional[date] = None) -> List[str]:
    """返回最近若干个月份字符串。

    :param back: 回溯的月份数。
    :param end: 结束日期，默认为今天。
    :return: 由早到晚的月份列表，格式为 ``YYYY-MM``。
    """
    moment = end or date.today()
    months: List[str] = []
    year, month = moment.year, moment.month
    for _ in range(max(1, back)):
        months.append(f"{year:04d}-{month:02d}")
        month -= 1
        if month == 0:
            year, month = year - 1, 12
    months.reverse()
    return months


def shift_month(month: str, offset: int) -> str:
    """把月份字符串前后平移若干个月。

    :param month: 月份字符串，格式为 ``YYYY-MM``。
    :param offset: 平移量，正数向后、负数向前。
    :return: 平移后的月份字符串。
    """
    year, mon = (int(part) for part in month.split("-"))
    total = year * 12 + (mon - 1) + offset
    return f"{total // 12:04d}-{total % 12 + 1:02d}"


def month_bounds(month: str) -> Tuple[date, date]:
    """返回某个月的第一天与最后一天。

    :param month: 月份字符串，格式为 ``YYYY-MM``。
    :return: ``(起始日期, 结束日期)``。
    """
    year, mon = (int(part) for part in month.split("-"))
    start = date(year, mon, 1)
    if mon == 12:
        end = date(year, 12, 31)
    else:
        end = date.fromordinal(date(year, mon + 1, 1).toordinal() - 1)
    return start, end
