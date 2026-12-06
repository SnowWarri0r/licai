from services import trade_handbook as hb

SAMPLE = """# 手册

## 心法

### 纪律

#### 不做计划外的交易
**情境**：盘中临时冒出交易冲动。  
**做法**：只做计划内的标的。  
**理由**：示例理由。  
**边界**：无。  
**强度**：铁律（反复强调）  
**来源**：2001-01-02 至 2003-04-05，5 篇，5 条；a1、a2  
**摘录**：
- 「示例摘录一」（2001-01-02）

#### 旧制度下的做法
- **情境**：示例情境。
- **做法**：示例做法。【时代性 2002】绑定旧规则。
- **强度**：经验（反复强调）
- **来源**：2002-03-04，3 篇
- **摘录**：

> 示例摘录二（2002-03-04，b1）

### 一次性观察
#### 当天盘面
**做法**：不收录。

## 买点

### 打板

#### 打板只打换手板
**情境**：连板股。  
**做法**：示例。  
**强度**：铁律（反复强调）  
**来源**：2001-01-01 至 2002-01-01，9 篇
"""


def test_parse_and_digest(tmp_path, monkeypatch):
    p = tmp_path / "hb.md"
    p.write_text(SAMPLE, encoding="utf-8")
    monkeypatch.setenv("LICAI_HANDBOOK", str(p))
    rs = hb.rules()
    assert [r["title"] for r in rs] == ["不做计划外的交易", "旧制度下的做法", "打板只打换手板"]
    a, b, _ = rs
    assert a["level"] == "铁律" and a["repeated"] and a["n_articles"] == 5 and a["span"] == "2001-2003"
    assert a["quotes"] == [{"text": "示例摘录一", "date": "2001-01-02"}]
    assert b["era"].startswith("2002") and b["quotes"][0]["text"] == "示例摘录二"
    # 复盘清单: 去掉时代性规则和只属于打板打法的规则
    assert [r["title"] for r in hb.review_digest()] == ["不做计划外的交易"]
    assert hb.lookup("不做计划外的交易")["chapter"] == "心法"
    assert hb.search("计划外")[0]["title"] == "不做计划外的交易"


def test_missing_file(tmp_path, monkeypatch):
    monkeypatch.setenv("LICAI_HANDBOOK", str(tmp_path / "none.md"))
    assert hb.rules() == [] and not hb.available() and hb.digest_text() == ""
