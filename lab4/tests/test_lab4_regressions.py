"""实验四缺陷修复的回归测试。

本文件里的每一条用例都对应「实验四定位并修复的一个缺陷」，
断言的是**修复之后应当成立的行为**。

对应关系：

| 用例 | 对应缺陷 | 修复位置 |
|---|---|---|
| ``TestPayerNameJoin`` | F-01 付款人姓名恒为 NULL | ``persistence/repositories.py`` |
| ``TestNumericOrdering`` | F-02 / F-03 TEXT 列按字典序排序 | ``persistence/repositories.py`` |
| ``TestIdempotencyIsolation`` | F-04 幂等去重未按用户隔离 | ``support/idempotent_guard.py`` 等 |
| ``TestLikeEscaping`` | F-05 关键字搜索未转义 LIKE 通配符 | ``persistence/repositories.py`` |
| ``TestAmountMagnitude`` | F-06 超大金额抛 InvalidOperation | ``support/amount_allocator.py`` |
| ``TestTransactionDepth`` | F-07 事务深度遇 BaseException 不复位 | ``persistence/database.py`` |
| ``TestStablePagination`` | F-09 分页排序缺少唯一 tiebreaker | ``persistence/repositories.py`` |
| ``TestMemberFilter`` | F-10 成员筛选标识混用 | ``persistence/repositories.py`` |
| ``TestUiAmountParsing`` | U-09 金额输入 NaN / Infinity | ``ui/widgets.py`` |
| ``TestInvitationOrdering`` | U-04 撤销的其实是最旧的邀请 | ``ui/member_page.py`` |

运行方式::

    python -m pytest tests/test_lab4_regressions.py -v
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest

from shared_ledger.app import ApplicationContext
from shared_ledger.domain.enums import RecordType, Role
from shared_ledger.domain.errors import ValidationError
from shared_ledger.persistence.repositories import RecordFilter, _escape_like
from shared_ledger.service.record_service import RecordDraftInput
from shared_ledger.support.amount_allocator import AmountAllocator
from shared_ledger.support.formatting import parse_amount


@pytest.fixture()
def ctx():
    """提供一套带账本、成员与分类的内存上下文。"""
    context = ApplicationContext(":memory:")
    admin = context.auth.register("admin", "管理员", "123456")
    writer = context.auth.register("writer", "记账员", "123456")
    reader = context.auth.register("reader", "只读员", "123456")
    book = context.members.create_ledger(admin.user_id, "合租账本")
    invitation = context.invitations.create_invitation(
        admin.user_id, book.ledger_id, Role.WRITER
    )
    context.invitations.accept_invitation(invitation.token, writer.user_id)
    invitation2 = context.invitations.create_invitation(
        admin.user_id, book.ledger_id, Role.READER
    )
    context.invitations.accept_invitation(invitation2.token, reader.user_id)
    writer_member = context.repos.members.find(book.ledger_id, writer.user_id)
    admin_member = context.repos.members.find(book.ledger_id, admin.user_id)
    category = next(
        item
        for item in context.categories.list_categories(admin.user_id, book.ledger_id)
        if item.name == "餐饮"
    )
    yield context, admin, writer, book.ledger_id, writer_member, admin_member, category
    context.close()


def make_input(category, member, amount, note=""):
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
# F-01：付款人姓名
# ======================================================================
class TestPayerNameJoin:
    """F-01：``records.payer_id`` 存的是成员标识，不能直接按 ``user_id`` 关联。"""

    def test_payer_name_is_resolved(self, ctx):
        """记录读回后付款人姓名应当是付款人的显示名而不是 None。"""
        context, admin, writer, ledger_id, writer_member, _, category = ctx
        created = context.records.create_draft(
            writer.user_id, ledger_id, make_input(category, writer_member, "88.00")
        )
        loaded = context.repos.records.find_by_id(created.record_id)
        assert loaded.payer_name == "记账员"

    def test_payer_name_resolved_in_list_query(self, ctx):
        """分页查询里带出的付款人姓名同样应当正确。"""
        context, admin, writer, ledger_id, writer_member, _, category = ctx
        context.records.create_draft(
            writer.user_id, ledger_id, make_input(category, writer_member, "88.00")
        )
        page = context.repos.records.query(ledger_id, RecordFilter())
        assert page.items[0].payer_name == "记账员"

    def test_creator_name_still_resolved(self, ctx):
        """修复不能影响录入人姓名（它本来就存的是用户标识）。"""
        context, admin, writer, ledger_id, writer_member, _, category = ctx
        created = context.records.create_draft(
            writer.user_id, ledger_id, make_input(category, writer_member, "88.00")
        )
        loaded = context.repos.records.find_by_id(created.record_id)
        assert loaded.creator_name == "记账员"


# ======================================================================
# F-02 / F-03：数值排序
# ======================================================================
class TestNumericOrdering:
    """F-02、F-03：金额以 TEXT 存储，排序必须按数值而不是字典序。"""

    def test_settlement_members_sorted_by_numeric_net(self, ctx):
        """结算成员净额 9.00 必须排在 100.00 之后。"""
        context, admin, writer, ledger_id, writer_member, admin_member, _ = ctx
        connection = context.repos.database.connection
        connection.execute(
            """
            INSERT INTO settlements (settlement_id, ledger_id, status, created_by,
                                     created_at, verdict, verdict_reason,
                                     snapshot_record_ids)
            VALUES ('ST-TEST', ?, 'DRAFT', ?, '2026-11-10T00:00:00', '', '', '[]')
            """,
            (ledger_id, admin.user_id),
        )
        for member_id, amount in (
            (admin_member.member_id, "100.00"),
            (writer_member.member_id, "9.00"),
        ):
            connection.execute(
                "INSERT INTO settlement_members (settlement_id, member_id, net_amount)"
                " VALUES ('ST-TEST', ?, ?)",
                (member_id, amount),
            )
        connection.commit()
        rows = context.repos.settlement_members.list_by_settlement("ST-TEST")
        assert [str(item.net_amount) for item in rows] == ["100.00", "9.00"]

    def test_share_items_sorted_by_numeric_amount(self, ctx):
        """分摊明细 9.00 必须排在 100.00 之后。"""
        context, admin, writer, ledger_id, writer_member, admin_member, category = ctx
        created = context.records.create_draft(
            writer.user_id,
            ledger_id,
            make_input(category, writer_member, "109.00"),
        )
        connection = context.repos.database.connection
        connection.execute(
            "DELETE FROM share_items WHERE record_id = ?", (created.record_id,)
        )
        for index, (member_id, amount) in enumerate(
            ((admin_member.member_id, "100.00"), (writer_member.member_id, "9.00"))
        ):
            connection.execute(
                "INSERT INTO share_items (share_id, record_id, member_id, amount,"
                " is_remainder_holder) VALUES (?, ?, ?, ?, 0)",
                (f"SH-TEST-{index}", created.record_id, member_id, amount),
            )
        connection.commit()
        shares = context.repos.shares.list_by_record(created.record_id)
        assert [str(item.amount) for item in shares] == ["100.00", "9.00"]


# ======================================================================
# F-04：幂等去重按用户隔离
# ======================================================================
class TestIdempotencyIsolation:
    """F-04：请求标识由客户端提供，去重必须按用户隔离。"""

    def test_other_user_cannot_reuse_request_id(self, ctx):
        """另一个用户用相同请求标识，应当创建自己的记录而不是拿到别人的。"""
        context, admin, writer, ledger_id, writer_member, admin_member, category = ctx
        reader = context.auth.register("reader2", "只读员2", "123456")
        invitation = context.invitations.create_invitation(
            admin.user_id, ledger_id, Role.WRITER
        )
        reader_member = context.invitations.accept_invitation(
            invitation.token, reader.user_id
        )

        first = context.records.create_draft(
            writer.user_id,
            ledger_id,
            make_input(category, writer_member, "66.00"),
            request_id="SHARED-REQ-1",
        )
        second = context.records.create_draft(
            reader.user_id,
            ledger_id,
            make_input(category, reader_member, "77.00"),
            request_id="SHARED-REQ-1",
        )
        assert second.record_id != first.record_id
        assert second.amount == Decimal("77.00")
        assert context.repos.records.count_by_ledger(ledger_id) == 2

    def test_same_user_still_deduplicated(self, ctx):
        """同一用户用相同请求标识仍然应当去重并返回首次结果。"""
        context, admin, writer, ledger_id, writer_member, _, category = ctx
        payload = make_input(category, writer_member, "66.00")
        first = context.records.create_draft(
            writer.user_id, ledger_id, payload, request_id="REQ-SAME-USER"
        )
        second = context.records.create_draft(
            writer.user_id, ledger_id, payload, request_id="REQ-SAME-USER"
        )
        assert first.record_id == second.record_id
        assert context.repos.records.count_by_ledger(ledger_id) == 1


# ======================================================================
# F-05：LIKE 转义
# ======================================================================
class TestLikeEscaping:
    """F-05：关键字里的 ``%`` 与 ``_`` 必须按字面量处理。"""

    def test_escape_like_helper(self):
        """转义函数把通配符与转义符本身都处理掉。"""
        assert _escape_like("50%") == "50\\%"
        assert _escape_like("a_b") == "a\\_b"
        assert _escape_like("a\\b") == "a\\\\b"

    def test_percent_keyword_does_not_match_plain_record(self, ctx):
        """备注里没有 ``%`` 的记录不应被关键字 ``50%`` 命中。"""
        context, admin, writer, ledger_id, writer_member, _, category = ctx
        context.records.create_draft(
            writer.user_id,
            ledger_id,
            make_input(category, writer_member, "50.00", note="餐费 50 元"),
        )
        page = context.repos.records.query(ledger_id, RecordFilter(keyword="50%"))
        assert page.total == 0

    def test_literal_keyword_still_matches(self, ctx):
        """普通关键字仍然应当正常命中。"""
        context, admin, writer, ledger_id, writer_member, _, category = ctx
        context.records.create_draft(
            writer.user_id,
            ledger_id,
            make_input(category, writer_member, "50.00", note="餐费 50 元"),
        )
        page = context.repos.records.query(ledger_id, RecordFilter(keyword="餐费"))
        assert page.total == 1


# ======================================================================
# F-06：超大金额
# ======================================================================
class TestAmountMagnitude:
    """F-06：金额量级过大时应当是业务异常而不是实现层异常。"""

    @pytest.mark.parametrize("amount", ["1e30", "1e308", "1e32", "99999999999999999999"])
    def test_huge_amount_raises_validation_error(self, amount):
        """超大金额按校验失败处理。"""
        with pytest.raises(ValidationError):
            AmountAllocator.validate_amount(Decimal(amount))

    def test_huge_amount_in_draft_mode_raises_validation_error(self):
        """草稿阶段不校验单笔上限，但量级过大仍应当被拒绝。"""
        with pytest.raises(ValidationError):
            AmountAllocator.validate_amount(Decimal("1e30"), check_limit=False)

    def test_huge_budget_amount_raises_validation_error(self):
        """预算金额同样不能因为量级过大而抛出实现层异常。"""
        with pytest.raises(ValidationError):
            AmountAllocator.validate_budget_amount(Decimal("1e30"))

    def test_normal_amount_still_works(self):
        """正常金额的归一化行为不受影响。"""
        assert AmountAllocator.validate_amount(Decimal("12.5")) == Decimal("12.50")


# ======================================================================
# F-07：事务深度
# ======================================================================
class TestTransactionDepth:
    """F-07：``BaseException`` 也必须让事务深度复位并回滚。"""

    def test_keyboard_interrupt_resets_depth(self, ctx):
        """Ctrl+C 之后事务标志必须回到 False。"""
        context = ctx[0]
        database = context.repos.database
        assert database.in_transaction is False
        with pytest.raises(KeyboardInterrupt):
            with database.transaction():
                raise KeyboardInterrupt("模拟用户按 Ctrl+C")
        assert database.in_transaction is False

    def test_system_exit_resets_depth(self, ctx):
        """SystemExit 之后事务标志同样必须复位。"""
        context = ctx[0]
        database = context.repos.database
        with pytest.raises(SystemExit):
            with database.transaction():
                raise SystemExit(1)
        assert database.in_transaction is False

    def test_normal_exception_still_rolls_back(self, ctx):
        """普通异常的回滚行为保持不变。"""
        context = ctx[0]
        database = context.repos.database
        with pytest.raises(RuntimeError):
            with database.transaction():
                raise RuntimeError("普通失败")
        assert database.in_transaction is False


# ======================================================================
# F-09：分页排序稳定性
# ======================================================================
class TestStablePagination:
    """F-09：排序必须带上唯一 tiebreaker，翻页结果才稳定。"""

    def test_pagination_does_not_repeat_or_drop_rows(self, ctx):
        """同一时刻创建的记录分页取出时既不重复也不遗漏。"""
        context, admin, writer, ledger_id, writer_member, _, category = ctx
        for amount in ("12.00", "13.00", "14.00", "15.00"):
            context.records.create_draft(
                writer.user_id, ledger_id, make_input(category, writer_member, amount)
            )
        connection = context.repos.database.connection
        connection.execute("UPDATE records SET created_at = '2026-11-10T00:00:00'")
        connection.commit()

        collected = []
        for page_number in (1, 2, 3):
            page = context.repos.records.query(
                ledger_id, RecordFilter(page=page_number, page_size=2)
            )
            collected.extend(item.record_id for item in page.items)
        assert len(collected) == 4
        assert len(set(collected)) == 4


# ======================================================================
# F-10：成员筛选
# ======================================================================
class TestMemberFilter:
    """F-10：录入人是用户标识，不能与成员标识直接比较。"""

    def test_creator_record_found_by_member_filter(self, ctx):
        """本人录入但未参与分摊的记录，按其成员标识筛选时必须能查到。"""
        context, admin, writer, ledger_id, writer_member, admin_member, category = ctx
        created = context.records.create_draft(
            writer.user_id,
            ledger_id,
            make_input(category, admin_member, "44.00"),
        )
        page = context.repos.records.query(
            ledger_id, RecordFilter(member_id=writer_member.member_id)
        )
        assert created.record_id in [item.record_id for item in page.items]

    def test_payer_record_found_by_member_filter(self, ctx):
        """按付款人筛选仍然有效。"""
        context, admin, writer, ledger_id, writer_member, _, category = ctx
        created = context.records.create_draft(
            writer.user_id, ledger_id, make_input(category, writer_member, "44.00")
        )
        page = context.repos.records.query(
            ledger_id, RecordFilter(member_id=writer_member.member_id)
        )
        assert created.record_id in [item.record_id for item in page.items]


# ======================================================================
# U-09：界面金额解析
# ======================================================================
class TestUiAmountParsing:
    """U-09：``NaN`` / ``Infinity`` 不是合法金额输入。"""

    @pytest.mark.parametrize("text", ["NaN", "nan", "Infinity", "-Infinity", "inf"])
    def test_non_finite_input_is_rejected(self, text):
        """非有限值解析结果必须是 None。"""
        assert parse_amount(text) is None

    def test_normal_input_is_parsed(self):
        """正常输入不受影响。"""
        assert parse_amount("12.50") == Decimal("12.50")
        assert parse_amount("1,200.00") == Decimal("1200.00")

    def test_garbage_input_is_rejected(self):
        """无法解析的输入仍然是 None。"""
        assert parse_amount("abc") is None
        assert parse_amount("") is None


# ======================================================================
# U-04：邀请撤销目标
# ======================================================================
class TestInvitationOrdering:
    """U-04：邀请列表必须能稳定地确定「哪一条是最近生成的」。

    补充背景：本机的系统时钟粒度较粗，``datetime.now()`` 连续两次调用
    可能返回**完全相同**的时间戳，因此只按 ``created_at`` 排序并不能
    区分先后。仓储层因此追加了 ``rowid`` 作为次级排序键，
    保证「列表第一条 = 最近生成的那条」这条约定成立。
    """

    def test_newest_invitation_is_first_in_list(self, ctx):
        """列表按创建时间倒序，最新生成的排在最前。"""
        context, admin, writer, ledger_id, _, _, _ = ctx
        first = context.invitations.create_invitation(
            admin.user_id, ledger_id, Role.WRITER
        )
        second = context.invitations.create_invitation(
            admin.user_id, ledger_id, Role.WRITER
        )
        listing = context.invitations.list_invitations(admin.user_id, ledger_id)
        # 夹具里已经建过两条邀请，因此这里只看最前面两条的相对次序。
        assert listing[0].invitation_id == second.invitation_id
        assert listing[1].invitation_id == first.invitation_id

    def test_revoking_newest_leaves_older_usable(self, ctx):
        """撤销最近生成的邀请后，早先那条仍然有效。"""
        context, admin, writer, ledger_id, _, _, _ = ctx
        older = context.invitations.create_invitation(
            admin.user_id, ledger_id, Role.WRITER
        )
        newer = context.invitations.create_invitation(
            admin.user_id, ledger_id, Role.WRITER
        )
        listing = context.invitations.list_invitations(admin.user_id, ledger_id)
        target = listing[0]
        assert target.invitation_id == newer.invitation_id

        context.invitations.revoke_invitation(
            admin.user_id, ledger_id, target.invitation_id
        )
        remaining = context.invitations.list_invitations(admin.user_id, ledger_id)
        alive = [item for item in remaining if item.status.value == "ISSUED"]
        assert older.invitation_id in [item.invitation_id for item in alive]
        assert newer.invitation_id not in [item.invitation_id for item in alive]

    def test_ordering_is_stable_when_timestamps_tie(self, ctx):
        """时间戳完全相同时，顺序仍然由插入次序决定（最新的在最前）。"""
        context, admin, writer, ledger_id, _, _, _ = ctx
        created = [
            context.invitations.create_invitation(
                admin.user_id, ledger_id, Role.WRITER
            )
            for _ in range(5)
        ]
        listing = context.invitations.list_invitations(admin.user_id, ledger_id)
        newest_first = [item.invitation_id for item in listing]
        expected = [item.invitation_id for item in reversed(created)]
        # 本次新建的五条应当占据列表最前面的五个位置。
        assert newest_first[:5] == expected
