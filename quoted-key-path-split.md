# 带引号属性名的路径切分与入库拼接诊断

## 结论先行：问题出在入库拼接，不在 STIX 解析结果

`cti-pattern-validator` 的 ANTLR 语法和 `InspectionListener`（`stix2patterns/v21/inspector.py`，
v2.0 版 `v20/inspector.py` 行为完全相同）对带引号的属性名做了**正确的切分与反转义**。
两条异常规则在解析结果里都是干净、可区分的；把它们变成“多层字段”和“同一列”的，是入库服务
拿到解析结果后自行做的字符串拼接 / 分隔符切分 / 字符清洗。

本文所有结论均可用 `probe/` 下的三个探针脚本复现（`python3 probe/diag_probe.py` 等）。

---

## 1. 带引号的属性名在解析结果里怎样切分和还原

### 1.1 解析结果的数据结构

`Pattern(pattern_str).inspect()` 返回命名元组 `pattern_data(comparisons, observation_ops, qualifiers)`，
其中 `comparisons` 形如：

```python
{对象类型: [(对象路径, 操作符, 比较值), ...]}
```

**对象路径是一个 Python list，每个属性名/索引是一个独立元素，而不是一个点分字符串。**
路径由三个监听器方法逐元素构造（`v21/inspector.py:129-149`）：

- `exitFirstPathComponent`：路径首段，新建 `self.__obj_path = [path_component]`；
- `exitKeyPathStep`：每个 `.键` 步骤，向 list 追加一个元素；
- `exitIndexPathStep`：每个 `[n]` 步骤追加 `int`，`[*]` 追加单例哨兵
  `stix2patterns.inspector.INDEX_STAR`。

### 1.2 引号键的还原规则（关键）

当路径步骤是 `StringLiteral` 时，代码调用 `_string_literal_to_string`
（`stix2patterns/inspector.py:17-26`）：

```python
token_text[1:-1].replace(u"\\'", u"'").replace(u"\\\\", u"\\")
```

即：**剥掉外层单引号，并把 STIX 转义 `\'` 还原成 `'`、`\\` 还原成 `\`**。
普通标识符（`IdentifierWithoutHyphen`）则直接取文本，不带引号也无需反转义。
注意该函数只识别这两种转义，顺序上先处理 `\'` 再处理 `\\`。

实测（探针 `diag_probe2.py`）：

| 模式片段 | 解析出的 `obj_path`（list） |
|---|---|
| `extension.'a.b'`（属性名本身带点号） | `['extension', 'a.b']` —— 长度 2，**点号保留在单个元素内部** |
| `extension.a.b`（真正的两层路径） | `['extension', 'a', 'b']` —— 长度 3 |
| `hashes.'sha\'256\\x'`（含单引号和反斜线） | `['hashes', "sha'256\\x"]` —— 引号/反斜线已还原 |
| `hashes.sha256x`（同对象的另一个属性） | `['hashes', 'sha256x']` |
| `a.b[*][1].'c-d'` | `['a', 'b', INDEX_STAR, 1, 'c-d']`（既有测试 `test_inspector.py:61-63` 锁定该契约） |

因此：

- **“带点号的扩展属性变成多层字段”** 只可能发生在入库侧对 list 做了 `".".join(...)`
  再按 `.` 切分（或直接把原始模式串按 `.` split）。解析器已经用“一个 list 元素”
  把 `'a.b'` 与 `a.b` 区分开了，join+split 恰好销毁了这一信息，两条不同的路径
  `['extension','a.b']` 与 `['extension','a','b']` 会塌缩成同一个点分串
  `extension.a.b`。
- **“含单引号和反斜线的属性与另一个属性落进同一列”** 同理：解析结果里
  `"sha'256\\x"` 与 `"sha256x"` 是两个不同元素；只有入库侧再做
  `.replace("'", "").replace("\\", "")` 之类的清洗，才会把两者归一成
  `sha256x` 而撞列（探针 `diag_probe3.py` C 段完整复现了这个碰撞）。

### 1.3 语法层面的补充事实

- 带引号的键在首段和后续步骤都合法：`[x-custom:'a.b' = ...]` 同样解析为
  单元素 `['a.b']`（已实测）。引号存在的意义就是允许点号、连字符、引号等
  出现在“一个属性名”内部。
- 引号键只在**路径**里被反转义；这与比较值的处理不对称，见下节。

---

## 2. 比较值以什么形态交出

监听器对所有比较操作符取的都是语法节点的 **`getText()` 原始词法文本，不做任何反转义、
去引号或类型转换**（`v21/inspector.py:61-124`）：

