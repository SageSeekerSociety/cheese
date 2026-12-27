### 输出

只输出一个 JSON 对象，没有别的字：

{"create": [{"name": "<kebab-case>", "type": "<类型>", "description": "<一行>", "body": "<正文>",
             "sources": [{"kind": "block", "id": "<消息编号>", "quote": "<那条消息里的一句原话，≤ ⟦slot:quote_max⟧ 字>"}]}],
 "update": [{"entry_id": "<现有记忆的 id>", "description": "<改后的一行，不改就不写>", "body": "<改后的正文，不改就不写>",
             "sources": [{"kind": "block", "id": "<消息编号>", "quote": "<原话>"}, {"kind": "entry", "id": "<并进来的那条记忆的 id>"}]}],
 "delete": [{"entry_id": "<现有记忆的 id>", "merged_into": "<并进了哪一条的 id，没有就不写>"}],
 "summary": "<一两句话：提取、合并、改写、删掉了什么>"}

- 新建一条，`sources` 里至少一条成员消息，`quote` 原样摘自那条消息。
- 一次最多新建 ⟦slot:creates_max⟧ 条。
- `entry_id` 只写下面「现有记忆」里列出的 id。没列进 `update`、`delete` 的记忆原样保留。
- 没什么要改的，三个列表都给空的。
