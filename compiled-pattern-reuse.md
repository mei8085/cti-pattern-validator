# 已编译 STIX 规则复用诊断：统计数膨胀与“编译通过却校验不合法”

- 排查对象：`stix2-patterns`（本工作区快照，分支 `task/903` @ `e1d38d6`，`setup.py` 版本 `2.1.2`，ANTLR runtime `antlr4-python3-runtime 4.13.2`，Python 3.12.3 实测）
- 场景：规则引擎启动时把每条指标（STIX Pattern）编译一次，之后在不同请求中反复取检查摘要；团队另写了一个属性使用频率遍历器挂到编译结果上。运维观察到两类故障：
  1. 同一条规则的频率统计随请求次数单调变大；
  2. 部分规则编译、取摘要都成功，提交校验服务却被判不合法。
- 验证方式：在工作区内用 `diagnose_repro.py` 复现两类现象，用 `safe_cache_example.py` 验证推荐做法；`python3 -m pytest stix2patterns/test -q` 结果 **219 passed**。

---

## 结论速览（TL;DR）

1. **编译产物本身在多次检查之间是安全共享的**：`Pattern` 只保存一棵编译期生成的 ANTLR 解析树（`stix2patterns/v21/pattern.py:20`）。`walk`/`visit` 是纯只读遍历，ANTLR 的 `ParseTreeWalker` 不保存任何 per-walk 状态，解析树也不会被遍历修改。
2. **每次检查真正需要重新收集的是“遍历器的累计状态”和“摘要结果”**。库自带的 `Pattern.inspect()` 正是这样做的：每次调用都 `InspectionListener()` 新建收集器再遍历同一棵树（`stix2patterns/v21/pattern.py:22-33`），所以官方摘要反复取是稳定的。
3. **症状一的根因是状态归属错误**：团队把**有状态的自定义 Listener/Visitor 实例当成跨请求单例**挂在编译结果上（或做成全局对象），每个请求用同一个实例再 walk 一次。遍历回调只做 `append`/`add`/`+=`，而 walk 永远不会清空遍历器；N 次请求后计数≈N× 真实出现次数。复用官方 `InspectionListener` 也会同样膨胀（其 `comparison_data` 是 list 累积）。**遍历器实例的生命周期等于一次遍历/一个请求，应由调用方在请求作用域内创建和持有**；属性频率这种只由规则文本决定的数据，应在编译期遍历一次、冻结成纯数据后随缓存的 `Pattern` 共享——复用的是“一次遍历的结论”，不是“带累计状态的遍历器”。
4. **症状二的根因是检查面不一致 + 版本错位**：
   - `Pattern(...)` 编译只做词法/语法解析，且用 `BailErrorStrategy` 遇第一个语法错误即抛 `ParseException`（`stix2patterns/v21/pattern.py:73,84-108`）；它**不运行** `object_validator`（哈希格式）和 `ValidationListener`（重复 qualifier）。
   - `inspect()` 只抽取结构化事实（比较元组、qualifier 字符串集合、观测操作集合），**不做合法性判定**；其 qualifier 集合按“完整字符串”去重，发现不了 `WITHIN 5 SECONDS` 与 `WITHIN 6 SECONDS` 这种“同类型、不同值”的重复。
   - 校验入口 `stix2patterns.validator.validate()`（默认 `stix_version='2.1'`）对原始文本**重新完整解析**并收集全部语法错误，随后还跑：① `object_validator.verify_object` 的 `hashes.*` 字面值正则（`stix2patterns/v21/object_validator.py:24-42`）；② v21 专属、带作用域的重复 qualifier 类型检查（`stix2patterns/v21/validator.py:39-66,109-112`）；③ 顶层 `brackets_check` 缺方括号提示（`stix2patterns/validator.py:36-40`）。
   - 隐蔽放大器：`stix2patterns/pattern.py:3` 导出的顶层 `Pattern` **恒为 v20 实现**，而 `stix2patterns/__init__.py:1` 的 `DEFAULT_VERSION = '2.1'`。引擎若用顶层 `stix2patterns.pattern.Pattern` 编译/摘要、校验服务用默认 2.1，两边检查的语法版本和语义规则都不同（实测重复 `WITHIN` 规则在 2.0 校验通过、在 2.1 被判失败）。
5. **稳妥做法**：缓存 key 为 `(规范化 pattern 文本, 显式 STIX 版本, 库/语法版本)`，value 为编译好的 `Pattern` 加一次性计算并冻结的频率/摘要与一次校验报告（有界 LRU + 锁）；请求期取摘要走 `pattern.inspect()` 或**每请求新建**自定义遍历器；提交前用与校验服务**同版本、同入口**的 `validate(..., ret_errs=True)` 做准入；严禁跨请求/跨线程共享有状态遍历器。文末给出经实测验证的参考实现。

---

## 1. 一次编译到底产出了什么

### 1.1 编译 = 一次词法 + 语法解析，产物是一棵解析树

