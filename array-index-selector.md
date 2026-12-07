# 数组下标选择器：表示、区分、缓存与校验诊断

本文面向使用 `stix2patterns` 的**告警富化/诊断服务**。该服务把 Threat Indicator 模式里的
对象路径（object path）交给 inspector，再按路径里的数组下标从观测数据中取出要比对的成员。
成员选错会把告警关联到错误实体，或漏掉应进入检测流程的恶意活动。

结论先行：

1. inspector 用**三种 Python 原生的、互不相同的表示**来编码路径成员：
   - 通配（`[*]`）→ 裸 `object()` 单例 `INDEX_STAR`，**只能靠 `is` 身份**判断；
   - 具体下标（`[0]`、`[+1]`）→ Python `int`，**不做范围检查、不做归一化**（`[+1]` 存成 `1`）；
   - 命名键（`foo:bar`、`foo:bar.'0'`）→ Python `str`，引号已被剥离，**无法得知它当初是否带引号**。
2. 在同一进程内，`[0]`（`int 0`）与 `.'0'`（`str '0'`）可以靠类型可靠区分；`[*]` 与二者也能靠
   `is` 区分。
3. 但**这种区分不能安全地穿过缓存/跨进程边界**：`object()` 哨兵经 pickle、deepcopy、队列、
   spawn 工作进程后都会变成**另一个对象**（`is INDEX_STAR` 变成 `False`）；JSON 根本无法序列化它；
   `pattern_data` 命名元组本身甚至不可 pickle。只有 fork 继承到的工作进程（共享父进程地址空间）
   才会保留身份。
4. 校验方面，STIX 2.0 与 2.1 的 grammar **完全一致**：`[0]`、`[+0]`、`[ * ]`、任意大整数通过；
   `[01]`、`[1.0]`、`['0']`、`[0x1]`、`[true]` 被拒绝；**`[-1]`、`[-0]` 会被 grammar 接受，
   却让 inspector/validator 直接抛出 `AttributeError`**（这是本库的缺陷，不是合法的“拒绝”）。

因此，富化服务和诊断工具**不应**对 inspector 原始输出做 `is`/`isinstance(object)`/真值判断，
也不应直接把原始路径塞进缓存；应先做**带类型的规范化编码**，再在每次取值时按显式分类规则判别。

---

## 1. 表示是怎么产生的（代码地图）

| 位置 | 作用 |
| --- | --- |
| `stix2patterns/inspector.py:9-10` | `_PatternData = collections.namedtuple("pattern_data", "comparisons observation_ops qualifiers")` |
| `stix2patterns/inspector.py:14` | `INDEX_STAR = object()`（裸 object 单例，`repr` 只显示内存地址） |
| `stix2patterns/inspector.py:17-26` | `_string_literal_to_string`：去掉首尾引号并反转义，**引号信息丢失** |
| `stix2patterns/v21/inspector.py:129-135` | `firstPathComponent`：带引号→去引号后的 `str`，否则 `getText()` 的 `str` |
| `stix2patterns/v21/inspector.py:137-143` | `keyPathStep`：`.名字`/`. '名字'` 都追加 `str` |
| `stix2patterns/v21/inspector.py:145-149` | `exitIndexPathStep`：`[*]`→`INDEX_STAR`；否则 `int(IntPosLiteral().getText())` |
| `stix2patterns/v20/inspector.py:145-149` | 与 v21 逐字相同（v20/v21 共用 `stix2patterns.inspector.INDEX_STAR` 同一对象） |
| `stix2patterns/v21/grammars/STIXPatternParser.py:1948` | 下标步的 token 掩码 `1125899906842630` = 位 `{1,2,50}` = `IntNegLiteral, IntPosLiteral, ASTERISK` |
| `stix2patterns/v20/grammars/STIXPatternParser.py:1899` | 掩码 `562949953421318` = 位 `{1,2,49}`（v20 的 `ASTERISK` 编号为 49），语义相同 |
| `stix2patterns/v21/object_validator.py:32-35` | `hash_selector.upper()`：假定哈希路径最后一段是 `str` |

行为抽样（在本仓库用 `Pattern(...).inspect()` 实跑所得）：

