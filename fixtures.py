"""recoverybraid 内存夹具：合成数据，遵守 5 账号 / 8 套件 / 24 事件上限。

所有数据均为函数内构造的合成内存对象，无任何 I/O。
"""

from __future__ import annotations

from recoverybraid import (
    BACKUP,
    EV_COMPLETE,
    EV_DELIVER,
    EV_FREEZE,
    EV_INDEP_WITNESS,
    EV_LATE_PROOF,
    EV_PROPOSE,
    EV_SWAP,
    EV_WITNESS,
    PRIMARY,
    Event,
    Receipt,
    Suite,
    World,
)


def receipts_for(account: str, generation: int) -> tuple[Receipt, Receipt]:
    """目录载明的两类回执，绑定指定账号与代际。"""
    return (Receipt(PRIMARY, account, generation), Receipt(BACKUP, account, generation))


def build_world() -> World:
    """3 账号、4 套件（均在上限内）。"""
    return World(
        accounts=("acct-a", "acct-b", "acct-c"),
        suites=(
            Suite("S1", "acct-a", owner="owner-1", generation=1, custodian="cara",
                  window_open=10, window_close=20),
            Suite("S2", "acct-a", owner="owner-1", generation=1, custodian="old-c",
                  window_open=10, window_close=20),
            Suite("S3", "acct-b", owner="owner-3", generation=2, custodian="cara",
                  window_open=5, window_close=15),
            Suite("S4", "acct-c", owner="owner-4", generation=1, custodian="cora",
                  window_open=0, window_close=100),
        ),
    )


# ---------------------------------------------------------------- 场景：两个提议争用唯一许可


def permit_contention_events() -> list[Event]:
    return [
        Event(10, 1, EV_PROPOSE, "S1", custodian="cara",
              receipts=receipts_for("acct-a", 1), use_permit=True),
        Event(11, 1, EV_DELIVER, "S1", custodian="cara"),
        Event(11, 2, EV_WITNESS, "S1", custodian="cara", witness="wendy"),
        # 第二个提议争用同一许可 -> R-PERMIT
        Event(12, 1, EV_PROPOSE, "S1", custodian="cara",
              receipts=receipts_for("acct-a", 1), use_permit=True),
        Event(13, 1, EV_FREEZE, "S1"),
        Event(14, 1, EV_COMPLETE, "S1", new_owner="owner-2"),
        # 许可已消费 -> R-PERMIT
        Event(15, 1, EV_PROPOSE, "S1", custodian="cara",
              receipts=receipts_for("acct-a", 2), use_permit=True),
        # 不带许可、用新代际回执 -> 受理
        Event(16, 1, EV_PROPOSE, "S1", custodian="cara",
              receipts=receipts_for("acct-a", 2)),
    ]


# ---------------------------------------------------------------- 场景：冻结期间代理更替


def swap_valid_events() -> list[Event]:
    """旧签章在冻结前已送达并见证；新保管人补齐独立见证 -> 完成成功。"""
    return [
        Event(10, 1, EV_PROPOSE, "S2", custodian="old-c", receipts=receipts_for("acct-a", 1)),
        Event(11, 1, EV_DELIVER, "S2", custodian="old-c"),
        Event(11, 2, EV_WITNESS, "S2", custodian="old-c", witness="w1"),
        Event(12, 1, EV_FREEZE, "S2"),
        Event(13, 1, EV_SWAP, "S2", custodian="new-c"),
        Event(14, 1, EV_INDEP_WITNESS, "S2", witness="w2"),
        Event(15, 1, EV_COMPLETE, "S2", new_owner="owner-2"),
    ]


def swap_stale_seal_events() -> list[Event]:
    """见证迟于冻结到达 -> 冻结快照未见证，旧签章无效 -> 完成被拒 R-SEAL。"""
    return [
        Event(10, 1, EV_PROPOSE, "S2", custodian="old-c", receipts=receipts_for("acct-a", 1)),
        Event(11, 1, EV_DELIVER, "S2", custodian="old-c"),
        Event(12, 1, EV_FREEZE, "S2"),
        Event(13, 1, EV_WITNESS, "S2", custodian="old-c", witness="w1"),  # 冻结后见证，太迟
        Event(14, 1, EV_SWAP, "S2", custodian="new-c"),
        Event(15, 1, EV_INDEP_WITNESS, "S2", witness="w2"),
        Event(16, 1, EV_COMPLETE, "S2", new_owner="owner-2"),
    ]


