# STIX Pattern 时间字面量的分层处理审计：日历合法性、报错位置与 START/STOP 一致性

- 审计对象：本仓库（`stix2-patterns` 2.1.2，分支 `task/901`，HEAD `e1d38d6`）
- 审计问题：情报平台用 STIX Pattern 指标中的时间字面量限定告警生效区间；审核员担心
  1. 日历上不存在的日期（闰年，含 `1900`/`2100` 这类整百年；各月月末越界）；
  2. 时、分、秒越界；
  3. START/STOP 起止颠倒；
  被当作合法时间带进规则。需要依据仓库代码判断一条时间字面量从**词法 → 语法 → 后续检查**各层如何处理、在哪一层被拒绝或放行、报错位置能否定位到出错字段，以及同一输入放在**比较条件**与 **START/STOP** 中结论是否一致。
- 方法：静态阅读全部相关源码与生成的 ANTLR 产物，并用仓库自带入口 `stix2patterns.validator.run_validator` / `validate` 对 20 余组边界输入做了实跑矩阵（Python 3.12.3 + `antlr4-python3-runtime` 4.13.2，与生成文件头 `Generated from STIXPattern.g4 by ANTLR 4.13.2` 一致）；全量测试 `python3 -m pytest stix2patterns/test -q` → **219 passed**。

---

## 0. 结论速览

1. **时间字面量在本仓库只有“词法形状”一层约束，没有任何日历/时钟语义校验。** 全包 grep 不到 `datetime` / `dateutil` / `strptime` / `calendar` / 闰年计算；运行时唯一依赖是 `antlr4-python3-runtime~=4.13.0`（`setup.py:39-41`）。
2. 词法规则 `TimestampLiteral` 用 ATN 字符区间**硬编码了分量范围**：月 `01–12`、日 `01–31`（不区分月份、不含闰年）、时 `00–23`、分 `00–59`、秒 `00–59` 或**恰好 `60`（RFC 3339 闰秒）**、小数秒至少一位、后缀只接受大写 `Z`、整体必须写成小写 `t'…'`。
   - 因此 `2024-13-01`、`2024-00-01`、`2024-01-00`、`2024-01-32`、`T24:00:00`、`T23:60:00`、`T23:59:61`、数字时区偏移、缺 `Z`、单位数月/日、斜杠分隔等**形状越界输入在词法层就无法形成 `TimestampLiteral` token**，最终由语法层报错，验证不通过。
   - 但 `1900-02-29`、`2100-02-29`（整百年非闰年）、`2023-02-29`（普通平年）、`2024-02-30`、`2024-04-31`、`2024-06-31`、`2024-09-31`、`2024-11-31` 这些**日历上不存在的日期形状完全合法，词法、语法、抽取、对象校验、限定符校验全部放行（返回空错误列表）**。
   - `START t'…晚…' STOP t'…早…'` 的**颠倒窗口以及起止相等窗口同样全部放行**——没有任何一层比较两个时间点。
3. **报错位置能定位到“出问题的那条时间字面量”，但定位不到具体越界分量。** 对规范的 `t'…'` 输入，错误列（0-based）恰好是字面量首字符 `t` 的列，消息引用的 offending symbol 就是 `'t'`；一条模式里有多个坏字面量时会逐条报错、各带各的列。但消息是 ANTLR 通用文案（`extraneous input 't' expecting {…Token…}` 或 `mismatched input 't' expecting TimestampLiteral`），不说明是年/月/日/时/分/秒哪一个错，列也不指向出错数字。若连 `t'` 包裹都缺失，日期被切成数字/运算符，首个错误可能落在表达式中部（实测 `1:17 mismatched input '-0' expecting ']'`），可定位性更差。
4. **比较条件与 START/STOP 的裁决结论完全一致**（v2.0 与 v2.1 也一致）：形状越界两处都 FAIL、列都指向该字面量的 `t`；日历不存在两处都 PASS。差异仅在错误文案措辞和随前缀长度变化的列号；颠倒窗口只可能出现在 START/STOP，当前无检查。
5. **补检查的正确位置是“语法通过之后的语义校验层”**（与现有 `object_validator.verify_object` 同阶段，接入 `v20/v21/validator.py` 的 `run_validator`；若平台使用 `Pattern` 编译 API 则在 `pattern.py::__do_parse` 后复用同一检查），而不是改 `.g4`/生成词法。该层做公历闰年与各月天数校验、时分秒（含闰秒 60 特判）校验、START≤STOP 配对比较，并把错误列精确定位到出错分量。按本报告第 8 节的规则实现并经原型验证：能拦截全部仍放行的非法日期与颠倒窗口，同时**不会误拒** `2024-02-29`、`2000-02-29`、真实月末、`23:59:59`、任意小数秒和 `…:59:60Z` 闰秒等现有合法输入。

---

## 1. 调用链与分层全景

仓库里有三套生成语法副本：

| 语法目录 | 版本 | 运行时是否使用 |
|---|---|---|
| `stix2patterns/grammars/` | v2.1（与 `v21/grammars/` 逐文件相同，已 `diff` 确认；包 `__init__.py` 为空） | **运行时代码无 import**；仅 `docs/api/stix2patterns.grammars.rst` 自动文档与 `v20/v21/pattern.py` 文档字符串提及 |
| `stix2patterns/v21/grammars/` | STIX 2.1（含 `EXISTS`） | `stix2patterns/v21/validator.py`、`v21/pattern.py`、`v21/inspector.py` 使用 |
| `stix2patterns/v20/grammars/` | STIX 2.0（由生成脚本从同一 `.g4` 删掉 `EXISTS` 相关行得到，见 `scripts/regenerate_grammars.sh:36-40`） | `stix2patterns/v20/validator.py`、`v20/pattern.py`、`v20/inspector.py` 使用 |

`.g4` 源文件不随仓库分发，由 `scripts/regenerate_grammars.sh` 从上游 `oasis-open/cti-stix2-json-schemas` 拉取后用 ANTLR 4.13.2 生成；因此**手改 `*Lexer.py`/`*Parser.py` 会在下次重新生成时被覆盖**。

