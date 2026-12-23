import json
import sys

# usage: seed_accounts.py <in_state.json> <out_state.json> <mode: single|multi|none|expired>
src, dst, mode = sys.argv[1], sys.argv[2], sys.argv[3]
with open(src, "r", encoding="utf-8") as f:
    state = json.load(f)

def acc(idx, alias, status):
    return {
        "id": "acc_%04d" % idx,
        "platform": "douyin",
        "alias": alias,
        "status": status,
        "status_message": "扫码登录成功" if status == "valid" else "登录状态已过期",
        "last_checked": "2026-12-23T09:00:00Z",
        "created_at": "2026-12-23T09:00:00Z",
    }

if mode == "single":
    state["accounts"] = [acc(1, "主号", "valid")]
elif mode == "multi":
    state["accounts"] = [acc(1, "主号", "valid"), acc(2, "小号", "valid")]
elif mode == "expired":
    state["accounts"] = [acc(1, "主号", "expired")]
elif mode == "none":
    state["accounts"] = []
else:
    raise SystemExit("unknown mode " + mode)

with open(dst, "w", encoding="utf-8") as f:
    json.dump(state, f, ensure_ascii=False, indent=2)
print("seeded", mode, "accounts:", [(a["alias"], a["status"]) for a in state["accounts"]])
print("mix_tasks:", [(t["id"], t["status"]) for t in state.get("mix_tasks", [])])
print("publish_tasks:", [(t["id"], t["status"], t.get("schedule")) for t in state.get("publish_tasks", [])])