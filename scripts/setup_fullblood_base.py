"""Create a dedicated Feishu Base once, only after explicit operator confirmation."""
import argparse
import asyncio
import json
import os
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from features.fullblood import bitable, feishu


def preview():
    return {"tables": bitable.TABLES, "fields": list(bitable.fields({}, "")),
            "requests_sent": 0, "credentials_read": False}


async def create(output, client, *, folder=""):
    config = client.config
    bitable.valid_id(config.app_id)
    if not config.secret or config.base or config.detail or config.summary:
        raise ValueError("requires unconfigured destination and app credentials")
    if folder:
        bitable.valid_id(folder)
    path = Path(output).expanduser()
    parent = path.parent.resolve(strict=True)
    if not path.name or parent.is_relative_to(ROOT) or any((p / ".git").exists() for p in (parent, *parent.parents)):
        raise ValueError("choose a new file outside source control")
    # Reserve before any request. A partial receipt is a reason to check Feishu, never to retry blindly.
    fd = os.open(parent / path.name, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as target:
        written = set()

        def checkpoint(ids):
            for name, value in ids.items():
                if name not in written:
                    target.write(f"EVAL_FULLBLOOD_{name}={bitable.valid_id(value)}\n")
                    written.add(name)
            target.flush()
            os.fsync(target.fileno())

        target.write("# Eval 渠道测试与人工核验。仅在末行标记完成时使用。\n")
        checkpoint({})
        await bitable.create_tables(client, checkpoint, folder=folder)
        target.write("# complete\n")
        checkpoint({})


def main():
    parser = argparse.ArgumentParser(description="默认只预览独立表结构，不读取配置或访问飞书。")
    parser.add_argument("--confirm-create", action="store_true", help="确认在飞书新建一份独立多维表和两张业务表")
    parser.add_argument("--output", help="保存配置的全新仓外文件，父目录须已存在")
    args = parser.parse_args()
    if not args.confirm_create:
        print(json.dumps(preview(), ensure_ascii=False))
        return 0
    if not args.output:
        parser.error("确认建表时必须指定 --output")
    try:
        asyncio.run(create(args.output, feishu.Client(feishu.Config.load()),
                           folder=os.getenv("EVAL_FULLBLOOD_FOLDER_TOKEN", "").strip()))
    except (Exception, KeyboardInterrupt):
        print("未确认建表完成。请核对应用权限、目标文件和飞书中的现有表。结果不明确时请勿重复创建。", file=sys.stderr)
        return 1
    print("独立表已创建。配置已写入指定文件，请按文档检查访问权限后再启用。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