平台可能用到的两个公共入口：

- 函数式校验：`stix2patterns/validator.py:18` `run_validator(pattern, stix_version=DEFAULT_VERSION)`，默认 `DEFAULT_VERSION='2.1'`（`stix2patterns/__init__.py:1`），按版本分发到 `v21/validator.py:69` 或 `v20/validator.py:14`；`validate()`（`validator.py:45-63`）是其布尔/带错误列表包装。命令行 `validate-patterns` 入口（`setup.py:46-48` → `stix2patterns/validator.py:66` `main`）每行读一条模式。
- 编译式 API：`stix2patterns/pattern.py:3` 直接再导出 `v20.pattern.Pattern`；`stix2patterns/v21/pattern.py` 另有同名类。`Pattern(pattern_str)` 用 `BailErrorStrategy` 解析，出错抛 `stix2patterns.exceptions.ParseException`（`v20/pattern.py:51-108`、`exceptions.py:18-28`）。

以默认 v2.1 为例，`run_validator` 的处理阶段（`stix2patterns/v21/validator.py:69-114`）：

```
输入字符串
  └─ L0 词法  STIXPatternLexer          (v21/validator.py:76)
       · lexer.removeErrorListeners()    (line 78) —— 收集器只挂在 parser 上，lexer 错误监听器被移除且未补挂
  └─ L1 语法  STIXPatternParser.pattern()(line 95)
       · parser.addErrorListener(STIXPatternErrorListener)  (line 86)
       · 语法错误经 exceptions.py:13-15 写成
         "FAIL: Error found at line %d:%d. %s"
       · ANTLR 默认错误策略：尽量恢复、继续解析，错误可多条
  └─ 仅当 len(err_strings)==0 (line 98) 才继续：
       ├─ L2 抽取  InspectionListener 遍历 → pattern_data()  (line 99-101; v21/inspector.py)
       ├─ L3 对象校验 object_validator.verify_object(patt_data) (line 104-106)
       │     └─ 只校验 hashes 路径的 MD5/SHA 等正则 (v21/object_validator.py:24-42)
       └─ L4 限定符校验 ValidationListener 遍历 (line 109-112)
             └─ 只检测同一观测表达式上同类限定符重复 (v21/validator.py:39-66)
  └─ L5 包装  回到 stix2patterns/validator.py:36-40：brackets_check() 缺方括号时插入一条提示
```

v2.0 的流水线（`stix2patterns/v20/validator.py:14-52`）少了 L4（不跑 `ValidationListener`），L2/L3 相同。

**整条链路中不存在“把时间字面量解析成日期时间并检查日历/比较先后”的 L6 语义层**——这正是审核员所担心的缺口。

---

## 2. L0 词法层：`TimestampLiteral` 规则的精确形状

`TimestampLiteral` 是词法 token 类型 9（`stix2patterns/v21/grammars/STIXPatternLexer.py:212`），规则名见同文件 `ruleNames`（line 284）。生成文件里规则以序列化 ATN 存放（`serializedATN()`，line 11-196）。用仓库自带的 antlr4 运行时反序列化 ATN 并导出规则 8 的状态图（状态 S227–S276），可重建出与 `.g4` 等价的规则：

```antlr
TimestampLiteral
  : 't' QUOTE                 // 固定小写前缀 t 和起始单引号
    Digit Digit Digit Digit   // 年 YYYY：[0-9]{4}，任意四位（含 0000、9999）
    HYPHEN                    // '-'
    ( '0' [1-9]               // 月：01..09
    | '1' [0-2] )             //     10..12   ← 月分量范围在词法层硬编码
    HYPHEN
    ( '0' [1-9]               // 日：01..09
    | [1-2] [0-9]             //     10..29
    | '3' [0-1] )             //     30..31  ← 日只做到 01..31 的通用范围，不看月份/闰年
    'T'
    ( [0-1] [0-9]             // 时：00..19
    | '2' [0-3] )             //     20..23  ← 时 00..23
    COLON
    [0-5] [0-9]               // 分：00..59
    COLON
    ( [0-5] [0-9]             // 秒：00..59
    | '6' '0' )               //     或字面量 60（RFC 3339 闰秒）
    ( DOT [0-9]+ )?           // 可选小数秒：'.' 后至少 1 位数字（任意位数）
    'Z'                       // 只接受大写 Z；没有 +hh:mm / -hh:mm 偏移分支
    QUOTE                     // 结束单引号
  ;
// QUOTE='\''（ATN ruleIndex 36）、COLON=':'（37）、DOT='.'（38）、HYPHEN='-'（45）
```

实测 tokenization 验证了该重建：

- `t'2024-02-29T00:00:00Z'`、`t'2024-02-29T00:00:00.123Z'` → 单个 `TimestampLiteral`（类型 9），token 文本就是完整的 `t'…Z'`。
- `t'2024-01-01T00:00:00+00:00'`、`t'…-05:00'` → **不是** TimestampLiteral，而被切成 `IdentifierWithoutHyphen('t')` + `StringLiteral("'2024-…+00:00'")`（字符串规则允许这些字符）。
- 不带 `t'` 包裹的裸 `2024-02-29T00:00:00Z` → 切成 `IntPosLiteral('2024')`、`IntNegLiteral('-0')`、`IntPosLiteral('2')`、`IntNegLiteral('-29')`、`IdentifierWithoutHyphen('T00')`、`COLON` … 一串碎片。

**词法层的关键行为：** ANTLR 词法要求某条规则走到接受态才产出该 token。当输入在某个带区间的分量上越界（例如月 `13`：走到 `'1' [0-2]` 分支时第三位 `3` 不在 `[0-2]`），`TimestampLiteral` 的 ATN 无法到达接受态；但位置开头的 `t` 仍能匹配 `IdentifierWithoutHyphen`、引号内内容仍能匹配 `StringLiteral`，所以**词法器不会报词法错误、也不会产生 `InvalidCharacter`**，而是把 `t` 当作普通标识符交给语法层。又因为 `run_validator` 在 `v21/validator.py:78` 调了 `lexer.removeErrorListeners()` 且从未把 `STIXPatternErrorListener` 挂到 lexer 上，词法层即使有诊断也不会被收集——所有可见报错都来自 L1。

