"""实验四集成测试：自底向上的集成测试。

## 测试策略

任务书 2.2.2 要求「对工具进行集成测试，可以自行选择自顶向下、自底向上
或其他的测试方法，进行 1 组集成测试」。本文件选择 **自底向上（Big-Up）**
的集成测试方法。

自底向上的做法是：从最底层模块开始，每加入一个上层模块就执行一次测试，
这样一旦失败就能立刻定位到刚加入的那个模块。本项目的分层是：

```
domain  →  support  →  persistence  →  service  →  ui
```

对应的集成测试序列为：

| 轮次 | 集成到哪一层 | 验证内容 |
|---|---|---|
| T1 | domain | 实体与枚举的取值约束（不变量成立） |
| T2 | domain + support | 分摊算法与状态机在领域实体上的协作 |
| T3 | + persistence | 仓储层把领域对象正确地读写进 SQLite，事务能整体回滚 |
| T4 | + service | 服务层串起「校验 → 落库 → 审核 → 统计」 |
| T5 | 全链路 | 端到端场景：记账 → 冲正 → 结算 → 统计口径一致 |

每一轮都断言**该层对外承诺的行为**，而不是实现细节；
后一轮不重复前一轮已经覆盖的断言，只验证新引入的层之间的协作。

## 运行方式

::

    python -m pytest tests/test_lab4_integration.py -v
"""

from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

import pytest

from shared_ledger.app import ApplicationContext
from shared_ledger.demo import run_demo
from shared_ledger.domain.entities import Record
from shared_ledger.domain.enums import RecordStatus, RecordType, Role
from shared_ledger.domain.errors import (
    BusinessRuleError,
    StateConflictError,
    ValidationError,
)
from shared_ledger.service.record_service import RecordDraftInput
from shared_ledger.support.amount_allocator import AmountAllocator, Participant
from shared_ledger.support.state_guard import StateGuard


def build_ledger(ctx):
    """建立一套完整的账本场景。

    :param ctx: 应用上下文。
    :return: ``(管理员, 记账员, 账本标识, 记账员成员, 餐饮分类)``
    """
    admin = ctx.auth.register("admin", "管理员", "123456")
    writer = ctx.auth.register("writer", "记账员", "123456")
    book = ctx.members.create_ledger(admin.user_id, "合租账本")
    invitation = ctx.invitations.create_invitation(
        admin.user_id, book.ledger_id, Role.WRITER
    )
    ctx.invitations.accept_invitation(invitation.token, writer.user_id)
    member = ctx.repos.members.find(book.ledger_id, writer.user_id)
    category = next(
        item
        for item in ctx.categories.list_categories(admin.user_id, book.ledger_id)
        if item.name == "餐饮"
    )
    return admin, writer, book.ledger_id, member, category


def make_payload(category, member, amount, note="集成用例"):
    """构造一条记录草稿的输入。

    :param category: 分类。
    :param member: 付款人成员。
    :param amount: 金额字符串。
    :param note: 备注。
    :return: :class:`RecordDraftInput` 实例。
    """
    return RecordDraftInput(
        record_type=RecordType.EXPENSE,
        amount=Decimal(amount),
        category_id=category.category_id,
        record_date=date(2026, 11, 10),
        note=note,
        payer_member_id=member.member_id,
        participant_member_ids=[member.member_id],
    )


