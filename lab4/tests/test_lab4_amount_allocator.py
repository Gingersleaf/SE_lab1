"""实验四单元测试：金额校验与分摊算法子功能。

任务书 2.2.1 要求「从该项目中选择 1 个子功能，测试覆盖率达到 80% 以上
或测试用例达到 10 条以上」。本文件选择 **金额校验与分摊算法**
（``shared_ledger/support/amount_allocator.py``）作为被测子功能，
理由是：

1. 它是支撑层里被记录、统计、结算三个服务共同调用的横切组件，
   算错一分钱会同时污染三处统计口径；
2. 它是纯函数式的，没有数据库依赖，既适合做白盒覆盖率分析，
   也适合作为模糊测试的入口；
3. 它的边界条件密集（除不尽的余数、精度、零人与重复成员），
   适合用判定覆盖与条件覆盖来度量测试的充分性。

本文件用 pytest 编写（实验三的用例是 unittest 风格，两者互不冲突：
``unittest discover`` 只收集 ``TestCase`` 子类，不会收���这些函数式用例）。

覆盖的边界包括：

- 金额必须大于零、至多两位小数、非有限值（NaN / Infinity）被拒；
- 单笔 500000.00 元上限只在提交阶段生效（草稿阶段允许超限）；
- 预算金额不受单笔上限约束；
- 分摊人数下限、重复成员被拒；
- 除不尽的余数归给**加入账本最早**的那一位；
- 分摊金额之和必须等于记录金额。

运行方式（在项目根目录 ``源代码/`` 下执行）::

    python -m pytest tests/test_lab4_amount_allocator.py -v
    python -m pytest tests/test_lab4_amount_allocator.py --cov=shared_ledger.support.amount_allocator --cov-report=term-missing
"""

from __future__ import annotations

from datetime import datetime, timedelta
from decimal import Decimal

import pytest

from shared_ledger.domain.errors import ValidationError
from shared_ledger.support.amount_allocator import (
    AmountAllocator,
    Participant,
    ShareAllocation,
)

BASE_TIME = datetime(2026, 11, 1, 8, 0, 0)


def make_participants(count: int, *, interval_minutes: int = 10):
    """构造一组加入时间依次递增的参与者。

    :param count: 参与者数量。
    :param interval_minutes: 相邻两人的加入时间间隔（分钟）。
    :return: 参与者列表。
    """
    return [
        Participant(
            member_id=f"M{index}",
            joined_at=BASE_TIME + timedelta(minutes=index * interval_minutes),
        )
        for index in range(count)
    ]


# ======================================================================
# 一、金额校验
# ======================================================================
class TestValidateAmount:
    """``AmountAllocator.validate_amount`` 的边界测试。"""

    def test_normal_amount_is_accepted(self):
        """普通金额通过校验并被归一化到两位小数。"""
        assert AmountAllocator.validate_amount(Decimal("12.5")) == Decimal("12.50")

    def test_amount_accepts_string_input(self):
        """字符串形式的金额也能被正确解析。"""
        assert AmountAllocator.validate_amount("0.10") == Decimal("0.10")

    def test_zero_amount_is_rejected(self):
        """金额为零必须被拒绝。"""
        with pytest.raises(ValidationError, match="必须大于零"):
            AmountAllocator.validate_amount(Decimal("0.00"))

    def test_negative_amount_is_rejected(self):
        """负数金额必须被拒绝。"""
        with pytest.raises(ValidationError, match="必须大于零"):
            AmountAllocator.validate_amount(Decimal("-1.00"))

    def test_three_decimal_places_are_rejected(self):
        """超过两位小数必须被拒绝（判定覆盖：精度分支）。"""
        with pytest.raises(ValidationError, match="最多保留两位小数"):
            AmountAllocator.validate_amount(Decimal("1.234"))

    def test_exactly_two_decimal_places_are_accepted(self):
        """恰好两位小数是合法边界。"""
        assert AmountAllocator.validate_amount(Decimal("1.23")) == Decimal("1.23")

    def test_nan_is_rejected(self):
        """NaN 不是有效数字，必须被拒绝。"""
        with pytest.raises(ValidationError, match="不是有效数字"):
            AmountAllocator.validate_amount(Decimal("NaN"))

    def test_infinity_is_rejected(self):
        """Infinity 不是有效数字，必须被拒绝。"""
        with pytest.raises(ValidationError, match="不是有效数字"):
            AmountAllocator.validate_amount(Decimal("Infinity"))

    def test_non_numeric_string_is_rejected(self):
        """无法解析为数字的字符串必须被拒绝。"""
        with pytest.raises(ValidationError, match="不是有效数字"):
            AmountAllocator.validate_amount("abc")

    def test_amount_over_limit_is_rejected_when_checking(self):
        """超过单笔上限且开启上限校验时被拒绝。"""
        with pytest.raises(ValidationError, match="超出单笔限额"):
            AmountAllocator.validate_amount(Decimal("500000.01"))

    def test_amount_at_limit_is_accepted(self):
        """恰好等于上限是合法边界。"""
        assert AmountAllocator.validate_amount(Decimal("500000.00")) == Decimal("500000.00")

    def test_amount_over_limit_is_allowed_for_draft(self):
        """草稿阶段关闭上限校验时，超限金额可以保存（REQ-018）。"""
        value = AmountAllocator.validate_amount(
            Decimal("800000.00"), check_limit=False
        )
        assert value == Decimal("800000.00")

    def test_limit_is_still_checked_in_draft_mode(self):
        """草稿模式下仍然校验正数与精度，只是不校验上限。"""
        with pytest.raises(ValidationError, match="必须大于零"):
            AmountAllocator.validate_amount(Decimal("0"), check_limit=False)

    def test_custom_field_name_appears_in_message(self):
        """提示语里使用调用方指定的字段名。"""
        with pytest.raises(ValidationError, match="预算金额"):
            AmountAllocator.validate_budget_amount(Decimal("-1"))