---

## 3. L1 语法层：两个使用位置与报错形态

时间字面量在语法里出现在两类产生式中，最终都只要求“这里有一个 TimestampLiteral token”：

- **比较条件**
  - `propTestEqual`（`=` / `!=`）→ `primitiveLiteral`（`STIXPatternParser.py:2118-2145`，候选 token 集合 `[1,2,3,4,5,6,7,9]`，含 `TimestampLiteral=9`）→ `orderableLiteral`（`2199-2219`，用位掩码 `766` 内联判定 token 类型 1–9）。
  - `propTestOrder`（`> < >= <=`）直接 → `orderableLiteral`；`IN (...)` 的集合字面量同样经由 `primitiveLiteral`。
  - 当当前 token 是游离的 `t`（类型 29）时，内联集合检查失败，调用 `recoverInline`，报 **`extraneous input 't' expecting {IntNegLiteral, …, StringLiteral, BoolLiteral, TimestampLiteral}`** 并消费掉 `t`，随后恢复继续解析。
- **START/STOP 限定符**：`startStopQualifier`（`STIXPatternParser.py:1478-1498`）依次 `match(START)`、`match(TimestampLiteral)`、`match(STOP)`、`match(TimestampLiteral)`。`match` 失败走标准不匹配报告，报 **`mismatched input 't' expecting TimestampLiteral`**。

错误收集格式由 `STIXPatternErrorListener.syntaxError` 统一为 `FAIL: Error found at line <line>:<column>. <msg>`（`stix2patterns/exceptions.py:13-15`）。ANTLR 的 `line` 从 1 起、`column` 从 0 起。

`Pattern` 编译 API 走另一套：`v20/pattern.py:73` 设置 `BailErrorStrategy`，首个错误即抛出被包装的 `ParseException`，消息由 `ParserErrorListener` 记为 `<line>:<column>: <msg>`（`exceptions.py:22-23`；`pattern.py:89-108` 强制报告一次真实异常）。实测同样的坏输入：

- 比较条件：`ParseException: 1:16: no viable alternative at input 't'`（`[file:created = …]` 前缀）；
- START/STOP：`ParseException: 1:22: mismatched input 't' expecting TimestampLiteral`（`[file:name='x'] START …` 前缀）。

---

## 4. L2–L5 后续层：只搬运、不理解时间

- **L2 抽取**：`stix2patterns/v21/inspector.py:40-45` 对 START/STOP 直接把两个 token 的原文拼进集合：
  ```python
  self.__qualifiers.add(u"START {0} STOP {1}".format(
      ctx.TimestampLiteral(0), ctx.TimestampLiteral(1)))
  ```
  比较条件在 `exitPropTestEqual`/`exitPropTestOrder` 中把 `ctx.primitiveLiteral().getText()` / `ctx.orderableLiteral().getText()`（即完整的 `t'…'` 原文）作为 `value` 存入 `_PatternData.comparisons`（`v21/inspector.py:61-79`；v20 同名文件行为相同）。实测对一个“日历非法 + 窗口颠倒”的模式：
  ```python
  "[file:created = t'1900-02-29T00:00:00Z'] "
  "START t'2024-12-31T23:59:59Z' STOP t'2024-01-01T00:00:00Z'"
  ```
  抽取结果原样保留：
  ```python
  comparisons = {'file': [(['created'], '=', "t'1900-02-29T00:00:00Z'")]}
  qualifiers = {"START t'2024-12-31T23:59:59Z' STOP t'2024-01-01T00:00:00Z'"}
  ```
  平台若使用 `inspector.pattern_data()` 做规则落地，拿到的就是这些未解析字符串。
- **L3 对象校验**：`stix2patterns/v21/object_validator.py:24-42` 只遍历 `obj_path` 含 `'hashes'` 的比较项做哈希正则；时间字段（如 `file:created`）完全不触碰。
- **L4 限定符校验**：`stix2patterns/v21/validator.py:46-66` 的 `ValidationListener` 仅通过 `__check_qualifier_type` 检测 `WITHIN/REPEATS/STARTSTOP` 同类限定符重复（仓库测试 `test_validator.py:58-60` 覆盖）。它不读取两个 TimestampLiteral 的值，更不比较先后。v20 根本不挂载该 listener。
- **L5 入口包装**：`stix2patterns/validator.py:36-40` 的 `brackets_check`（`helpers.py:1-26`）只做跳过前导括号/空白后首字符是否为 `[` 的粗检，与时间无关。

---

## 5. 审核员关心的输入：分层裁决总表

下表结论均为实跑 `run_validator(pattern, '2.1')` 的结果（v2.0 同矩阵逐项一致，见第 7 节）。“词法层”列描述 `TimestampLiteral` 规则是否形成 token；“最终”列是 `validate()` 的通过/失败。

### 5.1 闰年与整百年

| 时间字面量（`t'…Z'`） | 日历事实 | L0 词法 | L1 语法 | L2–L5 | 最终裁决 |
|---|---|---|---|---|---|
| `2024-02-29T00:00:00Z` | 2024 能被 4 整除且非整百年 → 闰日，合法 | 接受 | 通过 | 不检查 | **PASS（正确）** |
| `2000-02-29T00:00:00Z` | 2000 能被 400 整除 → 整百年仍为闰年，合法 | 接受 | 通过 | 不检查 | **PASS（正确；现有测试 `test_validator.py:85` 明确要求）** |
| `1900-02-29T00:00:00Z` | 1900 能被 100 整除但不能被 400 整除 → **平年，该日不存在** | 接受（日分量 `29` 落在通用 `10–29` 区间，规则不做闰年判断） | 通过 | 全部放行 | **PASS（缺口 ❗）** |
| `2100-02-29T00:00:00Z` | 同 1900，**不存在** | 接受 | 通过 | 全部放行 | **PASS（缺口 ❗）** |
| `2023-02-29T00:00:00Z` | 普通平年，**不存在** | 接受 | 通过 | 全部放行 | **PASS（缺口 ❗；且被 `test_validator.py:93` 固化为 PASS 夹具）** |
| `0000-02-29T00:00:00Z` | 词法允许四位年；按 proleptic Gregorian，0 年满足 `%400==0` 为闰年（Python `datetime` 不支持 year 0，需自行处理） | 接受 | 通过 | 全部放行 | **PASS（边界，补层需明确年份策略，见 8.4）** |

