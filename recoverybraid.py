"""recoverybraid —— 虚构账号离线恢复分期审计内核。

从事件流到阶段状态的纯函数内核：
  * 候选提交以 (时刻, 事件号) 建立总序；
  * 提议 / 冻结 / 完成三状态的失败产生审计拒绝，且不改变材料消费与拥有者；
  * 恢复套件 = 目录载明的两类回执 + 一次替换许可 + 恢复窗口；
  * 回执只可用于指定账号与当前代际；
  * 冻结期间更换代理保管人：旧签章效力取决于冻结时是否已送达并已见证，
    新保管人须补齐独立见证后方可完成启用；
  * 晚到证明只允许开启下一次提议，不允许回填前次已结束的阶段。

仅使用 Python 3.12 标准库；单进程同步；无网络 / 子进程 / 临时文件 / 任何 I/O。
"""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, replace
from typing import Mapping, Optional, Sequence

# ---------------------------------------------------------------- 上限（题面给定）

MAX_ACCOUNTS = 5
MAX_SUITES = 8
MAX_EVENTS = 24
ORACLE_MAX_EVENTS = 6

# ---------------------------------------------------------------- 常量

# 目录载明的两类回执
PRIMARY = "PRIMARY"
BACKUP = "BACKUP"
CATALOG_KINDS = (PRIMARY, BACKUP)

# 阶段相位
PROPOSED = "PROPOSED"
FROZEN = "FROZEN"

# 已结束阶段结局
STAGE_COMPLETED = "COMPLETED"
STAGE_EXPIRED = "EXPIRED"

# 事件类别
EV_PROPOSE = "PROPOSE"
EV_DELIVER = "DELIVER_SEAL"
EV_WITNESS = "WITNESS_SEAL"
EV_SWAP = "SWAP_CUSTODIAN"
EV_INDEP_WITNESS = "INDEPENDENT_WITNESS"
EV_FREEZE = "FREEZE"
EV_COMPLETE = "COMPLETE"
EV_LATE_PROOF = "LATE_PROOF"

# 裁决规则引用
R_ORDER = "R-ORDER"      # 总序：(时刻, 事件号) 唯一且按序处理
R_SUITE = "R-SUITE"      # 套件必须存在
R_STAGE = "R-STAGE"      # 阶段生命周期：提议 -> 冻结 -> 完成，不可重叠
R_KIND = "R-KIND"        # 回执类别须在目录载明的两类之内
R_ACCT = "R-ACCT"        # 回执只可用于指定账号
R_GEN = "R-GEN"          # 回执只可用于当前代际
R_DUP = "R-DUP"          # 提议须恰好齐备两类回执且不重复
R_PERMIT = "R-PERMIT"    # 一次替换许可：唯一、单用，完成时方消费
R_WINDOW = "R-WINDOW"    # 恢复窗口 [open, close)：close 刻度即过期
R_SEAL = "R-SEAL"        # 签章链：以冻结时快照为准
R_WITNESS = "R-WITNESS"  # 见证人须独立；新保管人须补齐独立见证
R_LOCK = "R-LOCK"        # 过期结束后须晚到证明解锁方可再提议
R_LATE = "R-LATE"        # 晚到证明只开启下一次提议，不得回填已结束阶段


# ---------------------------------------------------------------- 数据模型（全部不可变）


@dataclass(frozen=True)
class Receipt:
    """恢复回执：类别 + 绑定账号 + 绑定代际。"""

    kind: str
    account: str
    generation: int


@dataclass(frozen=True)
class Suite:
    """恢复套件：两类回执目录 + 一次替换许可 + 恢复窗口 [window_open, window_close)。"""

    suite_id: str
    account: str
    owner: str
    generation: int
    custodian: str
    window_open: int
    window_close: int  # 半开区间：完成时刻 == window_close 即过期


@dataclass(frozen=True)
class World:
    accounts: tuple[str, ...]
    suites: tuple[Suite, ...]


@dataclass(frozen=True)
class Event:
    """候选提交事件；总序键为 (tick, seq)。"""

    tick: int
    seq: int
    kind: str
    suite: str
    custodian: str = ""
    receipts: tuple[Receipt, ...] = ()
    use_permit: bool = False
    new_owner: str = ""
    witness: str = ""


