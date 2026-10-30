"""命令行：python -m relay pending --for Claude [--claim]

给定时任务用：列出写给某个 AI、还没处理的转达。--claim 会把列出的条目标记为已处理
（写进本机转达板的记录），这样转达板上不会再提示 Misaka 手动转达，定时任务也不会重复处理。
"""

import argparse
import sys

from relay import auto
from relay.github import RelayError, load_sources_from_github
from relay.parse import AGENTS
from relay.state import DoneState


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m relay")
    sub = parser.add_subparsers(dest="command", required=True)
    p = sub.add_parser("pending", help="列出写给某个 AI、还没处理的转达")
    p.add_argument("--for", dest="target", required=True, choices=AGENTS)
    p.add_argument("--claim", action="store_true", help="同时标记为已处理")
    args = parser.parse_args(argv)

    try:
        sources = load_sources_from_github()
    except RelayError as error:
        print(f"ERROR 读取 GitHub 失败：{error}")
        return 2
    rounds = auto.auto_rounds(args.target, sources)
    if rounds >= auto.AUTO_ROUND_LIMIT:
        print(f"AUTO_LIMIT_REACHED {rounds}")
        return 0
    state = DoneState()
    pending = auto.pending_for(args.target, sources, state.keys)
    if not pending:
        print("NO_PENDING")
        return 0
    print(f"PENDING {len(pending)}（自动轮次 {rounds}/{auto.AUTO_ROUND_LIMIT}）")
    for d in pending:
        print(f"- 来自 {d.sender}：{d.text}（{d.label}：{d.url}）")
        if args.claim:
            state.mark(d)
    return 0


if __name__ == "__main__":
    sys.exit(main())