### 5.2 各月月末与日期越界

| 时间字面量 | 日历事实 | L0 词法 | 最终裁决 |
|---|---|---|---|
| `2024-01-31`、`2024-03-31`、`2024-05-31`、`2024-07-31`、`2024-08-31`、`2024-10-31`、`2024-12-31` | 大月 31 日，合法 | 接受（`'3'[0-1]` 分支） | **PASS（正确，不能误拒）** |
| `2024-04-30`、`06-30`、`09-30`、`11-30` | 小月 30 日，合法 | 接受 | **PASS（正确）** |
| `2024-02-28` / `2024-02-29` | 2024 闰年，合法 | 接受 | **PASS（正确）** |
| `2024-04-31` | 4 月只有 30 天，**不存在** | 接受（`31` 命中 `'3'[0-1]`，词法不知道 4 月长度） | **PASS（缺口 ❗；`test_validator.py:92` 固化为 PASS）** |
| `2024-06-31`、`2024-09-31`、`2024-11-31` | 小月只有 30 天，**不存在** | 接受 | **PASS（缺口 ❗，实测三个均放行）** |
| `2024-02-30` | 2 月没有 30 日，**不存在** | 接受（`30` 命中 `'3'[0-1]`） | **PASS（缺口 ❗；`test_validator.py:91` 固化为 PASS）** |
| `2024-01-32` | 日 > 31 | **不形成 TimestampLiteral**（`32` 不匹配任何日分支）→ 语法报错 | **FAIL（L0 拦截，位置见第 6 节）** |
| `2024-01-00` | 日 < 1 | 不匹配（`00` 不命中 `'0'[1-9]` 等） | **FAIL（L0 拦截）** |
| `2024-13-01` | 月 > 12 | 月分支只到 `1[0-2]`，`13` 失配 | **FAIL（L0 拦截）** |
| `2024-00-01` | 月 = 0 | `00` 不匹配 `'0'[1-9]` | **FAIL（L0 拦截）** |

### 5.3 时、分、秒越界与时区/格式

| 时间字面量 | 说明 | L0 词法 | 最终裁决 |
|---|---|---|---|
| `2024-12-31T23:59:59Z` | 合法最大时分秒 | 接受 | **PASS（正确）** |
| `…T00:00:00Z` | 合法最小值 | 接受 | **PASS（正确）** |
| `…T24:00:00Z`、`…T25:00:00Z`、`…T99:99:99Z` | 时越界（规则小时限定 `00–23`） | 失配 | **FAIL（L0 拦截）** |
| `…T23:60:00Z` | 分 = 60（规则分限定 `00–59`） | 失配 | **FAIL（L0 拦截）** |
| `…T12:30:61Z` | 秒 = 61（规则秒仅 `00–59` 或恰 `60`） | 失配 | **FAIL（L0 拦截；`test_validator.py:114`）** |
| `…T23:59:60Z` | 秒 = 60，RFC 3339 允许的闰秒 | **显式接受 `'6''0'` 分支** | **PASS（当前行为；补语义层时必须保留，见 8.4）** |
| `…T23:59:60.5Z`、`…T2024-06-30T23:59:60.123Z` | 闰秒带小数秒 | 接受（小数部分在秒分支之后） | **PASS** |
| `…T00:00:00.1Z` / `.123` / `.123456` / `.123456789Z` | 任意位数小数秒（至少 1 位） | 接受 | **PASS（仓库 PASS_CASES 含 `.1`、`.123456`）** |
| `…T00:00:00.Z` | 小数点后无数字 | `DOT Digit+` 要求至少一位 → 失配 | **FAIL（L0 拦截）** |
| `…T00:00:00+00:00` / `…-05:00` | 数字时区偏移（STIX 该词法只支持 `Z`） | 不匹配 TimestampLiteral，退化为 `t`+StringLiteral | **FAIL（L0→L1）** |
| `…T00:00:00`（无 `Z`） | 缺时区设计ator | 规则末尾强制 `Z` | **FAIL（L0 拦截；`test_validator.py:117`）** |
| `2024-2-29T00:00:00Z`（单位数月/日） | 位数不足 | 各分量强制两位 | **FAIL（L0 拦截）** |
| `2024/02/29T00:00:00Z`、`… 00:00:00Z`（空格替 `T`）、`…00:00:00 Z`（Z 前空格）、大写 `T'…`（前缀大写） | 分隔符/大小写不符 | 失配 | **FAIL（L0 拦截）** |
| `t'not-a-timestamp'` | 完全不是时间形状 | 失配 | **FAIL（`test_validator.py:120`）** |

> 说明：词法层拦住的“分量越界”本质是**正则形状约束**，它对 `60` 秒网开一面是有意对齐 RFC 3339（`time-second` 允许闰秒 `60`）。这意味着“时分秒越界”在本仓库被分成两类：超出词法区间的（24 时、60 分、61 秒等）在 L0/L1 被拒；落在词法区间但日历语义可疑的（主要是日期部分）一路放行。

### 5.4 START/STOP 窗口顺序

| 模式（`[file:name = 'x']` 之后） | 事实 | 现有裁决 |
|---|---|---|
| `START t'2024-01-01T00:00:00Z' STOP t'2024-12-31T23:59:59Z'` | 正常区间 | **PASS（正确，`test_validator.py:87`）** |
| `START t'2024-01-01T00:00:00Z' STOP t'2024-01-01T00:00:00Z'` | 起止相等（零长度窗口） | **PASS** |
| `START t'2024-12-31T23:59:59Z' STOP t'2024-01-01T00:00:00Z'` | **起止颠倒，窗口为空/反向** | **PASS（缺口 ❗，实测无任何错误）** |
| `START t'2024-06-30T23:59:60Z' STOP t'2024-07-01T00:00:00Z'` | 含闰秒的正常跨日 | **PASS** |
| START 或 STOP 任一端是 5.1/5.2 的非法日期 | 日历非法 | 该端仍 PASS（见上）；顺序更无从比较 |