`Pattern.__init__` 只做一件事（`stix2patterns/v21/pattern.py:13-20`；v20 同构）：

```python
def __init__(self, pattern_str):
    self.__parse_tree = self.__do_parse(pattern_str)
```

`__do_parse`（`stix2patterns/v21/pattern.py:51-108`）每次调用都新建全套一次性解析对象：`antlr4.InputStream` → `STIXPatternLexer` → `CommonTokenStream` → `STIXPatternParser` → `ParserErrorListener`，并把错误策略换成 `BailErrorStrategy`（`pattern.py:73`），最后 `parser.pattern()` 得到 ANTLR 解析树；遇到第一个语法错误会包装成 `ParseException` 抛出（`pattern.py:89-108`）。

也就是说，**“编译成功”的语义是：该字符串能被这版语法在快速失败策略下解析出根节点**。编译过程不调用任何对象/语义校验。

### 1.2 取摘要 = 新建收集器，遍历同一棵树

```python
# stix2patterns/v21/pattern.py:22-49
def inspect(self):
    inspector = InspectionListener()      # 每次调用都是全新的有状态收集器
    self.walk(inspector)
    return inspector.pattern_data()

def walk(self, listener):
    antlr4.ParseTreeWalker.DEFAULT.walk(listener, self.__parse_tree)

def visit(self, visitor):
    return visitor.visit(self.__parse_tree)
```

`InspectionListener` 的全部累计状态都在实例字段里（`stix2patterns/v21/inspector.py:11-16`）：

```python
self.__comparison_data = {}   # obj_type -> list[(obj_path, op, value)]  ← list 累积
self.__qualifiers = set()
self.__observation_ops = set()
self.__obj_type = None
self.__obj_path = None
```

每个 `exitXxx` 回调都向这些容器写入：比较项走 `__add_prop_tuple` 的 `append`（`inspector.py:22-26`），qualifier/操作走 `set.add`（`inspector.py:28-59`），路径状态在 `exitObjectType/exitFirstPathComponent/exitKeyPathStep/exitIndexPathStep` 中维护（`inspector.py:126-149`）。

而 ANTLR 运行时的 `ParseTreeWalker.walk` 是纯递归：按 DFS 对树节点触发 `enterRule/exitRule`，**walker 自身没有任何被遍历修改的实例状态**（已核对 `antlr4/tree/Tree.py` 中 `ParseTreeWalker` 源码）；解析树节点在遍历中也只读。

### 1.3 多次检查之间：什么共享，什么每次重新收集

| 对象 | 生命周期 | 跨请求是否共享 | 说明 |
|---|---|---|---|
| 规则文本 `pattern_str` | 输入 | 作为缓存 key | 不可变字符串 |
| `Pattern` 实例 | 缓存后常驻 | **是** | 编译结果外壳，可被多请求/多线程只读使用 |
| `Pattern._Pattern__parse_tree` | 随 `Pattern` | **是，只读共享** | 编译期产物；`walk/visit` 不修改它 |
| `ParseTreeWalker.DEFAULT` | 进程级单例 | 是 | 无 per-walk 状态，可并发使用 |
| 生成语法类的类级表（`literalNames`/`symbolicNames`/`atn`/`decisionsToDFA`/`sharedContextCache`） | 进程级 | 是 | 语法元数据。编译/校验中把 `literalNames` 里的 `"<INVALID>"` 原位替换成 `symbolicNames`（`pattern.py:78-80`、`v21/validator.py:36-38`）改的是类级 list，幂等且只影响报错文案，不是本故障源 |
| `InspectionListener` / 团队自定义 Listener/Visitor **实例及其计数器** | 一次遍历 | **不应共享** | 所有“统计数”状态都在这里；复用即累积 |
| `_PatternData` 摘要 | 一次 `inspect()` | 否（官方路径每次新建） | 每次重新收集的产物。注意 `pattern_data()` 返回的 namedtuple 直接包装 listener 的内部容器（`v21/inspector.py:18-20`、`stix2patterns/inspector.py:9-10`）；若复用同一 listener，**此前发出去的摘要对象也会跟着后续遍历一起增长** |
| 校验用的 lexer/parser/error-listener | 每次 `run_validator` 新建 | 否 | 校验服务对原始文本重新词法/语法分析，不复用编译树 |

一句话：**共享的是“不可变的编译树 + 无状态的遍历机制”；每次必须重新收集的是“遍历器实例上的累加状态及其输出”。**

---

## 2. 症状一：统计数为什么随请求次数不断变大

### 2.1 机理：同一棵树被重复事件化，累加器从不复位

`walk(listener, tree)` 等价于把树的所有节点事件重新推送一遍。Listener/Visitor 的回调是有副作用的累加逻辑，但 **walk/visit 不会在开始前清空 listener**。因此典型的错误接线——

