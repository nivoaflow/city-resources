"""Read the numbers on a public ("publish to web") Power BI report, the way the report page itself does.

Some hospitals post their emergency wait only in such a report. The page's link carries a public key (the r=...
part, base64 JSON {"k": key}); with it, the report's layout (modelsAndExploration) lists its card visuals, and each
card's own query, with that card's filters, returns the one number the card shows. No login and no private data:
exactly what any visitor's browser receives.
"""
from __future__ import annotations

import base64
import gzip
import json
import time
import urllib.request

HOSTS = ("wabi-canada-central-api.analysis.windows.net", "wabi-us-east2-api.analysis.windows.net",
         "wabi-us-north-central-api.analysis.windows.net", "wabi-west-us-api.analysis.windows.net")
UA = "Mozilla/5.0 (compatible; TorontoHelpDirectory/0.3; free community help directory)"
_layout = {}  # key -> (fetched, host, layout)


def key_of(view_url):
    r = view_url.split("r=", 1)[1].split("&", 1)[0]
    return json.loads(base64.b64decode(r + "=" * (-len(r) % 4)))["k"]


def _call(host, path, key, body=None):
    req = urllib.request.Request(f"https://{host}/public/reports/{path}", data=body and json.dumps(body).encode(),
                                 headers={"X-PowerBI-ResourceKey": key, "User-Agent": UA, "Accept": "application/json",
                                          "Accept-Encoding": "gzip", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        raw = r.read()
    return json.loads(gzip.decompress(raw) if raw[:2] == b"\x1f\x8b" else raw)


def layout(key):
    hit = _layout.get(key)
    if hit and time.time() - hit[0] < 6 * 3600:
        return hit[1], hit[2]
    last = None
    for host in HOSTS:
        try:
            d = _call(host, f"{key}/modelsAndExploration?preferReadOnlySession=true", key)
            _layout[key] = (time.time(), host, d)
            return host, d
        except Exception as e:  # noqa: BLE001  the report lives in one region; the others refuse it
            last = e
    raise last


def _with_filters(query, filters):
    """the card's query plus its own filters, with the filters' table names mapped onto the query's"""
    q = json.loads(json.dumps(query))
    alias = {f["Entity"]: f["Name"] for f in q["From"] if not f.get("Schema")}
    where = list(q.get("Where", []))
    for flt in filters:
        f = (flt or {}).get("filter")
        if not f:
            continue
        rename = {}
        for src in f.get("From", []):
            if src["Entity"] not in alias:
                name = f"x{len(q['From'])}"
                q["From"].append({"Name": name, "Entity": src["Entity"], "Type": 0})
                alias[src["Entity"]] = name
            rename[src["Name"]] = alias[src["Entity"]]
        text = json.dumps(f.get("Where", []))
        for old, new in rename.items():
            text = text.replace(f'"Source": "{old}"', f'"Source": "{new}"')
        where += json.loads(text)
    if where:
        q["Where"] = where
    q.pop("OrderBy", None)
    used = json.dumps([q.get("Select"), q.get("Where")])
    q["From"] = [f for f in q["From"] if not f.get("Schema") or f'"Source": "{f["Name"]}"' in used]  # report-only tables, used only to order
    return q


def table(view_url, entity, columns, limit=500):
    """rows of one table in the report's model, as the report's own table visuals ask for them:
    [{column: value}], with Power BI's compressed rows unpacked (R: repeat these columns from the row above,
    Ø: these columns are empty; text columns come as indexes into ValueDicts)"""
    key = key_of(view_url)
    host, d = layout(key)
    model, ex = d["models"][0], d["exploration"]
    q = {"Version": 2, "From": [{"Name": "t", "Entity": entity, "Type": 0}],
         "Select": [{"Column": {"Expression": {"SourceRef": {"Source": "t"}}, "Property": c}, "Name": f"t.{c}"} for c in columns]}
    body = {"version": "1.0.0", "queries": [{"Query": {"Commands": [{"SemanticQueryDataShapeCommand": {
        "Query": q, "Binding": {"Primary": {"Groupings": [{"Projections": list(range(len(columns)))}]},
                                "DataReduction": {"DataVolume": 3, "Primary": {"Window": {"Count": limit}}}, "Version": 1}}}]},
        "QueryId": "", "ApplicationContext": {"DatasetId": model["dbName"], "Sources": [{"ReportId": ex["report"]["objectId"]}]}}],
        "cancelQueries": [], "modelId": model["id"]}
    ds = _call(host, "querydata?synchronous=true", key, body)["results"][0]["result"]["data"]["dsr"]["DS"][0]
    dicts = ds.get("ValueDicts", {})
    schema, rows, prev = None, [], [None] * len(columns)
    for r in ds["PH"][0]["DM0"]:
        schema = r.get("S", schema)
        repeat, empty = r.get("R", 0), r.get("Ø", 0)
        vals, it = [], iter(r.get("C", []))
        for i in range(len(columns)):
            if repeat >> i & 1:
                vals.append(prev[i])
            elif empty >> i & 1:
                vals.append(None)
            else:
                v = next(it, None)
                dn = schema[i].get("DN") if schema else None
                vals.append(dicts[dn][v] if dn and isinstance(v, int) else v)
        prev = vals
        rows.append(dict(zip(columns, vals)))
    return rows


def measures(view_url, entity, names):
    """{measure: value} for measures of the report's model, with no filters (what a card with no filters shows)"""
    key = key_of(view_url)
    host, d = layout(key)
    model, ex = d["models"][0], d["exploration"]
    out = {}
    for name in names:
        q = {"Version": 2, "From": [{"Name": "m", "Entity": entity, "Type": 0}],
             "Select": [{"Measure": {"Expression": {"SourceRef": {"Source": "m"}}, "Property": name}, "Name": f"m.{name}"}]}
        body = {"version": "1.0.0", "queries": [{"Query": {"Commands": [{"SemanticQueryDataShapeCommand": {
            "Query": q, "Binding": {"Primary": {"Groupings": [{"Projections": [0]}]}, "Version": 1}}}]},
            "QueryId": "", "ApplicationContext": {"DatasetId": model["dbName"], "Sources": [{"ReportId": ex["report"]["objectId"]}]}}],
            "cancelQueries": [], "modelId": model["id"]}
        try:
            row = _call(host, "querydata?synchronous=true", key, body)["results"][0]["result"]["data"]["dsr"]["DS"][0]["PH"][0]["DM0"][0]
            out[name] = row.get("M0")
        except Exception:  # noqa: BLE001  no value now
            out[name] = None
    return out


def cards(view_url):
    """{card visual name: (shown value, [filter values])} for every card in the report"""
    key = key_of(view_url)
    host, d = layout(key)
    model = d["models"][0]
    ex = d["exploration"]
    out = {}
    for sec in ex["sections"]:
        for vc in sec["visualContainers"]:
            cfg = json.loads(vc["config"])
            sv = cfg.get("singleVisual") or {}
            if sv.get("visualType") not in ("card", "multiRowCard", "cardVisual") or not sv.get("prototypeQuery"):
                continue
            filters = json.loads(vc.get("filters") or "[]")
            q = _with_filters(sv["prototypeQuery"], filters)
            q.pop("OrderBy", None)
            body = {"version": "1.0.0", "queries": [{"Query": {"Commands": [{"SemanticQueryDataShapeCommand": {
                "Query": q, "Binding": {"Primary": {"Groupings": [{"Projections": [0]}]}, "Version": 1}}}]},
                "QueryId": "", "ApplicationContext": {"DatasetId": model["dbName"],
                                                      "Sources": [{"ReportId": ex["report"]["objectId"], "VisualId": cfg["name"]}]}}],
                "cancelQueries": [], "modelId": model["id"]}
            try:
                res = _call(host, "querydata?synchronous=true", key, body)
                ds = res["results"][0]["result"]["data"]["dsr"]["DS"][0]
                row = ds["PH"][0]["DM0"][0]
                val = row.get("M0", row.get("G0"))
            except Exception:  # noqa: BLE001  a card with no value now
                val = None
            lits = []
            for flt in filters:
                for cond in ((flt or {}).get("filter") or {}).get("Where", []):
                    t = json.dumps(cond)
                    neg = '"Not"' in t
                    for part in t.split('"Value": "')[1:]:
                        v = part.split('"', 1)[0].strip("'")
                        if v != "null":
                            lits.append(("not " if neg else "") + v)
            out[cfg["name"]] = (val, lits, sv.get("prototypeQuery", {}).get("Select", [{}])[0].get("Name"))
    return out