@dataclass(frozen=True)
class CustodianState:
    name: str
    seal_delivered: bool = False
    seal_witnessed: bool = False
    independent_witnessed: bool = False


@dataclass(frozen=True)
class Stage:
    """进行中阶段。冻结时快照签章送达 / 见证状态，之后不可追改。"""

    stage_id: str
    custodian: str
    receipts: tuple[Receipt, ...]
    use_permit: bool
    phase: str
    delivered_at_freeze: Optional[bool] = None
    witnessed_at_freeze: Optional[bool] = None
    swapped_during_freeze: bool = False


@dataclass(frozen=True)
class EndedStage:
    stage_id: str
    outcome: str  # STAGE_COMPLETED | STAGE_EXPIRED
    end_tick: int


@dataclass(frozen=True)
class SuiteState:
    suite: Suite
    generation: int
    owner: str
    permit_consumed: bool = False
    consumed: tuple[Receipt, ...] = ()
    custodian: Optional[CustodianState] = None
    stage: Optional[Stage] = None
    locked: bool = False  # 上一阶段过期结束，待晚到证明解锁
    stage_seq: int = 0
    ended: tuple[EndedStage, ...] = ()


@dataclass(frozen=True)
class Rejection:
    """审计拒绝记录：引用事件与规则。"""

    event_ref: str
    rule: str
    detail: str


@dataclass(frozen=True)
class Decision:
    """逐条判定：是否受理 + 规则引用 + 说明。"""

    event_ref: str
    kind: str
    accepted: bool
    rules: tuple[str, ...]
    note: str


@dataclass(frozen=True)
class AuditResult:
    snapshot: Mapping[str, SuiteState]
    rejections: tuple[Rejection, ...]
    decisions: tuple[Decision, ...]


@dataclass(frozen=True)
class OracleStep:
    """oracle 逐条演算的一步：事件、判定、演算后的套件状态。"""

    event: Event
    decision: Decision
    suite_state: SuiteState


# ---------------------------------------------------------------- 工具


def _ev_ref(ev: Event) -> str:
    return f"E{ev.tick}.{ev.seq}"


def _ok(st: SuiteState, ev: Event, rules: tuple[str, ...], note: str):
    return st, Decision(_ev_ref(ev), ev.kind, True, rules, note), None


def _rej(st: SuiteState, ev: Event, rule: str, detail: str):
    return (
        st,
        Decision(_ev_ref(ev), ev.kind, False, (rule,), detail),
        Rejection(_ev_ref(ev), rule, detail),
    )


def initial_snapshot(world: World) -> dict[str, SuiteState]:
    return {
        s.suite_id: SuiteState(
            suite=s,
            generation=s.generation,
            owner=s.owner,
            custodian=CustodianState(name=s.custodian),
        )
        for s in world.suites
    }


def _check_limits(world: World, events: Sequence[Event]) -> None:
    if len(world.accounts) > MAX_ACCOUNTS:
        raise ValueError(f"账号数 {len(world.accounts)} 超过上限 {MAX_ACCOUNTS}")
    if len(world.suites) > MAX_SUITES:
        raise ValueError(f"套件数 {len(world.suites)} 超过上限 {MAX_SUITES}")
    if len(events) > MAX_EVENTS:
        raise ValueError(f"事件数 {len(events)} 超过上限 {MAX_EVENTS}")
    known = set(world.accounts)
    for s in world.suites:
        if s.account not in known:
            raise ValueError(f"套件 {s.suite_id!r} 的账号 {s.account!r} 不在账号册内")


# ---------------------------------------------------------------- 各类事件的处理（纯函数）


