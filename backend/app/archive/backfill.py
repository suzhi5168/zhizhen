"""把现有值守 JSON 与案卷 JSON 导入归档库。

用法（在 backend 目录）：
    ./.venv/bin/python -m app.archive.backfill
    ARCHIVE_DB=/path/to/test.db ./.venv/bin/python -m app.archive.backfill

可重复执行：alerts / alert_daily 每次清空后重建，runs / samples / cases
按主键或内容哈希幂等写入。
"""

import argparse
import json
import logging
import sys
from datetime import datetime
from pathlib import Path

from ..config import settings
from ..patrol.util import BEIJING, now_iso
from . import query, writer

logger = logging.getLogger(__name__)


def _read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except Exception as exc:  # noqa: BLE001
        logger.warning("跳过 %s：%s", path, exc)
        return None


def _items(path):
    data = _read_json(path)
    if isinstance(data, dict) and isinstance(data.get("items"), list):
        return [item for item in data["items"] if isinstance(item, dict)]
    if isinstance(data, list):
        return [item for item in data if isinstance(item, dict)]
    return []


def _mtime_iso(path):
    try:
        return datetime.fromtimestamp(path.stat().st_mtime, BEIJING).isoformat(timespec="seconds")
    except OSError:
        return now_iso()


def collect():
    runs = _items(settings.patrol_dir / "runs.json")
    incidents = _items(settings.patrol_dir / "incidents.json")
    signatures = _read_json(settings.patrol_dir / "signatures.json")
    cases = []
    for path in sorted(settings.cases_dir.glob("*.json")):
        try:
            text = path.read_text(encoding="utf-8")
            data = json.loads(text)
        except Exception as exc:  # noqa: BLE001
            logger.warning("跳过 %s：%s", path, exc)
            continue
        if isinstance(data, dict) and data.get("id"):
            cases.append((data, text, _mtime_iso(path)))
    return runs, incidents, cases, signatures


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="把 data/patrol/*.json 和 data/cases/*.json 导入 SQLite 归档库"
    )
    parser.add_argument("--db", default="", help="归档库路径，默认用 ARCHIVE_DB 或 data/zhizhen.db")
    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    if args.db:
        settings.archive_db = Path(args.db).expanduser()

    runs, incidents, cases, signatures = collect()
    items = signatures.get("items") if isinstance(signatures, dict) else {}
    if not isinstance(items, dict):
        items = {}
    non_baseline = len(
        [item for item in items.values() if isinstance(item, dict) and not item.get("baseline")]
    )
    print(
        "读取：runs %d，incidents %d，signatures %d（非基线 %d），cases %d"
        % (len(runs), len(incidents), len(items), non_baseline, len(cases))
    )
    writer.backfill(runs, incidents, cases, signatures)
    info = query.stats()
    print("库文件：%s（%d 字节）" % (info["db_path"], info["db_bytes"]))
    print(
        "表行数：runs %(runs)d，alerts %(alerts)d，alert_daily %(alert_daily)d，"
        "alert_round_seen %(alert_round_seen)d，samples %(samples)d，cases %(cases)d" % info
    )
    print(
        "日期：runs %(runs_from)s ~ %(runs_to)s，alerts %(alerts_from)s ~ %(alerts_to)s，"
        "daily %(alert_daily_from)s ~ %(alert_daily_to)s" % info
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
