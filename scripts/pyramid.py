#!/usr/bin/env python3
"""Measure demand overlap in one sample. Layer order always comes from the analyst."""
import argparse
import json
from fractions import Fraction
from html import escape
from itertools import combinations
from pathlib import Path
from string import Template

if __package__:
    from . import priority as core
else:
    import priority as core


def names(values, allow_empty=False):
    if not isinstance(values, list) or (not values and not allow_empty):
        raise ValueError("需求名称应为列表，只有组合明细中的要求可为空")
    if any(not isinstance(v, str) or not v.strip() or v.strip() != v for v in values):
        raise ValueError("需求名称应为非空文本，去掉首尾空格")
    if len(set(values)) != len(values):
        raise ValueError("同一需求不能重复列出")
    return values


def read_counts(data, items, n):
    if ("组合明细" in data) == ("单项人数" in data):
        raise ValueError("组合明细和单项人数须且只能提供一项")
    if "单项人数" in data:
        counts = data["单项人数"]
        core.fields(counts, items)
        for item in items:
            if core.number(counts[item], item, integer=True) > n:
                raise ValueError("单项人数不能超过样本量")
        return counts, None

    rows = data["组合明细"]
    if not isinstance(rows, list):
        raise ValueError("组合明细应为列表")
    groups = {}
    for row in rows:
        core.fields(row, ["要求", "人数"])
        key = frozenset(names(row["要求"], allow_empty=True))
        if not key.issubset(items) or key in groups:
            raise ValueError("只使用已列需求，相同组合请先合并")
        groups[key] = core.number(row["人数"], "人数", integer=True, positive=True)
    if sum(groups.values()) != n:
        raise ValueError("每人只计一组，含无要求者，合计须等于样本量")
    counts = {k: sum(x for group, x in groups.items() if k in group) for k in items}
    return counts, groups


def overlap(keys, counts, groups, n):
    """Return inclusive intersection and union bounds, never assume independence."""
    if groups is not None:
        both = sum(x for group, x in groups.items() if group.issuperset(keys))
        either = sum(x for group, x in groups.items() if not group.isdisjoint(keys))
        return [both, both], [either, either]
    values = [counts[k] for k in keys]
    total = sum(values)
    return [max(0, total-(len(keys)-1)*n), min(values)], [max(values), min(n, total)]


def percent(x, base):
    return core.pct(Fraction(x, base)) if base else None


def analyze(data):
    core.fields(data, ["口径", "样本量", "需求"],
                ["标题", "组合明细", "单项人数", "层级", "缺口", "建议"])
    n = core.number(data["样本量"], "样本量", integer=True, positive=True)
    items = names(data["需求"])
    counts, groups = read_counts(data, items, n)
    gaps = data.get("缺口", {})
    core.fields(gaps, [], items)
    single = {}
    for item in items:
        count = counts[item]
        single[item] = {"人数": count, "覆盖率%": percent(count, n)}
        if item in gaps:
            row = gaps[item]
            core.fields(row, ["未满足"], ["已行动"])
            unmet = core.number(row["未满足"], "未满足", integer=True)
            if unmet > count:
                raise ValueError("未满足人数不能超过该项要求人数")
            single[item].update({"未满足": unmet, "缺口率%": percent(unmet, count)})
            if "已行动" in row:
                acted = core.number(row["已行动"], "已行动", integer=True)
                if acted > unmet:
                    raise ValueError("已行动人数不能超过未满足人数")
                single[item].update({"已行动": acted, "缺口中行动率%": percent(acted, unmet)})

    all_items, any_item = overlap(items, counts, groups, n)
    pairs = []
    for keys in combinations(items, 2):
        both, either = overlap(keys, counts, groups, n)
        pairs.append({"需求": list(keys), "同时人数": both, "任一人数": either})

    tiers = data.get("层级", [])
    if "层级" in data and (not isinstance(tiers, list) or len(tiers) < 2):
        raise ValueError("层级至少两层，方向未知时请省略层级")
    levels, path = [], []
    for tier in tiers:
        core.fields(tier, ["本层", "依据"])
        keys = names(tier["本层"])
        if not set(keys).issubset(counts) or not set(keys).isdisjoint(path):
            raise ValueError("每项需求在一条路径上只能出现一次，且必须已列出")
        path.extend(keys)
        own, _ = overlap(keys, counts, groups, n)
        joint, _ = overlap(path, counts, groups, n)
        levels.append({"本层": keys, "依据": core.label(tier, "依据"), "本层同时人数": own,
                       "本层覆盖率%": [percent(x, n) for x in own],
                       "累计人数": joint, "累计覆盖率%": [percent(x, n) for x in joint]})
    out = {"标题": core.label(data, "标题") if "标题" in data else "需求金字塔",
           "口径": core.label(data, "口径"), "样本量": n,
           "计算依据": "同人组合明细" if groups is not None else "单项人数，仅知可能范围",
           "说明": "上下界相同表示人数已确定。层序来自输入，累计覆盖递减不能证明先后或销量。",
           "全部候选": {"同时人数": all_items, "任一人数": any_item},
           "单项": single, "两项": pairs, "自下而上": levels, "未分层": [k for k in items if k not in path]}
    if "建议" in data:
        keys = ["守住", "验证", "暂缓"]
        core.fields(data["建议"], keys)
        out["建议"] = {k: core.label(data["建议"], k) for k in keys}
    return out