def _propose(st: SuiteState, ev: Event):
    suite = st.suite
    if st.stage is not None:
        if ev.use_permit:
            return _rej(st, ev, R_PERMIT, "唯一替换许可已被进行中的阶段保留，争用失败")
        return _rej(st, ev, R_STAGE, "已存在进行中的阶段，提议不可重叠")
    if st.locked:
        return _rej(st, ev, R_LOCK, "上一阶段已过期结束，须先由晚到证明解锁")
    for r in ev.receipts:
        if r.kind not in CATALOG_KINDS:
            return _rej(st, ev, R_KIND, f"回执类别 {r.kind!r} 不在目录载明的两类之内")
        if r.account != suite.account:
            return _rej(st, ev, R_ACCT, f"回执账号 {r.account!r} 与套件账号 {suite.account!r} 不符")
        if r.generation != st.generation:
            return _rej(st, ev, R_GEN, f"回执代际 {r.generation} 与当前代际 {st.generation} 不符")
    if tuple(sorted(r.kind for r in ev.receipts)) != tuple(sorted(CATALOG_KINDS)):
        return _rej(st, ev, R_DUP, "提议须恰好齐备目录载明的两类回执且不得重复")
    if ev.use_permit and st.permit_consumed:
        return _rej(st, ev, R_PERMIT, "唯一替换许可已消费，不可再用")
    stage = Stage(
        stage_id=f"{suite.suite_id}#S{st.stage_seq + 1}",
        custodian=ev.custodian or st.custodian.name,
        receipts=tuple(ev.receipts),
        use_permit=ev.use_permit,
        phase=PROPOSED,
    )
    new = replace(st, stage=stage, stage_seq=st.stage_seq + 1)
    return _ok(
        new,
        ev,
        (R_STAGE, R_LOCK, R_KIND, R_ACCT, R_GEN, R_DUP, R_PERMIT),
        f"提议受理，阶段 {stage.stage_id} 开启",
    )


def _deliver(st: SuiteState, ev: Event):
    if ev.custodian != st.custodian.name:
        return _rej(st, ev, R_SEAL, f"保管人 {ev.custodian!r} 与现任 {st.custodian.name!r} 不符")
    new = replace(st, custodian=replace(st.custodian, seal_delivered=True))
    note = "签章送达已登记"
    if st.stage is not None and st.stage.phase == FROZEN:
        note += "（冻结后送达，不改变冻结时快照）"
    return _ok(new, ev, (R_SEAL,), note)


def _witness(st: SuiteState, ev: Event):
    if ev.custodian != st.custodian.name:
        return _rej(st, ev, R_SEAL, f"保管人 {ev.custodian!r} 与现任 {st.custodian.name!r} 不符")
    if not ev.witness or ev.witness == ev.custodian:
        return _rej(st, ev, R_WITNESS, "见证人缺失或不独立于保管人")
    new = replace(st, custodian=replace(st.custodian, seal_witnessed=True))
    note = f"签章见证已登记（见证人 {ev.witness}）"
    if st.stage is not None and st.stage.phase == FROZEN:
        note += "（冻结后见证，不改变冻结时快照）"
    return _ok(new, ev, (R_SEAL, R_WITNESS), note)


def _swap(st: SuiteState, ev: Event):
    if not ev.custodian or ev.custodian == st.custodian.name:
        return _rej(st, ev, R_SEAL, "新保管人缺失或与现任相同")
    stage = st.stage
    note = f"保管人更换为 {ev.custodian}"
    if stage is not None and stage.phase == FROZEN:
        stage = replace(stage, swapped_during_freeze=True)
        note += "（冻结期间更换：旧签章效力以冻结时快照为准，新保管人须补齐独立见证）"
    new = replace(st, custodian=CustodianState(name=ev.custodian), stage=stage)
    return _ok(new, ev, (R_SEAL, R_WITNESS), note)


def _independent_witness(st: SuiteState, ev: Event):
    if not ev.witness or ev.witness == st.custodian.name:
        return _rej(st, ev, R_WITNESS, "独立见证人缺失或与保管人相同")
    new = replace(st, custodian=replace(st.custodian, independent_witnessed=True))
    return _ok(new, ev, (R_WITNESS,), f"独立见证已补齐（见证人 {ev.witness}）")


