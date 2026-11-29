"""recoverybraid 单元测试：直接调用函数，全部使用内存合成夹具。"""

from __future__ import annotations

import dataclasses
import unittest

import fixtures
import recoverybraid as rb


class CustodianSwapTests(unittest.TestCase):
    """必测：冻住期间代理更替。"""

    def setUp(self):
        self.world = fixtures.build_world()

    def test_swap_during_freeze_old_seal_valid_completes(self):
        # 旧签章冻结前已送达并见证 + 新保管人补齐独立见证 -> 完成成功
        res = rb.evaluate(self.world, fixtures.swap_valid_events())
        self.assertEqual(res.rejections, ())
        st = res.snapshot["S2"]
        self.assertIsNone(st.stage)
        self.assertEqual(st.owner, "owner-2")
        self.assertEqual(st.generation, 2)
        self.assertEqual(len(st.consumed), 2)
        self.assertEqual(st.ended[-1].outcome, rb.STAGE_COMPLETED)

    def test_swap_during_freeze_stale_seal_rejected(self):
        # 见证迟于冻结 -> 冻结快照未见证 -> 旧签章无效 -> R-SEAL
        res = rb.evaluate(self.world, fixtures.swap_stale_seal_events())
        self.assertEqual(len(res.rejections), 1)
        rej = res.rejections[0]
        self.assertEqual(rej.rule, rb.R_SEAL)
        self.assertEqual(rej.event_ref, "E16.1")
        st = res.snapshot["S2"]
        # 失败不改变材料消费与拥有者
        self.assertEqual(st.consumed, ())
        self.assertEqual(st.owner, "owner-1")
        self.assertEqual(st.generation, 1)
        self.assertIsNotNone(st.stage)  # 签章类失败阶段仍冻结，可补正后重试

    def test_new_custodian_requires_independent_witness(self):
        # 新保管人未补齐独立见证 -> R-WITNESS
        res = rb.evaluate(self.world, fixtures.swap_no_independent_witness_events())
        self.assertEqual(len(res.rejections), 1)
        self.assertEqual(res.rejections[0].rule, rb.R_WITNESS)
        st = res.snapshot["S2"]
        self.assertEqual(st.consumed, ())
        self.assertEqual(st.owner, "owner-1")


class PermitContentionTests(unittest.TestCase):
    """必测：两个提议争用唯一许可。"""

    def setUp(self):
        self.world = fixtures.build_world()
        self.res = rb.evaluate(self.world, fixtures.permit_contention_events())

    def test_second_proposal_contending_permit_rejected(self):
        rej = {r.event_ref: r for r in self.res.rejections}
        self.assertEqual(rej["E12.1"].rule, rb.R_PERMIT)   # 争用唯一许可失败
        self.assertEqual(rej["E15.1"].rule, rb.R_PERMIT)   # 许可已消费
        self.assertEqual(len(self.res.rejections), 2)

    def test_permit_consumed_exactly_once_at_completion(self):
        st = self.res.snapshot["S1"]
        self.assertTrue(st.permit_consumed)
        self.assertEqual(st.owner, "owner-2")
        self.assertEqual(st.generation, 2)
        self.assertEqual(len(st.consumed), 2)

    def test_suite_reusable_without_permit(self):
        # 不带许可、持新代际回执的提议被受理
        dec = {d.event_ref: d for d in self.res.decisions}
        self.assertTrue(dec["E16.1"].accepted)


class ExpiryBoundaryTests(unittest.TestCase):
    """必测：过期恰在完成刻度。"""

    def setUp(self):
        self.world = fixtures.build_world()

    def test_complete_exactly_at_close_tick_expires(self):
        res = rb.evaluate(self.world, fixtures.expiry_boundary_events())
        rej = {r.event_ref: r for r in res.rejections}
        self.assertEqual(rej["E15.1"].rule, rb.R_WINDOW)  # 恰在闭端 15 即过期
        st = res.snapshot["S3"]
        # 失败不改变材料消费与拥有者
        self.assertEqual(st.consumed, ())
        self.assertFalse(st.permit_consumed)
        self.assertEqual(st.owner, "owner-3")
        self.assertEqual(st.generation, 2)
        # 阶段按过期结束
        self.assertEqual(st.ended[-1].outcome, rb.STAGE_EXPIRED)
        self.assertEqual(st.ended[-1].end_tick, 15)

    def test_complete_at_last_valid_tick_succeeds(self):
        res = rb.evaluate(self.world, fixtures.last_valid_tick_events())
        self.assertEqual(res.rejections, ())
        st = res.snapshot["S3"]
        self.assertEqual(st.owner, "owner-x")
        self.assertEqual(st.generation, 3)

    def test_late_proof_unlocks_next_proposal_but_never_backfills(self):
        res = rb.evaluate(self.world, fixtures.expiry_boundary_events())
        dec = {d.event_ref: d for d in res.decisions}
        rej = {r.event_ref: r for r in res.rejections}
        # 阶段未结束时的"晚到证明"被拒
        self.assertEqual(rej["E13.1"].rule, rb.R_LATE)
        # 过期结束后的晚到证明受理：解锁下一次提议
        self.assertTrue(dec["E16.1"].accepted)
        self.assertTrue(dec["E17.1"].accepted)
        st = res.snapshot["S3"]
        self.assertFalse(st.locked)
        # 不回填：已结束阶段记录保持一条 EXPIRED，结局与时刻未被改写
        self.assertEqual(len(st.ended), 1)
        self.assertEqual(st.ended[0].outcome, rb.STAGE_EXPIRED)
        self.assertEqual(st.ended[0].end_tick, 15)
        # 解锁后的新提议开启了全新阶段，而非复活旧阶段
        self.assertIsNotNone(st.stage)
        self.assertNotEqual(st.stage.stage_id, st.ended[0].stage_id)