def span(bounds):
    lo, hi = bounds
    return str(lo) if lo == hi else f"{lo}–{hi}"


def bar(name, limits, n, order=None):
    lo, hi = [percent(x, n) for x in limits]
    number = f"<small>{order:02}</small>" if order else ""
    rates = span([f"{x:g}" for x in (lo, hi)])
    return (f'<div class="level"><b>{number}{escape(name)}</b>'
            f'<div class="bar"><i style="width:{hi}%"></i><em style="width:{lo}%"></em></div>'
            f'<strong>{span(limits)} 人<small>{rates}%</small></strong></div>')


def render(out):
    def row(*cells):
        return "<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in cells) + "</tr>"

    levels = out["自下而上"]
    n = out["样本量"]

    def chart(key):
        return "".join(bar(" + ".join(t["本层"]), t[key], n, i)
                       for i, t in reversed(list(enumerate(levels, 1))))

    notes = "".join(f'<p><b>{escape(" + ".join(t["本层"]))}</b> {escape(t["依据"])}</p>' for t in levels)
    if levels and out["未分层"]:
        notes += "<p>另列未分层需求　" + escape("、".join(out["未分层"])) + "</p>"
    if notes:
        notes = "<details><summary>查看分层依据与待验证的问题</summary>" + notes + "</details>"
    singles = flat = ""
    for name, s in out["单项"].items():
        if not levels:
            flat += bar(name, [s["人数"]]*2, n)
        rate = s.get("缺口中行动率%")
        singles += row(name, s["人数"], f'{s["覆盖率%"]:.1f}%', s.get("未满足", "—"),
                       s.get("已行动", "—"), "—" if rate is None else f"{rate:.1f}%")
    pairs = "".join(row(" + ".join(p["需求"]), span(p["同时人数"]), span(p["任一人数"]))
                    for p in out["两项"])
    if len(out["单项"]) > 2:
        group = out["全部候选"]
        pairs += row("全部候选", span(group["同时人数"]), span(group["任一人数"]))
    advice = "".join(f'<div><h3>{k}</h3>{escape(v)}</div>' for k, v in out.get("建议", {}).items())
    template = Path(__file__).resolve().parents[1] / "assets" / "pyramid.html"
    return Template(template.read_text(encoding="utf-8")).substitute(
        title=escape(out["标题"]), scope=escape(out["口径"]), basis=out["计算依据"], n=out["样本量"],
        mode="tiered" if levels else "flat", joint=chart("累计人数"), own=chart("本层同时人数"), flat=flat,
        notes=notes, singles=singles, pairs=pairs, advice=advice, pair_hidden="" if pairs else "hidden")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="核算需求组合与每层覆盖，参见 assets/pyramid.json")
    parser.add_argument("file", type=Path)
    parser.add_argument("--html", action="store_true", help="输出可离线查看的需求图表")
    args = parser.parse_args()
    try:
        data = json.loads(args.file.read_text(encoding="utf-8-sig"), object_pairs_hook=core.object_once)
        result = analyze(data)
        print(render(result) if args.html else json.dumps(result, ensure_ascii=False, indent=2))
    except (OSError, ValueError, OverflowError) as error:
        parser.error(str(error))