```python
# 团队代码的问题形态（示意）
engine = {}
def startup(pattern_id, pattern_str):
    compiled = Pattern(pattern_str)          # 启动编译一次（正确）
    stats = AttrFreqListener()             # 遍历器只 new 一次
    compiled._stats = stats                # 挂到编译结果上 / 或放进全局 engine
    engine[pattern_id] = compiled

def handle_request(pattern_id):
    compiled = engine[pattern_id]
    compiled.walk(compiled._stats)          # 每请求用同一个遍历器再走一遍
    return dict(compiled._stats.freq)       # 读数：已经是 N 次遍历的叠加
```

——会让每个计数器在第 k 次请求后等于 **k × 单次遍历的真实出现次数**。若团队用的是 `Pattern.visit(shared_visitor)`，结论相同：`visitor.visit(tree)` 最终调用各 `visitXxx`，实例上的 Counter 一样只增不清。

### 2.2 实测复现（本工作区执行 `python3 diagnose_repro.py`）

**① 自定义频率 Listener 单例复用 5 次**（规则含 2 个比较，单次真实计数各为 1）：

```text
request 1 -> {'file-object:hashes.md5': 1, 'ipv4-addr:value': 1}
request 2 -> {'file-object:hashes.md5': 2, 'ipv4-addr:value': 2}
request 3 -> {'file-object:hashes.md5': 3, 'ipv4-addr:value': 3}
request 4 -> {'file-object:hashes.md5': 4, 'ipv4-addr:value': 4}
request 5 -> {'file-object:hashes.md5': 5, 'ipv4-addr:value': 5}
```

**② 即使复用的是官方 `InspectionListener`，比较项 list 也会重复堆积**（连续 3 次 `walk` 同一 listener 后 `pattern_data().comparisons` 中每对象的元组数）：

```text
request 1 -> {'file-object': 1, 'ipv4-addr': 1}
request 2 -> {'file-object': 2, 'ipv4-addr': 2}
request 3 -> {'file-object': 3, 'ipv4-addr': 3}
```

**③ 自定义 Visitor 复用 3 次**（规则 `[a:b = 1] AND [c:d = 2]`，单次 `eq` 应为 2）：

```text
reused visitor counters after 3 visits: {'eq': 6}
```

**④ 对照组——`Pattern.inspect()` 每次内部新建 listener，连调 3 次稳定为 1**：

```text
request 1 -> {'file-object': 1, 'ipv4-addr': 1}
request 2 -> {'file-object': 1, 'ipv4-addr': 1}
request 3 -> {'file-object': 1, 'ipv4-addr': 1}
```

**⑤ 并发放大**：4 个线程各执行 20 次 `compiled.walk(shared_listener)`，共享 listener 上计数为 `80/80`（= 全部 80 次遍历的确定性叠加；`Counter`/`list` 的复合更新在多线程下还存在丢更新、读到中间态的竞争风险）。而“共享同一个 `Pattern` 树、每个线程/每次遍历使用独立 listener”时，4 个线程的结果全部正确为 `1/1`。

### 2.3 自定义遍历器的状态应由谁管理

职责划分应当是：

- **遍历机制（walker、解析树、语法类）是无状态共享设施**，属于引擎/库，可以缓存、可以并发使用；
- **遍历器实例（Listener/Visitor）是“一次遍历的执行上下文 + 累加器”**，其状态只服务于这一次遍历，所有权属于**发起遍历的调用方（请求作用域）**，生命周期应与单次 `walk/visit` 相同。

落地有三种正确形态，按推荐度排序：

1. **每请求新建遍历器**（最简单、与库设计一致）：要官方摘要就直接 `pattern.inspect()`；要自定义统计就 `listener = MyListener(); pattern.walk(listener)`，取完结果丢弃。
2. **编译期算一次、冻结结果、随 `Pattern` 缓存**（最适合“属性使用频率”这类启动期统计）：频率是规则文本的纯函数，与请求无关。编译后 walk 一次得到 `Counter`/dict，转成不可变快照（`MappingProxyType` + 排序元组等），所有请求只读快照。这才是“复用遍历器/编译结果”的稳妥含义——**复用结论，不复用带状态的遍历器对象**。
3. **必须复用 traverser 对象时**：给遍历器实现 `reset()`（清空全部计数器、集合与路径上下文），在**每次 walk 之前**显式调用；多线程下用 `threading.local` 做线程封闭，或加锁。绝不能把 traverser 存成 `Pattern` 的实例属性、模块全局或单例 bean 被多请求共用。

防回归建议：加一条测试——同一 `Pattern` 连续 walk N 次（或多线程并发 walk），断言自定义统计恒等于单次期望；代码评审中把“`walk(`/`visit(` 调用点附近的 listener/visitor 是否为长生命周期实例”列为检查项。

---

## 3. 症状二：编译成功与校验通过之间相差哪些检查

### 3.1 三条路径的检查面对比