| 操作 | 取值方式 | 交出的 `value`（实测） |
|---|---|---|
| `=` / `!=` | `ctx.primitiveLiteral().getText()` | `"'v1'"`（**带外层单引号，转义原样保留**） |
| `>` `<` `>=` `<=` | `ctx.orderableLiteral().getText()` | 数字 `'443'`、布尔 `'true'`、时间戳 `"t'...'"` 均为字符串 |
| `IN` | `ctx.setLiteral().getText()` | `"('1.2.3.4','5.6.7.8')"`（含括号与逗号的整串） |
| `LIKE` / `MATCHES` / `ISSUBSET` / `ISSUPERSET` | `ctx.StringLiteral().getText()` | `"'mal%'"`、`"'^phish'"`，引号与反斜线原样保留 |
| 十六进制/二进制字面量 | `getText()` | `"h'deadbeef'"`、`"b'...'"`，前缀保留 |

实测对比（探针 `diag_probe3.py` A 段）：

```
模式: [x-custom:foo.'a.b\'c\\d' = 'x\\y\'z']
键路径元素（已反转义）: ['foo', "a.b'c\\d"]
比较值（原始 token） : "'x\\\\y\\'z'"      # 即文本 'x\\y\'z'，引号和反斜线都还在
```

即**路径键走反转义、比较值不走**——这是库刻意保留的契约（测试
`test_inspector.py:51-53` 断言 MATCHES 的值就是带引号的 `"'123\\\\d+'"`）。
入库侧若要让比较值与原指标含义一致，必须自己对值做字面量解码，而不能假设它已经是裸值，
也不能用处理键的同一套规则处理值。

---

## 3. 哈希摘要校验依据哪些路径片段认定算法

同批规则的哈希校验在 `v21/object_validator.py`（v2.0 同文），`verify_object` 的判定路径：

1. **对象识别**：遍历 `patt_data.comparisons.items()`，键即对象类型。
2. **是否哈希属性**：`if 'hashes' in obj_path` —— 对**路径 list 做子串成员判断**，
   即要求存在一个**恰好等于** `"hashes"` 的元素；`x_hashes_foo` 这类属性不会命中
   （实测 `diag_probe3.py` B 段）。
3. **算法选择器**：`hash_selector = obj_path[-1]`，取路径**最后一个元素**；
   若最后一步是 `[*]`（元素为 `INDEX_STAR` 单例）则整条跳过，不校验。
4. **算法名归一化**：
   `hash_selector.upper().replace('-', '').replace("'", "")`
   —— 大写、去连字符、去单引号，然后查 `HASHES_REGEX` 字典。
   例如 `'sha-256'` → `SHA256` 命中；`"sha'256\\x"` → `SHA256\\X`，**字典里没有，静默跳过**
   （不报错，也意味着这种自定义选择器不会被校验）。
5. **摘要值处理**：`hash_string = value.replace("'", "")` —— 只删单引号，
   不剥 `h'...'` 前缀、不处理反斜线转义；再用对应正则 `re.match` 校验长度/字符集。

需要留意的三个库内行为（影响入库侧对校验结果的解读）：

- **算法只由最后一段路径决定**，前面的 `hashes` 仅用于“是不是哈希对象”的成员判断；
  入库侧自行推断算法时应复用同一规则（list 成员 + 末元素），而不是 join 后做字符串匹配。
- **MD6 正则锚定不完整**：`r"^[a-fA-F0-9]{32}|[a-fA-F0-9]{40}|..."` 的 `$` 只锚在
  最后一个分支上，`re.match` 又只锚开头，因此 7 位以上的纯十六进制串几乎都能通过 MD6 分支
  （探针 D 段：7 个 `a` 不匹配、32/40 个 `a` 都匹配）。其余算法的正则是完整 `^...$`。
- 值的 `.replace("'", "")` 对带转义引号或 `h'` 前缀的写法并不稳健；正规 STIX 哈希摘要
  通常是普通字符串字面量，入库侧不应依赖这个弱清洗来得到真实摘要。

---

## 4. 正确的入库用法

### 4.1 路径列：以 list 为权威，杜绝 join/split 和二次清洗

1. **直接持久化 `obj_path` 这个 list**（JSON 数组列，或元素级关联表），一列对应一个
   属性名元素；索引步骤保留整数、`[*]` 保留 `INDEX_STAR` 哨兵（可落为约定标记如 `"*"`）。
   绝不要 `".".join(path)` 后再 `split(".")`——这正是带点号属性名塌缩成多层字段的根因。
