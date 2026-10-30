"""命令行：python -m exchange check —— 只读检查欧易连接（默认模拟盘，不下单）。"""

import argparse
import sys

from exchange import okx

LIVE_WARNING = """
!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
!!  LIVE_TRADING=true：现在连接的是欧易【实盘】账户（只读检查，不下单）  !!
!!  确认这是你想要的；平时请保持 LIVE_TRADING 未设置或为 false。        !!
!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!!
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m exchange", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="只读检查：公开行情、Key 权限、账户配置、USDT 余额")
    sub.add_parser("diagnose", help="Key 连不上时用：检查格式，并判断是模拟盘还是实盘的 Key")
    args = parser.parse_args(argv)

    env = okx.load_env()
    if args.command == "diagnose":
        print("诊断（只读，不下单，不显示密钥）：")
        for line in okx.shape_report(env):
            print("  " + line)
        if okx.has_keys(env):
            for line in okx.environment_report(env):
                print("  " + line)
        print("\n模拟盘那一行是 ✓ 就说明 Key 没问题，再运行 python -m exchange check。")
        return 0
    if okx.live_trading(env):
        print(LIVE_WARNING)
    else:
        print("模式：欧易【模拟盘】（默认；实盘需要显式设置 LIVE_TRADING=true）")
    report = okx.check(okx.make_client(env), env)
    for line in report.lines:
        print("  ✓ " + line)
    for problem in report.problems:
        print("  ✕ " + problem)
    print("\n结论：" + ("连接正常" if report.ok else "有问题，见上面 ✕ 的条目"))
    return 0 if report.ok else 1


if __name__ == "__main__":
    sys.exit(main())