# ======================================================================
# 二、预算金额校验
# ======================================================================
class TestValidateBudgetAmount:
    """``AmountAllocator.validate_budget_amount`` 的边界测试。"""

    def test_budget_amount_is_normalized(self):
        """预算金额被归一化到两位小数。"""
        assert AmountAllocator.validate_budget_amount(Decimal("3.5")) == Decimal("3.50")

    def test_budget_amount_has_no_upper_limit(self):
        """预算金额不受单笔 500000.00 元上限约束（REQ-028）。"""
        value = AmountAllocator.validate_budget_amount(Decimal("999999.99"))
        assert value == Decimal("999999.99")

    def test_budget_zero_is_rejected(self):
        """预算金额为零必须被拒绝。"""
        with pytest.raises(ValidationError, match="必须大于零"):
            AmountAllocator.validate_budget_amount(Decimal("0"))

    def test_budget_negative_is_rejected(self):
        """预算金额为负必须被拒绝。"""
        with pytest.raises(ValidationError, match="必须大于零"):
            AmountAllocator.validate_budget_amount(Decimal("-0.01"))

    def test_budget_three_decimals_are_rejected(self):
        """预算金额超过两位小数必须被拒绝。"""
        with pytest.raises(ValidationError, match="最多保留两位小数"):
            AmountAllocator.validate_budget_amount(Decimal("1.001"))

    def test_budget_nan_is_rejected(self):
        """预算金额为 NaN 必须被拒绝。"""
        with pytest.raises(ValidationError, match="必须大于零"):
            AmountAllocator.validate_budget_amount(Decimal("NaN"))

    def test_budget_non_numeric_is_rejected(self):
        """预算金额不是有效数字时被拒绝。"""
        with pytest.raises(ValidationError, match="不是有效数字"):
            AmountAllocator.validate_budget_amount("不是数字")


