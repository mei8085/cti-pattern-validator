# STIX 2.0 / 2.1 时间窗口限定符的接收差异

本文回答迁移前需要弄清的问题：**同一份带 `START` / `STOP` 时间窗口的模式，按 2.0 和 2.1 分别校验时，哪些写法只被其中一边接受，以及两边的判定是否符合各自版本的规范。**

结论先行：

- 两版之间**唯一**会造成“一边通过、另一边不通过”的差异是**限定符重复**（同一个观察表达式上出现两次同类型的限定符）。`START`/`STOP`、`WITHIN`、`REPEATS` 三类都会触发，机制完全相同。
- 该差异方向是单向的：**2.0 接受、2.1 拒绝**。2.0 规范没有“不得重复”的要求；2.1 规范明确要求 “An Observation Expression MUST NOT have more than one Qualifier of a particular type”。
- 时间戳的字面量格式（UTC、`Z` 结尾、小数秒位数）、`WITHIN` / `REPEATS` 的词法形式，在 2.0 与 2.1 中**判定完全一致**，因为它们共用同一份由 `scripts/regenerate_grammars.sh` 生成的语法，唯一差别是 `EXISTS` 操作符。
- 迁移动作：只需改写 **2.0 中被接受、但在同一表达式上重复了同类型限定符**的规则；其它写法（包括 2.0 与 2.1 都拒绝的写法）无需改动，且 2.1 已通过的结果不受影响。

---

## 1. 代码里版本是如何分流的

仓库对“2.0 规则”和“2.1 规则”走两条不同代码路径：

| 位置 | 作用 |
| --- | --- |
| `stix2patterns/validator.py:31-34` | 只认精确字符串 `'2.1'`；其余任何 `stix_version` 值都落到 2.0 分支 |
| `stix2patterns/__init__.py:1` | `DEFAULT_VERSION = '2.1'`（缺省即按 2.1 校验） |
| `stix2patterns/v20/validator.py:40-52` | 2.0：解析 + 对象/哈希值校验，**没有限定符重复检查** |
| `stix2patterns/v21/validator.py:108-112` | 2.1：解析 + 对象校验 + `ValidationListener` 限定符重复检查 |
| `stix2patterns/v21/validator.py:16,39-66` | `QualType` 枚举与 `ValidationListener`：对 `Simple` 表达式建集合，遇到同类型限定符即抛 `DuplicateQualifierTypeError` |

**迁移注意（路由）**：`stix_version` 只做精确匹配 `'2.1'`。`'2.1.0'`、`'2.1rc'`、`'v2.1'`、`''` 都会被当作 2.0 校验（行为上等于不做重复检查）。既然规则包元数据里登记的版本号决定交给哪套解析器，就必须保证 2.1 条目写的是精确的 `'2.1'`，否则重复限定符规则会被静默放行。

两套语法的差异仅在一处：`scripts/regenerate_grammars.sh:81-83` 从上游语法中删掉 `EXISTS`，生成 2.0 变体。`startStopQualifier`、`withinQualifier`、`repeatedQualifier`、`TimestampLiteral` 在两版生成代码里逐字相同（`v20/grammars/STIXPatternParser.py:1428` 与 `v21/grammars/STIXPatternParser.py:1478`）。**因此任何时间窗口差异都不可能来自词法/语法层，只可能来自 2.1 额外的限定符后置检查。**

---

## 2. 两版规范对时间窗口/限定符的定义

### 2.0（Part 5 §4.1.1）

> Each Observation Expression MAY have additional temporal or repetition restrictions using the respective WITHIN, START / STOP, and REPEATS keywords.
>
> `a START x STOP y` — **a MUST be an Observation Expression or a preceding Qualifier.** All Observations that match a MUST have an observation time >= x and < y.
>
> `x` and `y` **MUST be a timestamp** as defined in section 2.10 of STIX Version 2.0 Part 1（csprd01 版为 2.10，cs01 版编号为 2.11）. 两者定义文本逐字一致。