| 检查 | `Pattern(p)` 编译（v20/v21 `pattern.py`） | `Pattern.inspect()` | 校验服务入口 `validate(p, version)`（`stix2patterns/validator.py`） |
|---|---|---|---|
| 词法分析 | ✅ 新建 Lexer | 复用编译树 | ✅ 对原始文本新建 Lexer（`v21/validator.py:76-78`） |
| 语法分析 | ✅ `BailErrorStrategy`，首个错误即抛 `ParseException`（`pattern.py:73,89-108`） | 不重新解析 | ✅ 默认错误恢复 + `STIXPatternErrorListener` 收集**全部**语法错误（`exceptions.py:4-15`，`v21/validator.py:19-31,95`） |
| 错误产出形式 | 异常（消息来自只记最后一条的 `ParserErrorListener`，`exceptions.py:18-23`） | 无错误概念 | 返回 `err_strings` 列表，**空列表才通过**（`validator.py:53-63`） |
| 结构抽取（对象/路径/操作/qualifier） | ❌ | ✅ `InspectionListener` → `_PatternData` | ✅ 语法干净后新建 `InspectionListener` 再 walk 一次（`v21/validator.py:99-101`） |
| `hashes.*` 哈希字面值格式 | ❌ | ❌（只原样给出带引号 token，如 `"'f00'"`） | ✅ `object_validator.verify_object` 按算法正则校验（`v21/object_validator.py:5-42`；v20 同逻辑） |
| 重复 qualifier 类型（WITHIN/REPEATS/STARTSTOP） | ❌ | ❌（仅收 qualifier **字符串**到 set） | ✅ 仅 2.1：`ValidationListener` 作用域状态机，命中抛 `DuplicateQualifierTypeError` 并记入错误（`v21/validator.py:39-66,109-112`）；v20 校验器无此检查（`v20/validator.py:14-52`） |
| 缺方括号改进提示 | ❌（语法错误本身会抛） | ❌ | ✅ 顶层 `brackets_check`，去掉前导括号/空白后首字符非 `[` 即插入提示（`validator.py:36-40`、`helpers.py:1-26`） |
| 时间戳格式区间（月/日/时等） | ✅ 由共用的生成语法/词法规则约束，编译期同样会失败 | 间接 | ✅ 同一语法 |
| STIX 对象类型/属性是否在数据模型中、schema、受控词表、引用完整性 | ❌ 本仓库不做（`foo:bar` 这类自定义对象语法合法即过） | ❌ | ❌ 本仓库不做；若平台“校验服务”还接 OASIS `stix2-validator` 或自有 schema 服务，那是**本仓库之外的额外检查层**，需按服务返回的错误码/消息另行对照 |

> 注：语法层的时间戳规则只约束格式区间（如月份 `01-12`、小时 `00-23`），不做日历语义校验——仓库测试明确把 `t'2024-02-30T12:00:00Z'` 列为可通过用例（`stix2patterns/test/v21/test_validator.py` 中 `TIMESTAMP_PASS_CASES` 的注释与用例）。这类错误编译期就会拦住，不是“编译/校验差异”。

### 3.2 三类“编译+摘要全绿、校验失败”的实证

以下均为本工作区实测输出。

**① 哈希字面值不符合所选算法的格式（编译、摘要都成功，两个版本的校验都拒）**

规则：`[file:hashes.'SHA-256' = 'f00']`（正是 `test/v21/test_validator.py` 的 `FAIL_CASES` 用例）

```text
compile OK; inspect comparisons: {'file': [(['hashes', 'SHA-256'], '=', "'f00'")]}
validate(2.0) passed=False errors=["FAIL: 'f00' is not a valid SHA-256 hash"]
validate(2.1) passed=False errors=["FAIL: 'f00' is not a valid SHA-256 hash"]
```

机理：`verify_object` 遍历摘要，发现路径含 `hashes` 且末段是具体算法选择子（不是 `INDEX_STAR` 的 `hashes[*]`），把选择子大写、去 `-`、去引号得到 `SHA256`，再用 `HASHES_REGEX["SHA256"]`（64 位 hex）校验去引号后的字面值 `f00`（`object_validator.py:29-41`）。摘要层只如实记录 `('hashes','SHA-256') = 'f00'`，不做正则判定。同类还有 MD5/SHA1/SHA512/SSDEEP/WHIRLPOOL 等全部表内算法。

**② 同一作用域内重复同类 qualifier（摘要成功且“看起来正常”，仅 2.1 校验拒）**

规则：`[network-traffic:dst_ref.value = '192.0.2.1'] WITHIN 5 SECONDS WITHIN 6 SECONDS`

```text
compile OK; qualifiers summary: ['WITHIN 5 SECONDS', 'WITHIN 6 SECONDS']
inspect reports no error (set of distinct qualifier strings)
validate(2.0) passed=True  errors=[]
validate(2.1) passed=False errors=['FAIL: Duplicate qualifier type encountered: WITHIN']
```