# ======================================================================
# T1：domain 层自洽
# ======================================================================
class TestDomainLayer:
    """第一轮：只装配领域层，验证领域对象自身的不变量。"""

    def test_record_signed_amount(self):
        """收入取正、支出取负。"""
        income = Record(
            record_id="R-1",
            ledger_id="L-1",
            creator_id="U-1",
            payer_id="M-1",
            category_id="C-1",
            type=RecordType.INCOME,
            amount=Decimal("100.00"),
            record_date=date(2026, 11, 1),
        )
        expense = Record(
            record_id="R-2",
            ledger_id="L-1",
            creator_id="U-1",
            payer_id="M-1",
            category_id="C-1",
            type=RecordType.EXPENSE,
            amount=Decimal("100.00"),
            record_date=date(2026, 11, 1),
        )
        assert income.signed_amount == Decimal("100.00")
        assert expense.signed_amount == Decimal("-100.00")

    def test_state_guard_allows_legal_transition(self):
        """状态机允许草稿提交为待审核。"""
        StateGuard.assert_record_transition(RecordStatus.DRAFT, RecordStatus.PENDING)

    def test_state_guard_rejects_illegal_transition(self):
        """状态机拒绝「已作废 → 待审核」这种非法流转。"""
        with pytest.raises(StateConflictError):
            StateGuard.assert_record_transition(RecordStatus.VOIDED, RecordStatus.PENDING)

    def test_enum_values_are_stable(self):
        """枚举取值是持久化协议的一部分，不能随意改动。"""
        assert RecordStatus.APPROVED.value == "APPROVED"
        assert RecordType.EXPENSE.value == "EXPENSE"
        assert Role.ADMIN.value == "ADMIN"


# ======================================================================
# T2：domain + support 协作
# ======================================================================
class TestSupportLayerIntegration:
    """第二轮：把支撑组件接到领域实体上。"""

    def test_split_evenly_matches_entity_amount(self):
        """分摊结果与记录金额构成一个自洽的整体。"""
        participants = [
            Participant("M1", datetime(2026, 1, 1)),
            Participant("M2", datetime(2026, 1, 2)),
            Participant("M3", datetime(2026, 1, 3)),
        ]
        allocations = AmountAllocator.split_evenly(Decimal("100.00"), participants)
        AmountAllocator.validate_share_sum(
            Decimal("100.00"), [item.amount for item in allocations]
        )

    def test_amount_validation_blocks_before_state_machine(self):
        """金额校验失败时不进入状态机，异常类型是 ValidationError。"""
        with pytest.raises(ValidationError):
            AmountAllocator.validate_amount(Decimal("-1.00"))


# ======================================================================
# T3：+ persistence，领域对象能正确读写
# ======================================================================
class TestPersistenceLayerIntegration:
    """第三轮：接入持久层，验证仓储把领域对象正确地存取。"""

    @pytest.fixture()
    def ctx(self):
        """提供内存数据库上下文。"""
        context = ApplicationContext(":memory:")
        yield context
        context.close()

    def test_record_round_trip_preserves_amount(self, ctx):
        """记录写入再读出，金额与备注都不失真。"""
        admin, writer, ledger_id, member, category = build_ledger(ctx)
        created = ctx.records.create_draft(
            writer.user_id, ledger_id, make_payload(category, member, "123.45")
        )
        loaded = ctx.repos.records.find_by_id(created.record_id)
        assert loaded is not None
        assert loaded.amount == Decimal("123.45")
        assert loaded.note == "集成用例"
        assert loaded.status is RecordStatus.DRAFT

    def test_transaction_rollback_keeps_database_consistent(self, ctx):
        """事务块内抛异常时整体回滚，不留半条数据。"""
        admin, writer, ledger_id, member, category = build_ledger(ctx)
        payload = make_payload(category, member, "10.00")
        with pytest.raises(RuntimeError):
            with ctx.repos.database.transaction():
                ctx.records.create_draft(writer.user_id, ledger_id, payload)
                raise RuntimeError("模拟事务中途失败")
        assert ctx.repos.records.count_by_ledger(ledger_id) == 0

    def test_share_items_round_trip(self, ctx):
        """分摊明细写入后能按记录读回，金额之和等于记录金额。"""
        admin, writer, ledger_id, member, category = build_ledger(ctx)
        created = ctx.records.create_draft(
            writer.user_id, ledger_id, make_payload(category, member, "100.00")
        )
        shares = ctx.repos.shares.list_by_record(created.record_id)
        assert len(shares) == 1
        assert sum(item.amount for item in shares) == created.amount