def _freeze(st: SuiteState, ev: Event):
    if st.stage is None or st.stage.phase != PROPOSED:
        return _rej(st, ev, R_STAGE, "无待冻结的提议阶段")
    if not (st.suite.window_open <= ev.tick < st.suite.window_close):
        return _rej(
            st,
            ev,
            R_WINDOW,
            f"冻结时刻 {ev.tick} 不在恢复窗口 [{st.suite.window_open}, {st.suite.window_close}) 内",
        )
    stage = replace(
        st.stage,
        phase=FROZEN,
        delivered_at_freeze=st.custodian.seal_delivered,
        witnessed_at_freeze=st.custodian.seal_witnessed,
    )
    new = replace(st, stage=stage)
    return _ok(
        new,
        ev,
        (R_STAGE, R_WINDOW, R_SEAL),
        f"阶段 {stage.stage_id} 冻结，签章快照 送达={stage.delivered_at_freeze} 见证={stage.witnessed_at_freeze}",
    )


def _complete(st: SuiteState, ev: Event):
    if st.stage is None or st.stage.phase != FROZEN:
        return _rej(st, ev, R_STAGE, "无待完成的冻结阶段")
    stage = st.stage
    if not (st.suite.window_open <= ev.tick < st.suite.window_close):
        # 窗口外完成：拒绝 + 阶段按过期结束并锁定；材料与拥有者不变
        ended = EndedStage(stage.stage_id, STAGE_EXPIRED, ev.tick)
        new = replace(st, stage=None, locked=True, ended=st.ended + (ended,))
        detail = (
            f"完成时刻 {ev.tick} 不在恢复窗口 [{st.suite.window_open}, {st.suite.window_close}) 内"
            f"（恰在闭端 {st.suite.window_close} 即过期），阶段 {stage.stage_id} 按过期结束"
        )
        return (
            new,
            Decision(_ev_ref(ev), ev.kind, False, (R_WINDOW,), detail),
            Rejection(_ev_ref(ev), R_WINDOW, detail),
        )
    if stage.swapped_during_freeze:
        if not (stage.delivered_at_freeze and stage.witnessed_at_freeze):
            return _rej(st, ev, R_SEAL, "冻结期间更换保管人，旧签章在冻结时未送达并见证，签章链无效")
        if not st.custodian.independent_witnessed:
            return _rej(st, ev, R_WITNESS, "新保管人尚未补齐独立见证，不得完成启用")
    else:
        if not (stage.delivered_at_freeze and stage.witnessed_at_freeze):
            return _rej(st, ev, R_SEAL, "冻结时签章未送达或未见证，签章链无效")
    new = replace(
        st,
        stage=None,
        locked=False,
        generation=st.generation + 1,
        owner=ev.new_owner or st.owner,
        permit_consumed=st.permit_consumed or stage.use_permit,
        consumed=st.consumed + stage.receipts,
        ended=st.ended + (EndedStage(stage.stage_id, STAGE_COMPLETED, ev.tick),),
    )
    return _ok(
        new,
        ev,
        (R_STAGE, R_WINDOW, R_SEAL, R_WITNESS, R_PERMIT),
        f"阶段 {stage.stage_id} 完成：材料消费，代际升至 {new.generation}，拥有者={new.owner}",
    )


def _late_proof(st: SuiteState, ev: Event):
    if st.stage is not None:
        return _rej(st, ev, R_LATE, "阶段尚未结束，证明不构成晚到，不得回填进行中阶段")
    if not st.locked:
        return _rej(st, ev, R_LATE, "无待解锁的已结束阶段，晚到证明不得回填已结束阶段")
    new = replace(st, locked=False)
    return _ok(new, ev, (R_LATE, R_LOCK), "晚到证明受理：解锁下一次提议，已结束阶段记录保持不变")


_HANDLERS = {
    EV_PROPOSE: _propose,
    EV_DELIVER: _deliver,
    EV_WITNESS: _witness,
    EV_SWAP: _swap,
    EV_INDEP_WITNESS: _independent_witness,
    EV_FREEZE: _freeze,
    EV_COMPLETE: _complete,
    EV_LATE_PROOF: _late_proof,
}


# ---------------------------------------------------------------- 主入口：事件 -> 阶段状态


