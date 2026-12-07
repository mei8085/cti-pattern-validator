# 观察序列分级可行性证据分析

## 结论（先给答案）

**不能。** 分级器目前能拿到的 `inspect()` 摘要（`pattern_data` 三元组）是对解析树做
**扁平化 + 集合化** 后的产物，它：

1. **无法可靠区分**「单个观察表达式内部的 AND」与「多个观察表达式之间的 AND /
   FOLLOWEDBY」——只有最粗粒度的信号（观察层算子集合是否为空），且该信号在出现观察内
   OR、混合结构时会直接失真；
2. **无法还原**观测的先后顺序（FOLLOWEDBY 的左右次序、操作数归属）和括号分组；
3. 存在多组**摘要逐字段完全相同、但语义不同因而必须分到不同级别**的规则（见第 4 节，
   已用仓库代码实测确认）。

可靠的信息源是 ANTLR **解析树本身**，通过仓库已有的公开 API `Pattern.walk(listener)` /
`Pattern.visit(visitor)` 即可完整恢复（见第 6 节）。

---

## 1. 分级器手上到底有什么

入口：`stix2patterns/v21/pattern.py:22-33` 的 `Pattern.inspect()`，它用
`InspectionListener` 走一遍解析树，返回 `stix2patterns/inspector.py:9-10` 定义的具名三元组：

```python
_PatternData = collections.namedtuple("pattern_data",
                                      "comparisons observation_ops qualifiers")
```

三个字段的构造方式（`stix2patterns/v21/inspector.py`，v20 版本
`stix2patterns/v20/inspector.py` 代码逐行相同，结论对两个 STIX 版本同时成立）：

| 字段 | 容器类型 | 内容 | 扁平化发生在哪里 |
|---|---|---|---|
| `comparisons` | `dict[对象类型, list[(路径, 运算符, 值)]]` | 仅按对象类型归集的比较条件 | `__add_prop_tuple`（v21/inspector.py:22-26）把每个 `propTest` 无条件 append，不记录它属于哪个 `[...]` 观察、也不记录比较之间的 AND/OR |
| `observation_ops` | **`set`** | 只可能是 `{"AND"} / {"OR"} / {"FOLLOWEDBY"}` 的子集 | `exitObservationExpressions/Or/And`（v21/inspector.py:28-38）只做 `set.add` |
| `qualifiers` | **`set`** | `WITHIN/REPEATS/START STOP` 字符串 | v21/inspector.py:40-59，同样只做 `set.add` |

两个结构性事实决定了它的表达能力上限：

- **`observation_ops` 是集合而非序列**：算子出现几次、出现在树的哪个位置、左右操作数分别
  是谁，全部丢弃。`A FOLLOWEDBY B FOLLOWEDBY C` 与 `A FOLLOWEDBY B` 在该字段里都是
  `{"FOLLOWEDBY"}`。
- **listener 完全没有挂载比较层和括号分组的事件**：在两个 inspector.py 中 grep
  `comparisonExpression`、`ObservationExpressionCompound` 命中数均为 0。比较层的
  AND/OR（`[...]` 内部）和括号节点（语法规则 `observationExpression` 的
  `ObservationExpressionCompound` 分支，见 v21/grammars/STIXPatternParser.py:596-623）
  在摘要里不留任何痕迹。

## 2. 语法层面两种 AND 本来是不同的东西

仓库自带的 ANTLR 语法（v21/grammars/STIXPatternParser.py）层级为：

```text
pattern
└─ observationExpressions        # FOLLOWEDBY 在这一层（递归规则，:316-351）
   └─ observationExpressionOr    # 观察层 OR（:398-459）
      └─ observationExpressionAnd# 观察层 AND（:462-529）
         └─ observationExpression
             ├─ Simple:   [ comparisonExpression ]      # 一对方括号 = 一次观测
             ├─ Compound: ( observationExpressions )    # 括号分组，:594-621
             └─ + WITHIN / REPEATS / START STOP 限定词（:688 起的递归后缀）
comparisonExpression             # 比较层 OR（:819）
└─ comparisonExpressionAnd       # 比较层 AND（:902）
   └─ propTest                   # 单个比较条件
```

- `[a:x=1 AND a:y=2]` 的 AND 是 **`comparisonExpressionAnd`**：两个条件必须在**同一次
  观测（同一个 SCO / 同一个事件对象）**里同时成立。
- `[a:x=1] AND [a:y=2]` 的 AND 是 **`observationExpressionAnd`**：两次**不同的观测**
  各自成立即可（STIX 规范不要求同一对象）。
