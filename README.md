# sre-alert-route-loop-validator

告警路由状态机与循环验证器（Python 3.8.2，仅标准库）。

输入路由树（route tree）、匹配器（matchers）、receiver、continue 规则、
group wait、静默（silence）与升级规则（escalation），计算**每次告警的实际
通知集合**，并输出：

- 循环链（continue 互相触发 / 升级递归形成的环）；
- 重复通知（同一 receiver 被多个节点或多条路径命中，含证据路径）；
- 应停止节点（循环重入点、被静默且无有效升级出口的终止节点）。

> **本项目是纯计算的路由模拟器，不会发送任何真实通知。**
> 默认通知出口 `RecordingNotifier` 只把结果记录在内存列表中，不连接邮件、
> IM、webhook 等任何外部通道；仓库中也不存在任何网络发送代码。

## 目录结构

```
alertrouter/
  model.py       # Matcher / Route / Silence / EscalationRule / RouteSet
  engine.py      # 路由状态机：遍历、升级递归、静默、去重、停止节点
  validator.py   # 循环验证器：构图、三色 DFS 找环、静默重叠、重复预检
  notifier.py    # 通知出口协议与内存记录实现（无真实发送）
tests/           # unittest 用例
examples/demo.py # 端到端示例
```

## 路由语义

1. **匹配器**：支持 `=`、`!=`、`=~`、`!~` 四种操作符，正则完全锚定
   （等价 Alertmanager），缺失标签按空字符串处理。
2. **深度优先遍历**：子节点按声明顺序评估。
3. **continue 规则**：命中且 `continue=true` 时继续评估后续兄弟；
   命中且 `continue=false` 时截断后续兄弟（父路由截断）。
4. **父路由截断**：只要存在命中的子节点，父节点自身不再下发通知，
   由子路由接管该告警（与 Alertmanager 一致）。
5. **receiver / group_wait 继承**：节点未配置时向上继承最近的父级值。
6. **升级递归**：命中节点的每条 escalation 在等待 `wait_seconds` 后把目标
   节点重新送入状态机，支持多级升级；升级边与 continue 边统一参与循环检测。
7. **静默范围**：`scope_ids` 为空表示全局静默；非空时只静默指定节点及其
   子树。静默只抑制通知下发，**不改变遍历**，因此被静默分支上的循环仍会
   被识别。
8. **循环与菱形的区别**：仅当当前调用路径上重复出现同一节点才判定为循环；
   同一节点经不同合法路径到达（DAG 菱形汇聚）记为重复通知而非循环。
9. **重复通知去重**：同一 receiver 的多次投递合并为一条实际通知，
   同时保留全部命中节点与路径作为重复证据。

## 输入格式

用 `RouteSet.from_dict` 加载，或直接构造 dataclass：

```python
config = {
    "root": {
        "id": "root",
        "receiver": "platform-default",
        "group_wait": 10,
        "children": [
            {
                "id": "sre",
                "matchers": ['team=~"sre|all"'],
                "receiver": "sre-oncall",
                "continue": True,
                "group_wait": 30,
                "escalations": [{"target_id": "dba", "wait_seconds": 60}],
            },
            {
                "id": "dba",
                "matchers": ['team=~"dba|all"'],
                "receiver": "dba-oncall",
                "continue": True,
                "escalations": [{"target_id": "sre", "wait_seconds": 90}],
            },
        ],
    },
    "silences": [
        {"id": "dba-freeze", "matchers": ['env="prod"'], "scope_ids": ["dba"]}
    ],
}
route_set = RouteSet.from_dict(config)
result = RoutingEngine(route_set).route(
    Alert("alert-1", {"team": "all", "env": "prod"})
)
```

匹配器既可以传字符串，也可以传
`{"label": "team", "op": "=~", "value": "sre|all"}` 形式的字典。

## 输出说明

`RoutingResult` 字段：

- `notifications`：去重后的实际通知（receiver、触发时间、命中节点、路径）；
- `duplicates`：同一 receiver 的重复通知证据（`DuplicateReport`）；
- `silenced_dispatches`：被静默抑制的投递及其静默 id；
- `cycles`：循环链，每一跳含 `escalate:<node>` 标记；
- `stop_nodes`：应停止节点；
- `matched_nodes` / `dispatches`：完整匹配与投递轨迹。

`CycleValidator.validate(alert)` 另外提供静态视角的 `Cycle`、
`StopNode`、`SilenceOverlap` 与重复 receiver 预检。

## 运行

运行单元测试：

```bash
python -m unittest
```

运行示例（不发送真实通知）：

```bash
python examples/demo.py
```

## 测试覆盖

- `tests/test_continue_and_cycles.py`：continue fan-out、`continue=false`
  截断、互相升级循环链、循环重入停止节点、同 receiver 重复去重、继承语义；
- `tests/test_silence.py`：分支静默、全局静默、静默重叠、静默不掩盖循环、
  静默标签不匹配；
- `tests/test_escalation.py`：多级升级时序、升级路径记录、升级递归循环、
  升级进入静默目标、菱形汇聚重复；
- `tests/test_matchers.py`：四种操作符、正则锚定、非法配置报错。

## 兼容性

代码仅使用 Python 3.8.2 可用的标准库特性（`dataclasses`、`typing`、
`re`、`collections`），未使用 3.9+ 的内建泛型或 `X | Y` 联合类型注解。