机理：`InspectionListener` 把每条 qualifier 格式化成完整字符串塞进 set——`WITHIN 5 SECONDS` 与 `WITHIN 6 SECONDS` 是两个不同元素，set 照单全收，无法表达“同一观测表达式上同类 qualifier 只能有一个”。v21 的 `ValidationListener` 用 `__qual_types` 集合跟踪当前作用域已出现的 qualifier 类型：`exitObservationExpressionSimple` 时重置、`exitObservationExpressionCompound` 时置 `None`（`v21/validator.py:43-66`），重复即抛 `DuplicateQualifierTypeError`。该检查是**作用域感知**的，仓库 `PASS_CASES` 固化了反例：

```text
([win-registry-key:key = 'x']) WITHIN 5 SECONDS WITHIN 6 SECONDS   -> pass=True
([win-registry-key:key = 'x'] REPEATS 2 TIMES) REPEATS 2 TIMES     -> pass=True
```

即括号分组内外属于不同作用域时允许重复；朴素的“数 qualifier 字符串”自定义遍历器无法复刻这条语义。

**③ 缺方括号（编译直接抛异常，但校验给出更完整的错误列表）**

规则：`file:size = 1280`（`FAIL_CASES` 首条）

```text
compile raises ParseException: 1:0: no viable alternative at input 'file'
validate(2.1) passed=False
  error: FAIL: Error found at line 1:0. input is missing square brackets
  error: FAIL: Error found at line 1:0. mismatched input 'file' expecting {'(', '['}
```

这里编译并非“成功”，但说明两条路径的错误哲学不同：编译快速失败、只给第一条；校验收集全部语法错误并额外插入 `brackets_check` 的友好提示（测试断言 `errors[0].startswith(...)`）。引擎若只在启动时 `try: Pattern(p)`，对这类规则会拿到异常而不是服务侧那份标准化错误清单。

### 3.3 隐蔽放大器：顶层 `Pattern` 是 v20，校验默认是 2.1

- `stix2patterns/pattern.py:1-3`：

  ```python
  # Update or remove for 2.0.0
  from .exceptions import ParseException, ParserErrorListener  # noqa: F401
  from .v20.pattern import Pattern  # noqa: F401
  ```

  即 `from stix2patterns.pattern import Pattern` 拿到的**永远是 STIX 2.0 语法**的编译类。语法重生成脚本也明确把 v20 做成“删除 `EXISTS` 操作符的变体”，并在生成后校验 v20 lexer 不含 `EXISTS`（`scripts/regenerate_grammars.sh`）。
- `stix2patterns/__init__.py:1`：`DEFAULT_VERSION = '2.1'`；`stix2patterns/validator.py:31-34` 据此分派到 `run_validator21`，而 v21 比 v20 多了 `ValidationListener` 重复 qualifier 检查，生成语法的 ATN 也有演进（v20/v21 的 `STIXPatternParser.py`、`STIXPatternLexer.py` 均不同）。

实测同一重复 qualifier 规则的版本差：

```text
stix2patterns.DEFAULT_VERSION = 2.1
stix2patterns.pattern.Pattern -> stix2patterns.v20.pattern
stix2patterns.v21.pattern.Pattern -> stix2patterns.v21.pattern
validate(DUP_QUAL, '2.0') -> passed=True
validate(DUP_QUAL, '2.1') -> passed=False, Duplicate qualifier type encountered: WITHIN
```

因此典型错位链路是：引擎用顶层 `stix2patterns.pattern.Pattern`（v20）启动编译 + `inspect()` 取摘要 → 全绿；提交校验服务走 `validate(p)` 默认 2.1 → 命中 v21 专属检查（或 2.1 语法）而被拒。反过来，引擎显式用 v21 `Pattern` 而服务按 2.0 校验也会错配。**两端必须显式约定同一个 STIX 版本和同一个 `stix2-patterns` 运行时版本**（本快照已随 CHANGELOG 的 2.1.0 条目用 ANTLR 4.13 重新生成语法；升级后检查面可能变化，需回归 `spec_examples.txt` 与全部测试）。

### 3.4 为什么“摘要成功”不能作为“可提交”的依据

`inspect()` 的产物是**事实提取**而非判定：值保留原始 token 文本（含引号、含 `t'...'` 前缀形态），容器去重规则与校验规则不同，且完全不触达 `object_validator`/`ValidationListener`/`brackets_check`。`Pattern` 编译成功只证明语法可解析。所以“编译 + 摘要都成功”与“`validate` 返回空错误列表”之间隔着第 3.1 节表中右侧的全部语义检查；准入判断必须直接复用校验入口的结论，而不是用编译/摘要状态代替。

---

## 4. 规则引擎缓存编译结果与复用遍历器的稳妥做法

### 4.1 目标架构