# ======================================================================
# 三、均摊算法
# ======================================================================
class TestSplitEvenly:
    """``AmountAllocator.split_evenly`` 的边界测试。"""

    def test_even_split_has_no_remainder_holder(self):
        """整除时每份金额相同且没有余数归属者。"""
        result = AmountAllocator.split_evenly(Decimal("90.00"), make_participants(3))
        assert [item.amount for item in result] == [
            Decimal("30.00"),
            Decimal("30.00"),
            Decimal("30.00"),
        ]
        assert not any(item.is_remainder_holder for item in result)

    def test_remainder_goes_to_earliest_joiner(self):
        """除不尽时余数整体归给加入账本最早的一位（REQ-019）。"""
        participants = make_participants(3)
        result = AmountAllocator.split_evenly(Decimal("100.00"), participants)
        assert [item.amount for item in result] == [
            Decimal("33.34"),
            Decimal("33.33"),
            Decimal("33.33"),
        ]
        assert AmountAllocator.is_remainder_holder(result) == "M0"
        assert result[0].is_remainder_holder is True

    def test_remainder_holder_is_earliest_by_join_time_not_list_order(self):
        """余数归属由加入时间决定，与传入顺序无关（条件覆盖）。"""
        participants = make_participants(3)
        shuffled = [participants[2], participants[0], participants[1]]
        result = AmountAllocator.split_evenly(Decimal("100.00"), shuffled)
        holder = AmountAllocator.is_remainder_holder(result)
        assert holder == "M0"
        by_member = {item.member_id: item.amount for item in result}
        assert by_member["M0"] == Decimal("33.34")

    def test_same_join_time_falls_back_to_list_order(self):
        """加入时间完全相同时，按传入顺序决定余数归属。"""
        moment = BASE_TIME
        participants = [
            Participant(member_id="A", joined_at=moment),
            Participant(member_id="B", joined_at=moment),
        ]
        result = AmountAllocator.split_evenly(Decimal("10.01"), participants)
        assert AmountAllocator.is_remainder_holder(result) == "A"
        by_member = {item.member_id: item.amount for item in result}
        assert by_member["A"] == Decimal("5.01")
        assert by_member["B"] == Decimal("5.00")

    def test_single_participant_takes_everything(self):
        """只有一名参与者时全部金额归他，且没有余数。"""
        result = AmountAllocator.split_evenly(Decimal("12.34"), make_participants(1))
        assert len(result) == 1
        assert result[0].amount == Decimal("12.34")
        assert result[0].is_remainder_holder is False

    def test_allocation_order_matches_input_order(self):
        """返回顺序与传入的参与者顺序一致。"""
        participants = make_participants(4)
        result = AmountAllocator.split_evenly(Decimal("10.00"), participants)
        assert [item.member_id for item in result] == ["M0", "M1", "M2", "M3"]

    def test_zero_participants_is_rejected(self):
        """没有任何参与者参与分摊必须被拒绝。"""
        with pytest.raises(ValidationError, match="至少需要一名成员参与分摊"):
            AmountAllocator.split_evenly(Decimal("10.00"), [])

    def test_duplicate_participants_are_rejected(self):
        """同一名成员出现两次必须被拒绝。"""
        participants = make_participants(2)
        duplicated = [participants[0], participants[0]]
        with pytest.raises(ValidationError, match="重复人员"):
            AmountAllocator.split_evenly(Decimal("10.00"), duplicated)

    def test_total_amount_is_preserved_for_many_participants(self):
        """无论是否除得尽，分摊金额之和恒等于记录金额（REQ-020）。"""
        for total in ("0.01", "1.00", "33.33", "99.99", "123.45"):
            for count in (1, 2, 3, 7):
                result = AmountAllocator.split_evenly(Decimal(total), make_participants(count))
                assert sum(item.amount for item in result) == Decimal(total)

    def test_non_positive_total_is_rejected(self):
        """总额非正数时被拒绝。"""
        with pytest.raises(ValidationError, match="必须大于零"):
            AmountAllocator.split_evenly(Decimal("0.00"), make_participants(2))

    def test_total_over_limit_is_allowed(self):
        """分摊入口不校验单笔上限（草稿可超限），但总额仍必须为正。"""
        result = AmountAllocator.split_evenly(Decimal("600000.00"), make_participants(2))
        assert sum(item.amount for item in result) == Decimal("600000.00")

    def test_every_amount_has_two_decimal_places(self):
        """每个分摊金额都精确到分。"""
        result = AmountAllocator.split_evenly(Decimal("10.00"), make_participants(3))
        for item in result:
            assert item.amount.as_tuple().exponent == -2


# ======================================================================
# 四、分摊合计校验
# ======================================================================
class TestValidateShareSum:
    """``AmountAllocator.validate_share_sum`` 的边界测试。"""

    def test_matching_sum_is_accepted(self):
        """分摊合计与记录金额一致时通过。"""
        AmountAllocator.validate_share_sum(
            Decimal("100.00"), [Decimal("50.00"), Decimal("50.00")]
        )

    def test_mismatching_sum_is_rejected(self):
        """分摊合计与记录金额不一致时必须被拒绝（REQ-020）。"""
        with pytest.raises(ValidationError, match="分摊金额之和与记录金额不符"):
            AmountAllocator.validate_share_sum(
                Decimal("100.00"), [Decimal("50.00"), Decimal("40.00")]
            )

    def test_empty_share_list_is_rejected(self):
        """空分摊清单与任何非零记录金额都不相等。"""
        with pytest.raises(ValidationError, match="分摊金额之和与记录金额不符"):
            AmountAllocator.validate_share_sum(Decimal("100.00"), [])

    def test_sum_accepts_string_amounts(self):
        """分摊金额以字符串形式传入时也能正确比较。"""
        AmountAllocator.validate_share_sum(Decimal("10.00"), ["10.00"])

    def test_sum_comparison_ignores_scale_difference(self):
        """小数位不同但数值相同应当视为一致（10 与 10.00）。"""
        AmountAllocator.validate_share_sum(Decimal("10.00"), [Decimal("10")])


# ======================================================================
# 五、余数归属者查询
# ======================================================================
class TestRemainderHolder:
    """``AmountAllocator.is_remainder_holder`` 的边界测试。"""

    def test_returns_none_when_no_remainder(self):
        """没有余数时返回 None。"""
        allocations = [
            ShareAllocation("M0", Decimal("5.00"), False),
            ShareAllocation("M1", Decimal("5.00"), False),
        ]
        assert AmountAllocator.is_remainder_holder(allocations) is None

    def test_returns_holder_member_id(self):
        """有余数时返回余数归属者的成员标识。"""
        allocations = [
            ShareAllocation("M0", Decimal("5.01"), True),
            ShareAllocation("M1", Decimal("5.00"), False),
        ]
        assert AmountAllocator.is_remainder_holder(allocations) == "M0"

    def test_empty_list_returns_none(self):
        """空列表返回 None。"""
        assert AmountAllocator.is_remainder_holder([]) is None