- `[a:x=1] FOLLOWEDBY [a:y=2]` 是 **`observationExpressions`** 层：两次观测且有先后
  时序。

这正是检测工程组两条分级规则的语义分界。但 `InspectionListener` 只监听了观察层三个
规则，**没有监听 `comparisonExpression(And)`**，所以比较层 AND 在输出里与「没有任何
布尔算子的单条件观察」无法区分。

## 3. 对三个具体问题的逐项判断

### 3.1 能否区分观察内 AND 与观察间 AND / FOLLOWEDBY？

**只有一个脆弱的间接信号，不构成可靠区分。**

实测（仓库当前代码，Python 3.12 + antlr4 4.13）：

| 规则 | `comparisons` | `observation_ops` |
|---|---|---|
| `[process:name='a' AND process:pid=1]`（观察内 AND，一级） | `{process: [(name,=,'a'),(pid,=,1)]}` | `set()` |
| `[process:name='a'] AND [process:pid=1]`（观察间 AND，另一级） | **完全相同** | `{'AND'}` |
| `[process:name='a'] FOLLOWEDBY [process:pid=1]`（时序，另一级） | **完全相同** | `{'FOLLOWEDBY'}` |

即「`observation_ops` 为空」**有时**意味着单观察。但这个信号有两类致命反例：

1. **观察内 OR 同样得到空集合**——`[process:name='a' OR process:pid=1]` 的摘要是
   `obs_ops=set()`，与观察内 AND 的摘要逐字段相等（见 4.1 碰撞组 1）。它根本不是
   「条件同时成立」，却会被任何「空集合 ⇒ 单观察内 AND ⇒ 一级」的逻辑误判为一级。
2. **混合结构无法定位**：`[a AND (b OR c)]`（比较层）给出 `obs_ops=set()`；
   `[a] AND [b] OR [c]`（观察层）给出 `{'AND','OR'}`。分级器只能知道「这规则里出现过
   AND 和 OR」，不知道哪个条件与哪个条件在同一次观测里同时成立。

### 3.2 能否还原观测先后？

**不能。**

- FOLLOWEDBY 的方向性（左先右后）只存在于解析树的递归结构中；listener 在
  `exitObservationExpressions` 里只判断 `ctx.FOLLOWEDBY()` 是否存在并 `add` 一个字符串
  （v21/inspector.py:28-30），左右子树信息被丢弃。
- `comparisons` 里 list 的顺序只是 ANTLR 遍历到 `propTest` 的先后，跨对象类型被 dict
  拆桶，不能当作观测顺序。实测 `[a] FOLLOWEDBY [b]` 与逆序规则
  `[b] FOLLOWEDBY [a]`（同类型条件）只有 list 顺序差异，**没有任何字段标明谁先谁后**；
  一旦条件对象类型不同，dict 键顺序本身也不稳定。
- 连 FOLLOWEDBY **出现了几次**都拿不到：`A FB B FB C` 与 `A FB B` 的
  `observation_ops` 都是 `{"FOLLOWEDBY"}`。

### 3.3 能否还原括号分组？

**不能。** 括号对应语法中的 `ObservationExpressionCompoundContext`
（STIXPatternParser.py:596-623），而两个 inspector 都没有
`enter/exitObservationExpressionCompound` 处理器，括号在摘要里零痕迹。实测
`(A FB B) AND C` 与 `A FB (B AND C)` 输出完全相同（见 4.2 碰撞组 2）。

## 4. 同摘要、不同级别（或不同语义）的实测碰撞规则

以下每组均用 `stix2patterns.v21.pattern.Pattern(...).inspect()` 实测，三元组规范化后
**完全相等**（v20 同样成立，已验证 v20/v21 输出一致）。

### 4.1 碰撞组 1：观察内 AND vs 观察内 OR（直接打穿一级判定）

```text
R1  [process:name = 'a' AND process:pid = 1]     ← 同一次观测两条件同时成立，应判一级
R2  [process:name = 'a' OR  process:pid = 1]     ← 任一条件成立即可，语义是“或”
```

两者摘要均为：

```python
comparisons   = {'process': [(['name'], '=', "'a'"), (['pid'], '=', '1')]}
observation_ops = set()
qualifiers    = set()
```

原因：比较层 AND/OR 都没有任何 listener 记录。任何「同观测 AND ⇒ 一级」的规则在这份
摘要上都会把 OR 规则一起抬成一级。

### 4.2 碰撞组 2：括号分组 + FOLLOWEDBY 归属不同

