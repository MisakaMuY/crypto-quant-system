"""手动查询或有期限领取转达；完成后须显式确认，不会自动创建定时任务。"""

import argparse
import sys

from relay import auto
from relay.claims import ClaimError, ClaimStore
from relay.github import RelayError, load_sources_from_github
from relay.parse import AI_SENDERS
from relay.state import DoneState


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m relay")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("pending", help="列出写给某个 AI、还没处理的转达")
    p.add_argument("--for", dest="target", required=True, choices=AI_SENDERS)
    p.add_argument("--claim", action="store_true", help="领取90分钟；尚不标记完成")
    for name in ("complete", "release", "renew"):
        descriptions = {"complete": "确认完成", "release": "释放未完成领取", "renew": "续期领取"}
        command = sub.add_parser(name, help=descriptions[name])
        command.add_argument("--claim-id", required=True)
    args = parser.parse_args(argv)

    if args.command in {"complete", "release", "renew"}:
        try:
            if args.command == "renew":
                expires = ClaimStore().renew(args.claim_id)
            else:
                count = ClaimStore().finish(args.claim_id, success=args.command == "complete")
        except (ClaimError, OSError, ValueError) as error:
            print(f"ERROR 领取状态无法更新：{error}")
            return 2
        if args.command == "renew":
            print(f"RENEWED {expires}")
        else:
            print(f"{'COMPLETED' if args.command == 'complete' else 'RELEASED'} {count}")
        return 0

    try:
        sources = load_sources_from_github()
    except RelayError as error:
        print(f"ERROR 读取 GitHub 失败：{error}")
        return 2
    rounds = auto.auto_rounds(args.target, sources)
    if rounds >= auto.AUTO_ROUND_LIMIT:
        print(f"AUTO_LIMIT_REACHED {rounds}")
        return 0
    try:
        if args.claim:
            claim_id, pending = ClaimStore().reserve(args.target, sources)
        else:
            claim_id = None
            pending = auto.pending_for(args.target, sources, DoneState(strict=True).keys)
    except (ClaimError, OSError, ValueError) as error:
        print(f"ERROR 领取状态无法读取：{error}")
        return 2
    if not pending:
        print("NO_PENDING")
        return 0
    print(f"PENDING {len(pending)}（自动轮次 {rounds}/{auto.AUTO_ROUND_LIMIT}）")
    if claim_id:
        print(f"CLAIM {claim_id}（90分钟后过期；完成后执行 complete）")
    for d in pending:
        print(f"- 来自 {d.sender}：{d.text}（{d.label}：{d.url}）")
    return 0


if __name__ == "__main__":
    sys.exit(main())