2. **属性名的唯一性以“对象类型 + 完整路径序列”判等**。`['extension','a.b']` 与
   `['extension','a','b']` 天然不同；`"sha'256\\x"` 与 `"sha256x"` 作为 list 元素也天然不同。
   不要在入库前对元素做去引号、去反斜线、大小写折叠等归一化——反转义库已经做完，
   再清洗只会制造碰撞。确需归一化（如哈希算法名）时，对**末元素的副本**做，
   并另存一列，原始元素保持不动。
3. 若存储后端只能收字符串，使用**带长度前缀或转义的可逆编码**（如直接 `json.dumps(obj_path)`，
   或对每个元素做 `.` 转义后再拼接并记录元素个数），保证能无损还原出 list，而不是裸点分串。

### 4.2 比较值列：按字面量类型显式解码

库交出的是原始 token 文本，入库侧应集中实现一个解码函数：

- 字符串值（`'...'`）：剥外层单引号，并按 STIX 规则反转义（`\'` → `'`、`\\` → `\`），
  可直接复用 `stix2patterns.inspector._string_literal_to_string`（注意它是私有函数，
  建议在入库服务里固化同名逻辑并加测试）；
- `IN` 集合：先去掉外层括号，按逗号拆成元素后逐个解码，不要整串入库；
- 数字/布尔：按需 `int()`/`float()`/`bool()` 转换，或保留原文但标注类型；
- 时间戳 `t'...'`、十六进制 `h'...'`、二进制 `b'...'`：识别前缀、剥引号后按对应类型存储，
  保留前缀会让哈希正则等校验失真；
- `LIKE`/`MATCHES` 的值要保留通配符/正则语义，反转义后存为模式串，与等值列区分用途。

操作符 `op` 已是不含空白歧义的字符串（`'='`、`'NOT !='`、`'IN'`、`'LIKE'`、
`'MATCHES'`、`'ISSUBSET'` 等），可直接入库。

### 4.3 复用哈希校验时

- 用 `obj_path` 的 list 成员判断 `'hashes' in obj_path`，用末元素（且不是 `INDEX_STAR`）
  做 `upper().replace('-','').replace("'","")` 归一化后查算法表，与库保持一致；
- 摘要值先按 4.2 解码成裸十六进制再校验，不要沿用库里仅 `replace("'", "")` 的弱处理；
- 对未识别的算法选择器（如自定义引号键）保持“放行并标记未知算法”，与库的静默跳过对齐，
  但入库数据要保留原始末元素以便检索，不要丢弃。

### 4.4 最小示例

```python
import json
from stix2patterns.v21.pattern import Pattern
from stix2patterns.inspector import INDEX_STAR, _string_literal_to_string

class _Tok:  # 仅为复用库的反转义逻辑
    def __init__(self, text): self._t = text
    def getText(self): return self._t

def decode_string_literal(raw):
    return _string_literal_to_string(_Tok(raw))

def ingest(pattern_str):
    rows = []
    data = Pattern(pattern_str).inspect()
    for obj_type, comps in data.comparisons.items():
        for obj_path, op, value in comps:
            # 路径：整体作为 JSON 数组持久化，元素级身份不丢失
            path_col = json.dumps([
                "*" if p is INDEX_STAR else p for p in obj_path
            ], ensure_ascii=False)
            # 值：按字面量形态解码，含义与原指标一致
            if value.startswith("'") and value.endswith("'"):
                decoded = decode_string_literal(value)
            elif value.startswith("("):          # IN 集合
                decoded = [
                    decode_string_literal(v)
                    for v in value[1:-1].split(",") if v
                ]
            elif value[:2] in ("h'", "b'", "t'"):
                decoded = value[2:-1]            # 剥前缀与引号，按类型另标
            else:
                decoded = value                  # 数字/布尔原文
            rows.append((obj_type, path_col, op, decoded))
    return rows
```

对两条问题规则，该用法产出：

- `[x-custom:extension.'a.b' = 'v1']` → 路径列 `["extension", "a.b"]`（两元素，点号在元素内），
  值列 `v1`；
- `[file-object:hashes.'sha\'256\\x' = ...]` 与 `[file-object:hashes.sha256x = ...]`
  → 路径列分别为 `["hashes", "sha'256\\x"]` 与 `["hashes", "sha256x"]`，是两条可区分的记录，
  不再撞列。

---

## 附：验证入口

- `probe/diag_probe.py`：多类模式的对象类型/路径/操作符/原始值总览；
- `probe/diag_probe2.py`：点分引号键 vs 多层路径、转义引号/反斜线键、哈希选择器归一化；
- `probe/diag_probe3.py`：键反转义与值原文的不对称、哈希算法路径判定、清洗碰撞复现、MD6 正则锚定缺陷。

库版本：`stix2-patterns` 2.1.2（ANTLR 4.13.2 生成的语法），v2.0 与 v2.1 的 inspector、
object_validator 行为一致。
