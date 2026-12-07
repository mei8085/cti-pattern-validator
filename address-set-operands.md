# 地址集合类条件的解析摘要与网段规则转换分析

本文面向"把 STIX 指标中的地址集合条件自动转成防火墙网段规则"的转换器。转换器只读取
解析摘要（`Pattern.inspect()` 的产物）中每个条件的**对象路径、运算符、取值文本**三元组。
文中事实均依据本仓库代码（stix2-patterns），并用仓库自带解析器实测验证；范围放宽/收窄
的推断在这些事实之上结合运算符逻辑语义给出，文中已标明边界。

## 1. 摘要的数据结构

`Pattern.inspect()` 返回 `_PatternData` 命名元组
（`stix2patterns/inspector.py:9`）：

```python
pattern_data = collections.namedtuple("pattern_data",
                                      "comparisons observation_ops qualifiers")
```

- `comparisons`：`{对象类型: [(对象路径, 运算符, 取值文本), ...]}`，扁平 list，
  条件按解析出现顺序排列（`v21/inspector.py:22-26` 的 `__add_prop_tuple`）。
- `observation_ops`：只记录出现过哪些观测运算符（`AND`/`OR`/`FOLLOWEDBY`）的**集合**，
  不保留嵌套结构（`v21/inspector.py:28-38`）。
- `qualifiers`：限定符字符串集合（`WITHIN`/`REPEATS`/`START ... STOP ...`），
  同样不保留与具体条件的挂载关系（`v21/inspector.py:40-59`）。

对象路径已经被解析成 list（`v21/inspector.py:129-149`）：

- 普通键为字符串，路径里的字符串字面量键（如 `.'x-y'`）**已去引号、已反转义**；
- 数值索引为 Python `int`；
- `[*]` 通配索引是 `INDEX_STAR` 单例对象（`stix2patterns/inspector.py:14`），
  出现它意味着该字段可能是多值列表。

注意：取值文本与路径的处理程度不同——**路径是结构化且已清洗的，取值一律是
token 原文拼接，未做任何清洗或语义校验**（见第 4 节）。

v2.0 与 v2.1 的 inspector 代码逐字节相同（`diff` 确认），下文结论对两个版本一致；
默认版本为 2.1（`stix2patterns/__init__.py:1`）。

## 2. 三类条件在摘要中各自保留了什么

### 2.1 ISSUBSET / NOT ISSUBSET

语法规则要求操作数是**单个 StringLiteral**
（`v21/grammars/STIXPatternParser.py:1363-1380`，`match(ISSUBSET)` 后 `match(StringLiteral)`）。
监听器代码（`v21/inspector.py:108-115`）：

```python
def exitPropTestIsSubset(self, ctx):
    op_str = u"NOT " if ctx.NOT() else u""
    op_str += u"ISSUBSET"
    value = ctx.StringLiteral().getText()   # 注意：取 token 原文
    self.__add_prop_tuple(self.__obj_type, self.__obj_path, op_str, value)
```

实测：

| 模式片段 | 摘要三元组 |
|---|---|
| `[ipv4-addr:value ISSUBSET '192.168.0.1/24']` | `(['value'], 'ISSUBSET', "'192.168.0.1/24'")` |
| `[ipv4-addr:value NOT ISSUBSET '10.0.0.0/8']` | `(['value'], 'NOT ISSUBSET', "'10.0.0.0/8'")` |
| `[network-traffic:dst_ref.value ISSUBSET '2001:0db8:dead:beef:0000:0000:0000:0000/64']` | `(['dst_ref','value'], 'ISSUBSET', "'2001:0db8:...:0000/64'")` |

保留内容：

- 运算符字符串固定为 `ISSUBSET` 或 `NOT ISSUBSET`（NOT 是前缀拼在同一个字符串里，
  不是独立字段）；
- 取值是**带外层单引号的完整字符串字面量原文**，CIDR 文本、IPv4/IPv6 形式、前缀长度
  都原样保留在引号内；
