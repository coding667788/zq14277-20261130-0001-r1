# recoverybraid —— 字段与裁决规则说明

虚构账号离线恢复分期的审计内核。纯函数、单进程、同步、仅标准库、全内存数据。

## 文件

| 文件 | 内容 |
|---|---|
| `recoverybraid.py` | 审计内核：数据模型、`evaluate` / `validate_snapshot` / `validate_rejections` / `oracle` |
| `fixtures.py` | 内存夹具（3 账号 / 4 套件 / 每场景 ≤ 8 事件，均在 5 / 8 / 24 上限内） |
| `test_recoverybraid.py` | `python -m unittest test_recoverybraid -v` 直接运行 |

## 核心字段

**Suite（恢复套件）**：`suite_id`、`account`、`owner`、`generation`（当前代际）、
`custodian`（代理保管人）、`window_open` / `window_close`（恢复窗口，半开区间
`[open, close)`）。套件目录载明两类回执：`PRIMARY` 与 `BACKUP`，并含一次替换许可。

**Receipt（回执）**：`kind`（类别）、`account`（绑定账号）、`generation`（绑定代际）。

**Event（候选提交）**：总序键 `(tick, seq)`；`kind` ∈ `PROPOSE / DELIVER_SEAL /
WITNESS_SEAL / SWAP_CUSTODIAN / INDEPENDENT_WITNESS / FREEZE / COMPLETE / LATE_PROOF`。

**Stage（阶段）**：`PROPOSED → FROZEN → 完成或过期结束`。冻结时把保管人签章的
`delivered_at_freeze` / `witnessed_at_freeze` 拍成快照，之后不可追改。

**SuiteState（快照单元）**：`generation`、`owner`、`permit_consumed`、`consumed`
（已消费回执）、`custodian`、`stage`、`locked`（过期结束待解锁）、`ended`
（已结束阶段台账，晚到证明不得回填）。

## 裁决规则（判定引用）

| 引用 | 规则 |
|---|---|
| `R-ORDER` | 事件按 `(时刻, 事件号)` 总序处理；键重复即拒绝 |
| `R-SUITE` | 事件必须指向已登记套件 |
| `R-STAGE` | 生命周期不可越迁、不可重叠：提议→冻结→完成 |
| `R-KIND` | 回执类别须在目录载明的两类之内 |
| `R-ACCT` | 回执只可用于指定账号 |
| `R-GEN` | 回执只可用于当前代际（完成成功后代际 +1，旧回执即失效） |
| `R-DUP` | 提议须恰好齐备两类回执且不重复 |
| `R-PERMIT` | 替换许可唯一且单用：进行中阶段已保留或许可已消费时，争用提议即拒；许可仅在完成成功时消费 |
| `R-WINDOW` | 冻结与完成须落在 `[open, close)`；完成时刻恰等于 `close` 即过期 |
| `R-SEAL` | 签章链以冻结时快照为准：冻结期间更换保管人时，旧签章有效 ⟺ 冻结时已送达并已见证 |
| `R-WITNESS` | 见证人须独立于保管人；冻结期间换入的新保管人须补齐独立见证方可完成启用 |
| `R-LOCK` | 阶段过期结束后套件锁定，须晚到证明解锁才可再提议 |
| `R-LATE` | 晚到证明只开启下一次提议；阶段未结束或无待解锁阶段时提交即拒，已结束阶段台账一律不回填 |

## 关键语义

- **失败守恒**：提议 / 冻结 / 完成的失败只追加 `Rejection(event_ref, rule, detail)`，
  不改变 `consumed`、`permit_consumed`、`owner`、`generation`。
- **窗口过期**：窗口外的 `COMPLETE` 除拒绝外，阶段按 `EXPIRED` 结束并置 `locked`；
  签章类失败阶段保持 `FROZEN`，可补正后重试。
- **材料消费时机**：回执与许可仅在 `COMPLETE` 成功时消费，同时 `owner` 变更、
  `generation` 升级。
- **oracle**：`oracle(world, account, events)` 选一个账号、筛出该账号套件的事件
  （≤ 6 条），逐条演算，返回每步 `(event, decision, suite_state)`。
- **校验**：`validate_snapshot` / `validate_rejections` 重算事件流并与待校验的
  快照 / 拒绝记录逐字段比对，返回差异描述元组（空 = 通过）。
