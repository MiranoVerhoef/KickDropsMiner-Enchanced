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


def raw(client, name, variables):
    """Twitch's whole answer for one operation, errors included."""
    return client._post_gql(client._gql_body(name, variables))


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

    for name, variables in (("ViewerDropsDashboard", {"fetchRewardCampaigns": False}),
                            ("Inventory", {"fetchRewardCampaigns": False})):
        print(f"\n== {name}")
        try:
            answer = raw(client, name, variables)
        except Exception as exc:
            print(f"failed: {exc}")
            continue
        if isinstance(answer, dict):
            for error in answer.get("errors") or []:
                print(f"error: {error.get('message')} {json.dumps(error.get('path') or '')}")
            print(json.dumps(shape(answer.get("data")), indent=1)[:3000])
            if name == "ViewerDropsDashboard":
                campaigns = tw.dig(answer.get("data") or {}, "currentUser", "dropCampaigns") or []
                counts = {}
                for c in campaigns:
                    counts[c.get("status")] = counts.get(c.get("status"), 0) + 1
                print(f"campaigns by status: {counts}")
                for c in campaigns[:8]:
                    print(f"  - {c.get('status')}: {c.get('name')} ({tw.dig(c, 'game', 'displayName')})")
                first = next((c for c in campaigns if str(c.get("status")).upper() == "ACTIVE"), None)
                if first:
                    print(f"\n== DropCampaignDetails for {first.get('name')}")
                    detail = raw(client, "DropCampaignDetails", {"dropID": first["id"], "channelLogin": str(client.user_id)})
                    if isinstance(detail, dict):
                        for error in detail.get("errors") or []:
                            print(f"error: {error.get('message')}")
                        print(json.dumps(shape(detail.get("data")), indent=1)[:3000])
        else:
            print(f"unexpected answer: {type(answer).__name__}")

    print("\n== Through the app")
    try:
        found = client.drop_campaigns()
        print(f"drop_campaigns: {len(found)} campaigns; dashboard said {getattr(client, 'last_dashboard', {})}")
    except Exception as exc:
        print(f"drop_campaigns failed: {exc}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
