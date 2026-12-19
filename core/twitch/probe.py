"""Check what Twitch answers for drops, with the sign-in the app already has. Reads only.

    python -m core.twitch.probe [login]

Prints answer shapes, counts and error messages; never the sign-in itself.
"""
import json
import os
import sys

from core.twitch import client as tw


def shape(value, depth=0):
    """The answer's structure without its values: keys, types and list lengths."""
    if depth > 5:
        return "…"
    if isinstance(value, dict):
        return {k: shape(v, depth + 1) for k, v in list(value.items())[:25]}
    if isinstance(value, list):
        return [f"list of {len(value)}"] + ([shape(value[0], depth + 1)] if value else [])
    return type(value).__name__


def main():
    from core.service.twitch import TWITCH_ACCOUNTS_DIR
    files = sorted(f for f in os.listdir(TWITCH_ACCOUNTS_DIR) if f.endswith(".json")) if os.path.isdir(TWITCH_ACCOUNTS_DIR) else []
    wanted = (sys.argv[1].lower() + ".json") if len(sys.argv) > 1 else None
    files = [f for f in files if not wanted or f == wanted]
    if not files:
        print(f"No Twitch sign-in found in {TWITCH_ACCOUNTS_DIR}")
        return 1
    with open(os.path.join(TWITCH_ACCOUNTS_DIR, files[0]), encoding="utf-8") as handle:
        saved = json.load(handle)
    client = tw.TwitchClient(saved["access_token"], saved["device_id"], saved["user_id"], saved["login"])
    print(f"Account: {saved['login']} (id {saved['user_id']})")

    for name, text, variables in (("drops list", client._DASHBOARD, None), ("inventory", client._INVENTORY, None)):
        print(f"\n== {name}")
        try:
            answer = client._post_gql({"query": text, "variables": variables or {}})
        except Exception as exc:
            print(f"failed: {exc}")
            continue
        for error in answer.get("errors") or []:
            print(f"error: {error.get('message')} {json.dumps(error.get('path') or '')}")
        print(json.dumps(shape(answer.get("data")), indent=1)[:3000])
        if name == "drops list":
            campaigns = tw.dig(answer.get("data") or {}, "currentUser", "dropCampaigns") or []
            counts = {}
            for c in campaigns:
                counts[c.get("status")] = counts.get(c.get("status"), 0) + 1
            print(f"campaigns by status: {counts}")
            for c in campaigns[:8]:
                print(f"  - {c.get('status')}: {c.get('name')} ({tw.dig(c, 'game', 'displayName')})")

    print("\n== Where campaign details come from")
    try:
        games = client.drop_game_channels()
        print(f"games with a drops stream live: {len(games)}")
        game, channel = next(iter(games.items()), (None, None))
        if channel:
            answer = client._post_gql({"query": client._VIEWER_CAMPAIGNS, "variables": {"id": channel}})
            listed = tw.dig(answer.get("data") or {}, "channel", "viewerDropCampaigns")
            print(f"channel campaigns ({game}): " + ("null" if listed is None else
                  ", ".join(f"{c.get('name')} [{len(c.get('timeBasedDrops') or [])} drops]" for c in listed) or "none"))
            for error in answer.get("errors") or []:
                print(f"error: {error.get('message')}")
            short = (tw.dig(client.query(client._CHANNEL_CAMPAIGNS, {"id": channel}), "channelDropCampaignsProgress") or [])
            for c in short[:3]:
                for name, text, variables in (("user details", client._DETAILS, {"user": str(client.user_id), "id": c["id"]}),
                                              ("root details", client._ROOT_DETAILS, {"id": c["id"]})):
                    answer = client._post_gql({"query": text, "variables": variables})
                    raw = tw.dig(answer.get("data") or {}, "user", "dropCampaign") or tw.dig(answer.get("data") or {}, "dropCampaign")
                    print(f"  {c.get('name')}: {name} -> " + ("null" if not raw else f"{len(raw.get('timeBasedDrops') or [])} drops")
                          + "".join(f" (error: {e.get('message')})" for e in answer.get("errors") or []))
    except Exception as exc:
        print(f"failed: {exc}")

    print("\n== Through the app")
    try:
        try:
            ids = [str(f.get("id")) for f in client.follows() if f.get("id")]
        except Exception as exc:
            print(f"follows failed: {exc}")
            ids = []
        found = client.drop_campaigns(ids + list(client.drop_game_channels().values()), ["Rust"])
        for c in found[:60]:
            print(f"  - {c['name']} ({c['game']}): {len(c['drops'])} drops, connected={c['connected']}")
        print(f"drop_campaigns: {len(found)} campaigns; dashboard said {getattr(client, 'last_dashboard', {})}")
    except Exception as exc:
        print(f"drop_campaigns failed: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