```text
R3  ([process:name='a'] FOLLOWEDBY [process:pid=1]) AND [process:ppid=2]
    语义：先观测到(name)再观测到(pid)，这一整组与(ppid)观测同时成立（无先后要求）
R4  [process:name='a'] FOLLOWEDBY ([process:pid=1] AND [process:ppid=2])
    语义：(name)观测先发生，之后才出现(pid)与(ppid)同时成立的观测
```

两者摘要均为：

```python
comparisons    = {'process': [name='a', pid=1, ppid=2]}   # 顺序也一致
observation_ops = {'AND', 'FOLLOWEDBY'}
qualifiers     = set()
```

时序含义完全不同（FOLLOWEDBY 绑定的右操作数不同），分级器无法区分。

### 4.3 碰撞组 3：观察数量不同（2 个观察 vs 3 个观察）

```text
R5  [process:name='a'] AND [process:pid=1] AND [process:ppid=2]
    三次独立观测，两个观察间 AND
R6  [process:name='a'] AND [process:pid=1 AND process:ppid=2]
    两次观测；pid 与 ppid 必须在同一次观测里同时成立
```

两者摘要均为 `obs_ops={'AND'}`，三个比较条件的归集结果完全相同。若分级标准是
「N 次观测按先后/独立成立」，R5 与 R6 的级别应不同，却无法区分。

### 4.4 碰撞组 4：限定词挂载位置不同

```text
R7  ([process:name='a'] FOLLOWEDBY [process:pid=1]) WITHIN 5 SECONDS
    5 秒窗口约束整条时序（两次观测必须在 5 秒内先后发生）
R8  [process:name='a'] FOLLOWEDBY ([process:pid=1] WITHIN 5 SECONDS)
    WITHIN 只约束右侧单次观测；两次观测之间没有总时限
```

两者摘要均为 `obs_ops={'FOLLOWEDBY'}, qualifiers={'WITHIN 5 SECONDS'}`。限定词挂在
哪个子树上（`ObservationExpressionWithinContext` 的父子关系，STIXPatternParser.py:625
起）在 set 化后丢失。同类碰撞还有：同值 WITHIN 分别挂在 OR 的两个分支上 vs 挂在 OR
整体上，`qualifiers` 集合因去重而完全相等（已实测）。

### 4.5 补充：算子计数丢失导致的碰撞

```text
R9   [a:x=1] FOLLOWEDBY [b:y=2] FOLLOWEDBY [c:z=3]   # 两段时序、三次观测
R10  [a:x=1] AND [b:y=2] AND [c:z=3]                 # 无时序要求
```

二者 `observation_ops` 分别为 `{'FOLLOWEDBY'}` 与 `{'AND'}`——这一个最简场景尚可区分；
但只要规则里同时出现两种算子（如碰撞组 2），各算子**出现次数、覆盖的操作数范围**就无从
得知。`R9` 与任何「含一个 FOLLOWEDBY + 若干 AND」的三观察规则在算子集合层面同形。

## 5. 分级器还缺哪些信息

| 缺失信息 | 为什么需要 | 当前摘要中的状态 |
|---|---|---|
| **观察边界**：每个 `propTest` 属于哪个 `[...]`（第几个观察表达式） | 判定「同一次观测内同时成立」vs「多次观测」的根本依据 | 完全丢失，条件被拍平进按类型分桶的 dict |
| **比较层布尔结构**：观察内 AND / OR / NOT 及其嵌套（`comparisonExpression` / `comparisonExpressionAnd` 节点） | 碰撞组 1；一级规则要求的是 AND 而非 OR | inspector 无对应处理器，零记录 |
| **观察层算子的树状结构**：每个 AND/OR/FOLLOWEDBY 的左右子节点，而非算子名集合 | 碰撞组 2、3；区分算子作用域与操作数归属 | 只有 `set`，次数/位置/归属全丢 |
| **观测顺序**：FOLLOWEDBY 的方向与全序列表 | 「多次观测按先后顺序出现」这条分级规则的核心 | 方向信息丢弃；list 顺序不可用于跨桶推断 |
| **括号分组**：`ObservationExpressionCompound` 节点 | 碰撞组 2；决定算子结合方式 | 零记录 |
| **限定词作用域**：WITHIN/REPEATS/START STOP 挂在哪个子树、同类型限定词各自的值 | 碰撞组 4；时序窗口是分级的重要证据 | `set` 去重，挂载点与重复值丢失 |
| **观察表达式与限定词的对应关系** | REPEATS 几次、WITHIN 多长是针对哪条（子）序列 | 丢失 |

## 6. 可靠的信息源与取得方式

**唯一可靠来源是 ANTLR 解析树**，而且不需要重新实现解析器——仓库已经把通道公开了：