| 模式片段 | inspector 中的路径成员 |
| --- | --- |
| `foo:bar[0]` | `['bar', 0]`，`int` 0 |
| `foo:bar[1]` | `['bar', 1]` |
| `foo:bar[+1]` | `['bar', 1]`（`+` 被丢弃） |
| `foo:bar[*]` | `['bar', INDEX_STAR]`，`type` 恰为 `object` |
| `foo:bar.'0'` | `['bar', '0']`，`str` `'0'` |
| `foo:bar.'*'` | `['bar', '*']`，`str` `'*'`（**不是**通配） |
| `foo:bar[-1]` | 抛 `AttributeError: 'NoneType' object has no attribute 'getText'` |
| `foo:bar[999999999999999999999]` | `int` 任意大整数（无上限检查） |
| `foo:1`（首段裸数字） | 解析失败；首段只能是命名键，下标只能出现在键之后 |

---

## 2. 进程内能否可靠区分？

### 2.1 能区分的部分

- `[0]` 与 `.'0'`：类型不同（`int` vs `str`），可区分。
- `[*]` 与 `.'*'`：前者是 `object` 哨兵，后者是 `str '*'`，可区分。
- 零号下标与普通正整数：都是 `int`，彼此当然可区分（值不同）。

### 2.2 容易踩的坑

| 判别写法 | 结果 | 说明 |
| --- | --- | --- |
| `isinstance(c, object)` | **永远为真** | `object` 是所有实例的基类，无法识别通配 |
| `type(c) is object` | 对通配为真 | 但对任何“裸 `object()`”也为真，**不如 `is` 精确** |
| `c is INDEX_STAR` | **正确**（同进程） | 唯一可靠的哨兵判别方式 |
| `if c:` | **错误** | `0` 为假值，零号下标会被当成“缺失/通配”跳过 |
| `c == False` / `0 == False` | **错误** | `True`，`hash(0) == hash(False)`，会把 0 与布尔混淆 |
| `c[0] is INDEX_STAR` 套在字符串上 | 类型错误/误判 | `'0'[0]` 是字符，不是成员 |

补充：inspector 实际只产出 `int`，从不产出 `bool`，但 `bool` 是 `int` 的子类；若下游曾把
布尔塞进路径，`isinstance(c, int)` 会把 `True/False` 当合法下标。判别时应显式排除 `bool`。

### 2.3 字符串化会制造碰撞

`[0]` 与 `.'0'` 的路径用 `'.'.join(map(str, ...))` 都得到 `'bar.0'`：

```
[foo:bar[0] = 1]   -> path=['bar', 0]   -> str-join='bar.0'
[foo:bar.'0' = 1]  -> path=['bar', '0'] -> str-join='bar.0'
```

**绝不能用字符串拼接、`str()`、`repr()` 作为缓存键或成员身份。** 哨兵的 `repr` 还含内存地址
（`<object object at 0x...>`），跨进程必然不同。

---

## 3. 经过缓存与跨进程后是否成立？

结论：**同进程成立；fork 继承成立；任何序列化/复制之后都不成立。**

实测结果（本仓库代码）：

| 路径 | 通配哨兵是否仍为 `INDEX_STAR` | 说明 |
| --- | --- | --- |
| 直接使用 `pattern_data` | 是 | 同进程 |
| `copy.copy` / `copy.deepcopy(INDEX_STAR)` | **否** | 裸 `object()` 没有 `__deepcopy__`/`__reduce__`，复制出新对象 |
| `pickle.loads(pickle.dumps(comparisons))` | **否** | 反序列化得到新的 `object()` 实例 |
| `json.dumps(comparisons)` | **抛 `TypeError`** | `object` 不可 JSON 序列化 |
| fork 前建立模块级全局缓存，子进程直接读 | **是** | fork 复制地址空间与模块对象 |
| `Pool.apply(work, (comparisons,))`（fork 或 spawn） | **否** | 参数走 pickle 通道 |
| spawn 重新 import 模块后再收 pickle 结果 | **否** | 收到的是新对象 |

另外，`pattern_data` 命名元组**整体不可 pickle**：