```text
启动/规则变更
   │  对每条规则 (text, version)
   ▼
CompiledRuleCache.get(text)                 # 有界 LRU + 线程锁，key 含版本
   │  miss → _build:
   │     1) validate(text, stix_version=V, ret_errs=True)   # 与校验服务同入口同版本
   │     2) PatternCls[V](text)             # 编译一次（语法致命错误则 pattern=None）
   │     3) 一次性 AttrFrequencyListener 遍历 → freeze 成不可变快照
   │     4) 打包 CompiledRule(pattern, frequency 冻结, errors 元组)  ← 失败也缓存（负缓存）
   ▼
请求处理（多线程）
   ├─ 只需官方摘要：rule.pattern.inspect()            # 库内每次新建 listener，可反复调
   ├─ 读属性频率：直接读 rule.frequency（冻结快照）      # 不再触碰任何遍历器
   └─ 需要请求级自定义维度：listener = MyListener(); rule.pattern.walk(listener)
                                                         # 每请求新实例，用完即弃
提交校验服务：rule.validation_errors 非空 → 直接拒绝并回传错误；为空 → 提交
```

要点：

- **缓存 key**：`(text.strip()/规范化后的文本, stix_version, stix2patterns 版本或语法 ATN 版本)`。文本规范化至少做 `strip()`、统一换行；不要拿文件流对象当 key。
- **缓存 value**：`Pattern`（内部只有只读解析树，可安全跨线程共享）+ 冻结的纯数据摘要/频率 + 一次校验报告。**不要缓存 lexer/parser/listener/visitor 实例**——它们是 per-parse / per-walk 的有状态或一次性对象。
- **有界与并发**：用 `functools.lru_cache(maxsize=N)`（返回不可变结果的函数，CPython 下缓存填充线程安全）或下面的 `OrderedDict + Lock` LRU；容量按指标规模设定（如 1024–10000），避免无限增长。启动时预热全部指标。
- **负缓存**：编译/校验失败的规则也缓存 `(错误元组, pattern=None 或带树)`，避免坏规则在高 QPS 下每请求重复解析、刷错误日志；规则更新以新文本为新 key，或提供 `invalidate(text)`；必要时给缓存加 TTL。
- **版本锁定**：新代码显式 `from stix2patterns.v21.pattern import Pattern`（或 v20），不要用顶层 `stix2patterns.pattern.Pattern`（它是 v20 兼容垫片）；引擎与校验服务共用同一个 `STIX_VERSION` 常量和同一个依赖版本。
- **校验前置且只做一次**：在加载/变更时跑完整 `validate` 并把结果存入缓存条目；请求期不再重复解析。若校验服务是远程独立服务，则本地 `validate` 作为同等版本的预检，远程结论为准并把远程错误纳入分类监控。
- **遍历器复用红线**：长生命周期对象只能是无状态的 walker/树；任何带 `Counter/dict/list/set` 累加字段的 listener/visitor 必须请求级新建、或 walk 前 `reset()` 且线程封闭。

### 4.2 参考实现（已在本工作区实测通过）

下面代码即 `safe_cache_example.py` 的内容，自检覆盖：同一 key 多次获取返回同一实例、100 次读频率稳定、坏哈希/重复 qualifier 被正确判为无效、同规则 2.0/2.1 版本差异、16 线程并发共享同一缓存实例且计数正确、LRU 有界淘汰。

