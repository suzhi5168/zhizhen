"""归档库连接、建表与每日备份。

库文件默认 data/zhizhen.db，可用 ARCHIVE_DB 覆盖。
开 WAL，写操作各自一个事务；读接口只开只读连接。

v3 起告警按 signature 唯一：alerts + alert_daily，样本也按 signature 关联。
正式库还没建过，不兼容旧 v1/v2 的 incidents / incident_rounds 结构。
"""

import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from ..config import settings
from ..patrol.util import BEIJING, now_iso

logger = logging.getLogger(__name__)

SCHEMA_VERSION = 6
BACKUP_KEEP = 30

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS schema_version (
    version INTEGER PRIMARY KEY,
    applied_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS runs (
    t TEXT NOT NULL,
    kinds TEXT NOT NULL,
    errors INTEGER,
    signatures INTEGER,
    severe INTEGER,
    complete INTEGER,
    notes TEXT,
    auto_cases INTEGER,
    incidents INTEGER,
    ai_checked INTEGER,
    ai_downgraded INTEGER,
    ai_upgraded INTEGER,
    noise_downgraded INTEGER,
    error TEXT,
    raw_json TEXT,
    archived_at TEXT,
    PRIMARY KEY (t, kinds)
);

CREATE TABLE IF NOT EXISTS alerts (
    signature TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    service TEXT,
    title TEXT,
    severity TEXT,
    severity_max TEXT,
    status TEXT,
    ai_category TEXT,
    ai_reason TEXT,
    actionable INTEGER,
    first_seen TEXT,
    last_seen TEXT,
    total_count_est REAL NOT NULL DEFAULT 0,
    days_seen INTEGER NOT NULL DEFAULT 0,
    latest_incident_id TEXT,
    incident_ids TEXT NOT NULL DEFAULT '[]',
    case_ids TEXT NOT NULL DEFAULT '[]',
    updated_at TEXT,
    raw_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_alerts_last_seen ON alerts(last_seen);
CREATE INDEX IF NOT EXISTS idx_alerts_severity ON alerts(severity);
CREATE INDEX IF NOT EXISTS idx_alerts_service ON alerts(service);

CREATE TABLE IF NOT EXISTS alert_daily (
    signature TEXT NOT NULL,
    day TEXT NOT NULL,
    count_est REAL NOT NULL DEFAULT 0,
    rounds INTEGER NOT NULL DEFAULT 0,
    severity_max TEXT,
    first_seen TEXT,
    last_seen TEXT,
    PRIMARY KEY (signature, day)
);

CREATE INDEX IF NOT EXISTS idx_alert_daily_day ON alert_daily(day);

CREATE TABLE IF NOT EXISTS alert_round_seen (
    signature TEXT NOT NULL,
    round_t TEXT NOT NULL,
    day TEXT NOT NULL,
    recorded_at TEXT,
    PRIMARY KEY (signature, round_t)
);

CREATE INDEX IF NOT EXISTS idx_alert_round_seen_day ON alert_round_seen(day);

CREATE TABLE IF NOT EXISTS samples (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    signature TEXT NOT NULL,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    content_hash TEXT NOT NULL,
    log_time TEXT,
    trace_id TEXT,
    thread TEXT,
    logger TEXT,
    stack TEXT,
    first_seen TEXT,
    last_seen TEXT,
    hits INTEGER NOT NULL DEFAULT 1,
    created_at TEXT,
    UNIQUE (signature, kind, content_hash)
);

CREATE INDEX IF NOT EXISTS idx_samples_signature ON samples(signature);

CREATE TABLE IF NOT EXISTS cases (
    id TEXT PRIMARY KEY,
    status TEXT,
    source TEXT,
    module TEXT NOT NULL DEFAULT 'auto_patrol',
    created_at TEXT,
    question TEXT,
    conclusion TEXT,
    report_title TEXT,
    updated_at TEXT,
    series_id TEXT,
    episode_no INTEGER DEFAULT 1,
    previous_case_id TEXT,
    current_run_id TEXT,
    current_diagnosis_id TEXT,
    raw_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_cases_created_at ON cases(created_at);

CREATE TABLE IF NOT EXISTS alert_series_state (
    signature TEXT PRIMARY KEY,
    signature_version INTEGER NOT NULL DEFAULT 2,
    match_json TEXT NOT NULL DEFAULT '{}',
    current_case_id TEXT,
    current_diagnosis_id TEXT,
    current_episode_started_at TEXT,
    last_seen_at TEXT,
    last_case_id TEXT,
    current_episode_no INTEGER NOT NULL DEFAULT 0,
    resolved_at TEXT,
    resolution_reason TEXT NOT NULL DEFAULT '',
    lifecycle_status TEXT NOT NULL DEFAULT 'active',
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alert_occurrences (
    id TEXT PRIMARY KEY,
    series_id TEXT NOT NULL,
    occurrence_key TEXT NOT NULL,
    observed_at TEXT NOT NULL,
    first_seen_at TEXT,
    last_seen_at TEXT,
    count INTEGER NOT NULL DEFAULT 0,
    count_kind TEXT NOT NULL DEFAULT 'reported',
    samples_json TEXT NOT NULL DEFAULT '[]',
    source_record_ids_json TEXT NOT NULL DEFAULT '[]',
    facts_json TEXT NOT NULL DEFAULT '{}',
    case_id TEXT,
    diagnosis_id TEXT,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (series_id, occurrence_key)
);

CREATE INDEX IF NOT EXISTS idx_alert_occurrences_series ON alert_occurrences (series_id, observed_at);
CREATE INDEX IF NOT EXISTS idx_alert_occurrences_case ON alert_occurrences (case_id, observed_at);

CREATE TABLE IF NOT EXISTS investigation_runs (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    series_id TEXT,
    run_no INTEGER NOT NULL DEFAULT 1,
    question TEXT NOT NULL DEFAULT '',
    trigger_type TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'running',
    backend TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    started_at TEXT NOT NULL,
    ended_at TEXT,
    stop_reason TEXT NOT NULL DEFAULT '',
    budget_sec INTEGER NOT NULL DEFAULT 0,
    prompt_version TEXT NOT NULL DEFAULT '',
    conclusion TEXT NOT NULL DEFAULT '',
    report_title TEXT NOT NULL DEFAULT '',
    error_message TEXT NOT NULL DEFAULT '',
    occurrence_id TEXT,
    trigger_reason TEXT NOT NULL DEFAULT '',
    evidence_json TEXT NOT NULL DEFAULT '[]',
    raw_result_json TEXT NOT NULL DEFAULT '{}',
    UNIQUE (case_id, run_no)
);

CREATE INDEX IF NOT EXISTS idx_investigation_runs_case ON investigation_runs (case_id, run_no);

CREATE TABLE IF NOT EXISTS patrol_executions (
    id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    summary_json TEXT NOT NULL DEFAULT '{}',
    error_message TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_patrol_executions_started ON patrol_executions(started_at);

CREATE TABLE IF NOT EXISTS diagnoses (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    run_id TEXT,
    version_no INTEGER NOT NULL DEFAULT 1,
    title TEXT NOT NULL DEFAULT '',
    conclusion TEXT NOT NULL DEFAULT '',
    direct_confirmed INTEGER NOT NULL DEFAULT 0,
    root_cause_confirmed INTEGER NOT NULL DEFAULT 0,
    diagnosis_status TEXT NOT NULL DEFAULT '',
    findings_json TEXT NOT NULL DEFAULT '[]',
    unknowns_json TEXT NOT NULL DEFAULT '[]',
    code_verified INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    UNIQUE (case_id, version_no)
);

CREATE INDEX IF NOT EXISTS idx_diagnoses_case ON diagnoses (case_id, version_no);

CREATE TABLE IF NOT EXISTS case_outputs (
    id TEXT PRIMARY KEY,
    case_id TEXT NOT NULL,
    run_id TEXT,
    diagnosis_id TEXT,
    kind TEXT NOT NULL,
    audience TEXT NOT NULL,
    schema_version INTEGER NOT NULL DEFAULT 2,
    renderer_version TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL DEFAULT '{}',
    rendered_text TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    supersedes_id TEXT,
    UNIQUE (run_id, kind)
);

CREATE INDEX IF NOT EXISTS idx_case_outputs_case ON case_outputs (case_id, created_at);

CREATE TABLE IF NOT EXISTS pet_state (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    mood INTEGER NOT NULL DEFAULT 88,
    energy INTEGER NOT NULL DEFAULT 90,
    satiety INTEGER NOT NULL DEFAULT 82,
    sleeping INTEGER NOT NULL DEFAULT 0,
    proactive_mode TEXT NOT NULL DEFAULT 'normal',
    dingtalk_persona INTEGER NOT NULL DEFAULT 0,
    voice_preset TEXT NOT NULL DEFAULT 'loli_xiaoyi',
    pos_x REAL,
    pos_y REAL,
    last_user_seen_at TEXT,
    last_user_chat_at TEXT,
    last_patrol_seen_at TEXT,
    feed_count INTEGER NOT NULL DEFAULT 0,
    pat_count INTEGER NOT NULL DEFAULT 0,
    updated_at TEXT
);

CREATE TABLE IF NOT EXISTS pet_notes (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    source TEXT NOT NULL DEFAULT 'user',
    content TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_pet_notes_created_at ON pet_notes(created_at);

CREATE TABLE IF NOT EXISTS pet_diaries (
    day TEXT PRIMARY KEY,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    mood_tag TEXT NOT NULL DEFAULT '元气满满',
    patrol_runs INTEGER NOT NULL DEFAULT 0,
    alert_count INTEGER NOT NULL DEFAULT 0,
    case_count INTEGER NOT NULL DEFAULT 0,
    token_total INTEGER NOT NULL DEFAULT 0,
    title TEXT NOT NULL,
    content TEXT NOT NULL,
    feeling TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS pet_todos (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    title TEXT NOT NULL,
    due_at TEXT,
    done INTEGER NOT NULL DEFAULT 0,
    reminded_at TEXT,
    created_at TEXT NOT NULL,
    done_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_pet_todos_done_due ON pet_todos(done, due_at);

CREATE TABLE IF NOT EXISTS pet_chat_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL,
    role TEXT NOT NULL,
    content TEXT NOT NULL,
    thought TEXT NOT NULL DEFAULT '',
    anim TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_pet_chat_created_at ON pet_chat_history(created_at);
"""

_init_lock = threading.Lock()
_ready_paths = set()


def database_path():
    return Path(settings.archive_db)


def initialize():
    """Run explicit schema migration from writable startup, not from read paths."""
    _init_database(database_path())


def _samples_is_legacy(conn):
    """旧库 samples 以 incident_id 关联；v3 改为 signature。"""
    columns = {row[1] for row in conn.execute("PRAGMA table_info(samples)")}
    return bool(columns) and "signature" not in columns


def _init_database(path):
    """按路径只初始化一次；schema 全部 IF NOT EXISTS，可重复执行。"""
    with _init_lock:
        key = str(path)
        if key in _ready_paths and path.exists():
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(str(path), timeout=10)
        try:
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            if _samples_is_legacy(conn):
                # 旧测试库不做数据迁移，直接重建样本表。
                conn.execute("DROP TABLE IF EXISTS samples")
            conn.executescript(SCHEMA_SQL)
            pet_cols = {row[1] for row in conn.execute("PRAGMA table_info(pet_state)")}
            if pet_cols and "voice_preset" not in pet_cols:
                conn.execute("ALTER TABLE pet_state ADD COLUMN voice_preset TEXT NOT NULL DEFAULT 'loli_xiaoyi'")
            case_cols = {row[1] for row in conn.execute("PRAGMA table_info(cases)")}
            if case_cols and "module" not in case_cols:
                conn.execute("ALTER TABLE cases ADD COLUMN module TEXT NOT NULL DEFAULT 'auto_patrol'")
            for column, definition in (
                ("series_id", "TEXT"),
                ("episode_no", "INTEGER DEFAULT 1"),
                ("previous_case_id", "TEXT"),
                ("current_run_id", "TEXT"),
                ("current_diagnosis_id", "TEXT"),
            ):
                if case_cols and column not in case_cols:
                    conn.execute("ALTER TABLE cases ADD COLUMN %s %s" % (column, definition))
            occurrence_columns = {row[1] for row in conn.execute("PRAGMA table_info(alert_occurrences)")}
            if "facts_json" not in occurrence_columns:
                conn.execute("ALTER TABLE alert_occurrences ADD COLUMN facts_json TEXT NOT NULL DEFAULT '{}'")
            run_columns = {row[1] for row in conn.execute("PRAGMA table_info(investigation_runs)")}
            for column, definition in (
                ("occurrence_id", "TEXT"),
                ("trigger_reason", "TEXT NOT NULL DEFAULT ''"),
                ("evidence_json", "TEXT NOT NULL DEFAULT '[]'"),
                ("raw_result_json", "TEXT NOT NULL DEFAULT '{}'"),
            ):
                if column not in run_columns:
                    conn.execute("ALTER TABLE investigation_runs ADD COLUMN %s %s" % (column, definition))
            if "evidence_json" not in run_columns:
                conn.execute("""
                    UPDATE investigation_runs AS r
                    SET evidence_json = COALESCE((
                        SELECT CASE WHEN json_array_length(c.raw_json, '$.investigation_evidence') > 0
                            THEN json_extract(c.raw_json, '$.investigation_evidence')
                            ELSE json_extract(c.raw_json, '$.evidence') END
                        FROM cases AS c WHERE c.id = r.case_id AND c.current_run_id = r.id AND json_valid(c.raw_json)
                    ), '[]')
                """)
            conn.execute(
                "INSERT OR IGNORE INTO schema_version (version, applied_at) VALUES (?, ?)",
                (SCHEMA_VERSION, now_iso()),
            )
            conn.commit()
        finally:
            conn.close()
        _ready_paths.add(key)


def _prune_backups(directory):
    try:
        files = sorted(directory.glob("zhizhen-*.db"), key=lambda item: item.name)
    except OSError:
        return
    for old in files[:-BACKUP_KEEP]:
        try:
            old.unlink()
        except OSError:
            pass


def _backup_once_per_day(conn, path):
    """每天第一次写库前用 sqlite3 backup() 复制一份；失败只记日志，不挡写入。"""
    try:
        today = datetime.now(BEIJING).strftime("%Y%m%d")
        directory = path.parent / "backup"
        target = directory / ("zhizhen-%s.db" % today)
        if target.exists():
            return
        directory.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".tmp")
        try:
            tmp.unlink()
        except OSError:
            pass
        dest = sqlite3.connect(str(tmp))
        try:
            conn.backup(dest)
        finally:
            dest.close()
        os.replace(str(tmp), str(target))
        _prune_backups(directory)
        logger.info("归档库已备份：%s", target)
    except Exception as exc:  # noqa: BLE001
        logger.warning("归档库备份失败：%s", exc)


@contextmanager
def write_conn():
    """写事务：建库（首次）、每日备份、BEGIN IMMEDIATE，异常整体回滚。"""
    path = database_path()
    _init_database(path)
    conn = sqlite3.connect(str(path), timeout=15)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=8000")
        _backup_once_per_day(conn, path)
        conn.execute("BEGIN IMMEDIATE")
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def read_conn():
    """只读连接；库文件不存在时返回 None，不创建空库。"""
    path = database_path()
    if not path.exists():
        return None
    conn = sqlite3.connect(str(path), timeout=5)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    conn.execute("PRAGMA query_only=ON")
    return conn
