"""Data for the Charts tab: the paper database shaped for many kinds of chart, so ways of showing it can be compared
on real numbers (static/charts.js draws them). Read only.

Everything is counted from verified and flagged examples alike (as the Defect x sensor page does), leaving out
detection claims judged unsupported. Sensors and defects are put in their groups from vocab/groups.yaml.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from itertools import combinations

from .groups import OTHER, Groups

PERIODS = [(1990, 2009, "≤2009"), (2010, 2014, "2010–14"), (2015, 2018, "2015–18"), (2019, 2021, "2019–21"),
           (2022, 2023, "2022–23"), (2024, 2026, "2024–26")]


def _period(year):
    for lo, hi, label in PERIODS:
        if year and lo <= year <= hi:
            return label
    return None


def build(con) -> dict:
    g = Groups.load()
    # one row per detection claim: the example's defect and paper, the sensor and its category, when, the result
    det = [dict(r) for r in con.execute(
        "SELECT e.id AS ex, e.paper_id AS paper, p.year, dt.name AS defect, st.name AS sensor, st.category AS cat, "
        "f.timing, f.result FROM facts f JOIN examples e ON e.id = f.example_id JOIN papers p ON p.id = e.paper_id "
        "JOIN terms dt ON dt.id = e.defect_id JOIN terms st ON st.id = f.sensor_id "
        "WHERE f.kind = 'detection' AND f.support != 'unsupported'")]
    for d in det:
        d["sg"] = g.of("sensor", d["sensor"], d["cat"])
        d["dg"] = g.of("defect", d["defect"])
    ex = [dict(r) for r in con.execute(
        "SELECT e.id, e.paper_id AS paper, p.year, dt.name AS defect, e.status FROM examples e "
        "JOIN papers p ON p.id = e.paper_id JOIN terms dt ON dt.id = e.defect_id")]
    for e in ex:
        e["dg"] = g.of("defect", e["defect"])
    sgroups = [x for x in g.order["sensor"] if x != OTHER and any(d["sg"] == x for d in det)]
    dgroups = [x for x in g.order["defect"] if x != OTHER and any(e["dg"] == x for e in ex)]

    defects = Counter(e["defect"] for e in ex)
    sensors = Counter(d["sensor"] for d in det)
    top_d = [n for n, _ in defects.most_common(12)]
    top_s = [n for n, _ in sensors.most_common(12)]

    # results per sensor (diverging: detected vs partial / missed)
    res = defaultdict(Counter)
    for d in det:
        res[d["sensor"]][d["result"]] += 1
    results = [{"sensor": s, "detected": res[s]["detected"], "partial": res[s]["partial"], "missed": res[s]["missed"]}
               for s in top_s]

    # when each sensor group detects (dumbbell: in situ vs after the build)
    when = defaultdict(Counter)
    for d in det:
        when[d["sg"]][d["timing"]] += 1
    timing = [{"group": s, "in_situ": when[s]["in_situ"], "between_layers": when[s]["between_layers"],
               "post_print": when[s]["post_print"]} for s in sgroups]

    # the evidence-and-gap map: defect group x sensor group, distinct examples, and how many of them in situ
    cell, cell_in = defaultdict(set), defaultdict(set)
    for d in det:
        cell[(d["dg"], d["sg"])].add(d["ex"])
        if d["timing"] in ("in_situ", "between_layers"):
            cell_in[(d["dg"], d["sg"])].add(d["ex"])
    gap = {"rows": dgroups, "cols": sgroups, "cells": [[a, b, len(v), len(cell_in[(a, b)])] for (a, b), v in cell.items()
                                                      if a in dgroups and b in sgroups]}

    # UpSet: which sensor groups a paper uses together
    per_paper = defaultdict(set)
    for d in det:
        if d["sg"] in sgroups:
            per_paper[d["paper"]].add(d["sg"])
    combos = Counter(tuple(sorted(s, key=sgroups.index)) for s in per_paper.values())
    upset = {"sets": sgroups, "set_sizes": [sum(1 for s in per_paper.values() if x in s) for x in sgroups],
             "combos": [[list(k), n] for k, n in combos.most_common(16)], "papers": len(per_paper)}

    # beeswarm: reported accuracy of proposed methods, by the sensor group of the detection it belongs to
    acc = [dict(r) for r in con.execute(
        "SELECT ar.accuracy, ar.method, p.title, st.name AS sensor, st.category AS cat FROM accuracy_results ar "
        "JOIN papers p ON p.id = ar.paper_id JOIN examples e ON e.paper_id = ar.paper_id "
        "JOIN facts f ON f.example_id = e.id AND f.fact_key = ar.fact_key JOIN terms st ON st.id = f.sensor_id "
        "WHERE ar.accuracy IS NOT NULL AND ar.role != 'baseline or comparison'")]
    accuracy = [{"v": a["accuracy"], "group": g.of("sensor", a["sensor"], a["cat"]), "method": (a["method"] or "")[:80],
                 "title": a["title"][:90]} for a in acc]

    # over time: detections per year by sensor group (stream / small multiples), and defects' rank by period (bump)
    yr = defaultdict(Counter)
    for d in det:
        if d["year"] and 2000 <= d["year"] <= 2026:
            yr[d["year"]][d["sg"]] += 1
    years = sorted(yr)
    stream = {"years": years, "groups": sgroups, "values": [[yr[y][s] for s in sgroups] for y in years]}
    by_period = defaultdict(Counter)
    for e in ex:
        p = _period(e["year"])
        if p:
            by_period[p][e["defect"]] += 1
    periods = [label for _, _, label in PERIODS if by_period[label]]
    top8 = [n for n, _ in defects.most_common(8)]
    rank_in = {p: {d: i + 1 for i, (d, _) in enumerate(sorted(by_period[p].items(), key=lambda kv: (-kv[1], kv[0])))}
               for p in periods}                    # ties broken by name, so no two defects share a rank
    bump = {"periods": periods, "defects": top8, "counts": [[by_period[p][d] for p in periods] for d in top8],
            "ranks": [[rank_in[p].get(d) if by_period[p][d] else None for p in periods] for d in top8]}

    # part to whole: defect groups -> defects (treemap / sunburst), examples verified or not (waffle), timing split
    tree = defaultdict(Counter)
    for e in ex:
        tree[e["dg"]][e["defect"]] += 1
    hierarchy = {"name": "Defect examples", "children": [{"name": grp, "children": [{"name": n, "value": v} for n, v in tree[grp].most_common()]}
                                                         for grp in dgroups + ([OTHER] if tree.get(OTHER) else [])]}
    status = Counter(e["status"] for e in ex)
    split = Counter(d["timing"] for d in det)

    # flow: sensor group -> when -> result (alluvial / Sankey); defects -> what they result in (Sankey)
    flow = Counter((d["sg"], d["timing"], d["result"]) for d in det if d["sg"] in sgroups)
    cons = [dict(r) for r in con.execute("SELECT defect, grp FROM consequence_items WHERE status = 'verified'")]
    top_cd = [n for n, _ in Counter(c["defect"] for c in cons).most_common(7)]
    top_cg = [n for n, _ in Counter(c["grp"] for c in cons if c["defect"] in top_cd).most_common(8)]
    conseq = Counter((c["defect"], c["grp"]) for c in cons if c["defect"] in top_cd and c["grp"] in top_cg)

    # the cause web in one picture: process parameter -> defect (from the extracted causes) -> what the defect
    # results in (from the consequence reading); the two halves come from separate readings of the papers
    pd_ = Counter()
    for r in con.execute(
            "SELECT DISTINCT cl.fact_id, cl.src, dt.name FROM cause_links cl JOIN examples e ON e.id = cl.example_id "
            "JOIN terms dt ON dt.id = e.defect_id WHERE cl.src_type = 'process parameter'"):
        pd_[(r[1], r[2])] += 1
    per_param, per_defect = Counter(), Counter()
    for (a, b), n in pd_.items():
        per_param[a] += n
    top_p = [n for n, _ in per_param.most_common(7)]
    for (a, b), n in pd_.items():
        if a in top_p:
            per_defect[b] += n
    top_pd = [n for n, _ in per_defect.most_common(6)]
    cons_all = Counter((c["defect"], c["grp"]) for c in cons)
    top_g = [n for n, _ in Counter(c["grp"] for c in cons if c["defect"] in top_pd).most_common(7)]
    chain = {"param_defect": [[a, b, n] for (a, b), n in pd_.items() if a in top_p and b in top_pd],
             "defect_conseq": [[a, b, n] for (a, b), n in cons_all.items() if a in top_pd and b in top_g]}

    # networks: defects seen in the same paper (co-occurrence), and sensor -> defect links with their groups
    papers_d = defaultdict(set)
    for e in ex:
        papers_d[e["paper"]].add(e["defect"])
    net_nodes = [n for n, _ in defects.most_common(26)]
    co = Counter()
    for ds in papers_d.values():
        for a, b in combinations(sorted(d for d in ds if d in net_nodes), 2):
            co[(a, b)] += 1
    dgroup_of = {n: g.of("defect", n) for n in net_nodes}
    pairs = Counter((d["sensor"], d["defect"]) for d in det if d["sensor"] in top_s and d["defect"] in top_d)
    # defect group x defect group (chord): papers in which both groups appear
    co_g = Counter()
    for ds in papers_d.values():
        gs = sorted({g.of("defect", d) for d in ds} - {OTHER}, key=lambda x: dgroups.index(x) if x in dgroups else 99)
        for a in gs:
            co_g[(a, a)] += 1
        for a, b in combinations(gs, 2):
            co_g[(a, b)] += 1

    return {
        "totals": {"examples": len(ex), "detections": len(det), "papers": len({e["paper"] for e in ex})},
        "defects": [{"name": n, "n": v, "group": g.of("defect", n)} for n, v in defects.most_common(12)],
        "sensors": [{"name": n, "n": v} for n, v in sensors.most_common(12)],
        "results": results, "timing": timing, "gap": gap, "upset": upset, "accuracy": accuracy,
        "stream": stream, "bump": bump, "hierarchy": hierarchy,
        "status": {"verified": status["verified"], "flagged": status["flagged"]},
        "split": {k: split[k] for k in ("in_situ", "between_layers", "post_print")},
        "flow": [[a, b, c, n] for (a, b, c), n in flow.items()],
        "conseq": [[a, b, n] for (a, b), n in conseq.items()], "chain": chain,
        "network": {"nodes": [{"name": n, "n": defects[n], "group": dgroup_of[n]} for n in net_nodes],
                    "links": [[a, b, n] for (a, b), n in co.items() if n >= 2],
                    "groups": [x for x, _ in Counter(dgroup_of[n] for n in net_nodes if dgroup_of[n] != OTHER).most_common(3)]},
        "pairs": {"sensors": [{"name": s, "group": g.of("sensor", s, next((d["cat"] for d in det if d["sensor"] == s), None))} for s in top_s],
                  "defects": [{"name": d, "group": g.of("defect", d)} for d in top_d],
                  "links": [[s, d, n] for (s, d), n in pairs.items()]},
        "chord": {"groups": dgroups, "matrix": [[co_g[(a, b)] if (a, b) in co_g else co_g[(b, a)] for b in dgroups] for a in dgroups]},
    }