```python
from __future__ import annotations

import collections
import threading
from dataclasses import dataclass
from types import MappingProxyType
from typing import Optional, Tuple

from stix2patterns.inspector import INDEX_STAR, _string_literal_to_string
from stix2patterns.v20.pattern import Pattern as Pattern20
from stix2patterns.v21.pattern import Pattern as Pattern21
from stix2patterns.v21.grammars.STIXPatternListener import STIXPatternListener
from stix2patterns.validator import validate as stix_validate

PATTERN_CLASSES = {"2.0": Pattern20, "2.1": Pattern21}


class AttrFrequencyListener(STIXPatternListener):
    """属性使用频率收集器：实例持有全部累计状态，一个实例只 walk 一次。

    需要复用请新建实例或调用 reset()；切勿挂到 Pattern 上或做成全局单例。
    路径处理与 stix2patterns/v21/inspector.py 保持一致（正确处理带引号路径段
    与 INDEX_STAR，避免把 '.' 计入属性名）。
    """

    def __init__(self):
        self.frequency: collections.Counter = collections.Counter()
        self._obj_type: Optional[str] = None
        self._path: Optional[list] = None

    def reset(self) -> None:
        self.frequency.clear()
        self._obj_type = None
        self._path = None

    def exitObjectType(self, ctx):
        self._obj_type = ctx.getText()

    def exitFirstPathComponent(self, ctx):
        if ctx.StringLiteral():
            component = _string_literal_to_string(ctx.StringLiteral())
        else:
            component = ctx.getText()
        self._path = [component]

    def exitKeyPathStep(self, ctx):
        if ctx.IdentifierWithoutHyphen():
            component = ctx.IdentifierWithoutHyphen().getText()
        else:
            component = _string_literal_to_string(ctx.StringLiteral())
        self._path.append(component)

    def exitIndexPathStep(self, ctx):
        if ctx.ASTERISK():
            self._path.append(INDEX_STAR)
        else:
            self._path.append(int(ctx.IntPosLiteral().getText()))

    def _count(self):
        if self._obj_type is not None and self._path is not None:
            attr = "{}:{}".format(
                self._obj_type, ".".join(str(part) for part in self._path)
            )
            self.frequency[attr] += 1

    # 所有比较出口都计入一次属性使用（按业务需要可只统计特定算子）
    def exitPropTestEqual(self, ctx): self._count()
    def exitPropTestOrder(self, ctx): self._count()
    def exitPropTestSet(self, ctx): self._count()
    def exitPropTestLike(self, ctx): self._count()
    def exitPropTestRegex(self, ctx): self._count()
    def exitPropTestIsSubset(self, ctx): self._count()
    def exitPropTestIsSuperset(self, ctx): self._count()


def freeze_frequency(counter: collections.Counter) -> MappingProxyType:
    """把每次遍历的可变 Counter 变成可跨请求共享的不可变快照。"""
    return MappingProxyType(dict(sorted(counter.items())))


@dataclass(frozen=True)
class CompiledRule:
    pattern_str: str
    stix_version: str
    pattern: Optional[object]            # 缓存的编译 Pattern；致命语法错误时为 None
    frequency: MappingProxyType          # 编译期一次性计算并冻结
    validation_errors: Tuple[str, ...]  # 与校验服务同入口的完整报告；空=可准入

    @property
    def valid(self) -> bool:
        return not self.validation_errors

    def summary(self):
        """官方摘要：内部每次新建 InspectionListener，可安全反复调用。"""
        return self.pattern.inspect() if self.pattern is not None else None


class CompiledRuleCache:
    """有界、线程安全的编译结果缓存。key=(规范化文本, 显式版本)。"""

    def __init__(self, stix_version: str = "2.1", maxsize: int = 1024):
        if stix_version not in PATTERN_CLASSES:
            raise ValueError("unsupported stix_version: %r" % stix_version)
        self._version = stix_version
        self._maxsize = maxsize
        self._lock = threading.Lock()
        self._cache: "collections.OrderedDict[Tuple[str, str], CompiledRule]" = (
            collections.OrderedDict()
        )

    @staticmethod
    def normalize(pattern_str: str) -> str:
        return pattern_str.strip()

    def get(self, pattern_str: str) -> CompiledRule:
        key = (self.normalize(pattern_str), self._version)
        with self._lock:
            rule = self._cache.get(key)
            if rule is not None:
                self._cache.move_to_end(key)
                return rule
            rule = self._build(pattern_str)
            self._cache[key] = rule
            self._cache.move_to_end(key)
            while len(self._cache) > self._maxsize:
                self._cache.popitem(last=False)  # LRU 淘汰最久未用
            return rule

    def _build(self, pattern_str: str) -> CompiledRule:
        normalized = self.normalize(pattern_str)

        # 准入检查：与校验服务相同的入口、相同版本，错误列表作为缓存的一部分
        _passed, errors = stix_validate(
            normalized, stix_version=self._version, ret_errs=True
        )

        pattern = None
        frequency = MappingProxyType({})
        try:
            pattern = PATTERN_CLASSES[self._version](normalized)  # 只编译一次
            listener = AttrFrequencyListener()                     # 一次性遍历器
            pattern.walk(listener)
            frequency = freeze_frequency(listener.frequency)       # 冻结后共享
        except Exception:
            # 致命语法错误：validate 已收集消息，pattern 留空，错误进负缓存
            pattern = None

        return CompiledRule(
            pattern_str=normalized,
            stix_version=self._version,
            pattern=pattern,
            frequency=frequency,
            validation_errors=tuple(errors),
        )

    def invalidate(self, pattern_str: str) -> None:
        key = (self.normalize(pattern_str), self._version)
        with self._lock:
            self._cache.pop(key, None)


def request_scoped_frequency(pattern: object) -> dict:
    """请求期需要自定义遍历维度时的标准写法：每次调用新建 listener。"""
    listener = AttrFrequencyListener()
    pattern.walk(listener)
    return dict(listener.frequency)
```

引擎请求处理的典型用法：

```python
cache = CompiledRuleCache(stix_version="2.1", maxsize=10000)

def submit_indicator(pattern_str: str):
    rule = cache.get(pattern_str)
    if not rule.valid:
        # 与校验服务一致的拒绝原因（哈希格式 / 重复 qualifier / 语法 / 缺括号）
        return {"accepted": False, "errors": list(rule.validation_errors)}
    # 频率统计直接读冻结快照；需要官方摘要则 rule.summary()
    return {"accepted": True, "frequency": dict(rule.frequency)}

def get_summary(pattern_str: str):
    rule = cache.get(pattern_str)
    return rule.summary()  # 内部每调用新建 InspectionListener，无累积问题
```

### 4.3 若不想引入缓存类，最小改动清单

