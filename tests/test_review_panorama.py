from services import review_panorama as rp


def test_env_label():
    up = [100 + i * 0.5 for i in range(80)]
    assert rp.env_label(up)[0] == "强势"
    assert rp.env_label(list(reversed(up)))[0] == "弱势"
    assert rp.env_label([100.0] * 80)[0] == "震荡"
    assert rp.env_label([100.0] * 10)[0] == ""


def test_mood_label_thresholds():
    assert rp.mood_label(3.5, 5) == "情绪高潮"
    assert rp.mood_label(3.5, 2) == "回暖/进攻"
    assert rp.mood_label(0, 2) == "分歧/震荡"
    assert rp.mood_label(-2, 2) == "退潮/亏钱效应"
    assert rp.mood_label(None, 2) == ""


def test_lane_caps_first_match_and_wildcard():
    rules = [{"env": "弱势", "mood": "*", "aggr": 0, "dip": 10, "swing": 10},
             {"env": "*", "mood": "退潮/亏钱效应", "aggr": 5, "dip": 20, "swing": None}]
    assert rp.lane_caps(rules, "弱势", "退潮/亏钱效应")["rule"] == 1
    c = rp.lane_caps(rules, "震荡", "退潮/亏钱效应")
    assert c["rule"] == 2 and c["aggr"] == 5 and c["swing"] is None
    assert rp.lane_caps(rules, "强势", "情绪高潮")["rule"] is None
    assert rp.lane_caps([], "强势", "情绪高潮")["aggr"] is None


def _auto():
    return {"env": {"label": "震荡", "facts": []}, "mood": {"label": "分歧/震荡", "facts": []},
            "theme": {"label": ["甲题材"], "facts": []},
            "stocks": [
                {"code": "100001", "name": "示例一", "sources": ["连板", "成交额前100"], "theme": "甲题材、乙概念",
                 "industry": "", "lb": 3, "jj": "3天3板", "decile": None, "leiqu": ""},
                {"code": "100002", "name": "示例二", "sources": ["首板"], "theme": "丙题材", "industry": "",
                 "lb": 1, "jj": "1天1板", "decile": None, "leiqu": "雷区"},
                {"code": "100003", "name": "示例三", "sources": ["成交额前100"], "theme": "丁题材", "industry": "",
                 "lb": 0, "jj": "", "decile": 9, "leiqu": ""},
            ]}


def test_assemble_paths_and_user_overrides():
    saved = {"steps": {"mood": {"label": "退潮/亏钱效应"}},
             "picks": {"100001": {"lane": "aggr"}, "100003": {"lane": "swing"}}}
    rules = [{"env": "*", "mood": "退潮/亏钱效应", "aggr": 0, "dip": 20, "swing": 30}]
    plans = [{"code": "100003"}]
    d = rp.assemble("2001-01-02", _auto(), saved, rules, plans, [])
    s = d["stocks"]
    assert s["100001"]["path"] == ["连板", "主线内", "激进", "未建计划"]
    assert s["100002"]["path"] == ["首板", "雷区标记"]
    assert s["100003"]["path"] == ["成交额前100", "非主线", "波段", "已建计划"]
    # 用户改写的情绪参与查表
    assert d["mood"] == "退潮/亏钱效应" and d["caps"]["rule"] == 1 and d["caps"]["swing"] == 30
    st = {x["key"]: x for x in d["steps"]}
    assert st["mood"]["status"] == "已改写" and st["env"]["status"] == "待确认"
    # 每条流向的只数与节点一致
    links = {(l["from"], l["to"]): l["count"] for l in d["links"]}
    assert links[("范围:连板", "扫描:主线内")] == 1 and links[("选择:波段", "计划:已建计划")] == 1


def test_only_mainline_reaches_selection():
    d = rp.assemble("2001-01-02", _auto(), {}, [], [], [])
    s = d["stocks"]
    assert s["100001"]["path"] == ["连板", "主线内", "待选"]
    assert s["100003"]["path"] == ["成交额前100", "非主线"]
    assert {n["name"] for n in d["nodes"] if n["col"] == "选择"} == {"待选"}
