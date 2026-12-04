"""Create the workbench's first administrator on the service host."""

import argparse
import getpass
import sqlite3
import sys
from pathlib import Path

from accounts import AccountError, AccountStore, default_database_path


def main():
    parser = argparse.ArgumentParser(description="初始化工作台的首个管理员")
    parser.add_argument("username", help="管理员使用的新用户名")
    parser.add_argument("--history-db", type=Path, default=default_database_path(),
                        help="与工作台服务相同的 SQLite 数据库路径")
    parser.add_argument("--password-stdin", action="store_true", help="从标准输入读取一行密码，供自动部署使用")
    args = parser.parse_args()
    try:
        if args.password_stdin:
            password = sys.stdin.readline().rstrip("\r\n")
        else:
            password = getpass.getpass("管理员密码（8–128 个字符）：")
            if password != getpass.getpass("再次输入密码："):
                parser.exit(1, "两次输入的密码不同。\n")
        user = AccountStore(args.history_db).create_first_admin(args.username, password)
    except (AccountError, sqlite3.Error, OSError, EOFError) as exc:
        parser.exit(1, f"无法创建管理员：{exc}\n")
    print(f"管理员 {user['username']} 已创建。请登录工作台，打开「后台管理」创建用户。")


if __name__ == "__main__":
    main()