- 只可能有一个操作数字符串，不存在集合、逗号或多个元素；
- 转义序列（`\\`、`\'`）保留原始反斜杠形式，不做反转义。

### 2.2 ISSUPERSET / NOT ISSUPERSET（题目关注 NOT ISSUPERSET）

语法同样要求单个 StringLiteral
（`STIXPatternParser.py:1382-1399`），监听器代码
（`v21/inspector.py:117-124`）与 ISSUBSET 对称：

```python
def exitPropTestIsSuperset(self, ctx):
    op_str = u"NOT " if ctx.NOT() else u""
    op_str += u"ISSUPERSET"
    value = ctx.StringLiteral().getText()
    ...
```

实测（亦见仓库测试 `test/v21/test_inspector.py:61-63`）：

| 模式片段 | 摘要三元组 |
|---|---|
| `[ipv4-addr:value ISSUPERSET '172.16.0.0/12']` | `(['value'], 'ISSUPERSET', "'172.16.0.0/12'")` |
| `[obj-type:a.b[*][1].'c-d' NOT ISSUPERSET '1.2.3.4/16']` | `(['a','b',INDEX_STAR,1,'c-d'], 'NOT ISSUPERSET', "'1.2.3.4/16'")` |

保留内容与 ISSUBSET 完全同构：`ISSUPERSET`/`NOT ISSUPERSET` 运算符字符串 +
带引号的单字符串原文。摘要层面**没有任何字段区分操作数是主机地址还是网段、是 v4 还是 v6**，
也不记录字段是否多值（多值信息只能从路径里的 `INDEX_STAR` 间接推断）。

### 2.3 IN / NOT IN

语法要求操作数是 `setLiteral`：一对括号内 0 个或多个逗号分隔的 `primitiveLiteral`，
允许空集 `()`，不允许尾随逗号（`STIXPatternParser.py:2035-2081`）。
监听器代码（`v21/inspector.py:81-88`）：

```python
def exitPropTestSet(self, ctx):
    op_str = u"NOT " if ctx.NOT() else u""
    op_str += u"IN"
    value = ctx.setLiteral().getText()   # 整个集合节点的 getText()
    ...
```

实测：

| 模式片段 | 摘要中的取值文本 |
|---|---|
| `... IN ('10.0.0.1', '10.0.0.2')` | `('10.0.0.1','10.0.0.2')` |
| `... NOT IN ('192.168.1.1')` | `('192.168.1.1')`（运算符为 `NOT IN`） |
| `... IN ( 'a',  'b' , 1 , true, t'2020-01-01T00:00:00Z', h'12ab', b'aaaa')` | `('a','b',1,true,t'2020-01-01T00:00:00Z',h'12ab',b'aaaa')` |
| `... IN (1, 2, 2)` | `(1,2,2)`（重复元素原样保留） |
| `... IN ()` | `()`（空集合法） |

保留内容与特征：

- 运算符为 `IN` 或 `NOT IN`；
- 取值是**整段集合文本**：含外层括号、元素间逗号，元素各自保留字面量前缀和引号
  （字符串元素带单引号，整数/布尔裸写，时间戳 `t'...'`、hex `h'...'`、binary `b'...'`
  带类型前缀，见 `primitiveLiteral` 规则 `STIXPatternParser.py:2118-2145`）；
- `getText()` 拼接的是 token 流，token 之间的空白在隐藏通道上，因此**元素之间的
  空白被归一化丢弃**（`IN ( 'a',  'b' )` → `('a','b')`），但字符串字面量内部的空白
  属于 token 本身，仍保留；
- 摘要不拆分元素、不去重、不校验元素类型；空集、重复值、混合类型都原样落到一个字符串里。

## 3. 转换成网段规则时的覆盖范围变化

