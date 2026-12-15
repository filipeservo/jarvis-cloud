"""Cloud copy of ~/jarvis/jarvis/dynamicisland.py: runs on GitHub Actions every 10 minutes, so the iPhone keeps
getting store numbers and order alerts while the Mac is off.

- Live Activity (Dynamic Island) at fixed Amsterdam times, at most once per time slot
- a push per new approved order (rebills and upsells count in the totals, no push of their own)
- the Reign numbers for the home screen widget (reign.json in the widget gist)
Python standard library only. This repository is public: the script prints nothing but short status codes, and all
keys and state live in Actions secrets and secret gists, never in this repository.
"""
import datetime as dt, json, os, sys, time, urllib.error, urllib.parse, urllib.request
from zoneinfo import ZoneInfo

NY, AMS = ZoneInfo("America/New_York"), ZoneInfo("Europe/Amsterdam")
SLOTS = ["08:00", "10:30", "13:00", "16:10", "18:30", "21:00", "23:00"]
SLOT_LATE_MIN = 60                     # GitHub can start a scheduled run late; after this a slot is skipped
CAP_ACTIVITY, CAP_NOTIF = 240, 480     # free plan: 250 / 500 a month
BACKUP_AFTER_S = 30 * 60               # the Mac takes over when the cloud has been silent this long
MAX_SINGLE = 5                         # more new orders at once: one summary push
SLUG, CYAN, NAVY = "reign-vandaag", "#22D3EE", "#050A18"
ENV = os.environ
status = []                            # the only output: short codes, no data