def evaluate(world: World, events: Sequence[Event]) -> AuditResult:
    """纯函数：按 (时刻, 事件号) 总序逐条演算，产出快照、拒绝记录与逐条判定。"""
    _check_limits(world, events)
    states = initial_snapshot(world)
    ordered = sorted(events, key=lambda e: (e.tick, e.seq))
    decisions: list[Decision] = []
    rejections: list[Rejection] = []
    seen: set[tuple[int, int]] = set()
    for ev in ordered:
        ref = _ev_ref(ev)
        key = (ev.tick, ev.seq)
        if key in seen:
            rej = Rejection(ref, R_ORDER, "(时刻, 事件号) 重复，总序不成立")
            rejections.append(rej)
            decisions.append(Decision(ref, ev.kind, False, (R_ORDER,), rej.detail))
            continue
        seen.add(key)
        st = states.get(ev.suite)
        if st is None:
            rej = Rejection(ref, R_SUITE, f"未知套件 {ev.suite!r}")
            rejections.append(rej)
            decisions.append(Decision(ref, ev.kind, False, (R_SUITE,), rej.detail))
            continue
        handler = _HANDLERS.get(ev.kind)
        if handler is None:
            rej = Rejection(ref, R_ORDER, f"未知事件类别 {ev.kind!r}")
            rejections.append(rej)
            decisions.append(Decision(ref, ev.kind, False, (R_ORDER,), rej.detail))
            continue
        new_st, decision, rej = handler(st, ev)
        states[ev.suite] = new_st
        decisions.append(decision)
        if rej is not None:
            rejections.append(rej)
    return AuditResult(snapshot=states, rejections=tuple(rejections), decisions=tuple(decisions))


# ---------------------------------------------------------------- 快照与拒绝记录校验


def validate_snapshot(
    world: World, events: Sequence[Event], claimed: Mapping[str, SuiteState]
) -> tuple[str, ...]:
    """重算并与待校验快照逐字段比对，返回差异描述（空元组 = 校验通过）。"""
    actual = evaluate(world, events).snapshot
    problems: list[str] = []
    for sid in sorted(set(actual) | set(claimed)):
        if sid not in claimed:
            problems.append(f"{sid}: 快照缺少该套件")
            continue
        if sid not in actual:
            problems.append(f"{sid}: 快照多出该套件")
            continue
        a, c = actual[sid], claimed[sid]
        if a != c:
            for f in dataclasses.fields(SuiteState):
                av, cv = getattr(a, f.name), getattr(c, f.name)
                if av != cv:
                    problems.append(f"{sid}.{f.name}: 重算值 {av!r}，快照值 {cv!r}")
    return tuple(problems)


def validate_rejections(
    world: World, events: Sequence[Event], claimed: Sequence[Rejection]
) -> tuple[str, ...]:
    """重算并与待校验拒绝记录比对，返回差异描述（空元组 = 校验通过）。"""
    actual = evaluate(world, events).rejections
    claimed = tuple(claimed)
    problems: list[str] = []
    for i, (a, c) in enumerate(zip(actual, claimed)):
        if a != c:
            problems.append(f"第 {i} 条: 重算值 {a!r}，记录值 {c!r}")
    for i in range(len(claimed), len(actual)):
        problems.append(f"第 {i} 条: 记录缺失，重算值 {actual[i]!r}")
    for i in range(len(actual), len(claimed)):
        problems.append(f"第 {i} 条: 记录多出，记录值 {claimed[i]!r}")
    return tuple(problems)


# ---------------------------------------------------------------- oracle：单账号逐条演算


def oracle(world: World, account: str, events: Sequence[Event]) -> tuple[OracleStep, ...]:
    """选一个账号、不超过 6 条事件，逐条演算并返回每步判定与套件状态。"""
    if account not in world.accounts:
        raise ValueError(f"未知账号 {account!r}")
    suite_ids = {s.suite_id for s in world.suites if s.account == account}
    picked = sorted((e for e in events if e.suite in suite_ids), key=lambda e: (e.tick, e.seq))
    if len(picked) > ORACLE_MAX_EVENTS:
        raise ValueError(f"oracle 单次至多演算 {ORACLE_MAX_EVENTS} 条事件，收到 {len(picked)} 条")
    steps: list[OracleStep] = []
    for i in range(1, len(picked) + 1):
        res = evaluate(world, picked[:i])
        ev = picked[i - 1]
        steps.append(OracleStep(event=ev, decision=res.decisions[-1], suite_state=res.snapshot[ev.suite]))
    return tuple(steps)