以下分析的事实基础是第 2 节的保留方式；运算符本身的集合论含义来自 STIX Patterning
语义（仓库语法实现了这些运算符，但不做语义求值）。防火墙网段规则的表达能力只有
"地址 ∈/∉ 若干网段"，凡超出这个模型的语义都会发生放宽或收窄。

### 3.1 ISSUBSET

语义：数据值是操作数集合的子集；用于地址字段即"观测地址落在操作数 CIDR 内"。
这是与防火墙"匹配某网段"最天然对齐的形式。

- **取值为规范 CIDR 时：等价**，直接下发该网段，不放宽也不收窄。
- **放宽的情形**：
  - 取值无法解析（仓库不拦，见 4.5）而转换器做了"兜底放行/any"处理；
  - 取值是主机位非零的 CIDR（如 `192.168.0.1/24`，仓库测试和校验均接受）：
    若设备按字符串宽松解释为包含该主机的更大范围，或转换器自行扩展成超网，
    覆盖会大于严格的前缀范围；
  - 设备不支持 IPv6（规范示例里就有 IPv6 CIDR，`spec_examples.txt:21`），
    若失败后回退成宽泛规则而非丢弃，即放宽。
- **收窄的情形**：
  - 设备不支持某前缀长度（如 `/0`、`/128`、`/31`），规则被裁剪、取整或直接丢弃；
  - 取值其实是不带掩码的主机 IP，转换器若误加了比 /32 更短的固定前缀是放宽，
    但若因解析失败丢弃该条件，则相对原意（/32 单主机）收窄为无。
- **NOT ISSUBSET**：原语义是"全集减去该 CIDR"。设备支持否定/排除规则时可等价实现；
  不支持否定时若转换器跳过该条件，覆盖从"全集减一网段"塌缩为无规则（收窄）；
  若改用"允许任意 + 拒绝该网段"的规则组合，语义是否等价取决于动作（permit/deny）
  与规则顺序，顺序错误会变成实际放宽。

### 3.2 NOT ISSUPERSET（风险最高）

语义：NOT（数据值 ⊇ 操作数 X）。它和 NOT ISSUBSET 不是一回事，摘要却只给了
运算符名和一个字符串，转换器极易按 NOT ISSUBSET 的模子处理。

对单值地址字段（路径不含 `INDEX_STAR`，一个对象只有一个地址值）：

- 单地址只可能是 `/32`（IPv6 `/128`）主机路由的超集，不可能是任何更宽前缀的超集。
  因此当 X 是短前缀（如 `1.2.3.4/16`，仓库测试原样接受）时，ISSUPERSET 恒假，
  **NOT ISSUPERSET 恒真，原规则覆盖全部地址（等价 `0.0.0.0/0`）**；
- 当 X 是主机路由（/32 或无掩码单 IP）时，NOT ISSUPERSET 退化为"地址 ≠ X"，
  与 NOT ISSUBSET 等价。

由此产生的范围偏差：

- **按"排除网段 X"实现（即误用 NOT ISSUBSET 语义）**：当 X 是短前缀时，
  原规则本应覆盖全集，转换后变成"全集 − X"，**收窄**，漏掉 X 前缀内的所有地址；
  仅当 X 为 /32 主机时两者恰好等价。
- **按字面"非超集"无法实现而兜底成 any**：对短前缀恰好与原语义一致；
  但对 /32 操作数，原规则只排除一个地址，兜底 any 属于**放宽**。
- **多值字段（路径含 `INDEX_STAR`）**：ISSUPERSET 表达的是"观测到的地址集合包含
  X 的全部元素"，这是针对观测对象集合的判断，单包防火墙的"地址 ∈ 网段"模型
  无法表达，任何逐包近似都不再等价——转换器应显式标记"不可精确转换"，而不是
  静默生成网段规则。
- 正向的 **ISSUPERSET** 同理：单值字段上仅 /32 操作数可能成立，转成网段匹配
  通常没有对应物；若强行生成"匹配 X"的规则，方向相反（把"数据包含 X"换成
  "数据属于 X"），覆盖范围不可预测。