规范**没有**“同一表达式不得出现两个同类型限定符”的规定；反而 “a MUST be … a preceding Qualifier” 的写法把限定符链（后一个限定符作用于前一个限定符的结果）当作合法结构。规范还专门说 “more complex patterns may use more than one [Qualifier]”。所以 2.0 接受同类型限定符重复，与 2.0 规范是一致的。

### 2.1（§9.5.1）

> Each Observation Expression MAY have additional temporal or repetition restrictions using the respective WITHIN, START / STOP, and REPEATS keywords. **An Observation Expression MUST NOT have more than one Qualifier of a particular type.**
>
> `a START x STOP y` — a MUST be an Observation Expression or a preceding Qualifier. … `x` and `y` **MUST be of type timestamp**.

新增了一句 2.0 没有的硬性约束。所以 2.1 拒绝重复限定符，与 2.1 规范也是一致的。

### 时间戳字面量（两版逐字相同）

2.0 Part 5 §2 “Constants”：

> timestamp … MUST be surrounded by apostrophes (U+0027) and **prefixed with a 't'** (U+0074).

2.0 Part 1 §2.10（csprd01；cs01 版编号为 §2.11）/ 2.1 §2.16（Requirements 段逐字一致）：

> MUST be a valid RFC 3339-formatted timestamp using the format `YYYY-MM-DDTHH:mm:ss[.s+]Z` … sub-second precision is optional, and that if no digits are provided, the decimal place MUST NOT be present. The timestamp MUST be represented in the UTC timezone and MUST use the "Z" designation.

即两版对 `START`/`STOP` 里时间戳的要求完全相同：必须带 `t'...'`、必须是 UTC 的 `Z` 结尾、小数秒可省略但省略时不得留小数点。

---

## 3. 实测：两版接收差异矩阵

以下结果由仓库代码实测（`stix2patterns.validator.run_validator`，分别为 `stix_version='2.0'` 与 `'2.1'`）。`S` / `E` 代表任意合法 UTC 时间戳。

### 3.1 唯一的分歧：限定符重复（2.0 PASS / 2.1 FAIL）

| 模式（`[x:a='b']` 为占位观察表达式） | 2.0 | 2.1 | 2.1 错误 |
| --- | --- | --- | --- |
| `[x:a='b'] START S STOP E START S STOP E` | PASS | FAIL | `Duplicate qualifier type encountered: STARTSTOP` |
| `[x:a='b'] WITHIN 5 SECONDS WITHIN 6 SECONDS` | PASS | FAIL | `… : WITHIN` |
| `[x:a='b'] REPEATS 2 TIMES REPEATS 3 TIMES` | PASS | FAIL | `… : REPEATS` |
| `[x:a='b'] START S STOP E WITHIN 5 SECONDS START S STOP E` | PASS | FAIL | `… : STARTSTOP` |
| `[x:a='b'] WITHIN 5 SECONDS START S STOP E WITHIN 6 SECONDS` | PASS | FAIL | `… : WITHIN` |
| `[x:a='b'] WITHIN 5 SECONDS REPEATS 2 TIMES WITHIN 6 SECONDS` | PASS | FAIL | `… : WITHIN` |
| `([x:a='b'] WITHIN 5 SECONDS WITHIN 6 SECONDS)` | PASS | FAIL | `… : WITHIN` |
| `([x:a='b'] START S STOP E START S STOP E)` | PASS | FAIL | `… : STARTSTOP` |
| `[x:a='b'] AND [y:c='d'] START S STOP E START S STOP E` | PASS | FAIL | `… : STARTSTOP` |

要点：

- 只要**同一个（非括号复合的）观察表达式**上，同类型限定符出现两次，2.0 收、2.1 拒。实现上 `ValidationListener` 对每个 `ObservationExpressionSimple` 新建一个类型集合（`v21/validator.py:53-54`），后续每挂一个限定符就检查一次（`v21/validator.py:59-66`）。
- `START`/`STOP` 在实现中被当作**一个** `STARTSTOP` 类型：重复的是整对 `START … STOP`，不是单独重复 `START` 或 `STOP`。仅写 `START` 或仅写 `STOP` 两版都拒绝（语法要求成对）。
- 复合（带括号）表达式上的重复**不会**在 2.1 报错（见 3.2），因为检查以“直接挂在某个 simple 表达式上”为粒度，括号分组把作用对象换成了 `Compound` 节点。