- `stix2patterns/v21/pattern.py:13-20`：`Pattern(pattern_str)` 构造时即生成完整解析树
  （`self.__parse_tree`，v20 同名类同构）。
- `pattern.py:35-40` `Pattern.walk(listener)`：公开 API，传入自定义
  `STIXPatternListener` 子类即可遍历全树。
- `pattern.py:42-49` `Pattern.visit(visitor)`：公开 API，可用 visitor 模式自底向上
  直接构造结构化结果。
- 语法生成代码 `stix2patterns/v21/grammars/STIXPatternParser.py`（v20 同理）给出了全部
  可用的上下文类型与取 token 方法：
  - 观察边界：`ObservationExpressionSimpleContext`（一个实例 = 一次观测），
    其 `comparisonExpression()` 可取该观察完整的比较表达式树；
  - 括号：`ObservationExpressionCompoundContext`；
  - 观察层算子：`ObservationExpressionsContext.FOLLOWEDBY()`、
    `ObservationExpressionOrContext.OR()`、`ObservationExpressionAndContext.AND()`，
    各自的子上下文即左右操作数；
  - 比较层算子：`ComparisonExpressionContext.OR()` 与
    `ComparisonExpressionAndContext`（含 `.AND()`）；
  - 限定词作用域：`ObservationExpressionWithin/Repeated/StartStopContext`，父子关系即
    作用域；
  - 顺序的底层保障：每个 context 的 `start.tokenIndex / stop.tokenIndex` 保留了源码
    token 位置（实测两个 simple observation 分别得到 tokenIndex 0..6 与 8..14），
    FOLLOWEDBY 的左右子树天然按位置有序。

### 建议的落地方式

1. **新增一个结构化 listener（推荐）**：仿照现有 `InspectionListener` 实现，在
   `enterObservationExpressionSimple` 时开启新观察、在其内部按
   `comparisonExpression(And)` 节点递归记录 AND/OR 树；在
   `exitObservationExpressions/Or/And` 中把左右子结果组成带算子标签的节点（而不是
   `set.add`）；在 `enter/exitObservationExpressionCompound` 记录分组；限定词在对应
   `exitObservationExpression*` 节点上就地挂载。输出建议为嵌套树，例如：

   ```python
   # 示意：[a] FOLLOWEDBY ([b] AND [c])
   ("FOLLOWEDBY",
     [("OBS", [("AND"| "OR" | "PROP", ...)])],
     ("GROUP", ("AND", obs_b, obs_c), qualifiers=...))
   ```

   已用概念验证代码确认：仅通过公开的 `Pattern.walk()` 挂载上述事件，就能从
   `(A FB B) AND C` 与 `A FB (B AND C)` 两棵树打印出不同的分组与算子归属（见本仓库
   分析过程中的实测输出），信息完备。
2. **不要试图从现有 `pattern_data` 反推**：第 4 节的碰撞证明信息在 `inspect()` 阶段已
   被不可逆地销毁（集合去重、dict 分桶），下游任何启发式都无法恢复。
3. **分级判定改在结构化树上做**：
   - 一级（同次观测同时成立）⇔ 条件同属一个 `ObservationExpressionSimpleContext` 且
     比较层路径上为 AND；
   - 另一级（多次观测）⇔ 条件分属不同 simple observation，经
     `observationExpressionAnd`（独立成立）或 `observationExpressions` 的
     FOLLOWEDBY（按 token 位置确定先后）连接；
   - 括号与限定词直接读取 compound/within 节点，不再依赖字符串猜测。
4. **v20/v21 需分别处理**：两个版本各自有独立的 grammars 包与 listener 基类
   （`stix2patterns/v20/`、`stix2patterns/v21/`），但规则名与上下文类型一致，同一套
   listener 逻辑可复制适配；入口已有版本分流（`stix2patterns/validator.py:31-34`）。

## 附：实测环境与复现方式

- 代码版本：当前工作区 `stix2-patterns` 2.1.2，ANTLR 4.13 生成的语法，Python 3.12；
- 基线：`pytest stix2patterns/test/v20/test_inspector.py
  stix2patterns/test/v21/test_inspector.py` 共 39 项全部通过；
- 复现：对第 4 节任意两条规则分别调用
  `Pattern(rule).inspect()`，比较 `comparisons / observation_ops / qualifiers`
  三个字段即可看到逐字段相等；解析树差异可对同一规则调用 lexer+parser 后
  `tree.toStringTree(recog=parser)` 查看（观察内 AND 显示为
  `comparisonExpressionAnd`，观察间 AND 显示为 `observationExpressionAnd`，
  括号显示为 `ObservationExpressionCompound`）。