```
PicklingError: Can't pickle <class 'stix2patterns.inspector.pattern_data'>:
attribute lookup pattern_data on stix2patterns.inspector failed
```

原因是 `namedtuple` 的 typename 是 `pattern_data`，而模块里绑定的是 `_PatternData`；
pickle 要求“typename 能在定义模块里按同名属性找到”。即使只缓存 `comparisons`（dict，本身可
pickle），里面的通配哨兵也会被复制成新对象。

后果：

- 富化服务在 worker 里做 `c is INDEX_STAR` → `False`，会把通配当成“普通键”，
  从列表开头只取一个成员（甚至用 `object` 查字典），**选错成员**；
- 诊断服务的 `object_validator.verify_object` 在缓存的副本上会 `AttributeError`
  （`'object' object has no attribute 'upper'`，见 `v21/object_validator.py:35`），
  本应“跳过通配”的分支失效；
- 本来合法的 `[file:hashes.MD5[*] = ...]`，在原始数据上校验通过，在 pickle 往返后崩溃。

---

## 4. STIX 指标校验会接受/拒绝哪些下标写法

grammar 对下标步只允许 `IntNegLiteral`（负整数）、`IntPosLiteral`（非负整数）、`ASTERISK`（`*`）
三种 token。实测（`validate(..., stix_version='2.1')`，2.0 结果相同）：

| 写法 | 是否接受 | 产生的表示 | 备注 |
| --- | --- | --- | --- |
| `[0]` | 接受 | `int 0` | 零号下标正常 |
| `[1]`、`[10]` | 接受 | `int` | |
| `[+0]`、`[+1]` | 接受 | `int 0/1` | `+` 被忽略，可能与字面混淆（但语义等价） |
| `[ 1 ]`、`[ * ]`、换行空白 | 接受 | `int` / 哨兵 | 空白被跳过 |
| `[999999999999999999999]` | 接受 | 任意大 `int` | **无上限/范围检查** |
| `[*]` | 接受 | `INDEX_STAR` | |
| `[01]`、`[00]`、`[012]` | **拒绝** | — | lexer 把 `0` 与 `1` 切成两个 `IntPosLiteral`，`no viable alternative` |
| `[1.0]` | **拒绝** | — | `FloatPosLiteral` 不在下标 token 集 |
| `[0x1]` | **拒绝** | — | 切成 `IntPosLiteral '0'` + `IdentifierWithoutHyphen 'x1'` |
| `[true]` | **拒绝** | — | `BoolLiteral` 不在下标 token 集 |
| `['0']`、`["0"]`、`['*']` | **拒绝** | — | 方括号内只允许整数或 `*`；数字键必须走点键路径 |
| `[]` | **拒绝** | — | 空 |
| `[-0]`、`[-1]` | **grammar 接受，但随即崩溃** | — | `IntNegLiteral` 在下标 token 集内，但 inspector 只取 `IntPosLiteral()`，取到 `None` 后 `.getText()` 抛 `AttributeError`；`validate()` 直接抛异常而非返回错误 |

关于“数字键”：`foo:bar.'0'` 是**合法**点键路径，inspector 产出 `str '0'`；它和 `[0]` 是
不同成员，却共享同样的 `int`/`str` 类型区别。校验器 `[foo:'0' = 1]` 也合法（首段带引号）。

哈希校验的额外缺陷：`v21/object_validator.py:31-35` 只要路径包含 `'hashes'` 就取最后一段做
`str.upper()`。因此 `[file:hashes[0] = 'x']`、`[file:hashes.MD5[0] = 'x']` 这类**语法合法**的
模式会让校验器崩溃（`'int' object has no attribute 'upper'`）；只有 `[*]` 会被显式跳过。

---

## 5. 富化服务与诊断工具应采用的判别方法

### 5.1 统一分类器（唯一入口）

把每个路径成员判成四种互斥类别，下游只认这四类：