### 3.2 两版判定一致、且都接受的写法

| 写法类别 | 例子 | 2.0 | 2.1 |
| --- | --- | --- | --- |
| 单次 START/STOP | `[x:a='b'] START S STOP E` | PASS | PASS |
| 不同类限定符链 | `[x:a='b'] START S STOP E WITHIN 5 SECONDS` / `… WITHIN 5 SECONDS START S STOP E` / `… START S STOP E REPEATS 5 TIMES` | PASS | PASS |
| 括号分组后挂限定符 | `([x:a='b'] AND [y:c='d']) START S STOP E START S STOP E` | PASS | PASS |
| 括号把重复“藏”到 compound 上 | `([x:a='b'] AND [y:c='d']) WITHIN 5 SECONDS WITHIN 6 SECONDS`；`([x:a='b'] REPEATS 2 TIMES) REPEATS 2 TIMES` | PASS | PASS |
| 分组内重复 + 额外外层限定符 | `([x:a='b'] START S STOP E) WITHIN 30 SECONDS` | PASS | PASS |
| 两个分支各挂一对 START/STOP | `[x:a='b'] START S STOP E AND [y:c='d'] START S STOP E` | PASS | PASS |
| 秒级/小数秒时间戳 | `START t'…:00Z'`、`.1Z`、`.123456Z`、`.123456789Z` | PASS | PASS |
| 时间戳边界年份 | `t'0000-01-01T00:00:00Z'`、`t'9999-12-31T23:59:59Z'` | PASS | PASS |
| 反向/相同窗口、语义不合规但语法合法 | `START t'2024-12-31…Z' STOP t'2024-01-01…Z'`；`START S STOP S` | PASS | PASS |
| 语法合法但日历上不存在的日期 | `t'2024-02-30T…Z'`（`04-31`、非闰年 `02-29` 同类） | PASS | PASS |
| WITHIN 整数或小数、零值 | `WITHIN 300 SECONDS`、`300.5`、`.5`、`0`、`0.0` | PASS | PASS |
| REPEATS 整数、零值 | `REPEATS 5 TIMES`、`REPEATS 0 TIMES` | PASS | PASS |

### 3.3 两版判定一致、且都拒绝的写法

这些写法在两版中都失败（因此不属于“只有一边接受”的差异，迁移时**不需要**为了跨版本而改写——它们本来就不是合法的 2.0 模式）：

| 写法 | 共同原因 |
| --- | --- |
| `START t'2024-01-01T00:00:00' STOP …`（无 `Z`） | 词法要求 UTC `Z` 结尾 |
| `START t'2024-01-01T00:00:00+01:00' STOP …`（时区偏移） | 规范要求 UTC，词法只认 `Z` |
| `START t'2024-01-01T00:00:00z'`（小写 `z`） | 只有大写 `Z` |
| `START t'2024-01-01 00:00:00Z'`（空格替代 `T`） | 词法要求 `T` |
| `t'24-01-01T00:00:00Z'`（两位年份） | 年份必须 4 位 |
| `t'2024-13-…Z'` / `t'2024-01-32…Z'` / `t'…T25:00:00Z'` / `t'…T12:60:00Z'` | 月/日/时/分超出词法允许范围 |
| `START t '…Z'`（`t` 与引号间有空格） | `t'` 必须紧邻 |
| 只写 `START …` 或只写 `STOP …` | 限定符必须成对 |
| `WITHIN 5 HOURS` / `WITHIN -5 SECONDS` / `WITHIN 1e3 SECONDS` | 只认 `SECONDS`、非负整数/小数 |
| `WITHIN 0300 SECONDS`（前导零）/ `WITHIN 5. SECONDS`（尾随小数点） | 词法不接受 |
| `REPEATS 5.0 TIMES` / `REPEATS -5 TIMES` | 只认正整数 |
| 小写关键字 `within 2 seconds` | 关键字必须大写 |

### 3.4 实现与规范的已知偏差（两版相同，不影响版本差异结论）