# ======================================================================
# T4：+ service，各服务协同
# ======================================================================
class TestServiceLayerIntegration:
    """第四轮：接入服务层，验证「录入 → 提交 → 审核 → 统计」的协作。"""

    @pytest.fixture()
    def ledger(self):
        """建立一套完整的账本场景。"""
        ctx = ApplicationContext(":memory:")
        yield (*build_ledger(ctx), ctx)
        ctx.close()

    def _approved_record(self, ctx, admin, writer, ledger_id, member, category, amount):
        """走完录入、提交、审核三步，返回已通过记录。

        :return: 已通过的记录。
        """
        created = ctx.records.create_draft(
            writer.user_id, ledger_id, make_payload(category, member, amount)
        )
        ctx.records.submit(writer.user_id, ledger_id, created.record_id)
        return ctx.audits.approve(admin.user_id, ledger_id, created.record_id)

    def test_full_record_lifecycle(self, ledger):
        """草稿 → 待审核 → 已通过，状态与统计口径同步更新。"""
        admin, writer, ledger_id, member, category, ctx = ledger
        created = self._approved_record(
            ctx, admin, writer, ledger_id, member, category, "120.00"
        )
        assert created.status is RecordStatus.APPROVED

        overview = ctx.statistics.overview(writer.user_id, ledger_id, "2026-11")
        assert overview.expense == Decimal("120.00")
        assert overview.net == Decimal("-120.00")

        stats = ctx.statistics.member_statistics(writer.user_id, ledger_id)
        assert len(stats) == 1
        assert stats[0].expense == Decimal("120.00")

    def test_audit_log_written_together_with_operation(self, ledger):
        """关键操作与其日志同生共死（REQ-039）。"""
        admin, writer, ledger_id, member, category, ctx = ledger
        self._approved_record(ctx, admin, writer, ledger_id, member, category, "50.00")
        actions = {
            item.action.value for item in ctx.repos.logs.list_by_ledger(ledger_id)
        }
        assert "RECORD_SUBMIT" in actions
        assert "RECORD_APPROVE" in actions

    def test_reversal_net_zero_in_statistics(self, ledger):
        """冲正审核通过后统计净额归零。"""
        admin, writer, ledger_id, member, category, ctx = ledger
        original = self._approved_record(
            ctx, admin, writer, ledger_id, member, category, "288.00"
        )
        assert ctx.statistics.total_net(ledger_id) == Decimal("-288.00")

        reversal = ctx.records.create_reversal(
            admin.user_id, ledger_id, original.record_id
        )
        ctx.records.submit(admin.user_id, ledger_id, reversal.record_id)
        # 管理员自己发起的冲正走「自审豁免」，提交后可能已经直接通过；
        # 只有仍处于待审核时才需要再走一次审核。
        current = ctx.repos.records.find_by_id(reversal.record_id)
        if current.status is RecordStatus.PENDING:
            ctx.audits.approve(admin.user_id, ledger_id, reversal.record_id)

        assert ctx.statistics.total_net(ledger_id) == Decimal("0.00")


# ======================================================================
# T5：全链路
# ======================================================================
class TestEndToEndIntegration:
    """第五轮：全链路端到端，验证各层组合后的整体行为。"""

    def test_record_then_settlement_matches_statistics(self):
        """结算净额与统计服务给出的账本净额一致（REQ-030）。"""
        ctx = ApplicationContext(":memory:")
        try:
            admin, writer, ledger_id, member, category = build_ledger(ctx)
            created = ctx.records.create_draft(
                writer.user_id, ledger_id, make_payload(category, member, "300.00")
            )
            ctx.records.submit(writer.user_id, ledger_id, created.record_id)
            ctx.audits.approve(admin.user_id, ledger_id, created.record_id)

            ledger_net = ctx.statistics.total_net(ledger_id)
            detail = ctx.settlements.create_settlement(admin.user_id, ledger_id)
            member_sum = sum(item.net_amount for item in detail.members)
            assert member_sum == ledger_net
            assert detail.ledger_net == ledger_net
        finally:
            ctx.close()

    def test_demo_scenario_runs_end_to_end(self):
        """实验三的演示剧本在当前代码上仍能完整跑通。"""
        ctx = ApplicationContext(":memory:")
        try:
            result = run_demo(ctx)
            assert result.steps
        finally:
            ctx.close()
