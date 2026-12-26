#!/usr/bin/env python3
"""Add the watch's hooks (claude-hooks.json) to a Claude Code settings file, or take them out again.

  python install_hooks.py             add them to ~/.claude/settings.json (every Claude Code session of this user)
  python install_hooks.py --check     show what would change; write nothing
  python install_hooks.py --remove    take them out again
  python install_hooks.py --settings PATH    use another settings file, e.g. a project's .claude/settings.local.json

Only hooks that post to the daemon's address are touched; every other setting and hook stays as it is. The
file as it was is kept next to it as <name>.before-liveview. Each hook makes Claude Code POST the event
(prompt text and tool input included) to the daemon on this computer; nothing leaves the machine.
"""
import argparse
import json
import os
import shutil
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def ours(hook, url):
    return isinstance(hook, dict) and hook.get("type") == "http" and hook.get("url") == url


def without(settings, url):
    """The settings with every hook that posts to `url` taken out (and nothing left behind empty)."""
    hooks = {}
    for event, groups in (settings.get("hooks") or {}).items():
        kept = []
        for group in groups if isinstance(groups, list) else []:
            rest = [h for h in group.get("hooks", []) if not ours(h, url)] if isinstance(group, dict) else None
            if rest is None or len(rest) == len(group.get("hooks", [])):
                kept.append(group)                              # not ours: untouched
            elif rest:
                kept.append({**group, "hooks": rest})
        if kept:
            hooks[event] = kept
    out = {k: v for k, v in settings.items() if k != "hooks"}
    if hooks:
        out["hooks"] = hooks
    return out


def with_ours(settings, template, url):
    out = without(settings, url)
    hooks = out.setdefault("hooks", {})
    for event, groups in template["hooks"].items():
        for group in groups:
            entry = {**group, "hooks": [{**h, "url": url} for h in group["hooks"]]}
            hooks.setdefault(event, []).append(entry)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--settings", default=os.path.join(os.path.expanduser("~"), ".claude", "settings.json"))
    ap.add_argument("--port", type=int, default=8765, help="the daemon's port (default 8765)")
    ap.add_argument("--remove", action="store_true", help="take the hooks out")
    ap.add_argument("--check", action="store_true", help="show what would change; write nothing")
    args = ap.parse_args()

    url = f"http://127.0.0.1:{args.port}/hook"
    with open(os.path.join(HERE, "claude-hooks.json"), encoding="utf-8") as f:
        template = json.load(f)
    try:
        with open(args.settings, encoding="utf-8-sig") as f:
            text = f.read()
        settings = json.loads(text) if text.strip() else {}
    except FileNotFoundError:
        text, settings = None, {}
    except ValueError as e:
        sys.exit(f"{args.settings} is not valid JSON ({e}); fix that first, nothing was changed.")
    if not isinstance(settings, dict):
        sys.exit(f"{args.settings} does not hold a JSON object; nothing was changed.")

    new = without(settings, url) if args.remove else with_ours(settings, template, url)
    had = sorted(e for e, groups in (settings.get("hooks") or {}).items()
                 if any(ours(h, url) for g in groups if isinstance(g, dict) for h in g.get("hooks", [])))
    other = sorted(e for e in (without(settings, url).get("hooks") or {}))
    print(f"settings file: {args.settings}" + ("" if text is not None else " (does not exist yet)"))
    print(f"watch hooks in it now: {', '.join(had) if had else 'none'}")
    print(f"other hooks in it (left alone): {', '.join(other) if other else 'none'}")
    if new == settings:
        print("nothing to change.")
        return
    events = ", ".join(template["hooks"])
    print("would remove the watch hooks." if args.remove and args.check else
          "removing the watch hooks." if args.remove else
          f"{'would add' if args.check else 'adding'} hooks that POST to {url} for: {events}")
    if args.check:
        return
    if text is not None:
        shutil.copyfile(args.settings, args.settings + ".before-liveview")
    else:
        os.makedirs(os.path.dirname(os.path.abspath(args.settings)), exist_ok=True)
    tmp = args.settings + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(new, f, indent=2, ensure_ascii=False)
        f.write("\n")
    os.replace(tmp, args.settings)
    print("done." + (f" The file as it was: {args.settings}.before-liveview" if text is not None else ""))
    print("Sessions that are already open may need a restart to pick the change up.")


if __name__ == "__main__":
    main()
