"""Puts what installer/kuraboshi-check found into plain words."""


def median(numbers):
    s = sorted(numbers)
    return s[len(s) // 2] if s else 0


def words(found, disks, events):
    """A list of (level, text). 'bad' is very likely the reason, 'warn' may be part of it."""
    out = []
    add = lambda level, text: out.append({"level": level, "text": text})
    label = {d["path"][5:]: f"{d['name']} ({d['model']}, serial {d['serial']})" for d in disks if d.get("path")}
    called = lambda n: label.get(n, n)

    hot = [e for e in events if "Shutting down safely" in e["text"] and e["at"] > found["at"] - 2 * 86400]
    if hot:
        ago = round((found["at"] - hot[0]["at"]) / 3600)
        add("bad" if ago < 6 else "warn", ("Less than an hour" if ago < 1 else "An hour" if ago == 1 else f"{ago} hours") + " ago the server turned itself off because of heat: " + hot[0]["text"] + " A copy that is running then stops.")
    if found.get("uptime", 1e9) < 3600 and not hot:
        add("warn", f"The server started only {max(2, round(found['uptime'] / 60))} minutes ago. If it restarted during your copy, that is why the copy stopped.")

    net = found.get("network")
    if net:
        if net["wifi"]:
            add("warn", "The server is on Wi-Fi. A cable is a lot faster and doesn't drop out.")
        elif net["speed"] and net["speed"] <= 100:
            add("bad", f"The server's network cable only runs at {net['speed']} Mbit, about {net['speed'] // 9} MB a second at most. That is nearly always the cable or the plug: try another cable (Cat 5e or better) and another port on the router.")
        if net["errors"] > 100 and net["errors"] > net["packets"] / 100000:
            add("warn", f"The network cable or port makes mistakes ({net['errors']} so far). Try another cable.")

    through = sorted({c["from"] for c in found.get("sharing", []) if c.get("tailscale")})
    if through:
        add("warn", f"{'A device has' if len(through) == 1 else f'{len(through)} devices have'} network drives open through Tailscale ({', '.join(through)}). That is slower, and only needed away from home. At home, quit Tailscale on that device and copy again.")

    for p in found.get("pools", []):
        if p["health"] not in ("ONLINE", None):
            add("bad", f"A pool isn't healthy ({p['health'].lower()}). It is slower until its drive is replaced. See Storage.")
        if p["busy"]:
            add("warn", "The storage is busy checking or rebuilding itself right now, so everything else is slower until that is done.")
        if (p["full"] or 0) >= 85:
            add("warn", f"A pool is {p['full']}% full. Above about 85% writing gets a lot slower.")
        for m in p["members"]:
            if m["errors"]:
                add("bad", f"{called(m['name'])} made mistakes that had to be corrected. Check its cable and power plug first, then think about replacing it.")

    by = found.get("complaints", {}).get("by", {})
    for name, count in sorted(by.items(), key=lambda x: -x[1]):
        if name.startswith("mpt"):
            if count >= 3:
                add("bad", f"The controller card had {count} problems talking to the drives. These cards stop answering when they get too hot, and a loose cable does the same. Check that air blows over the card, and press its plugs in firmly.")
        elif count >= 2:
            add("bad", f"{called(name)} stopped answering or made mistakes {count} times since the server started. That makes a copy hang. Check its power and data plugs first.")

    drives = found.get("drives", {})
    for pool in {d["pool"] for d in drives.values()}:
        mine = {n: d for n, d in drives.items() if d["pool"] == pool}
        speeds = [d["read"] for d in mine.values() if d.get("read")]
        for n, d in mine.items():
            if d.get("read") is None:
                add("bad", f"{called(n)} couldn't be read at all.")
            elif len(speeds) > 2 and d["read"] < min(median(speeds) * 0.6, 150):
                add("bad", f"{called(n)} is much slower than the others: {d['read']} MB a second, and they do about {median(speeds)}. One slow drive holds all of them back.")
            elif d["worst"] > 2000:
                add("warn", f"{called(n)} took {d['worst'] / 1000:.0f} seconds to answer once.")
        off = [n for n, d in mine.items() if d.get("cache") == "write through"]
        if off:
            add("warn", f"The write cache of {len(off)} drives is off and couldn't be turned on, so writing is slower.")

    names = {"kura": "The main storage", "kurafast": "The fast space"}
    for pool, speed in found.get("writes", {}).items():
        name = names.get(pool, "The pool " + pool)
        if speed is None:
            add("warn", f"{name} couldn't be tested for writing. It may be nearly full.")
        elif speed < 60:
            add("bad", f"{name} only writes {speed} MB a second. That is very slow.")
        else:
            add("ok", f"{name} writes {speed} MB a second.")
    if not any(o["level"] in ("bad", "warn") for o in out):
        add("ok", "The drives and the server's own network port look fine. If copies are still slow, the connection between your device and the server is the place to look.")
    return sorted(out, key=lambda o: ("bad", "warn", "ok").index(o["level"]))