- `WITHIN 0 SECONDS`、`REPEATS 0 TIMES`：两版都 PASS，但规范要求 `x` 是**正**浮点数/整数（`0` 不满足 “positive”）。这是语法层的共同偏差，不是 2.0/2.1 差异。
- 日历语义（`2024-02-30`、反向 `START` 晚于 `STOP`）：两版都只做词法区间检查（日 01–31、月 01–12），不校验真实日历或窗口先后，两版一致。

---

## 4. 旧 2.0 规则迁入 2.1 时的改写清单

只有**2.0 通过、2.1 因重复限定符报错**的规则需要改。原则：把“重复的同类型限定符”变成“互不相同的类型”或“括号分组”，让任一 simple 表达式上同类型限定符最多一个。

| 待迁移写法（2.0 通过） | 2.1 改写 | 说明 |
| --- | --- | --- |
| `[a] START S STOP E START S STOP E` | 删去多余的一对，或把其中一对移入括号分支：`[a] AND ([b] START S STOP E) START S STOP E` | 同类型限定符只保留一个作用点 |
| `[a] WITHIN 5 SECONDS WITHIN 6 SECONDS` | 合并/取其一：`[a] WITHIN 6 SECONDS`（或 `5`），或 `([a] WITHIN 5 SECONDS) WITHIN 6 SECONDS` | 后者把内层移到括号内，外层作用于 compound |
| `[a] REPEATS 2 TIMES REPEATS 3 TIMES` | 合并为等效次数：`[a] REPEATS 6 TIMES`（若确为连乘语义）或 `([a] REPEATS 2 TIMES) REPEATS 3 TIMES` | 两版语义解释不同，务必与规则作者确认意图后改写 |
| `[a] START S STOP E WITHIN 5 SECONDS START S STOP E` | `[a] START S STOP E WITHIN 5 SECONDS` 或 `([a] START S STOP E WITHIN 5 SECONDS) START S STOP E` | 同上 |
| `[a] AND [b] START S STOP E START S STOP E` | `[a] AND ([b] START S STOP E) START S STOP E` | 明确把重复那一对只挂到一个分支 |

**不要**为“迁就 2.0”改动以下内容（它们在两版中判定一致）：UTC `Z` 时间戳的写法、小数秒、`WITHIN` 的整数/小数值、合法的跨类型限定符链（如 `START S STOP E WITHIN 5 SECONDS`）。这些写法在 2.1 下本来就通过，迁移无需触碰。

**口径基准**：2.1 已通过（PASS）的规则，其校验结果保持不变。上面的改写只针对 2.0 通过、2.1 报 `Duplicate qualifier type encountered` 的条目；改写的目标形态都选在两版中仍是 PASS 的写法（已实测，见 3.2），因此不会把 2.1 的既有通过结果改坏。

> 提示：规则包元数据里的版本号必须写精确的 `'2.1'`（见第 1 节）。写成 `'2.1.0'`、`'v2.1'` 等会落到 2.0 分支，重复限定符将被放行，等于没有执行 2.1 的规范约束。

---

## 5. 一句话总结

两代解析器在 `START`/`STOP` 时间窗口上的**词法与时间戳格式判定完全一致**；唯一的“只被一边接受”的差异是**同一观察表达式上的限定符重复**——2.0 放行（符合 2.0 规范，规范未禁止且允许限定符链），2.1 拒绝（符合 2.1 规范，规范明文禁止同类型限定符重复）。迁移时只需改写旧 2.0 规则中重复同类型限定符的条目，2.1 已通过的规则保持不变。

---

## 参考

- STIX Version 2.0. Part 5: STIX Patterning（§4.1.1 Observation Expression Qualifiers；§2 Constants 的 timestamp 常量）
- STIX Version 2.0. Part 1: STIX Core Concepts §2.10 Timestamp Type
- STIX Version 2.1 §9.5.1 Observation Expression Qualifiers；§2.16 Timestamp Type
- 本仓库：`stix2patterns/validator.py`、`stix2patterns/v20/validator.py`、`stix2patterns/v21/validator.py`、`scripts/regenerate_grammars.sh`