`ValidationListener`（`v21/validator.py:65-66`）只登记 `QualType.STARTSTOP` 以检测重复限定符；`exitStartStopQualifier` 在 inspector 里只做字符串拼接。**没有任何代码解析这两个 token 或比较先后。**

---

## 6. 被拒绝时的报错位置：能否找到出错字段？

### 6.1 实测列号（`run_validator` 返回的第一条错误）

下列模式中时间字面量均为规范 `t'…'` 开头、但含词法可判定的分量越界（以 `2024-13-01…` 为代表；`T24`、`T23:60`、`T12:30:61`、`day00/32` 等同列）：

| 放置位置 | 模式前缀（`→` 表示 `t` 的列） | 实测错误 |
|---|---|---|
| 比较 `=`，短对象路径 | `[x:created = ` → 列 **13** | `FAIL: Error found at line 1:13. extraneous input 't' expecting {…TimestampLiteral}` |
| 比较 `>` 等任意算子 | 同上，列 13 | 同上文案（`propTestOrder` 路径） |
| START（紧凑前缀） | `[x:name='q'] START ` → 列 **19** | `FAIL: Error found at line 1:19. mismatched input 't' expecting TimestampLiteral` |
| STOP（紧凑前缀） | `[x:name='q'] START t'2023-01-01T00:00:00Z' STOP ` → 坏 `t` 列 **48** | `FAIL: Error found at line 1:48. mismatched input 't' expecting TimestampLiteral` |
| 比较，带空格长路径 | `[file:created = ` → 列 **16** | `line 1:16. extraneous input 't' …` |
| START，带空格长前缀 | `[file:name = 'x'] START ` → 列 **24** | `line 1:24. mismatched input 't' expecting TimestampLiteral` |
| STOP，带空格长前缀 | 同上 START 合法字面量后 `STOP ` → 列 **53** | `line 1:53. mismatched input 't' expecting TimestampLiteral` |
| 一条 OR 中两个坏字面量 | `[x:a = t'2024-13-01…' OR x:b > t'2024-99-99…']` | **两条错误**：`line 1:7 …`（第一个 `t`）与 `line 1:40 …`（第二个 `t`） |
| 跨行 | `"[x:created =\n t'2024-13-01…']"` | `FAIL: Error found at line 2:1. extraneous input 't' …`（行号、列随换行正确重置） |
| `IN` 集合中第二个坏值 | `[x:created IN (t'…ok…', t'2024-13-01…')]` | `line 1:40. extraneous input 't' …`（定位到集合内那个字面量） |

列号与 token 位置完全吻合：能形成 TimestampLiteral 时，token 的 `line/column` 就是 `t` 的位置（例如 `[file:created = t'1900-02-29…']` 中 token 为 `line 1, col 16, start 16, stop 38`）；形状失败时没有该 token，解析器报错的 offending symbol 是词法回退产出的 `IdentifierWithoutHyphen('t')`，其列同样是字面量首字符。

### 6.2 定位能力评估

- **能找到字段**：对审核场景中最典型的“`t'…'` 里某个分量写错”，错误的 `line:column` 精确指向该时间字面量的第一个字符 `t`，且一条模式多个坏值时逐条给出各自位置；配合模式通常单行、以及平台对 `line:col` 的高亮，审核员可以直接跳到对应指标字段。仓库现有失败测试只断言 `errors[0].startswith("FAIL: Error found at line 1:")`（`test_validator.py:99` 等），没有锁定更细列号。
- **找不到具体出错分量**：消息不包含“月份必须 01–12”“小时必须 00–23”这类原因，也不区分是哪一位数字；列停在包裹符 `t`，而真正越界的数字在字面量内部（例如 `2024-13-01` 的 `13` 位于 token 内偏移 7–8）。审核员仍需人工逐段比对。
- **文案是语法层词汇**：比较路径的期望集合是 ANTLR token 符号名列表（`IntNegLiteral, …, TimestampLiteral`），且恢复后期望集合在个别恢复路径下还会缺少 `BoolLiteral`（实测同一类错误在第二条恢复后消息里少列一项），对业务审核员不友好。
- **包裹缺失时定位会漂移**：裸写 `[x:created = 2024-01-15T12:30:45Z]`（没有 `t'…'`）时，`2024` 被当作合法整数比较值消费，首个错误是 `line 1:17. mismatched input '-0' expecting ']'`——列指向被切碎的 `-0`，而不是日期开头；`[x:created = t]`、`t''`、字面量内含 `@` 等也都只报 `t` 处的通用期望错误。这类输入仍会被拒，但位置不能直接引导到“时间字段”。
- **词法层错误不可见**：收集器 `STIXPatternErrorListener` 只注册给 parser（`v21/validator.py:86`），lexer 的默认监听器在 line 78 被移除且未替换；好在本仓库时间畸形几乎都退化为合法 token 而非词法致命错误，所以表现为语法错误。

---

## 7. 比较条件 vs START/STOP：一致性实测

用同一组 21 个时间输入，分别放进：

- CMP：`[x:created = <TS>]`（并另测 `!= > < >= <=` 与 `NOT =`、`IN`）；
- START：`[x:name='q'] START <TS> STOP t'2025-01-01T00:00:00Z'`；
- STOP：`[x:name='q'] START t'2023-01-01T00:00:00Z' STOP <TS>`；

并对 `stix_version='2.1'` 与 `'2.0'` 各跑一遍。裁决矩阵（节略；`FAIL@1:NN` 为第一条错误的行列）：