```python
from stix2patterns.inspector import INDEX_STAR

KEY, INDEX, WILDCARD, INVALID = "key", "index", "wildcard", "invalid"

def classify_path_component(c, sentinel=INDEX_STAR):
    # 1) 通配：只按身份判断。仅在同一进程/ fork 继承时可靠。
    if c is sentinel:
        return (WILDCARD, None)
    # 2) 显式排除 bool（bool 是 int 的子类，且 0 == False）
    if isinstance(c, bool):
        return (INVALID, c)
    # 3) 具体下标：必须是真正的 int，且为 0 基、非负
    if isinstance(c, int):
        if c < 0:
            return (INVALID, c)      # grammar 可能放进来，但数据模型不允许
        return (INDEX, c)            # 零号下标同样是 INDEX，勿走真值判断
    # 4) 命名键：原样保留字符串，绝不做 int() 强转
    if isinstance(c, str):
        return (KEY, c)              # '0' 是键，不是下标
    return (INVALID, c)
```

要点：

- **不要**用 `isinstance(c, object)`、`type(c) is object` 单独判定通配；
- **不要**用 `if c:` 或 `c == False`；`0` 是合法下标；
- **不要**对 `str` 做 `int(c)` 试探；`'0'` 必须是键；
- 先排除 `bool`，再判 `int`；
- 取成员时按类别：`INDEX` → `0 <= i < len(seq)` 才取，越界按“不匹配”处理；`WILDCARD` → 遍历全部成员；`KEY` → 字典查找。

### 5.2 缓存/跨进程的正确做法

**方案 A（推荐）：缓存带类型标签的规范化结构，而不是 inspector 原始对象。**

```python
def encode_path(path, sentinel=INDEX_STAR):
    out = []
    for c in path:
        kind, val = classify_path_component(c, sentinel)
        if kind == WILDCARD:
            out.append({"kind": "wildcard"})
        elif kind == INDEX:
            out.append({"kind": "index", "value": val})
        elif kind == KEY:
            out.append({"kind": "key", "value": val})
        else:
            raise ValueError("invalid path component: %r" % (c,))
    return out
```

- `encode_path` 的结果是纯 `dict/list/str/int`，可 JSON、可 pickle、可跨 queue/spawn；
- `index` 的 `value` 是十进制整数，`'0'` 作为 `key` 的 `value` 是字符串，二者在序列化后
  仍保持类型区分（JSON 会把 `0` 与 `"0"` 分开）；
- 各 worker 反序列化后**按 `kind` 判别**，不再依赖 `is`；
- 若要保留原始 `Pattern`，可缓存**模式字符串**并在 worker 中重新 `Pattern(s).inspect()`，
  解析成本低且避免哨兵问题；但工程上仍建议叠加 `encode_path` 作为边界格式。

**方案 B（若坚持直接存 Python 对象）：把哨兵改成可保身份的真正的单例类型。**

```python
class ArrayWildcard(object):
    __slots__ = ()
    _instance = None
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance
    def __reduce__(self):
        return (_get_wildcard, ())
    def __deepcopy__(self, memo):
        return self
    def __copy__(self):
        return self
    def __repr__(self):
        return "INDEX_STAR"

def _get_wildcard():
    return ARRAY_WILDCARD

ARRAY_WILDCARD = ArrayWildcard()
```

实测：该对象经 `pickle`、`copy`、`deepcopy`、嵌套 deepcopy 往返后都保持 `is` 身份，`repr` 稳定；
但它**仍不可 JSON 化**，且需要服务与库共用同一个类（放到 `stix2patterns.inspector` 并由库导出）。
若无法改库，则用方案 A。

### 5.3 富化时的成员选择伪代码

```python
def select_members(seq_or_dict, components):
    # components 已是 encode_path 解码后的带类型列表；此处用 tagged dict 示意
    current = [seq_or_dict]
    for comp in components:
        nxt = []
        for node in current:
            if comp["kind"] == "wildcard":
                if isinstance(node, (list, tuple)):
                    nxt.extend(node)
            elif comp["kind"] == "index":
                i = comp["value"]
                if isinstance(node, (list, tuple)) and 0 <= i < len(node):
                    nxt.append(node[i])
            elif comp["kind"] == "key":
                if isinstance(node, dict) and comp["value"] in node:
                    nxt.append(node[comp["value"]])
        current = nxt
    return current
```

### 5.4 校验侧应施加的守卫

在把外部指标送入富化链路前，诊断服务应：

