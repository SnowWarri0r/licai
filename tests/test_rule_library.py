import json
import sqlite3

import pytest

from services import rule_library as rl


@pytest.fixture()
def lib(tmp_path, monkeypatch):
    rules = [
        {"id": "a1", "system": "aggressive", "kind": "卖出", "title": "炸板当天先降仓位",
         "text": "持有的连板股盘中炸板, 先降一半仓位再看回封。", "confidence": "high", "tags": ["炸板", "仓位"]},
        {"id": "b1", "system": "band", "kind": "买入", "title": "回踩均线的波段买点",
         "text": "上升趋势中回踩 20 日线不破可分批买入。", "confidence": "medium", "tags": ["均线"]},
    ]
    themes = {"cards": [{"category": "情绪周期", "title": "冰点次日修复的前提", "content": "冰点后次日修复要看抛压是否出清。",
                         "is_hard_rule": True, "hypothesis": "存量市场", "falsify_cond": "量化循环杀跌"}]}
    (tmp_path / "rules.json").write_text(json.dumps(rules, ensure_ascii=False), encoding="utf-8")
    (tmp_path / "themes.json").write_text(json.dumps(themes, ensure_ascii=False), encoding="utf-8")
    con = sqlite3.connect(tmp_path / "notes.sqlite")
    con.execute("CREATE TABLE kb_note (doc_id TEXT PRIMARY KEY, source TEXT, date TEXT, year TEXT, title TEXT, body TEXT)")
    con.execute("CREATE VIRTUAL TABLE kb_note_fts USING fts5(doc_id UNINDEXED, date UNINDEXED, year UNINDEXED, title, "
                "para_no UNINDEXED, text, tokenize='trigram')")
    notes = [("n1", "2023-03-17", "复盘一", "今天传媒股一字定方向, 板块批量拉板。"),
             ("n2", "2025-06-02", "复盘二", "量化砸盘, 冰点之后没有修复。")]
    for doc_id, date, title, body in notes:
        con.execute("INSERT INTO kb_note VALUES (?, 'x', ?, ?, ?, ?)", (doc_id, date, date[:4], title, body))
        con.execute("INSERT INTO kb_note_fts VALUES (?, ?, ?, ?, 0, ?)", (doc_id, date, date[:4], title, body))
    con.commit()
    con.close()
    monkeypatch.setenv("LICAI_RULE_LIBRARY", str(tmp_path))
    return tmp_path


def test_missing_dir_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("LICAI_RULE_LIBRARY", str(tmp_path / "none"))
    assert not rl.available()
    assert rl.search("炸板") == []
    assert rl.search_notes("一字定方向") == []


def test_rules_and_cards_loaded(lib):
    assert rl.stats() == {"rules": {"aggressive": 1, "band": 1, "theme": 1}, "notes": 2}


def test_search_ranks_title_hits_and_filters_system(lib):
    hits = rl.search("炸板 仓位")
    assert hits[0]["id"] == "a1" and hits[0]["system"] == "打板"
    assert [h["id"] for h in rl.search("买点", system="波段")] == ["b1"]
    assert rl.search("买点", system="打板") == []


def test_card_fields_exposed(lib):
    card = rl.search("冰点修复")[0]
    assert card["system"] == "主题卡片" and card["hard"] is True
    assert card["premise"] == "存量市场" and card["invalid_when"] == "量化循环杀跌"


def test_search_notes_fts_short_terms_and_dates(lib):
    assert [n["doc_id"] for n in rl.search_notes("一字定方向")] == ["n1"]
    assert "【一字定方向】" in rl.search_notes("一字定方向")[0]["excerpt"]
    assert [n["doc_id"] for n in rl.search_notes("量化 冰点")] == ["n2"]
    assert rl.search_notes("量化", until="2024-12-31") == []


def test_read_note(lib):
    assert rl.read_note("n2")["title"] == "复盘二"
    assert rl.read_note("nope") is None