| 输入类别 | v21 CMP | v20 CMP | v21 START | v20 START | v21 STOP | v20 STOP |
|---|---|---|---|---|---|---|
| 合法闰日 `2024-02-29`、`2000-02-29` | PASS | PASS | PASS | PASS | PASS | PASS |
| 整百年非闰 `1900/2100-02-29` | **PASS** | **PASS** | **PASS** | **PASS** | **PASS** | **PASS** |
| 平年闰日 `2023-02-29`、`02-30`、`04/06/09/11-31` | **PASS** | **PASS** | **PASS** | **PASS** | **PASS** | **PASS** |
| 真实月末 `01-31`、`T23:59:59`、1 位小数 `.1` | PASS | PASS | PASS | PASS | PASS | PASS |
| 闰秒 `T23:59:60` | PASS | PASS | PASS | PASS | PASS | PASS |
| 月 13/00、日 00/32、时 24、分 60、秒 61 | FAIL `1:13` | FAIL `1:13` | FAIL `1:19` | FAIL `1:19` | FAIL `1:48` | FAIL `1:48` |
| 偏移 `+00:00`、缺 `Z`、单位数月、斜杠、`.Z` | FAIL `1:13` | FAIL `1:13` | FAIL `1:19` | FAIL `1:19` | FAIL `1:48` | FAIL `1:48` |

算子维度补充实测：`=、!=、>、<、>=、<=、NOT =、IN` 对同一“日历非法”输入全部 PASS，对同一“形状越界”输入全部在 `t` 列 FAIL（文案均为 `extraneous input 't' expecting {…}`）。

**一致性结论：**

- 对“形状/分量区间”类畸形，比较条件与 START/STOP 的**通过/失败结论相同、根因相同**（都是 `TimestampLiteral` 词法规则失配 → 解析器在字面量首字符 `t` 处报错），v2.0/v2.1 完全一致；差异仅是：
  1. 错误措辞：比较路径是 `extraneous input 't' expecting {token 集合}`（`orderableLiteral` 内联集合 + `recoverInline`），START/STOP 是 `mismatched input 't' expecting TimestampLiteral`（`match`），`Pattern` Bail API 下比较路径还可能是 `no viable alternative at input 't'`；
  2. 列号随各自前缀长度平移（同一条字面量在不同模式里列不同，但都等于自身 `t` 的列）。
- 对“日历语义非法”类，两种放置**一致放行**，因为没有任何语义层；这不是“一处严一处松”，而是两处都缺同一检查。
- “起止颠倒”是 START/STOP 独有的关系约束，比较条件没有对应概念；当前该约束完全缺失。
- 因此补检查时应当对**所有位置的 TimestampLiteral 统一做日历校验**（token 流扫描天然覆盖比较、`IN`、START/STOP），再对 START/STOP 配对做顺序校验，从机制上保证两条路径结论不再分叉。

---

## 8. 仍会放行的情形与补检查方案

### 8.1 需要补的检查清单（按审核员关切映射）

| 当前仍放行的情形 | 应补的检查 | 建议所在层 |
|---|---|---|
| `1900-02-29`、`2100-02-29`（整百年非闰） | 公历闰年规则：`y%4==0 and (y%100!=0 or y%400==0)`；2 月天数随之 28/29 | 新增**语义校验层**（L6），语法通过后执行 |
| `2023-02-29` 等普通平年 2 月 29 | 同上 | L6 |
| `02-30`、`04-31`、`06-31`、`09-31`、`11-31` 等 | 各月天数表 `[31,28/29,31,30,31,30,31,31,30,31,30,31]` | L6 |
| `…T23:59:60Z` 闰秒 | **保留接受**（词法已显式允许，属 RFC 3339 合法）；做时间比较时归一化为下一瞬 | L6（特判，不能用裸 `datetime` 严格构造） |
| START 晚于 STOP / 相等 | 解析为可比时刻后 `start <= stop`；颠倒报错，相等可放行（或按业务策略告警） | L6，基于 `StartStopQualifier` 配对 |
| 错误位置不指分量 | 用 token 的 `line/column` + 分量在 token 文本内偏移，把列落到出错数字首位，消息写明字段与原因 | L6 报错格式 |
| 平台直接用 `Pattern`/`inspector` 绕过 `run_validator` | 同一 L6 检查在 `Pattern.__do_parse` 成功后执行并抛 `ParseException`；或平台消费 `pattern_data` 前自行再校验 | 库内两个入口统一；平台侧兜底 |

### 8.2 为什么应加在“语法之后的语义层”，而不是改词法/语法

1. **日历规则无法用 ANTLR 词法正则表达**：2 月天数依赖年份的整除关系（尤其整百年 `1900/2000/2100`），不是有限字符区间能描述的；把年份与月日联动塞进 ATN 既不可行也会让生成器产物更难读。
2. **生成文件不应手改**：三套语法由 `scripts/regenerate_grammars.sh` 从上游 `.g4` 重新生成（脚本还会重建 v20 变体），改 `STIXPatternLexer.py` 会在下次再生时丢失，并造成与上游 grammar 的无谓漂移。
3. **现有分层已经预留了同一阶段**：`v21/validator.py:98-106` 在语法零错误后依次跑 InspectionListener、`object_validator.verify_object`（语义内容校验的先例）；时间日历校验与哈希正则校验同属“语法正确但内容语义需校验”，接入此处最自然，且能复用 `err_strings` 收集与 `FAIL: Error found at line L:C. …` 格式，平台现有解析与测试断言不受破坏。
4. **词法层已有的分量区间检查应保留**：它以零成本拦掉了 `13` 月、`32` 日、`24` 时、`60` 分、`61` 秒等明显畸形，并给出模式级报错；L6 只处理词法形状无法表达的“真实日历存在性”和“窗口顺序”，两层职责互补、不重复报错（L6 只扫描到真实存在的 `TimestampLiteral` token；形状失败时没有该 token，仍由 L1 报错）。

### 8.3 建议的实现形态（已用原型验证判定正确性）

新增 `stix2patterns/timestamp_check.py`（示意，原型逻辑已在本审计中实跑验证）：

