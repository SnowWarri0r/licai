"""cc_bridge 无 tap 模式: Claude Code 不加载预加载时, 工具调用取自 MCP, 正文与结束取自会话记录。"""
import queue
import threading
import time

from services.cc_bridge import convert, run as ccrun

P = convert.PREFIX


def _row(mid, block, stop="tool_use", usage=None):
    return {"type": "assistant", "message": {"id": mid, "stop_reason": stop, "content": [block],
                                             "usage": usage or {"input_tokens": 5, "output_tokens": 9}}}


def _text(mid, text, stop="tool_use"):
    return _row(mid, {"type": "text", "text": text}, stop)


def _use(mid, tid, name, stop="tool_use"):
    return _row(mid, {"type": "tool_use", "id": tid, "name": P + name, "input": {}}, stop)


def test_rows_before_results_keep_text_with_calls():
    # 2.1.341 的顺序: 正文与调用先写进会话记录, 工具结果后到
    tx = convert.TxState("m")
    tx.row(_text("m1", "先查一下"))
    tx.call("t1", "get_quote", {"code": "603009"})
    tx.row(_use("m1", "t1", "get_quote"))
    tx.call("t2", "get_trend", {})
    tx.row(_use("m1", "t2", "get_trend"))
    r = tx.take_calls()
    assert r["stop_reason"] == "tool_use"
    assert [b["type"] for b in r["content"]] == ["text", "tool_use", "tool_use"]
    assert [b["name"] for b in r["content"][1:]] == ["get_quote", "get_trend"]
    assert r["content"][1]["input"] == {"code": "603009"}
    assert r["usage"]["output_tokens"] == 9          # 同一条消息的用量只算一次
    tx.row(_text("m2", "结论如下", stop="end_turn"))
    f = tx.finish()
    assert f["stop_reason"] == "end_turn" and f["content"] == [{"type": "text", "text": "结论如下"}]


def test_rows_after_results_are_not_returned_twice():
    # 2.1.339 的顺序: 一条消息在它的工具结果回来以后才写进会话记录
    tx = convert.TxState("m")
    tx.call("t1", "get_quote", {})
    r = tx.take_calls()
    assert [b["id"] for b in r["content"]] == ["t1"]
    tx.row(_text("m1", "先查一下"))                   # 迟到的正文: 属于已交出的消息, 丢弃
    tx.row(_use("m1", "t1", "get_quote"))
    tx.call("t1", "get_quote", {})                   # 同一个调用不会再交一次
    assert not tx.has_calls
    tx.row(_text("m2", "答完了", stop="end_turn"))
    assert tx.finish()["content"] == [{"type": "text", "text": "答完了"}]


def test_own_web_search_kept_as_server_tool_use():
    tx = convert.TxState("m")
    tx.row(_row("m1", {"type": "tool_use", "id": "w1", "name": "WebSearch", "input": {"query": "x"}}))
    tx.row(_text("m2", "搜到了", stop="end_turn"))
    f = tx.finish()
    assert [b["type"] for b in f["content"]] == ["server_tool_use", "text"]
    assert f["content"][0]["name"] == "web_search"


def _fake_run():
    r = ccrun.Run.__new__(ccrun.Run)
    r.model, r.tapped, r.closed = "m", False, False
    r.events = queue.Queue()
    r.tx = convert.TxState("m")
    r.last_used = 0

    class P:
        def poll(self):
            return None
    r._proc = P()
    r.screen = lambda n=0: "esc to interrupt"
    return r


def test_reply_tx_collects_parallel_calls_then_finishes(monkeypatch):
    monkeypatch.setattr(ccrun, "CALL_SETTLE", 0.2)
    r = _fake_run()

    def feed():
        r.events.put(("call", {"id": "t1", "name": "get_quote", "input": {}}))
        time.sleep(0.05)
        r.events.put(("call", {"id": "t2", "name": "get_trend", "input": {}}))
    threading.Thread(target=feed).start()
    resp = r.reply(timeout=5)
    assert resp["stop_reason"] == "tool_use" and [b["id"] for b in resp["content"]] == ["t1", "t2"]

    r.events.put(("tx", _text("m2", "好了", stop="end_turn")))
    r.events.put(("turn_end", None))
    resp = r.reply(timeout=5)
    assert resp["stop_reason"] == "end_turn" and resp["content"][0]["text"] == "好了"


def test_reply_tx_ends_on_end_turn_without_turn_duration(monkeypatch):
    monkeypatch.setattr(ccrun, "END_SETTLE", 0.2)
    r = _fake_run()
    r.events.put(("tx", _text("m1", "直接回答", stop="end_turn")))
    resp = r.reply(timeout=5)
    assert resp["content"][0]["text"] == "直接回答"
    # 晚到的 turn_duration 在下一轮发消息前被清掉
    r.events.put(("turn_end", None))
    r.events.put(("exit", 0))
    r._drop_stale()
    assert r.events.get_nowait()[0] == "exit" and r.events.empty()