1. **拒绝负下标**：`[-1]`、`[-0]` 即便 grammar 接受，也会让本库抛异常；在外层捕获并报清晰错误，
   或收紧为“仅非负整数 + `*`”。
2. **拒绝会导致哈希校验崩溃的路径**：路径含 `'hashes'` 且末段不是 `str` 或通配时
   （如 `[file:hashes[0]]`），不要调用 `verify_object`，先按 `classify_path_component`
   判定；非 `KEY`/`WILDCARD` 直接判无效。
3. **明确 0 基、做越界检查**；不要用 `str` 拼接路径键。
4. 若使用本库的 `object_validator`，在缓存边界之后**不要**再传原始表示；
   改用带类型标签结构或方案 B 的单例，否则通配会被误判。

---

## 6. 本库层面的缺陷清单（供修复参考）

| # | 位置 | 症状 | 建议 |
| --- | --- | --- | --- |
| 1 | `v20|v21/inspector.py:145-149` | `IntNegLiteral` 在 grammar 内合法，但只取 `IntPosLiteral()` → `AttributeError` | 分支处理 `ctx.IntNegLiteral()`：要么明确报“负下标不支持”，要么存负 `int` |
| 2 | `v21/object_validator.py:31-35`（v20 同） | 哈希路径末段为 `int`/哨兵时 `str.upper()` 崩溃；仅 `[*]` 被 `is` 跳过 | 先用类型分类器判定；非 `str` 非通配则跳过或明确报错 |
| 3 | `stix2patterns/inspector.py:14` | 裸 `object()` 哨兵不可 pickle/deepcopy 保身份、`repr` 含地址、不能 JSON | 改为 `ArrayWildcard` 单例（`__reduce__`/`__deepcopy__`/稳定 `repr`） |
| 4 | `stix2patterns/inspector.py:9-10` | typename `pattern_data` 未与模块属性同名 → `pattern_data` 不可 pickle | 把类绑定到 `pattern_data`（保留 `_PatternData` 别名兼容），或重命名 typename |
| 5 | `inspector.py:17-26` | 引号被剥离，`'MD5'` 与 `MD5` 无法区分来源 | 若需要 provenance，另存“原始是否带引号”标志；当前下游按 `str` 处理即可 |
| 6 | 全局 | 下标无范围/上限校验 | 在富化侧做 `0 <= i < len`；无需改语法 |

---

## 7. 复现命令

```bash
# 观察表示
python3 -c "
from stix2patterns.v21.pattern import Pattern
from stix2patterns.inspector import INDEX_STAR
for s in [\"[foo:bar[0] = 1]\",\"[foo:bar[+1] = 1]\",\"[foo:bar[*] = 1]\",
          \"[foo:bar.'0' = 1]\",\"[foo:bar.'*' = 1]\"]:
    p = Pattern(s).inspect().comparisons['foo'][0][0]
    print(s, '->', [(type(x).__name__, x if isinstance(x,(int,str)) else 'STAR') for x in p])
"

# 负下标： grammar 接受但抛异常
python3 -c "
from stix2patterns.validator import validate
try: print(validate('[foo:bar[-1] = 1]', ret_errs=True, print_errs=False))
except Exception as e: print(type(e).__name__, e)
"

# 缓存/跨进程会破坏哨兵身份
python3 -c "
import pickle
from stix2patterns.v21.pattern import Pattern
from stix2patterns.inspector import INDEX_STAR
c = dict(Pattern(\"[file:hashes.MD5[*] = 'f00']\").inspect().comparisons)
print('identity after pickle:', pickle.loads(pickle.dumps(c))['file'][0][0][-1] is INDEX_STAR)
"

# 哈希校验在缓存副本上崩溃
python3 -c "
from stix2patterns.v21.pattern import Pattern
from stix2patterns.v21.object_validator import verify_object
d = Pattern(\"[file:hashes.MD5[0] = 'f00']\").inspect()
try: print(verify_object(d))
except Exception as e: print('CRASH:', type(e).__name__, e)
"
```

（本仓库自带测试 `python3 -m pytest -q`，当前 219 项通过；上述问题未被现有用例覆盖。）