```python
import re
from datetime import datetime, timedelta

_TS = re.compile(
    r"^t'(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}):(\d{2})(\.\d+)?Z'$"
)
_MONTH_DAYS = [31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31]
# 各分量首位相对 token 起始列(t 的列)的偏移：
# t ' Y Y Y Y - M M - D D T H H : m m : s s ...
_COL_OFF = {"month": 7, "day": 10, "hour": 13, "minute": 16, "second": 19}

def _is_leap(y):
    return y % 4 == 0 and (y % 100 != 0 or y % 400 == 0)

def check_timestamp_token(tok):
    """tok 是 antlr Token(type=TimestampLiteral)；返回 FAIL 消息字符串列表。"""
    m = _TS.match(tok.text)
    if not m:                       # 词法已保证不会发生，防御性兜底
        return [f"FAIL: Error found at line {tok.line}:{tok.column}. "
                f"invalid timestamp literal {tok.text!r}"]
    y, mo, d, h, mi, se = (int(x) for x in m.groups()[:6])
    errs = []
    if not 1 <= mo <= 12:
        errs.append(("month", f"month {mo:02d} is not in 01-12"))
        dim = None
    else:
        dim = _MONTH_DAYS[mo - 1] - (1 if mo == 2 and not _is_leap(y) else 0)
        if not 1 <= d <= dim:
            why = (f"{y} is a common year; Feb {y} has 28 days "
                   f"(century rule: divisible by 100 but not 400)"
                   if mo == 2 and d == 29 and not _is_leap(y)
                   else f"{y:04d}-{mo:02d} has only {dim} days")
            errs.append(("day", f"day {d:02d} does not exist: {why}"))
    if h > 23:
        errs.append(("hour", f"hour {h:02d} is not in 00-23"))
    if mi > 59:
        errs.append(("minute", f"minute {mi:02d} is not in 00-59"))
    if se > 59 and se != 60:
        errs.append(("second", f"second {se:02d} is not in 00-59 "
                              f"(60 is the RFC3339 leap second)"))
    return [f"FAIL: Error found at line {tok.line}:{tok.column + _COL_OFF[comp]}. "
            f"Invalid timestamp {tok.text}: {msg}" for comp, msg in errs]

def _instant(tok):
    """把词法接受的时间映射为可比较时刻；秒=60 闰秒归一化为下一秒。"""
    m = _TS.match(tok.text)
    y, mo, d, h, mi, se = (int(x) for x in m.groups()[:6])
    frac = m.group(7) or ""
    us = int((frac[1:] + "000000")[:6]) if frac else 0
    if se == 60:
        return datetime(y, mo, d, h, mi, 59, us) + timedelta(seconds=1)
    return datetime(y, mo, d, h, mi, se, us)

def check_start_stop_pairs(parse_tree, parser):
    """遍历 StartStopQualifier 上下文，仅当两端日历均合法时比较顺序。"""
    ...  # 用 ParseTreeWalker + 一个小 Listener，在 exitStartStopQualifier 取
         # ctx.TimestampLiteral(0).getSymbol() / (1).getSymbol()
         # 若任一 token 已有日历错误则跳过顺序比较；
         # 若 _instant(t0) > _instant(t1)，报：
         # FAIL: Error found at line L:C. START <t0> is later than STOP <t1>
```

接线点：

- `stix2patterns/v21/validator.py` 的 `run_validator`：在 line 98 的 `if len(parseErrListener.err_strings) == 0:` 块内，与 `object_validator.verify_object` 并列调用，把返回消息 `extend` 进 `parseErrListener.err_strings`；`stix2patterns/v20/validator.py:44` 块内同样接入（v20 语法规则相同，检查可共用）。
- `stix2patterns/v21/pattern.py` 与 `stix2patterns/v20/pattern.py` 的 `__do_parse`：`parser.pattern()` 成功后运行同一检查；若有错误，复用现有 `ParserErrorListener`/`ParseException` 通道抛出（或新增 `TimestampValidationException`），保证 `Pattern(...)` 编译 API 与 `validate()` 口径一致。
- 平台侧（情报平台自身代码，不在本仓库）：若直接消费 `inspector.pattern_data().qualifiers/comparisons` 中的原始 `t'…'` 字符串，应在指标入库/生成告警规则前再做一次同样的解析与窗口校验，作为纵深防御；但根治点是库内 L6，使 CLI、`validate()`、`Pattern` 三个入口统一拦截。

报错位置示例（原型实测，模式 `[x:a = t'1900-02-29T00:00:00Z']`，`t` 在 col 7）：

```
(1, 17, 'CAL/TIME', "day 29 does not exist: 1900 is a common year "
                     "(not divisible by 400; 1900-style century rule)")
```

列 17 正是日分量首位 `2` 的列（token 内偏移 10：`t'(col7) ' (8) 1(9)9(10)0(11)0(12)-(13)0(14)2(15)-(16)2(17)9(18)`）。颠倒窗口实测报出 START 的 `t` 列与 STOP 的 `t` 列：

```
[WINDOW] (1, 19) START t'2024-12-31T23:59:59Z' (col 19) is later than
         STOP t'2024-01-01T00:00:00Z' (col 48)
```

### 8.4 防止误拒现有合法时间的硬性约束

新层上线时必须保持以下输入继续 PASS（已在原型矩阵中逐项验证无发现）：