class ReceiptBindingTests(unittest.TestCase):
    """回执只能用于指定账号和当前代际。"""

    def test_account_generation_and_duplication(self):
        world = fixtures.build_world()
        res = rb.evaluate(world, fixtures.receipt_binding_events())
        rules = [r.rule for r in res.rejections]
        self.assertEqual(rules, [rb.R_ACCT, rb.R_GEN, rb.R_DUP])
        dec = res.decisions[-1]
        self.assertTrue(dec.accepted)  # 合规提议受理
        st = res.snapshot["S4"]
        self.assertEqual(st.consumed, ())  # 三次失败均未消费材料
        self.assertEqual(st.owner, "owner-4")


class OrderingTests(unittest.TestCase):
    """候选提交以 (时刻, 事件号) 建立总序。"""

    def test_total_order_independent_of_input_order(self):
        world = fixtures.build_world()
        events = fixtures.swap_valid_events()
        shuffled = list(reversed(events))
        a = rb.evaluate(world, events)
        b = rb.evaluate(world, shuffled)
        self.assertEqual(a.snapshot, b.snapshot)
        self.assertEqual(a.rejections, b.rejections)
        self.assertEqual(a.decisions, b.decisions)

    def test_duplicate_tick_seq_rejected(self):
        world = fixtures.build_world()
        events = [
            rb.Event(10, 1, rb.EV_PROPOSE, "S4", custodian="cora",
                     receipts=fixtures.receipts_for("acct-c", 1)),
            rb.Event(10, 1, rb.EV_PROPOSE, "S4", custodian="cora",
                     receipts=fixtures.receipts_for("acct-c", 1)),
        ]
        res = rb.evaluate(world, events)
        self.assertEqual(len(res.rejections), 1)
        self.assertEqual(res.rejections[0].rule, rb.R_ORDER)


class ValidationTests(unittest.TestCase):
    """对快照和拒绝记录的校验。"""

    def setUp(self):
        self.world = fixtures.build_world()
        self.events = fixtures.expiry_boundary_events()
        self.res = rb.evaluate(self.world, self.events)

    def test_validate_snapshot_ok(self):
        self.assertEqual(rb.validate_snapshot(self.world, self.events, self.res.snapshot), ())

    def test_validate_snapshot_detects_tamper(self):
        tampered = dict(self.res.snapshot)
        st = tampered["S3"]
        tampered["S3"] = dataclasses.replace(st, owner="attacker")
        problems = rb.validate_snapshot(self.world, self.events, tampered)
        self.assertTrue(any("S3.owner" in p for p in problems))

    def test_validate_rejections_ok(self):
        self.assertEqual(
            rb.validate_rejections(self.world, self.events, self.res.rejections), ())

    def test_validate_rejections_detects_tamper(self):
        # 少报一条拒绝
        problems = rb.validate_rejections(self.world, self.events, self.res.rejections[:-1])
        self.assertTrue(any("缺失" in p for p in problems))
        # 篡改规则引用
        bad = list(self.res.rejections)
        bad[0] = dataclasses.replace(bad[0], rule=rb.R_SEAL)
        problems = rb.validate_rejections(self.world, self.events, bad)
        self.assertTrue(problems)


class OracleTests(unittest.TestCase):
    """oracle 选一个账号和不超过 6 事件逐条演算。"""

    def setUp(self):
        self.world = fixtures.build_world()

    def test_oracle_stepwise(self):
        steps = rb.oracle(self.world, "acct-a", fixtures.oracle_events())
        self.assertEqual(len(steps), 5)
        for step in steps:
            self.assertTrue(step.decision.accepted)
        # 逐步推进：提议后阶段开启，冻结后相位为 FROZEN，完成后代际升级
        self.assertEqual(steps[0].suite_state.stage.phase, rb.PROPOSED)
        self.assertEqual(steps[3].suite_state.stage.phase, rb.FROZEN)
        final = steps[-1].suite_state
        self.assertIsNone(final.stage)
        self.assertEqual(final.generation, 2)
        self.assertEqual(final.owner, "owner-2")

    def test_oracle_limits(self):
        with self.assertRaises(ValueError):
            rb.oracle(self.world, "acct-a", fixtures.swap_valid_events())  # 7 条 > 6
        with self.assertRaises(ValueError):
            rb.oracle(self.world, "acct-unknown", [])


class LimitTests(unittest.TestCase):
    """夹具上限：5 账号、8 套件、24 事件。"""

    def test_event_limit(self):
        world = fixtures.build_world()
        events = [
            rb.Event(i, 1, rb.EV_PROPOSE, "S4", custodian="cora",
                     receipts=fixtures.receipts_for("acct-c", 1))
            for i in range(rb.MAX_EVENTS + 1)
        ]
        with self.assertRaises(ValueError):
            rb.evaluate(world, events)

    def test_account_and_suite_limits(self):
        with self.assertRaises(ValueError):
            rb.evaluate(rb.World(tuple(f"a{i}" for i in range(6)), ()), [])
        suites = tuple(
            rb.Suite(f"S{i}", "acct-a", "o", 1, "c", 0, 10) for i in range(9))
        with self.assertRaises(ValueError):
            rb.evaluate(rb.World(("acct-a",), suites), [])


if __name__ == "__main__":
    unittest.main()