def swap_no_independent_witness_events() -> list[Event]:
    """新保管人未补齐独立见证 -> 完成被拒 R-WITNESS。"""
    return [
        Event(10, 1, EV_PROPOSE, "S2", custodian="old-c", receipts=receipts_for("acct-a", 1)),
        Event(11, 1, EV_DELIVER, "S2", custodian="old-c"),
        Event(11, 2, EV_WITNESS, "S2", custodian="old-c", witness="w1"),
        Event(12, 1, EV_FREEZE, "S2"),
        Event(13, 1, EV_SWAP, "S2", custodian="new-c"),
        Event(14, 1, EV_COMPLETE, "S2", new_owner="owner-2"),
    ]


# ---------------------------------------------------------------- 场景：过期恰在完成刻度


def expiry_boundary_events() -> list[Event]:
    """S3 窗口 [5, 15)：完成恰在刻度 15 -> 过期拒绝，阶段结束并锁定；
    晚到证明解锁下一次提议。"""
    return [
        Event(10, 1, EV_PROPOSE, "S3", custodian="cara", receipts=receipts_for("acct-b", 2)),
        Event(11, 1, EV_DELIVER, "S3", custodian="cara"),
        Event(11, 2, EV_WITNESS, "S3", custodian="cara", witness="wendy"),
        Event(12, 1, EV_FREEZE, "S3"),
        Event(13, 1, EV_LATE_PROOF, "S3"),  # 阶段未结束 -> R-LATE
        Event(15, 1, EV_COMPLETE, "S3", new_owner="owner-x"),  # 恰在闭端 -> R-WINDOW 过期
        Event(16, 1, EV_LATE_PROOF, "S3"),  # 解锁下一次提议
        Event(17, 1, EV_PROPOSE, "S3", custodian="cara", receipts=receipts_for("acct-b", 2)),
    ]


def last_valid_tick_events() -> list[Event]:
    """完成在窗口内最后有效刻度 14 -> 成功。"""
    return [
        Event(10, 1, EV_PROPOSE, "S3", custodian="cara", receipts=receipts_for("acct-b", 2)),
        Event(11, 1, EV_DELIVER, "S3", custodian="cara"),
        Event(11, 2, EV_WITNESS, "S3", custodian="cara", witness="wendy"),
        Event(12, 1, EV_FREEZE, "S3"),
        Event(14, 1, EV_COMPLETE, "S3", new_owner="owner-x"),
    ]


# ---------------------------------------------------------------- 场景：回执账号 / 代际绑定


def receipt_binding_events() -> list[Event]:
    return [
        # 回执账号不符 -> R-ACCT
        Event(1, 1, EV_PROPOSE, "S4", custodian="cora",
              receipts=(Receipt(PRIMARY, "acct-x", 1), Receipt(BACKUP, "acct-c", 1))),
        # 回执代际不符 -> R-GEN
        Event(2, 1, EV_PROPOSE, "S4", custodian="cora",
              receipts=receipts_for("acct-c", 9)),
        # 回执类别重复 -> R-DUP
        Event(3, 1, EV_PROPOSE, "S4", custodian="cora",
              receipts=(Receipt(PRIMARY, "acct-c", 1), Receipt(PRIMARY, "acct-c", 1))),
        # 合规 -> 受理
        Event(4, 1, EV_PROPOSE, "S4", custodian="cora",
              receipts=receipts_for("acct-c", 1)),
    ]


# ---------------------------------------------------------------- 场景：oracle 逐条演算（acct-a / S2，5 条）


def oracle_events() -> list[Event]:
    return [
        Event(10, 1, EV_PROPOSE, "S2", custodian="old-c", receipts=receipts_for("acct-a", 1)),
        Event(11, 1, EV_DELIVER, "S2", custodian="old-c"),
        Event(11, 2, EV_WITNESS, "S2", custodian="old-c", witness="w1"),
        Event(12, 1, EV_FREEZE, "S2"),
        Event(16, 1, EV_COMPLETE, "S2", new_owner="owner-2"),
    ]