### 3.3 IN

语义：数据值等于集合中任一元素，是离散的成员判断。

- **元素全部是主机 IP（字符串字面量）时：等价**，展开成多个 /32（IPv6 /128）
  地址对象即可，范围一致。
- **放宽的情形**：
  - 元素带 CIDR 标记（语法允许，实测 `IN ('10.0.0.1/24')` 通过校验）：
    IN 的原意是值与该字面量相等，只匹配一个字面值；若转换器按 CIDR 下发，
    会匹配整个前缀的所有地址，**显著放宽**；
  - 集合里混入非地址类型（域名等字符串、整数、布尔、`t'...'`、`h'...'`、`b'...'`，
    语法都合法）：若把不可识别元素兜底为 any 或放行，即放宽；
  - 空集 `IN ()`：原语义匹配空集（任何地址都不命中）。若转换器把空输入
    误当成"无限制"生成 any，是最严重的放宽；正确处理应是不生成匹配规则。
- **收窄的情形**：
  - 无法解析的元素被静默丢弃，覆盖地址数少于原集合；
  - 设备对单条规则的地址对象数量有上限，超出部分被截断。
- **重复元素**（如 `(1,2,2)`）：摘要不去重。范围上去重前后等价，但转换器应自行
  去重以避免冗余规则和对象组容量浪费。
- **NOT IN**：原语义为"全集减去这些离散元素"，与 NOT ISSUBSET 面临相同的
  否定规则支持问题；元素若含 CIDR 字面量，还会叠加 3.3 的成员/前缀语义偏差。

### 3.4 小结对照表

| 运算符 | 理想转换 | 主要放宽来源 | 主要收窄来源 |
|---|---|---|---|
| ISSUBSET | 直接下发 CIDR | 非法值兜底 any；主机位非零处理失当；v6 失败回退过宽 | 前缀长度不支持被裁剪/丢弃 |
| NOT ISSUBSET | 否定/排除规则 | 否定用 permit/deny 组合且顺序错误 | 设备不支持否定而跳过 |
| NOT ISSUPERSET | 无通用网段等价物 | 短前缀操作数被兜底成 any（/32 情形下放宽） | 误按 NOT ISSUBSET 排除 X，短前缀时漏掉 X 内地址；多值字段不可表达 |
| IN | 多元素 /32 地址对象组 | 元素带 CIDR 按下发前缀；非地址元素兜底；空集误成 any | 元素解析失败被丢弃；对象组容量截断 |
| NOT IN | 排除若干主机 | 同 NOT ISSUBSET | 同 NOT ISSUBSET，叠加 CIDR 元素偏差 |

## 4. 哪些取值必须由转换器自己再处理

仓库在取值侧不做任何清洗或语义校验，以下工作全部落在转换器上。

1. **剥外层引号（ISSUBSET/ISSUPERSET）**：取值形如 `"'192.168.0.1/24'"`，
   首尾各有一个单引号。仓库已有 `_string_literal_to_string()`
   （`stix2patterns/inspector.py:17-26`，去引号并处理 `\\`/`\'` 反转义），
   但它只被对象路径使用（`v21/inspector.py:131,141`），**取值侧没有调用**，
   转换器可复用该函数或自行实现同等逻辑。
2. **反转义**：字符串原文保留 `\\`、`\'` 等转义的原始反斜杠形式，
   需反转义后才能做地址解析。
3. **IN 集合的拆解**：取值是 `('a','b',1,...)` 一整段文本，需要剥掉首尾括号、
   按逗号切分，再对每个字符串元素剥引号；不能依赖元素间空白格式
   （`getText()` 已归一化），但要保留字符串内部的空格。
4. **IN 元素的类型识别**：按字面量前缀区分字符串、整数/浮点、布尔、
   `t'...'` 时间戳、`h'...'` hex、`b'...'` binary（语法规则见
   `STIXPatternParser.py:2118-2145`）。只有地址类字符串才能进入网段规则，
   其余类型必须走别的处置策略，不能塞进地址对象组。