1. 所有真实存在的公历日期：`2024-02-29`（普通闰年）、`2000-02-29`（整百年且被 400 整除）、平年 2 月 28、大小月真实月末（含 `2024-04-30` 等）。
2. 边界时刻 `00:00:00` 与 `23:59:59`；任意位数小数秒（仓库现有用例含 1 位与 6 位，实测 9 位也应通过）。
3. **闰秒 `…:59:60Z`**：词法规则显式为它开了 `'6''0'` 分支（实测当前 `run_validator` 对比较与 START/STOP 均判 PASS），这是 RFC 3339 允许的闰秒；实现时**不能直接 `datetime(y,m,d,H,M,60)`**（Python 抛 `ValueError: second must be in 0..59`），必须像 `_instant` 那样把 60 归一化为 `:59` 加 1 秒再参与比较；日历校验对 `se==60` 放行。
4. 规范形式仅限词法已接受的 `t'YYYY-MM-DDTHH:MM:SS[.fraction]Z'`；不要在语义层额外引入词法不支持的 `+00:00` 偏移（那些输入已在 L1 被拒，语义层看不到对应 token）。
5. 年份 `0000` 是词法允许的四位年：建议用上面的手写公历规则按 proleptic Gregorian 处理（`0` 满足 `%400==0`，`0000-02-29` 视为合法），或明确把 STIX 时间戳年份下限设为 1 并给出“year out of supported range”的专门错误；**不要让 `datetime.date(0, …)` 的 `ValueError` 逃逸成未捕获异常**。
6. 顺序比较只在两端日历/时间都合法时进行；任一端已有日历错误时只报日历错误，避免 `datetime(1900,2,29)` 这类构造异常中断校验（原型在该用例上遇到并确认了这一接线细节）。
7. 与仓库现有测试的衔接：`stix2patterns/test/v21/test_validator.py:75-94` 的 `TIMESTAMP_PASS_CASES` 中，`2024-02-30`、`2024-04-31`、`2023-02-29` 三条（line 91-93）是**刻意保留的“词法合法、语义非法”夹具**，其注释（line 88-90）已写明“Calendar validation … is not performed by the parser”。L6 上线后这三条应改判 FAIL 并移入 `TIMESTAMP_FAIL_CASES`（同时补 `1900/2100-02-29`、各小月 31、颠倒窗口、闰秒保持 PASS 的用例）；现有 11 条 `TIMESTAMP_FAIL_CASES`（line 96-124）全部由 L0/L1 继续拦截，断言的 `FAIL: Error found at line 1:` 前缀不受影响。全量 219 个测试在仅做审计、未改代码的当前快照上全部通过。

### 8.5 原型验证摘要

按 8.3 实现的独立原型层（token 扫描 + 公历月长/闰年表 + 闰秒归一化 + START/STOP 配对）在 25 个用例上的裁决与预期完全一致：

- 报出日历错误且列精确定位分量：`1900-02-29`、`2100-02-29`、`2023-02-29`、`2024-02-30`、`2024-04-31/06-31/09-31/11-31`、`0000-02-30`；
- 报出窗口颠倒：`START 2024-12-31… STOP 2024-01-01…`；
- 无发现（保持 PASS）：`2024-02-29`、`2000-02-29`、`2024-01-31`、`2024-12-31T23:59:59`、`…:59:60` 及带小数闰秒、9 位小数、`0000-02-29`、相等/正常窗口；
- 对词法已拒的 `T24`/`T23:60`/`T12:30:61`/`month13` 等，token 流中不存在 TimestampLiteral，原型层不产生重复结论，仍由现有 L1 报错。

---

## 9. 复现实验索引

- 全量测试（基线，未修改仓库代码）：
  ```bash
  python3 -m pytest stix2patterns/test -q
  # 219 passed in 0.45s
  ```
- 分层行为探针（词法 token 化）：直接用 `stix2patterns.v21.grammars.STIXPatternLexer.STIXPatternLexer` + `CommonTokenStream` 打印 token 类型/文本/行列；导出 `lexer.atn.ruleToStartState[8]` 可达状态图可核对第 2 节重构规则。
- 裁决矩阵：`from stix2patterns.validator import run_validator`，对 `[x:created = <TS>]`、`[x:name='q'] START <TS> STOP …`、`… START … STOP <TS>` 三类模式分别以 `'2.1'`/`'2.0'` 调用，检查返回错误列表是否为空及首条消息中的 `line:col`。
- 抽取数据核对：`stix2patterns.v21.inspector.InspectionListener` + `ParseTreeWalker`，查看 `pattern_data().comparisons` 与 `.qualifiers` 中时间值均为原始 `t'…'` 字符串。
- 关键源码位置：
  - 入口与版本分发：`stix2patterns/validator.py:18-63`；方括号粗检：`stix2patterns/validator.py:36-40`、`stix2patterns/helpers.py:1-26`
  - v2.1 流水线与错误监听挂载：`stix2patterns/v21/validator.py:69-114`；重复限定符检查：`stix2patterns/v21/validator.py:39-66`
  - v2.0 流水线（无 L4）：`stix2patterns/v20/validator.py:14-52`
  - 错误消息格式：`stix2patterns/exceptions.py:13-28`
  - 时间原文抽取：`stix2patterns/v21/inspector.py:40-45,61-79`（v20 同构）
  - 仅哈希的对象校验：`stix2patterns/v21/object_validator.py:24-42`
  - 语法中时间产生式：`stix2patterns/v21/grammars/STIXPatternParser.py:1478-1498`（startStopQualifier）、`2118-2219`（primitiveLiteral/orderableLiteral）
  - 词法 token 常量与 ATN：`stix2patterns/v21/grammars/STIXPatternLexer.py:11-196,212,283-293`（`stix2patterns/grammars/` 为同一 v2.1 副本）
  - 编译 API 与 ParseException：`stix2patterns/v20/pattern.py:51-108`、`stix2patterns/v21/pattern.py`
  - 既有时间测试（含“语法校验但不做日历语义”的注释与 PASS/FAIL 夹具）：`stix2patterns/test/v21/test_validator.py:75-184`

---

## 10. 给审核员的一句话答复

当前版本对时间字面量的把关止于 **ANTLR 词法的“形状 + 粗分量区间”**：月 01–12、日 01–31、时 00–23、分 00–59、秒 00–59/60、`t'…Z'` 格式——越界的形状错误会在语法层被拒，报错列指向该时间字面量开头的 `t`，足以找到字段但不指出具体分量；而**闰年/整百年（`1900`、`2100` 的 2 月 29）、小月 31 日、2 月 30 等真实日历不存在的日期，以及 START 晚于 STOP 的颠倒窗口，在比较条件和 START/STOP 中都被一致放行**。应在语法通过后的语义校验阶段（`v20/v21/validator.py` 现有对象校验同层，必要时同步接入 `Pattern` 编译 API）新增公历日历校验与 START≤STOP 比较，并把错误列定位到具体分量、对闰秒 60 与 `2000-02-29` 等合法边界特判保留，即可在不误拒任何现有合法时间的前提下闭环审核员担心的两类问题。