1. 用 `@functools.lru_cache(maxsize=...)` 缓存**编译函数**：`@lru_cache` 装饰 `def compile_rule(p): return Pattern21(p)`，key 用 `(p.strip(), version)`（版本固定时可只按文本）。
2. 所有摘要调用改用 `compiled.inspect()`；删除“创建一次、反复 walk”的自定义遍历器单例。
3. 团队频率统计改为：启动时对每条规则 `freq = {}; l = MyListener(); compiled.walk(l); freq = dict(l.freq)`，把结果放进规则元数据；请求只读。
4. 提交前统一调用 `stix2patterns.validator.validate(p, stix_version=STIX_VERSION, ret_errs=True)`，`passed` 为假即拒绝并记录分类错误。
5. 把 `STIX_VERSION = "2.1"` 作为引擎与校验服务的共享常量；导入改为 `stix2patterns.v21.pattern`。

### 4.4 上线前核查清单

- [ ] 全仓 grep `\.walk\(|\.visit\(`：每个调用点的 listener/visitor 是否为本次调用新建（或 walk 前 `reset()` 且线程封闭）；不存在挂在 `Pattern` 属性/全局/单例上的有状态遍历器。
- [ ] 频率指标加“重复 N 次遍历数值不变”的单元测试与并发测试。
- [ ] 编译入口与校验入口显式使用同一 STIX 版本；消除顶层 `stix2patterns.pattern.Pattern`（v20 垫片）与默认 2.1 校验的错配。
- [ ] 准入流程调用完整 `validate` 而非仅 `Pattern(...)` 构造；覆盖哈希格式、重复 qualifier、缺括号等已知拒绝类。
- [ ] 缓存 key 含版本与文本规范化；缓存有界；失败规则有负缓存与失效手段。
- [ ] 与远程校验服务核对版本/额外检查层（STIX schema、受控词表等），并把服务拒绝消息纳入监控；升级 `stix2-patterns`/重新生成语法后跑全量测试与 `spec_examples.txt`。
- [ ] 监控：缓存命中率、编译/校验失败数及错误分类、单规则统计漂移告警。

---

## 5. 验证记录

- 环境：`python3` → Python 3.12.3；`antlr4-python3-runtime 4.13.2`；依赖与测试工具已安装（pytest 9.2.0）。
- 全量测试：`python3 -m pytest stix2patterns/test -q` → **219 passed in 0.53s**（含 v20/v21 inspector、validator 全部用例）。
- 症状复现：工作区临时脚本 `diagnose_repro.py` 稳定复现第 2、3 节全部现象（复用 listener/visitor 的线性膨胀、官方 listener 复用膨胀、并发叠加、坏哈希/重复 qualifier/缺括号的编译-校验差、v20/v21 版本错位）。
- 做法验证：`safe_cache_example.py` 全部自检通过（缓存同一性、100 次读稳定、两类语义拒绝、版本差异、16 线程并发正确、LRU 淘汰）。
- 关键行为均与仓库测试语义一致：`stix2patterns/test/v21/test_validator.py` 的 `FAIL_CASES`（坏 SHA-256、重复 WITHIN/REPEATS/STARTSTOP、缺括号等）与 `PASS_CASES`（括号作用域内重复 qualifier）。

## 附录：关键代码位置索引

| 关注点 | 位置 |
|---|---|
| 顶层 `Pattern` 恒为 v20 的兼容垫片 | `stix2patterns/pattern.py:1-3` |
| 默认 STIX 版本 = 2.1 | `stix2patterns/__init__.py:1` |
| 编译（一次解析、私有解析树、Bail 策略、ParseException） | `stix2patterns/v21/pattern.py:13-20, 51-108`（v20 同构） |
| `inspect()` 每次新建 listener；`walk`/`visit` 入口 | `stix2patterns/v21/pattern.py:22-49` |
| 有状态 `InspectionListener`（累加容器与路径状态） | `stix2patterns/v21/inspector.py:11-26, 126-149` |
| `_PatternData` / `INDEX_STAR` / 字面量去转义 | `stix2patterns/inspector.py:9-26` |
| 校验总入口（版本分派、brackets 提示、`validate`） | `stix2patterns/validator.py:18-63` |
| v21 校验流程 + 重复 qualifier 状态机 | `stix2patterns/v21/validator.py:39-66, 69-114` |
| v20 校验流程（无重复 qualifier 检查） | `stix2patterns/v20/validator.py:14-52` |
| 哈希字面值格式检查 | `stix2patterns/v21/object_validator.py:5-42`（v20 同） |
| 缺方括号轻量检查 | `stix2patterns/helpers.py:1-26` |
| 错误监听器与异常 | `stix2patterns/exceptions.py:4-29` |
| 编译/校验语义快照测试 | `stix2patterns/test/v21/test_validator.py`、`stix2patterns/test/v21/test_inspector.py` |
| 语法重生成与 v20 变体（去 EXISTS） | `scripts/regenerate_grammars.sh`、`CHANGELOG.rst`（2.1.0 条目） |