5. **IP/CIDR 合法性与版本校验**：仓库只做语法校验。实测
   `ISSUBSET 'not-an-address'`、`ISSUBSET '192.168.0.1/33'`、
   `ISSUPERSET '999.999.999.999/24'`、`IN ('garbage', '')` 全部通过验证。
   `object_validator.py:24-42` 仅校验 hashes 路径下的哈希格式，不含任何地址校验。
   转换器必须自行完成：IPv4/IPv6 判定、前缀长度范围（v4 0-32、v6 0-128）、
   地址格式校验，并决定非法值是拒绝转换还是隔离告警（切勿静默兜底 any）。
6. **主机位非零 CIDR 的策略**：如 `192.168.0.1/24`，需明确是截断为主机位清零的
   网络地址、拒绝、还是保留原字符串交设备解释，并在文档中固定该行为。
7. **空集与重复元素**：`IN ()` 应生成"永不匹配"的结果而非 any；重复元素去重。
8. **NOT 前缀识别**：否定形式在同一个运算符字符串里（`NOT ISSUBSET`、
   `NOT ISSUPERSET`、`NOT IN`），需先识别否定，再核对目标设备对否定/排除规则、
   规则顺序和动作语义的支持能力。
9. **多值路径判断**：路径 list 中出现 `INDEX_STAR` 表明字段可能多值，
   超集/子集类条件在单包网段规则上不可精确转换，应走人工审核或标记降级，
   而不是按单值字段近似。
10. **布尔结构缺失的认知**：`comparisons` 是扁平 list，`observation_ops` 只存
    出现过的运算符种类，无法从摘要还原条件间的 AND/OR/FOLLOWEDBY 嵌套和
    限定符挂载关系。只依赖三元组的转换器无法可靠合并多条地址条件
    （无法判断两个网段条件是"同时满足"还是"任一满足"），组合规则需要回到
    完整解析树（`Pattern.walk()` 自定义 listener）获取。

## 5. 代码依据索引

| 结论 | 代码位置 |
|---|---|
| 三元组组装、扁平 list 结构 | `stix2patterns/v21/inspector.py:22-26` |
| IN/NOT IN 取 `setLiteral().getText()` 原文 | `stix2patterns/v21/inspector.py:81-88` |
| ISSUBSET 取 `StringLiteral().getText()` 原文 | `stix2patterns/v21/inspector.py:108-115` |
| ISSUPERSET 同上 | `stix2patterns/v21/inspector.py:117-124` |
| 路径解析（去引号键、int 索引、INDEX_STAR） | `stix2patterns/v21/inspector.py:129-149` |
| `_PatternData`/`INDEX_STAR`/反转义辅助函数 | `stix2patterns/inspector.py:9-26` |
| 语法：IN 与 setLiteral（允许空集、禁尾随逗号） | `stix2patterns/v21/grammars/STIXPatternParser.py:1306-1323, 2035-2081` |
| 语法：ISSUBSET/ISSUPERSET 仅接单个 StringLiteral | `stix2patterns/v21/grammars/STIXPatternParser.py:1363-1399` |
| 语法：集合元素可为各类 primitive literal | `stix2patterns/v21/grammars/STIXPatternParser.py:2118-2145` |
| 语义校验仅覆盖哈希，不含地址/CIDR | `stix2patterns/v21/object_validator.py:24-42` |
| 实测断言：ISSUBSET/NOT ISSUPERSET 摘要形态 | `stix2patterns/test/v21/test_inspector.py:55-63` |
| 实测断言：ISSUBSET CIDR、IN 集合合法用例 | `stix2patterns/test/v21/test_validator.py:136-141` |
| 规范示例：IPv6 CIDR 上的 ISSUBSET | `stix2patterns/test/v21/spec_examples.txt:21` |