def http(method, url, body=None, headers=None, timeout=25):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(url, data=data, method=method, headers={"User-Agent": "jarvis-cloud", **(headers or {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
            return r.status, json.loads(raw) if raw else {}
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except ValueError:
            return e.code, {}


# ---------------- Reign ----------------
def reign(path, params):
    q = urllib.parse.urlencode(params)
    code, d = http("GET", f"https://api.reign.com/v1{path}?{q}", headers={"Authorization": "Bearer " + ENV["REIGN_API_KEY"]})
    if code != 200:
        raise RuntimeError(f"reign {code}")
    return d


def amt(x):
    return ((x or {}).get("amount") or 0) / 100 if isinstance(x, dict) else float(x or 0) / 100


def ts(s):
    return dt.datetime.fromisoformat(s.replace("Z", "+00:00"))


def numbers():
    """Today in New York time, like the Reign dashboard and the menu bar."""
    day = dt.datetime.now(NY).date()
    q = {"storeIds": ENV["REIGN_STORE_IDS"], "from": day.isoformat(), "to": day.isoformat()}
    sa, ap = reign("/dashboard/sales", q), reign("/dashboard/approval", q)
    rows, token = [], None
    for _ in range(10):
        p = {"storeIds": ENV["REIGN_STORE_IDS"], "from": (day - dt.timedelta(days=1)).isoformat(),
             "to": day.isoformat(), "pageSize": 500}
        if token:
            p["pageToken"] = token
        d = reign("/orders", p)
        rows += d.get("data", [])
        token = d.get("nextPageToken")
        if not token:
            break
    rows = sorted((o for o in rows if not o.get("isUpsell")), key=lambda o: o["createdAt"])  # paid orders only
    today = [o for o in rows if ts(o["createdAt"]).astimezone(NY).date() == day]
    seen_any = (ap.get("approvedCount") or 0) + (ap.get("declinedCount") or 0)
    return {"revenue": amt(sa.get("total")), "orders": len(today), "rows": rows, "last_week": last_week(day),
            "approval": round(100 * (ap.get("approvalRate") or 0)) if seen_any else None}


def last_week(day):
    """Revenue on the same day last week up to the same time (sum of paid orders, which matches the dashboard)."""
    try:
        d = day - dt.timedelta(days=7)
        cutoff = dt.datetime.now(dt.timezone.utc) - dt.timedelta(days=7)
        rows = reign("/orders", {"storeIds": ENV["REIGN_STORE_IDS"], "from": d.isoformat(), "to": d.isoformat(),
                                 "pageSize": 500}).get("data", [])
        return round(sum(amt(o["total"]) for o in rows if ts(o["createdAt"]) <= cutoff), 2) or None
    except Exception:
        return None


def product(oid):
    """'3× DryGuard™' for the most ordered item, or empty."""
    try:
        d = reign(f"/orders/{oid}", {})
        d = d.get("data", d)
        qty = {}
        for i in d.get("lineItems") or d.get("items") or []:
            if i.get("name"):
                qty[i["name"]] = qty.get(i["name"], 0) + (i.get("quantity") or 1)
        if qty:
            n = max(qty, key=qty.get)
            return f"{qty[n]}× {n.split()[0]}"
    except Exception:
        pass
    return ""


def money(x, dec=False):
    s = f"{x:,.2f}" if dec else f"{x:,.0f}"
    return "$" + s.replace(",", "X").replace(".", ",").replace("X", ".")


# ---------------- PushWard ----------------
def pw(method, path, body=None, extra=None):
    h = {"Authorization": "Bearer " + ENV["PUSHWARD_KEY"], "Content-Type": "application/json"}
    h.update(extra or {})
    return http(method, "https://api.pushward.app" + path, body, h)


def usage():
    code, me = pw("GET", "/auth/me")
    if code != 200:
        raise RuntimeError(f"pushward {code}")
    return me.get("live_activity_updates_used") or 0, me.get("notifications_used") or 0


def push_activity(n):
    now = dt.datetime.now(AMS)
    info = [now.strftime("%H:%M")]
    if n["approval"] is not None:
        info.append(f"{n['approval']}% approval")
    body = {"state": "ongoing", "stale_ttl": 8 * 3600 if 6 <= now.hour < 22 else int(3.5 * 3600), "dismissal_ttl": 0,
            "content": {"template": "board", "icon": "bolt.fill", "accent_color": CYAN, "background_color": NAVY,
                        "state": " · ".join(info), "compact_trailing_label": None, "subtitle": None,
                        "tiles": [{"label": "Omzet", "value": money(n["revenue"])},
                                  {"label": "Orders", "value": str(n["orders"])}]}}
    mp = {"Content-Type": "application/merge-patch+json"}
    code, _ = pw("PATCH", f"/activities/{SLUG}", body, mp)
    if code == 404:
        pw("POST", "/activities", {"slug": SLUG, "name": "Reign vandaag", "priority": 5, "dismissal_ttl": 0})
        code, _ = pw("PATCH", f"/activities/{SLUG}", body, mp)
    status.append(f"activity:{code}")
    return code


def notify(title, text, key):
    code, _ = pw("POST", "/notifications", {"title": title, "body": text, "thread_id": "reign-orders",
                                            "source": "reign", "source_display_name": "Reign"},
                 {"Idempotency-Key": key})
    status.append(f"notif:{code}")
    return code


# ---------------- gists (state + widget) ----------------
def gist(method, gid, files=None):
    h = {"Authorization": "Bearer " + ENV["GIST_TOKEN"], "Accept": "application/vnd.github+json",
         "Content-Type": "application/json"}
    body = None if files is None else {"files": {k: {"content": json.dumps(v)} for k, v in files.items()}}
    code, d = http(method, f"https://api.github.com/gists/{gid}", body, h)
    if code != 200:
        raise RuntimeError(f"gist {code}")
    return d


def load_state():
    f = gist("GET", ENV["STATE_GIST"])["files"].get("state.json") or {}
    return json.loads(f.get("content") or "{}")


def due_slot(state):
    """The latest slot that has passed (at most SLOT_LATE_MIN ago) and has not been sent yet."""
    now = dt.datetime.now(AMS)
    for s in reversed(SLOTS):
        h, m = map(int, s.split(":"))
        at = now.replace(hour=h, minute=m, second=0, microsecond=0)
        if at <= now < at + dt.timedelta(minutes=SLOT_LATE_MIN):
            key = at.strftime("%Y-%m-%d %H:%M")
            return key if state.get("last_slot", "") < key else None
    return None


def check_orders(n, state, notif_used):
    new_ones = [o for o in n["rows"] if o.get("billingType") == "Direct Sale"]
    seen = state.get("seen")
    if seen is None:                   # first run: remember, do not report old orders
        state["seen"] = [o["id"] for o in new_ones]
        return
    new = [o for o in new_ones if o["id"] not in seen]
    if not new:
        return
    today = f"vandaag {money(n['revenue'])} ({n['orders']} order{'' if n['orders'] == 1 else 's'})"
    if len(new) > MAX_SINGLE:
        jobs = [(new, f"{len(new)} nieuwe orders 💰", f"Samen {money(sum(amt(o['total']) for o in new), True)} · {today}")]
    else:
        jobs = [([o], "Nieuwe order 💰", " · ".join(x for x in (money(amt(o["total"]), True), product(o["id"]), today) if x))
                for o in new]
    for group, title, text in jobs:
        if notif_used >= CAP_NOTIF:
            status.append("notif:cap")
        else:
            code = notify(title, text, "order-" + group[-1]["id"])
            notif_used += 1
            if code >= 300 and code != 429:
                return                 # try again next run
        seen += [o["id"] for o in group]
    state["seen"] = seen[-2000:]


def main():
    mode = sys.argv[1] if len(sys.argv) > 1 else "run"   # run (cloud) | backup (Mac) | check (read only)
    try:
        if mode == "backup" and time.time() - load_state().get("cloud_at", 0) < BACKUP_AFTER_S:
            print("skip: cloud is running")
            return
        n = numbers()
        status.append("reign:ok")
        act_used, notif_used = usage()
        status.append("pushward:ok")
        state = load_state()
        if mode == "run":
            state["cloud_at"] = int(time.time())
        before = json.dumps(state, sort_keys=True)
        if mode in ("run", "backup"):
            check_orders(n, state, notif_used)
            slot = due_slot(state)
            if slot:
                if act_used >= CAP_ACTIVITY:
                    status.append("activity:cap")
                elif push_activity(n) < 300:
                    state["last_slot"] = slot
        if json.dumps(state, sort_keys=True) != before:
            gist("PATCH", ENV["STATE_GIST"], {"state.json": state})
        gist("PATCH", ENV["WIDGET_GIST"], {"reign.json": {k: n[k] for k in ("revenue", "orders", "approval", "last_week")}
                                           | {"at": int(time.time())}})
        status.append("widget:ok")
    except Exception as e:
        status.append("error:" + (str(e)[:20] if isinstance(e, RuntimeError) else type(e).__name__))
        print(" ".join(status))
        sys.exit(1)
    print(" ".join(status))


if __name__ == "__main__":
    main()
